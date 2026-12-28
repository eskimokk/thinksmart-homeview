import asyncio
from collections import deque
from contextlib import asynccontextmanager
import logging
import platform
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.config import AppConfig, config_store, resolve_dashscope_host
from app.services.asr_client import asr_client
from app.services.audio_frontend import AudioFrontend, SAMPLE_RATE
from app.services.capability_registry import capability_registry
from app.services.echo_cancellation import CapturedAudio, SpeakerEchoCancellation
from app.services.ha_client import ha_client
from app.services.hardware import hardware_service
from app.services.mpv_player import mpv_player
from app.services.tts_service import tts_service
from app.services.voice_agent import voice_agent
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.voice_listener")

DEFAULT_KWS_MODEL_DIR = (
    Path(__file__).resolve().parent.parent.parent
    / "models"
    / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
)
KEYWORDS_FILE = Path(__file__).resolve().parent.parent.parent / "models" / "thinksmart_keywords.txt"
BLOCK_SAMPLES = 1600  # 100 ms per chunk @ 16 kHz
PRE_ROLL_BLOCKS = 8  # 800 ms for the denoiser and speech detector to recognize short, quiet commands
MAX_UTTERANCE_BLOCKS = 100  # 10.0 s hard cap
END_SILENCE_BLOCKS = 8  # 0.15 s Silero hangover + 0.8 s = ~0.95 s crisp endpoint
START_TIMEOUT_BLOCKS = 50  # 5.0 s waiting for user speech
_MEANINGFUL_TEXT_RE = re.compile(r"[\w\u4e00-\u9fff]")

try:
    import numpy as np  # type: ignore
    import sounddevice as sd  # type: ignore

    HAS_SOUNDDEVICE = True
except Exception:
    HAS_SOUNDDEVICE = False

try:
    import sherpa_onnx  # type: ignore

    HAS_SHERPA = True
except Exception:
    HAS_SHERPA = False


def _kws_signature(cfg: AppConfig) -> tuple[Any, ...]:
    vc = cfg.voice
    return (vc.enabled, vc.kws_enabled, vc.wake_word, vc.wake_word_pinyin, vc.kws_threshold, vc.kws_model_dir)


AEC_RECHECK_SECONDS = 10.0
NATIVE_SINK_PREFIX = "alsa_output.platform-c051000."


def _native_aec_output() -> bool:
    device = config_store.config.music.audio_device.lower()
    return device == "pipewire" or NATIVE_SINK_PREFIX in device


def _aec_reference_sink() -> str | None:
    if not config_store.config.voice.aec_enabled or platform.system() != "Linux" or not _native_aec_output():
        return None
    try:
        sink = subprocess.run(
            ["pactl", "get-default-sink"], capture_output=True, text=True, timeout=2, check=True,
        ).stdout.strip()
        if sink.startswith(NATIVE_SINK_PREFIX):
            return sink
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _select_input_device_and_channels() -> tuple[int | None, int, bool]:
    """Returns (device_idx, channels, using_aec_mic). Prefers 2ch PipeWire ALSA bridge on Linux.

    Software AEC is applied after capture; keep the native PCM open.
    """
    if not HAS_SOUNDDEVICE:
        return None, 1, False
    try:
        devices = sd.query_devices()
        if platform.system() == "Linux":
            # PipeWire-ALSA preserves the UCM HiFi routing and resamples to 16 kHz.
            for preferred in ("pipewire", "pulse", "default"):
                for idx, dev in enumerate(devices):
                    max_ch = int(dev.get("max_input_channels", 0))
                    if max_ch > 0 and str(dev.get("name", "")).strip().lower() == preferred:
                        for channels in (2, 1):
                            if max_ch < channels:
                                continue
                            try:
                                sd.check_input_settings(device=idx, channels=channels, samplerate=SAMPLE_RATE, dtype="float32")
                                return idx, channels, False
                            except Exception:
                                continue

            # Only fall back to a hardware input that supports the capture format.
            for idx, dev in enumerate(devices):
                max_ch = int(dev.get("max_input_channels", 0))
                for channels in (2, 1):
                    if max_ch >= channels:
                        try:
                            sd.check_input_settings(device=idx, channels=channels, samplerate=SAMPLE_RATE, dtype="float32")
                            return idx, channels, False
                        except Exception:
                            continue

        default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
        if isinstance(default_in, int) and 0 <= default_in < len(devices):
            max_ch = int(devices[default_in].get("max_input_channels", 1))
            ch = 2 if (platform.system() == "Linux" and max_ch >= 2) else 1
            return None, ch, False
    except Exception:
        pass
    return None, 1, False


def _make_drop_oldest_callback(loop: asyncio.AbstractEventLoop, audio_q: asyncio.Queue[Any], timestamped: bool = False):
    """Thread-safe sounddevice callback that drops oldest frame on overflow instead of raising QueueFull."""

    def _cb(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
        frame = indata.copy()
        if timestamped:
            frame = CapturedAudio(frame, time.monotonic())

        def _enqueue() -> None:
            if audio_q.full():
                try:
                    audio_q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                audio_q.put_nowait(frame)
            except asyncio.QueueFull:
                pass

        try:
            loop.call_soon_threadsafe(_enqueue)
        except RuntimeError:
            # The capture callback can race with shutdown of the asyncio loop.
            pass

    return _cb


@asynccontextmanager
async def _open_input_stream(**kwargs):
    """PortAudio may block while PipeWire negotiates a device on cold boot."""
    def open_stream():
        stream = sd.InputStream(**kwargs)
        stream.__enter__()
        return stream

    pending = asyncio.create_task(asyncio.to_thread(open_stream))
    try:
        stream = await asyncio.shield(pending)
    except asyncio.CancelledError:
        # The native open cannot be canceled by asyncio. Reap it when it returns.
        def close_late(task):
            if not task.cancelled() and task.exception() is None:
                asyncio.create_task(asyncio.to_thread(task.result().__exit__, None, None, None))
        pending.add_done_callback(close_late)
        raise
    try:
        yield stream
    finally:
        await asyncio.to_thread(stream.__exit__, None, None, None)


def _decode_kws_streams(spotter: Any, streams: list[Any], audio_streams: list[Any]) -> str:
    """Feeds 1 or 2 clean audio streams (dual_channel / mono / broadside) into parallel KWS streams."""
    active = streams[:len(audio_streams)]
    for st, samples in zip(active, audio_streams):
        st.accept_waveform(SAMPLE_RATE, samples)
    while ready := [st for st in active if spotter.is_ready(st)]:
        spotter.decode_streams(ready)
    for st in active:
        result = spotter.get_result(st)
        if result:
            for s in streams:
                spotter.reset_stream(s)
            return str(result).strip()
    return ""


def _float_to_pcm16(samples: Any) -> bytes:
    if samples.size == 0:
        return b""
    return (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def _should_end_utterance(speech_started: bool, silence_blocks: int, total_blocks: int) -> bool:
    return (
        total_blocks >= MAX_UTTERANCE_BLOCKS
        or (speech_started and silence_blocks >= END_SILENCE_BLOCKS)
        or (not speech_started and total_blocks >= START_TIMEOUT_BLOCKS)
    )


class VoiceListener:
    """Single owner of voice session lifecycle: 2ch native capture + software AEC -> Dual-Channel KWS -> Wake-Word DOA Lock ->
    Dual-Mic Beamforming + GTCRN ENC + Silero VAD -> Pre-roll lazy Bailian Streaming ASR + AEC-guarded Barge-in."""

    def __init__(self) -> None:
        vc = config_store.config.voice
        self._frontend = AudioFrontend(mic_distance_m=vc.mic_distance_m, vad_threshold=vc.vad_threshold)

        self._listening: bool = False
        self._stop_event: asyncio.Event = asyncio.Event()
        self._kws_task: asyncio.Task[None] | None = None
        self._kws_running: bool = False
        self._kws_error: str = ""
        self._using_aec_mic: bool = False
        self._aec_route_changed = asyncio.Event()
        self._echo: SpeakerEchoCancellation | None = None
        self._next_aec_check = 0.0
        self._capture_channels = 2

        self._response_task: asyncio.Task[dict[str, Any]] | None = None
        self._manual_trigger_event: asyncio.Event = asyncio.Event()
        self._manual_result_future: asyncio.Future[dict[str, Any]] | None = None
        self._barge_in_count: int = 0
        self._session_lock = asyncio.Lock()
        self._last_capture: dict[str, Any] = {"state": "idle", "frames": 0, "speech_frames": 0, "input_rms_max": 0.0, "processed_rms_max": 0.0}

    async def on_config_updated(self, prev: AppConfig, saved: AppConfig) -> None:
        if (prev.voice.aec_enabled, prev.music.audio_device) != (
            saved.voice.aec_enabled, saved.music.audio_device
        ):
            self._aec_route_changed.set()
        if (saved.voice.mic_distance_m, saved.voice.vad_threshold) != (
            prev.voice.mic_distance_m,
            prev.voice.vad_threshold,
        ):
            await self.sync_frontend_config()
        if _kws_signature(saved) != _kws_signature(prev):
            await self.restart_kws_daemon()

    async def _close_aec(self) -> None:
        echo, self._echo = self._echo, None
        self._using_aec_mic = False
        if echo is not None:
            await echo.close()

    async def _clean_capture_frame(self, frame: Any) -> Any:
        if not isinstance(frame, CapturedAudio):
            return frame
        now = time.monotonic()
        if now >= self._next_aec_check or self._aec_route_changed.is_set():
            self._next_aec_check = now + AEC_RECHECK_SECONDS
            self._aec_route_changed.clear()
            sink = await asyncio.to_thread(_aec_reference_sink)
            if self._echo is not None and (
                self._echo.sink != sink or self._echo.task.done()
                or now - self._echo.last_reference_at > 2.0
            ):
                await self._close_aec()
            if sink and self._echo is None:
                try:
                    self._echo = SpeakerEchoCancellation(sink, self._capture_channels)
                    self._echo.start()
                    logger.info("Started software AEC for %s", sink)
                except (OSError, RuntimeError) as exc:
                    logger.warning("Software AEC unavailable: %s", exc)
        if self._echo is None:
            return frame.samples
        try:
            output = await self._echo.clean(frame)
        except Exception:
            logger.exception("AEC reference processing failed; keeping native microphone open")
            await self._close_aec()
            return frame.samples
        self._using_aec_mic = self._echo.active
        return output

    def _resolve_kws_dir(self) -> Path | None:
        raw = config_store.config.voice.kws_model_dir.strip()
        if raw:
            p = Path(raw).expanduser()
            if p.exists():
                return p
        return DEFAULT_KWS_MODEL_DIR if DEFAULT_KWS_MODEL_DIR.exists() else None

    def _find_model_file(self, model_dir: Path, prefix: str) -> str:
        int8 = sorted(model_dir.glob(f"{prefix}*.int8.onnx"))
        if int8:
            return str(int8[0])
        full = sorted(model_dir.glob(f"{prefix}*.onnx"))
        if full:
            return str(full[0])
        raise FileNotFoundError(f"Missing {prefix}*.onnx in {model_dir}")

    def _build_spotter(self) -> Any:
        model_dir = self._resolve_kws_dir()
        if not model_dir:
            raise FileNotFoundError("未找到 sherpa-onnx 中文唤醒词模型目录")

        vc = config_store.config.voice
        pinyin = vc.wake_word_pinyin.strip() or "n ǐ h ǎo x iǎo l iú"
        label = (vc.wake_word.strip() or "你好小刘").replace(" ", "_")
        KEYWORDS_FILE.parent.mkdir(parents=True, exist_ok=True)
        KEYWORDS_FILE.write_text(f"{pinyin} @{label}\n", encoding="utf-8")

        return sherpa_onnx.KeywordSpotter(
            tokens=str(model_dir / "tokens.txt"),
            encoder=self._find_model_file(model_dir, "encoder"),
            decoder=self._find_model_file(model_dir, "decoder"),
            joiner=self._find_model_file(model_dir, "joiner"),
            # Encoder/decoder/joiner each create an ONNX Runtime thread pool.
            # On the A53 a single thread avoids three busy-waiting workers;
            # batch the two mic streams to amortize inference overhead.
            num_threads=1,
            max_active_paths=4,
            keywords_file=str(KEYWORDS_FILE),
            keywords_score=1.5,
            keywords_threshold=float(vc.kws_threshold or 0.25),
            provider="cpu",
        )

    def _barge_in_state(self) -> tuple[bool, str]:
        """Automatic KWS barge-in requires closed AEC loop to prevent TTS self-triggering."""
        vc = config_store.config.voice
        if not vc.barge_in_enabled:
            return False, "disabled"
        if not vc.aec_enabled:
            return False, "已关闭 AEC，播报期自动抑制防自唤醒"
        if "bluez_output" in config_store.config.music.audio_device.lower():
            return False, "蓝牙音箱模式无 AEC，播报期自动抑制防自唤醒"
        if not _native_aec_output():
            return False, "当前音频输出与本机扬声器 AEC 参考不匹配"
        if not self._using_aec_mic:
            return False, "当前采音无有效扬声器参考，播报期自动抑制防自唤醒"
        return True, ""

    def _kws_blocked(self) -> bool:
        """Without AEC, allow a new keyword during silent ASR/LLM/TTS processing."""
        if self._barge_in_state()[0]:
            return False
        if tts_service.echo_guard_active():
            return True
        return (
            not config_store.config.voice.barge_in_enabled
            and self._response_task is not None
            and not self._response_task.done()
        )

    async def sync_frontend_config(self) -> None:
        vc = config_store.config.voice
        await asyncio.to_thread(self._frontend.configure, vc.mic_distance_m, vc.vad_threshold)

    def _resolve_manual_future(self, result: dict[str, Any]) -> None:
        fut = self._manual_result_future
        self._manual_result_future = None
        self._manual_trigger_event.clear()
        if fut is not None and not fut.done():
            fut.set_result(result)

    async def start_kws_daemon(self) -> None:
        await self.sync_frontend_config()
        vc = config_store.config.voice
        if not (vc.enabled and vc.kws_enabled and HAS_SHERPA and HAS_SOUNDDEVICE):
            self._kws_running = False
            return
        if not self._resolve_kws_dir():
            self._kws_running = False
            self._kws_error = "未找到唤醒模型目录"
            return
        if self._kws_task and not self._kws_task.done():
            return
        self._kws_error = ""
        self._kws_task = asyncio.create_task(self._kws_loop())

    async def stop_kws_daemon(self) -> None:
        self._kws_running = False
        self._stop_event.set()
        self._resolve_manual_future({"ok": False, "error": "语音监听服务已停止"})
        if self._kws_task:
            self._kws_task.cancel()
            try:
                await self._kws_task
            except asyncio.CancelledError:
                pass
            self._kws_task = None
        await self.interrupt_active_response()

    async def restart_kws_daemon(self) -> None:
        await self.stop_kws_daemon()
        await self.start_kws_daemon()

    async def interrupt_active_response(self) -> bool:
        """Immediately stop ongoing TTS playback and cancel any in-flight LLM/TTS response task (Barge-in)."""
        stopped = tts_service.stop_playback()
        task = self._response_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            if self._response_task is task:
                self._response_task = None
            stopped = True
        if stopped:
            self._barge_in_count += 1
            logger.info("Voice barge-in executed (#%d)", self._barge_in_count)
        return stopped

    def _drain_queue(self, q: asyncio.Queue[Any]) -> None:
        while not q.empty():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def _capture_utterance(
        self,
        audio_q: asyncio.Queue[Any],
        on_partial: Callable[[str], Awaitable[None]],
    ) -> tuple[bool, asyncio.Task[str] | None]:
        """Shared VAD endpointing loop with pre-roll; connects to ASR on detected speech."""
        vc = config_store.config.voice
        pre_roll: deque[bytes] = deque(maxlen=PRE_ROLL_BLOCKS)
        pcm_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        stream_task: asyncio.Task[str] | None = None

        speech_started = False
        silence_blocks = 0
        total_blocks = 0
        diagnostics = {"state": "capturing", "frames": 0, "speech_frames": 0, "input_rms_max": 0.0, "processed_rms_max": 0.0}
        self._last_capture = diagnostics

        try:
            while not self._stop_event.is_set():
                if stream_task is not None and stream_task.done():
                    # Surface early ASR failures (bad key / network down / task-failed) immediately.
                    break
                try:
                    frame = await asyncio.wait_for(audio_q.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    total_blocks += 2.5
                    if speech_started:
                        silence_blocks += 2.5
                    if _should_end_utterance(speech_started, int(silence_blocks), int(total_blocks)):
                        break
                    continue

                frame = await self._clean_capture_frame(frame)
                enhanced, is_speech = await asyncio.to_thread(
                    self._frontend.process_asr_frame,
                    frame,
                    vc.beamforming_enabled,
                    vc.enc_enabled,
                )
                diagnostics["frames"] += 1
                diagnostics["speech_frames"] += int(is_speech)
                if frame.size:
                    diagnostics["input_rms_max"] = max(diagnostics["input_rms_max"], float(np.sqrt(np.mean(frame * frame))))
                if enhanced.size:
                    diagnostics["processed_rms_max"] = max(diagnostics["processed_rms_max"], float(np.sqrt(np.mean(enhanced * enhanced))))
                if self._stop_event.is_set():
                    break
                pcm_bytes = _float_to_pcm16(enhanced)
                total_blocks += 1

                if is_speech:
                    if not speech_started:
                        speech_started = True
                        for pre in pre_roll:
                            pcm_queue.put_nowait(pre)
                        pre_roll.clear()
                        stream_task = asyncio.create_task(
                            asr_client.stream_pcm_dashscope(pcm_queue, on_partial=on_partial)
                        )
                    silence_blocks = 0
                    if pcm_bytes:
                        await pcm_queue.put(pcm_bytes)
                elif speech_started:
                    silence_blocks += 1
                    if pcm_bytes:
                        await pcm_queue.put(pcm_bytes)
                elif pcm_bytes:
                    pre_roll.append(pcm_bytes)

                if _should_end_utterance(speech_started, int(silence_blocks), int(total_blocks)):
                    break

            if self._stop_event.is_set():
                diagnostics["state"] = "interrupted"
                if stream_task is not None:
                    stream_task.cancel()
                    await asyncio.gather(stream_task, return_exceptions=True)
                return False, None
            if speech_started and stream_task is not None:
                tail = await asyncio.to_thread(self._frontend.flush_asr, vc.enc_enabled)
                tail_pcm = _float_to_pcm16(tail)
                if tail_pcm:
                    await pcm_queue.put(tail_pcm)
                await pcm_queue.put(None)

            diagnostics["state"] = "recognizing" if speech_started else "no_speech"
            return speech_started, stream_task
        except BaseException:
            diagnostics["state"] = "interrupted" if self._stop_event.is_set() else "capture_error"
            if stream_task and not stream_task.done():
                stream_task.cancel()
                await asyncio.gather(stream_task, return_exceptions=True)
            raise

    async def _kws_loop(self) -> None:
        """Single always-on capture stream supporting dual-channel KWS, Wake-Word DOA Lock, and AEC-guarded Barge-in."""
        try:
            spotter = await asyncio.to_thread(self._build_spotter)
        except Exception as exc:
            self._kws_error = str(exc)
            self._kws_running = False
            logger.warning("Failed to initialize sherpa-onnx KWS: %s", exc)
            return

        loop = asyncio.get_running_loop()
        while True:
            while self._listening:
                await asyncio.sleep(0.1)
            input_dev, channels, _ = await asyncio.to_thread(_select_input_device_and_channels)
            audio_q: asyncio.Queue[Any] = asyncio.Queue(maxsize=40)
            cb = _make_drop_oldest_callback(loop, audio_q, timestamped=True)

            try:
                async with _open_input_stream(
                    device=input_dev,
                    samplerate=SAMPLE_RATE,
                    channels=channels,
                    dtype="float32",
                    blocksize=BLOCK_SAMPLES,
                    callback=cb,
                ):
                    # Qualcomm capture controls may reset when the native microphone opens.
                    await hardware_service.ensure_builtin_microphone()
                    self._capture_channels = channels
                    self._next_aec_check = 0.0
                    self._kws_error = ""
                    self._kws_running = True
                    self._frontend.reset_kws_context()
                    kws_streams = [spotter.create_stream(), spotter.create_stream()]
                    kws_mode = config_store.config.voice.kws_input_mode
                    kws_suppressed = False
                    last_frame_at = loop.time()
                    logger.info("KWS native capture: %dch", channels)

                    while True:
                        vc = config_store.config.voice
                        if vc.kws_input_mode != kws_mode:
                            for stream in kws_streams:
                                spotter.reset_stream(stream)
                            self._frontend.reset_kws_context()
                            kws_mode = vc.kws_input_mode
                        if self._manual_trigger_event.is_set():
                            self._manual_trigger_event.clear()
                            fut = self._manual_result_future
                            self._manual_result_future = None
                            await self._handle_utterance_in_stream(
                                audio_q, kws_streams, spotter, wake_label="", result_future=fut
                            )
                            last_frame_at = loop.time()
                            continue

                        try:
                            frame = await asyncio.wait_for(audio_q.get(), timeout=0.25)
                        except asyncio.TimeoutError:
                            if loop.time() - last_frame_at > 3.0:
                                raise RuntimeError("麦克风采音流超过 3 秒未返回音频")
                            continue
                        last_frame_at = loop.time()
                        frame = await self._clean_capture_frame(frame)
                        if self._kws_blocked():
                            if not kws_suppressed:
                                for stream in kws_streams:
                                    spotter.reset_stream(stream)
                                self._frontend.reset_kws_context()
                                kws_suppressed = True
                            continue
                        kws_suppressed = False

                        kws_inputs = await asyncio.to_thread(
                            self._frontend.prepare_kws_streams, frame, vc.kws_input_mode
                        )
                        detected = await asyncio.to_thread(_decode_kws_streams, spotter, kws_streams, kws_inputs)
                        if detected and not self._manual_trigger_event.is_set() and not self._listening and not self._kws_blocked():
                            logger.info("Wake word detected: %s", detected)
                            await self._handle_utterance_in_stream(audio_q, kws_streams, spotter, wake_label=detected)
                            last_frame_at = loop.time()
            except asyncio.CancelledError:
                self._kws_running = False
                self._resolve_manual_future({"ok": False, "error": "语音监听已取消"})
                raise
            except Exception as exc:
                self._kws_running = False
                self._kws_error = str(exc)
                self._resolve_manual_future({"ok": False, "error": f"音频流异常：{exc}"})
                logger.warning("KWS audio stream error: %s", exc)
            finally:
                self._kws_running = False
                await self._close_aec()
            await asyncio.sleep(3.0)

    async def _handle_utterance_in_stream(
        self,
        audio_q: asyncio.Queue[Any],
        kws_streams: list[Any],
        spotter: Any,
        wake_label: str,
        result_future: asyncio.Future[dict[str, Any]] | None = None,
    ) -> None:
        """Runs one far-field utterance on the already-open stream, then spawns response task so KWS can barge-in."""
        vc = config_store.config.voice
        if not vc.enabled or self._listening:
            if result_future and not result_future.done():
                result_future.set_result({"ok": False, "error": "语音已禁用或正在聆听"})
            return
        self._listening = True
        self._stop_event.clear()

        async def _on_partial(partial_text: str) -> None:
            await ws_hub.broadcast("voice", {"state": "listening", "text": partial_text, "reply": "", "actions": []})

        response_spawned = False
        ducked = False
        try:
            async with self._session_lock:
                await self.sync_frontend_config()
                await mpv_player.duck()
                ducked = True
                await self.interrupt_active_response()
                doa = await asyncio.to_thread(
                    self._frontend.start_asr_session,
                    vc.beamforming_enabled,
                    bool(wake_label),
                )
                if wake_label:
                    logger.info("Wake-Word DOA locked: %s", doa)
            if self._stop_event.is_set():
                return
            if wake_label:
                await hardware_service.wake_screen()
            if not self._barge_in_state()[0]:
                await tts_service.wait_for_echo_tail(self._stop_event)
            self._drain_queue(audio_q)
            if self._stop_event.is_set():
                return
            if wake_label:
                ack_text = vc.wake_ack_text.strip() or "我在哦"
                await ws_hub.broadcast("voice", {"state": "listening", "text": ack_text, "reply": "", "actions": []})
                await tts_service.play_wake_ack()
                # Discard frames recorded during the prompt, then immediately accept the user's reply.
                # The post-playback guard controls keyword detection, not command capture.
                self._drain_queue(audio_q)
                if self._stop_event.is_set():
                    return
                await ws_hub.broadcast("voice", {"state": "listening", "text": "请说话…", "reply": "", "actions": []})
            else:
                await ws_hub.broadcast("voice", {"state": "listening", "text": "本机麦克风聆听中，请说话…", "reply": "", "actions": []})

            speech_started, stream_task = await self._capture_utterance(audio_q, _on_partial)
            self._listening = False

            for s in kws_streams:
                spotter.reset_stream(s)
            self._drain_queue(audio_q)

            if self._stop_event.is_set():
                if stream_task:
                    stream_task.cancel()
                    await asyncio.gather(stream_task, return_exceptions=True)
                return
            response_spawned = True
            self._response_task = asyncio.create_task(
                self._complete_response_task(speech_started, stream_task, result_future)
            )
        except Exception as exc:
            res = await self._broadcast_failure(exc)
            if result_future and not result_future.done():
                result_future.set_result(res)
        finally:
            self._listening = False
            if not response_spawned:
                if ducked:
                    await mpv_player.unduck()
                if result_future and not result_future.done():
                    result_future.set_result({"ok": False, "interrupted": True})

    async def _complete_response_task(
        self,
        speech_started: bool,
        stream_task: asyncio.Task[str] | None,
        result_future: asyncio.Future[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Completes ASR -> LLM -> TTS in the background while KWS listens for AEC-guarded keyword barge-in."""
        try:
            if not speech_started or stream_task is None:
                if stream_task and not stream_task.done():
                    stream_task.cancel()
                res = await self._dismiss_silently()
            else:
                text = await stream_task
                self._last_capture["state"] = "recognized" if text.strip() else "empty_asr"
                res = await self._run_transcript_pipeline(text)
            if result_future and not result_future.done():
                result_future.set_result(res)
            return res
        except asyncio.CancelledError:
            self._last_capture["state"] = "interrupted"
            if stream_task and not stream_task.done():
                stream_task.cancel()
            tts_service.stop_playback()
            if result_future and not result_future.done():
                result_future.set_result({"ok": False, "interrupted": True})
            raise
        except Exception as exc:
            if self._last_capture["state"] == "recognizing":
                self._last_capture["state"] = "asr_error"
            if stream_task and not stream_task.done():
                stream_task.cancel()
            res = await self._broadcast_failure(exc)
            if result_future and not result_future.done():
                result_future.set_result(res)
            return res
        finally:
            await mpv_player.unduck()

    async def _broadcast_failure(self, exc: Exception) -> dict[str, Any]:
        detail = str(exc).strip() or ("请求超时" if isinstance(exc, TimeoutError) else type(exc).__name__)
        reply = f"语音识别失败：{detail}"
        await ws_hub.broadcast("voice", {"state": "done", "text": "", "reply": reply, "actions": []})
        return {"ok": False, "error": detail, "reply": reply}

    def get_status(self) -> dict[str, Any]:
        vc = config_store.config.voice
        barge_in_active, suppressed_reason = self._barge_in_state()
        return {
            "listening": self._listening,
            "speaking": tts_service.is_speaking(),
            "mic_available": HAS_SOUNDDEVICE,
            "sherpa_available": HAS_SHERPA,
            "kws_enabled": vc.kws_enabled,
            "kws_model_ready": self._resolve_kws_dir() is not None,
            "kws_running": self._kws_running,
            "kws_error": self._kws_error,
            "wake_word": vc.wake_word,
            "dashscope_host": resolve_dashscope_host(vc),
            "dashscope_model": vc.dashscope_model,
            "asr_configured": bool(vc.dashscope_api_key.strip()),
            "tts_enabled": vc.tts_enabled,
            "barge_in_count": self._barge_in_count,
            "capture": self._last_capture.copy(),
            "audio_frontend": {
                **self._frontend.get_status(
                    beamforming_enabled=vc.beamforming_enabled,
                    enc_enabled=vc.enc_enabled,
                    kws_input_mode=vc.kws_input_mode,
                    barge_in_enabled=vc.barge_in_enabled,
                    barge_in_active=barge_in_active,
                    barge_in_suppressed_reason=suppressed_reason,
                ),
                "aec_enabled": vc.aec_enabled,
                "aec_diagnostics": {
                    "processed_blocks": self._echo.processed_blocks,
                    "alignment_resets": self._echo.alignment_resets,
                    "echo_lag_ms": round(self._echo.echo_lag_samples * 1000 / SAMPLE_RATE, 1) if self._echo.echo_lag_samples is not None else None,
                    "echo_correlation": round(self._echo.echo_correlation, 3) if self._echo.echo_correlation is not None else None,
                    "processing_ms": round(self._echo.processing_ms, 2),
                    "render_active_energy_ratio_db": self._echo.last_energy_ratio_db,
                } if self._echo is not None else None,
                "aec_active": vc.aec_enabled and self._using_aec_mic and (self._kws_running or self._listening),
                "quiet_barge_in_active": vc.enabled and vc.barge_in_enabled and self._kws_running,
            },
        }

    async def stop_listening(self) -> dict[str, Any]:
        self._stop_event.set()
        self._resolve_manual_future({"ok": False, "interrupted": True})
        await self.interrupt_active_response()
        await ws_hub.broadcast("voice", {"state": "idle", "text": "", "reply": "", "actions": []})
        return {"listening": False}

    async def _dismiss_silently(self) -> dict[str, Any]:
        await ws_hub.broadcast("voice", {"state": "idle", "text": "", "reply": "", "actions": []})
        await tts_service.play_dismiss_chime()
        return {"ok": False, "silent_dismiss": True, "text": "", "reply": "", "actions": []}

    async def _run_transcript_pipeline(self, text: str, play_asr_ack: bool = True) -> dict[str, Any]:
        """Shared post-ASR execution pipeline: fast-path direct run or parallel asr_ack + LLM + interruptible TTS."""
        cleaned = text.strip()
        if not cleaned or not _MEANINGFUL_TEXT_RE.search(cleaned):
            return await self._dismiss_silently()

        is_fast = capability_registry.match_fast_path(cleaned, ha_configured=ha_client.is_configured()) is not None
        asr_ack_task: asyncio.Task[None] | None = None
        if play_asr_ack and not is_fast:
            asr_ack_task = asyncio.create_task(tts_service.play_asr_ack())

        try:
            result = await voice_agent.handle_text_command(cleaned)
            if asr_ack_task is not None:
                await asr_ack_task
            spoken = await tts_service.speak_text(str(result.get("reply", "")))
            if spoken is False:
                result["tts_error"] = "语音播报失败"
                await ws_hub.broadcast("voice", {"state": "done", "text": cleaned, "reply": f"{result.get('reply', '')}（语音播报失败）", "actions": result.get("actions", [])})
            action_results = [a.get("result") or {} for a in result.get("actions", [])]
            ok = not result.get("error") and all(a.get("ok") is not False and not a.get("error") for a in action_results)
            return {"ok": ok, "text": cleaned, **result}
        except asyncio.CancelledError:
            tts_service.stop_playback()
            raise
        finally:
            if asr_ack_task and not asr_ack_task.done():
                asr_ack_task.cancel()
                await asyncio.gather(asr_ack_task, return_exceptions=True)

    async def _run_tracked_session(self, runner: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        """Runs any non-KWS voice request under unified ducking and barge-in task tracking."""
        async def _wrapped() -> dict[str, Any]:
            try:
                return await runner()
            finally:
                await mpv_player.unduck()

        async with self._session_lock:
            if not config_store.config.voice.enabled:
                return {"ok": False, "error": "语音控制已禁用"}
            if self._listening or self._manual_trigger_event.is_set():
                return {"ok": False, "error": "设备正在聆听，请先结束当前录音"}
            await mpv_player.duck()
            try:
                await self.interrupt_active_response()
                self._stop_event.clear()
                task = asyncio.create_task(_wrapped())
                self._response_task = task
            except BaseException:
                await mpv_player.unduck()
                raise
        try:
            return await task
        except asyncio.CancelledError:
            return {"ok": False, "reply": "", "actions": [], "interrupted": True}

    async def handle_text_command(self, text: str) -> dict[str, Any]:
        """Unified entry for /api/voice/command."""
        return await self._run_tracked_session(lambda: self._run_transcript_pipeline(text, play_asr_ack=False))

    async def regenerate_ack(self, kind: str, text: str | None, voice: str | None) -> dict[str, Any]:
        if not config_store.config.voice.enabled:
            return await tts_service.regenerate_ack(kind, text=text, voice=voice, preview=False)
        return await self._run_tracked_session(
            lambda: tts_service.regenerate_ack(kind, text=text, voice=voice)
        )

    async def start_local_listen(self, wake_label: str = "") -> dict[str, Any]:
        """Trigger local host mic capture (reuses always-on stream when KWS is active, or opens one-shot stream)."""
        if not config_store.config.voice.enabled:
            return {"ok": False, "error": "语音控制已禁用"}
        if not HAS_SOUNDDEVICE:
            return {"ok": False, "error": "本机未安装 sounddevice / numpy，请使用浏览器麦克风按钮或安装 voice 依赖。"}
        if self._listening or (self._manual_result_future is not None and not self._manual_result_future.done()):
            return {"ok": False, "error": "已经在聆听中"}

        if self._kws_running and self._kws_task and not self._kws_task.done():
            fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self._manual_result_future = fut
            self._manual_trigger_event.set()
            return await fut

        # Fallback one-shot capture when KWS daemon is disabled (reuses identical _capture_utterance loop)
        self._listening = True
        self._stop_event.clear()
        loop = asyncio.get_running_loop()
        audio_q: asyncio.Queue[Any] = asyncio.Queue(maxsize=40)

        async def _on_partial(partial_text: str) -> None:
            await ws_hub.broadcast("voice", {"state": "listening", "text": partial_text, "reply": "", "actions": []})

        response_spawned = False
        capture_finished = False
        ducked = False
        try:
            async with self._session_lock:
                await self.sync_frontend_config()
                vc = config_store.config.voice
                await mpv_player.duck()
                ducked = True
                await self.interrupt_active_response()
                await asyncio.to_thread(self._frontend.start_asr_session, vc.beamforming_enabled, False)
            if self._stop_event.is_set():
                return {"ok": False, "interrupted": True}
            if not self._barge_in_state()[0]:
                await tts_service.wait_for_echo_tail(self._stop_event)
            if self._stop_event.is_set():
                return {"ok": False, "interrupted": True}
            input_dev, channels, _ = await asyncio.to_thread(_select_input_device_and_channels)
            if self._stop_event.is_set():
                return {"ok": False, "interrupted": True}
            await ws_hub.broadcast("voice", {"state": "listening", "text": "本机麦克风聆听中，请说话…", "reply": "", "actions": []})
            async with _open_input_stream(
                device=input_dev,
                samplerate=SAMPLE_RATE,
                channels=channels,
                dtype="float32",
                blocksize=BLOCK_SAMPLES,
                callback=_make_drop_oldest_callback(loop, audio_q, timestamped=True),
            ):
                await hardware_service.ensure_builtin_microphone()
                self._capture_channels = channels
                self._next_aec_check = 0.0
                speech_started, stream_task = await self._capture_utterance(audio_q, _on_partial)
            await self._close_aec()
            self._listening = False
            capture_finished = True
            if self._stop_event.is_set():
                if stream_task:
                    stream_task.cancel()
                    await asyncio.gather(stream_task, return_exceptions=True)
                return {"ok": False, "interrupted": True}
            response_spawned = True
            task = asyncio.create_task(self._complete_response_task(speech_started, stream_task))
            self._response_task = task
            return await task
        except asyncio.CancelledError:
            return {"ok": False, "interrupted": True}
        except Exception as exc:
            return await self._broadcast_failure(exc)
        finally:
            if not capture_finished:
                await self._close_aec()
                self._listening = False
            if not response_spawned and ducked:
                await mpv_player.unduck()

    async def handle_uploaded_wav(self, wav_bytes: bytes) -> dict[str, Any]:
        """Processes 16kHz WAV audio uploaded from the browser/phone microphone."""

        async def _run() -> dict[str, Any]:
            await ws_hub.broadcast("voice", {"state": "thinking", "text": "正在语音识别…", "reply": "", "actions": []})

            async def _on_partial(partial_text: str) -> None:
                await ws_hub.broadcast("voice", {"state": "thinking", "text": partial_text, "reply": "", "actions": []})

            try:
                text = await asr_client.transcribe_wav(wav_bytes, on_partial=_on_partial)
                return await self._run_transcript_pipeline(text)
            except Exception as exc:
                return await self._broadcast_failure(exc)

        return await self._run_tracked_session(_run)


voice_listener = VoiceListener()
config_store.subscribe(voice_listener.on_config_updated)
