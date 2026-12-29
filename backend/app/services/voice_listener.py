import asyncio
from collections import deque
from contextlib import asynccontextmanager, suppress
import logging
import platform
import re
import subprocess
import time
import uuid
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
from app.services.tts_service import TtsService, tts_service
from app.services.voice_agent import current_voice_meta, current_voice_turn_id, voice_agent
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.voice_listener")

DEFAULT_KWS_MODEL_DIR = (
    Path(__file__).resolve().parent.parent.parent
    / "models"
    / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
)
KEYWORDS_FILE = Path(__file__).resolve().parent.parent.parent / "models" / "thinksmart_keywords.txt"
BLOCK_SAMPLES = 1600  # 100 ms per chunk @ 16 kHz
PRE_ROLL_BLOCKS = 10  # 1 s covers slower VAD onset on quiet, multi-syllable commands
MAX_UTTERANCE_BLOCKS = 100  # 10.0 s hard cap
END_SILENCE_BLOCKS = 5  # 0.15 s Silero hangover + 0.5 s = ~0.65 s crisp endpoint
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
    cached = getattr(hardware_service.audio, "default_sink", "")
    if cached:
        return cached if cached.startswith(NATIVE_SINK_PREFIX) else None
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


def _make_drop_oldest_callback(
    loop: asyncio.AbstractEventLoop, audio_q: asyncio.Queue[Any], timestamped: bool = False,
    *, on_overflow: Callable[[], None] | None = None,
):
    """Thread-safe sounddevice callback that drops oldest frame on overflow instead of raising QueueFull."""

    def _cb(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
        frame = indata.copy()
        if timestamped:
            frame = CapturedAudio(frame, time.monotonic())

        def _enqueue() -> None:
            if audio_q.full():
                try:
                    audio_q.get_nowait()
                    if on_overflow is not None:
                        on_overflow()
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


async def _wait_for_native_task(task: asyncio.Task[Any]) -> bool:
    """Keep the device lease until an operation that cannot be cancelled has finished."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            # The caller retrieves the worker's result.
            break
    return cancelled


async def _select_capture_device() -> tuple[int | None, int, bool]:
    task = asyncio.create_task(asyncio.to_thread(_select_input_device_and_channels))
    if await _wait_for_native_task(task):
        task.exception()
        raise asyncio.CancelledError
    return task.result()


@asynccontextmanager
async def _open_input_stream(**kwargs):
    """PortAudio may block while PipeWire negotiates a device on cold boot."""
    def open_stream():
        stream = sd.InputStream(**kwargs)
        try:
            stream.__enter__()
        except BaseException:
            with suppress(Exception):
                stream.close()
            raise
        return stream

    pending = asyncio.create_task(asyncio.to_thread(open_stream))
    interrupted = await _wait_for_native_task(pending)
    if interrupted and pending.exception() is not None:
        raise asyncio.CancelledError
    stream = pending.result()
    try:
        if interrupted:
            raise asyncio.CancelledError
        yield stream
    finally:
        closing = asyncio.create_task(asyncio.to_thread(stream.__exit__, None, None, None))
        interrupted = await _wait_for_native_task(closing)
        closing.result()
        if interrupted:
            raise asyncio.CancelledError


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

        self._input_lock = asyncio.Lock()
        self._kws_wants_input = False
        self._capture_queue_drops = 0
        self._listening: bool = False
        self._capture_idle: asyncio.Event = asyncio.Event()
        self._capture_idle.set()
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
        self._response_cleanups: dict[asyncio.Task[Any], Callable[[], Awaitable[None]]] = {}
        self._background_cleanup_tasks: set[asyncio.Task[None]] = set()
        self._manual_trigger_event: asyncio.Event = asyncio.Event()
        self._manual_result_future: asyncio.Future[dict[str, Any]] | None = None
        self._manual_turn_id: int | None = None
        self._manual_client_turn_id: str | None = None
        self._barge_in_count: int = 0
        self._turn_epoch: str = uuid.uuid4().hex[:12]
        self._turn_seq: int = 0
        self._last_started_turn_id: int = 0
        self._active_capture_turn_id: int | None = None
        self._active_capture_client_turn_id: str | None = None
        self._active_response_turn_id: int | None = None
        self._active_response_client_turn_id: str | None = None
        self._cancelled_client_turn_ids: deque[str] = deque(maxlen=64)
        self._session_lock = asyncio.Lock()
        self._last_capture: dict[str, Any] = {"state": "idle", "frames": 0, "speech_frames": 0, "input_rms_max": 0.0, "processed_rms_max": 0.0}

    def _next_turn_id(self) -> int:
        self._turn_seq += 1
        return self._turn_seq

    def _mark_turn_started(self, turn_id: int) -> None:
        if turn_id > self._last_started_turn_id:
            self._last_started_turn_id = turn_id

    def _is_client_turn_cancelled(self, client_turn_id: str | None) -> bool:
        return bool(client_turn_id and client_turn_id in self._cancelled_client_turn_ids)

    def _remember_cancelled_client_turn(self, client_turn_id: str | None) -> None:
        if client_turn_id and client_turn_id not in self._cancelled_client_turn_ids:
            self._cancelled_client_turn_ids.append(client_turn_id)

    @property
    def turn_epoch(self) -> str:
        return self._turn_epoch

    def _turn_fields(self, turn_id: int | None = None, client_turn_id: str | None = None) -> dict[str, Any]:
        fields: dict[str, Any] = {"turn_epoch": self._turn_epoch}
        if turn_id is not None:
            fields["turn_id"] = turn_id
        if client_turn_id:
            fields["client_turn_id"] = client_turn_id
        return fields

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

    def _note_capture_queue_drop(self) -> None:
        self._capture_queue_drops += 1

    @asynccontextmanager
    async def _kws_input_lease(self):
        self._kws_wants_input = True
        try:
            async with self._input_lock:
                yield
        finally:
            self._kws_wants_input = False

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

    def _process_kws_frame(self, frame: Any, input_mode: str, spotter: Any, streams: list[Any]) -> str:
        kws_inputs = self._frontend.prepare_kws_streams(frame, input_mode)
        return _decode_kws_streams(spotter, streams, kws_inputs)

    def _resolve_manual_future(self, result: dict[str, Any]) -> None:
        fut = self._manual_result_future
        turn_id = self._manual_turn_id
        client_turn_id = self._manual_client_turn_id
        self._manual_result_future = None
        self._manual_turn_id = None
        self._manual_client_turn_id = None
        self._manual_trigger_event.clear()
        if fut is not None and not fut.done():
            enriched = {**self._turn_fields(turn_id, client_turn_id), **result}
            fut.set_result(enriched)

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
        last_turn = self._last_started_turn_id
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
        await asr_client.discard_prewarm()
        if last_turn == self._last_started_turn_id and not self._listening:
            await ws_hub.broadcast("voice", {"state": "idle", **self._turn_fields(last_turn)})

    async def restart_kws_daemon(self) -> None:
        await self.stop_kws_daemon()
        await self.start_kws_daemon()

    async def interrupt_active_response(self) -> bool:
        """Immediately stop ongoing TTS playback and cancel any in-flight LLM/TTS response task (Barge-in)."""
        stopped = tts_service.stop_playback()
        task = self._response_task
        if task is not None and task is not asyncio.current_task():
            if not task.done():
                if not task.cancelling():
                    task.cancel()
                await asyncio.shield(asyncio.gather(task, return_exceptions=True))
                stopped = True
            cleanup = self._response_cleanups.get(task)
            if cleanup is not None:
                await cleanup()
            if self._response_task is task:
                self._response_task = None
                self._active_response_turn_id = None
                self._active_response_client_turn_id = None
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
        silence_blocks = 0.0
        pre_speech_blocks = 0.0
        speech_blocks = 0.0
        started_at = time.monotonic()
        drops_at_start = self._capture_queue_drops
        diagnostics = {
            "state": "capturing", "turn_id": self._active_capture_turn_id, "frames": 0, "speech_frames": 0,
            "input_rms_max": 0.0, "processed_rms_max": 0.0, "queue_age_max_ms": 0,
            "frame_processing_max_ms": 0, "queue_drops": 0,
        }
        self._last_capture = diagnostics

        try:
            while not self._stop_event.is_set():
                if stream_task is not None and stream_task.done():
                    # Surface early ASR failures (bad key / network down / task-failed) immediately.
                    break
                try:
                    frame = await asyncio.wait_for(audio_q.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    if speech_started:
                        speech_blocks += 2.5
                        silence_blocks += 2.5
                    else:
                        pre_speech_blocks += 2.5
                    if _should_end_utterance(
                        speech_started,
                        int(silence_blocks),
                        int(speech_blocks if speech_started else pre_speech_blocks),
                    ):
                        break
                    continue

                processing_started = time.monotonic()
                if isinstance(frame, CapturedAudio):
                    age_ms = round((processing_started - frame.received_at) * 1000)
                    diagnostics["queue_age_max_ms"] = max(diagnostics["queue_age_max_ms"], age_ms)
                frame = await self._clean_capture_frame(frame)
                enhanced, is_speech = await asyncio.to_thread(
                    self._frontend.process_asr_frame,
                    frame,
                    vc.beamforming_enabled,
                    vc.enc_enabled,
                )
                diagnostics["frames"] += 1
                processing_ms = round((time.monotonic() - processing_started) * 1000)
                diagnostics["frame_processing_max_ms"] = max(diagnostics["frame_processing_max_ms"], processing_ms)
                diagnostics["speech_frames"] += int(is_speech)
                if frame.size:
                    diagnostics["input_rms_max"] = max(diagnostics["input_rms_max"], float(np.sqrt(np.mean(frame * frame))))
                if enhanced.size:
                    diagnostics["processed_rms_max"] = max(diagnostics["processed_rms_max"], float(np.sqrt(np.mean(enhanced * enhanced))))
                if self._stop_event.is_set():
                    break
                pcm_bytes = _float_to_pcm16(enhanced)

                if is_speech:
                    if not speech_started:
                        speech_started = True
                        diagnostics["speech_onset_ms"] = round((processing_started - started_at) * 1000)
                        for pre in pre_roll:
                            pcm_queue.put_nowait(pre)
                        pre_roll.clear()
                        stream_task = asyncio.create_task(
                            asr_client.stream_pcm_dashscope(pcm_queue, on_partial=on_partial)
                        )
                    speech_blocks += 1
                    silence_blocks = 0
                    if pcm_bytes:
                        await pcm_queue.put(pcm_bytes)
                elif speech_started:
                    speech_blocks += 1
                    silence_blocks += 1
                    if pcm_bytes:
                        await pcm_queue.put(pcm_bytes)
                else:
                    pre_speech_blocks += 1
                    if pcm_bytes:
                        pre_roll.append(pcm_bytes)

                if _should_end_utterance(
                    speech_started,
                    int(silence_blocks),
                    int(speech_blocks if speech_started else pre_speech_blocks),
                ):
                    break

            if self._stop_event.is_set():
                diagnostics["state"] = "interrupted"
                if stream_task is not None:
                    stream_task.cancel()
                    await asyncio.gather(stream_task, return_exceptions=True)
                await asr_client.discard_prewarm()
                return False, None
            if speech_started and stream_task is not None:
                tail = await asyncio.to_thread(self._frontend.flush_asr, vc.enc_enabled)
                tail_pcm = _float_to_pcm16(tail)
                if tail_pcm:
                    await pcm_queue.put(tail_pcm)
                await pcm_queue.put(None)
            else:
                await asr_client.discard_prewarm()

            diagnostics["state"] = "recognizing" if speech_started else "no_speech"
            return speech_started, stream_task
        except BaseException:
            diagnostics["state"] = "interrupted" if self._stop_event.is_set() else "capture_error"
            if stream_task and not stream_task.done():
                stream_task.cancel()
                await asyncio.gather(stream_task, return_exceptions=True)
            raise
        finally:
            diagnostics["queue_drops"] = self._capture_queue_drops - drops_at_start
            diagnostics["capture_ms"] = round((time.monotonic() - started_at) * 1000)
            diagnostics["ended_at"] = time.monotonic()

    async def _kws_loop(self) -> None:
        """Single always-on capture stream supporting dual-channel KWS, Wake-Word DOA Lock, and AEC-guarded Barge-in."""
        try:
            spotter = await asyncio.to_thread(self._build_spotter)
        except Exception as exc:
            self._kws_error = str(exc)
            self._kws_running = False
            logger.warning("Failed to initialize sherpa-onnx KWS: %s", exc)
            return

        while True:
            async with self._kws_input_lease():
                try:
                    await self._run_kws_stream(spotter)
                except asyncio.CancelledError:
                    self._resolve_manual_future({"ok": False, "error": "语音监听已取消"})
                    raise
                except Exception as exc:
                    self._kws_error = str(exc)
                    self._resolve_manual_future({"ok": False, "error": f"音频流异常：{exc}"})
                    logger.warning("KWS audio stream error: %s", exc)
                finally:
                    self._kws_running = False
                    await self._close_aec()
            await asyncio.sleep(3.0)

    async def _run_kws_stream(self, spotter: Any) -> None:
        loop = asyncio.get_running_loop()
        input_dev, channels, _ = await _select_capture_device()
        audio_q: asyncio.Queue[Any] = asyncio.Queue(maxsize=40)
        cb = _make_drop_oldest_callback(loop, audio_q, timestamped=True, on_overflow=self._note_capture_queue_drop)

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
                    m_turn_id = self._manual_turn_id
                    m_client_turn_id = self._manual_client_turn_id
                    self._manual_result_future = None
                    self._manual_turn_id = None
                    self._manual_client_turn_id = None
                    if fut is None or fut.cancelled():
                        continue
                    await self._handle_utterance_in_stream(
                        audio_q,
                        kws_streams,
                        spotter,
                        wake_label="",
                        result_future=fut,
                        turn_id=m_turn_id,
                        client_turn_id=m_client_turn_id,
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

                detected = await asyncio.to_thread(
                    self._process_kws_frame, frame, vc.kws_input_mode, spotter, kws_streams
                )
                if detected and not self._manual_trigger_event.is_set() and not self._listening and not self._kws_blocked():
                    logger.info("Wake word detected: %s", detected)
                    await self._handle_utterance_in_stream(audio_q, kws_streams, spotter, wake_label=detected)
                    last_frame_at = loop.time()

    async def _handle_utterance_in_stream(
        self,
        audio_q: asyncio.Queue[Any],
        kws_streams: list[Any],
        spotter: Any,
        wake_label: str,
        result_future: asyncio.Future[dict[str, Any]] | None = None,
        turn_id: int | None = None,
        client_turn_id: str | None = None,
    ) -> None:
        """Runs one far-field utterance on the already-open stream, then spawns response task so KWS can barge-in."""
        vc = config_store.config.voice
        if not vc.enabled or self._listening:
            if result_future and not result_future.done():
                result_future.set_result(
                    {"ok": False, "error": "语音已禁用或正在聆听", **self._turn_fields(turn_id, client_turn_id)}
                )
            return
        if self._is_client_turn_cancelled(client_turn_id):
            if result_future and not result_future.done():
                result_future.set_result(
                    {"ok": False, "interrupted": True, **self._turn_fields(turn_id, client_turn_id)}
                )
            return
        if turn_id is None:
            turn_id = self._next_turn_id()
        self._mark_turn_started(turn_id)
        t_fields = self._turn_fields(turn_id, client_turn_id)
        self._listening = True
        self._active_capture_turn_id = turn_id
        self._active_capture_client_turn_id = client_turn_id
        self._capture_idle.clear()
        self._stop_event.clear()

        async def _on_partial(partial_text: str) -> None:
            await ws_hub.broadcast(
                "voice",
                {"state": "listening", "text": partial_text, "reply": "", "actions": [], **t_fields},
            )

        response_spawned = False
        ducked = False
        try:
            async with self._session_lock:
                await self.sync_frontend_config()
                await mpv_player.duck()
                ducked = True
                if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                    return
                await self.interrupt_active_response()
                if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                    return
                doa = await asyncio.to_thread(
                    self._frontend.start_asr_session,
                    vc.beamforming_enabled,
                    bool(wake_label),
                )
                if wake_label:
                    logger.info("Wake-Word DOA locked: %s", doa)
            if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                return
            if wake_label:
                await hardware_service.wake_screen()
            # Pre-open TLS/WS connection in parallel with wake_ack ("我在哦！") to hide handshake latency.
            asr_client.start_prewarm()
            if not self._barge_in_state()[0]:
                await tts_service.wait_for_echo_tail(self._stop_event)
            self._drain_queue(audio_q)
            if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                return
            if wake_label:
                ack_text = vc.wake_ack_text.strip() or "我在哦"
                await ws_hub.broadcast(
                    "voice", {"state": "listening", "text": ack_text, "reply": "", "actions": [], **t_fields}
                )
                # Keep feeding AEC frames while wake_ack plays so the adaptive filter never resets right before user speech.
                ack_done = asyncio.Event()

                async def _pump_aec_during_ack() -> None:
                    while not ack_done.is_set() and not self._stop_event.is_set():
                        try:
                            f = await asyncio.wait_for(audio_q.get(), timeout=0.1)
                        except asyncio.TimeoutError:
                            continue
                        if self._echo is not None:
                            await self._clean_capture_frame(f)

                pump_task = asyncio.create_task(_pump_aec_during_ack()) if self._echo is not None else None
                try:
                    await tts_service.play_wake_ack()
                finally:
                    ack_done.set()
                    if pump_task is not None:
                        await asyncio.gather(pump_task, return_exceptions=True)
                self._drain_queue(audio_q)
                if self._stop_event.is_set():
                    return
                await ws_hub.broadcast(
                    "voice", {"state": "listening", "text": "请说话…", "reply": "", "actions": [], **t_fields}
                )
            else:
                await ws_hub.broadcast(
                    "voice",
                    {"state": "listening", "text": "本机麦克风聆听中，请说话…", "reply": "", "actions": [], **t_fields},
                )

            speech_started, stream_task = await self._capture_utterance(audio_q, _on_partial)
            self._listening = False
            if self._active_capture_turn_id == turn_id:
                self._active_capture_turn_id = None
                self._active_capture_client_turn_id = None
            self._capture_idle.set()

            for s in kws_streams:
                spotter.reset_stream(s)
            self._drain_queue(audio_q)

            if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                if stream_task:
                    stream_task.cancel()
                    await asyncio.gather(stream_task, return_exceptions=True)
                return
            response_spawned = True
            self._spawn_response_task(
                speech_started,
                stream_task,
                result_future=result_future,
                turn_id=turn_id,
                client_turn_id=client_turn_id,
                ducked=ducked,
            )
        except Exception as exc:
            res = await self._broadcast_failure(exc, turn_id=turn_id, client_turn_id=client_turn_id)
            if result_future and not result_future.done():
                result_future.set_result(res)
        finally:
            self._listening = False
            if self._active_capture_turn_id == turn_id:
                self._active_capture_turn_id = None
                self._active_capture_client_turn_id = None
            self._capture_idle.set()
            if not response_spawned:
                await asr_client.discard_prewarm()
                if ducked:
                    await mpv_player.unduck()
                if result_future and not result_future.done():
                    result_future.set_result({"ok": False, "interrupted": True, **t_fields})

    def _spawn_response_task(
        self,
        speech_started: bool,
        stream_task: asyncio.Task[str] | None,
        result_future: asyncio.Future[dict[str, Any]] | None = None,
        turn_id: int | None = None,
        client_turn_id: str | None = None,
        ducked: bool = True,
    ) -> tuple[asyncio.Task[dict[str, Any]], Callable[[], Awaitable[None]]]:
        """Spawns _complete_response_task with an idempotent cleanup guarantor that runs even if
        the child task is cancelled BEFORE its very first coroutine step."""
        t_fields = self._turn_fields(turn_id, client_turn_id)
        cleanup_task: asyncio.Task[None] | None = None
        task_ref: asyncio.Task[dict[str, Any]] | None = None
        diagnostics = self._last_capture

        async def _do_cleanup() -> None:
            try:
                if stream_task and not stream_task.done():
                    if not stream_task.cancelling():
                        stream_task.cancel()
                    await asyncio.gather(stream_task, return_exceptions=True)
                if result_future and not result_future.done():
                    result_future.set_result({"ok": False, "interrupted": True, **t_fields})
                if ducked:
                    await mpv_player.unduck()
            finally:
                if task_ref is not None:
                    self._response_cleanups.pop(task_ref, None)
                    if self._response_task is task_ref:
                        self._response_task = None
                        self._active_response_turn_id = None
                        self._active_response_client_turn_id = None

        def _get_cleanup_task() -> asyncio.Task[None]:
            nonlocal cleanup_task
            if cleanup_task is None:
                cleanup_task = asyncio.create_task(_do_cleanup())
                self._background_cleanup_tasks.add(cleanup_task)
                cleanup_task.add_done_callback(self._background_cleanup_tasks.discard)
            return cleanup_task

        async def _ensure_cleanup() -> None:
            # Several requests can wait on this task. Cancelling a waiter must not cancel restoration.
            await asyncio.shield(_get_cleanup_task())

        self._active_response_turn_id = turn_id
        self._active_response_client_turn_id = client_turn_id
        task = asyncio.create_task(
            self._complete_response_task(
                speech_started,
                stream_task,
                result_future,
                turn_id=turn_id,
                client_turn_id=client_turn_id,
                cleanup=_ensure_cleanup,
            )
        )
        task_ref = task
        self._response_task = task
        self._response_cleanups[task] = _ensure_cleanup

        def _on_done(finished: asyncio.Task[dict[str, Any]]) -> None:
            if finished.cancelled() and self._response_task is finished:
                diagnostics["state"] = "interrupted"
            # A child cancelled before its first step never enters its finally block.
            _get_cleanup_task()

        task.add_done_callback(_on_done)
        return task, _ensure_cleanup

    async def _complete_response_task(
        self,
        speech_started: bool,
        stream_task: asyncio.Task[str] | None,
        result_future: asyncio.Future[dict[str, Any]] | None = None,
        turn_id: int | None = None,
        client_turn_id: str | None = None,
        cleanup: Callable[[], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Completes ASR -> LLM -> TTS in the background while KWS listens for AEC-guarded keyword barge-in."""
        t_fields = self._turn_fields(turn_id, client_turn_id)
        diagnostics = self._last_capture
        turn_token = current_voice_turn_id.set(turn_id)
        meta_token = current_voice_meta.set(t_fields)
        try:
            if not speech_started or stream_task is None:
                if stream_task and not stream_task.done():
                    stream_task.cancel()
                res = await self._dismiss_silently(turn_id=turn_id, client_turn_id=client_turn_id)
            else:
                text = await stream_task
                diagnostics["state"] = "recognized" if text.strip() else "empty_asr"
                if "ended_at" in diagnostics:
                    diagnostics["asr_finalize_ms"] = round((time.monotonic() - diagnostics["ended_at"]) * 1000)
                response_started = time.monotonic()
                res = await self._run_transcript_pipeline(text)
                diagnostics["response_ms"] = round((time.monotonic() - response_started) * 1000)
            if result_future and not result_future.done():
                result_future.set_result(res)
            return res
        except asyncio.CancelledError:
            diagnostics["state"] = "interrupted"
            if stream_task and not stream_task.done():
                stream_task.cancel()
            tts_service.stop_playback()
            if result_future and not result_future.done():
                result_future.set_result({"ok": False, "interrupted": True, **t_fields})
            raise
        except Exception as exc:
            if diagnostics["state"] == "recognizing":
                diagnostics["state"] = "asr_error"
            if stream_task and not stream_task.done():
                stream_task.cancel()
            res = await self._broadcast_failure(exc, turn_id=turn_id, client_turn_id=client_turn_id)
            if result_future and not result_future.done():
                result_future.set_result(res)
            return res
        finally:
            current_voice_meta.reset(meta_token)
            current_voice_turn_id.reset(turn_token)
            if cleanup is not None:
                await cleanup()
            else:
                if self._active_response_turn_id == turn_id:
                    self._active_response_turn_id = None
                    self._active_response_client_turn_id = None
                await mpv_player.unduck()

    async def _broadcast_failure(
        self,
        exc: Exception,
        turn_id: int | None = None,
        client_turn_id: str | None = None,
    ) -> dict[str, Any]:
        detail = str(exc).strip() or ("请求超时" if isinstance(exc, TimeoutError) else type(exc).__name__)
        reply = f"语音识别失败：{detail}"
        t_fields = self._turn_fields(turn_id, client_turn_id)
        await ws_hub.broadcast("voice", {"state": "done", "text": "", "reply": reply, "actions": [], **t_fields})
        return {"ok": False, "error": detail, "reply": reply, **t_fields}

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
            "capture": {key: value for key, value in self._last_capture.items() if key != "ended_at"},
            "capture_queue_drops": self._capture_queue_drops,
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

    async def stop_listening(
        self,
        target_turn_id: int | None = None,
        target_turn_epoch: str | None = None,
        target_client_turn_id: str | None = None,
    ) -> dict[str, Any]:
        if target_turn_epoch and target_turn_epoch != self._turn_epoch:
            return {
                "ok": True,
                "listening": self._listening,
                "released": not self._listening,
                "superseded": True,
                **self._turn_fields(target_turn_id, target_client_turn_id),
            }

        if target_client_turn_id:
            self._remember_cancelled_client_turn(target_client_turn_id)

        entry_turn_id: int | None = target_turn_id
        if entry_turn_id is None and target_client_turn_id:
            if self._active_capture_client_turn_id == target_client_turn_id:
                entry_turn_id = self._active_capture_turn_id
            elif self._manual_client_turn_id == target_client_turn_id:
                entry_turn_id = self._manual_turn_id
            elif self._active_response_client_turn_id == target_client_turn_id:
                entry_turn_id = self._active_response_turn_id
            else:
                # Target client turn has not arrived yet (pre-cancelled above) or already ended;
                # do NOT kill any unrelated turn that may currently be running.
                return {
                    "ok": True,
                    "listening": self._listening,
                    "released": not self._listening,
                    **self._turn_fields(None, target_client_turn_id),
                }
        elif entry_turn_id is None and (not self._listening or self._active_capture_turn_id is not None):
            entry_turn_id = (
                self._active_capture_turn_id
                or self._manual_turn_id
                or self._active_response_turn_id
                or (self._last_started_turn_id if self._last_started_turn_id > 0 else None)
            )
        t_fields = self._turn_fields(entry_turn_id, target_client_turn_id)
        started_at_entry = self._last_started_turn_id
        capture_client_at_entry = self._active_capture_client_turn_id

        def _newer_turn_started() -> bool:
            if entry_turn_id is None:
                return self._last_started_turn_id > started_at_entry or (
                    self._listening and self._active_capture_client_turn_id != capture_client_at_entry
                )
            if self._listening and self._active_capture_turn_id is None:
                return True
            if self._last_started_turn_id > entry_turn_id:
                return True
            if self._active_capture_turn_id is not None and self._active_capture_turn_id > entry_turn_id:
                return True
            if self._active_response_turn_id is not None and self._active_response_turn_id > entry_turn_id:
                return True
            return False

        if _newer_turn_started():
            return {
                "ok": True,
                "listening": self._listening,
                "released": not self._listening,
                "superseded": True,
                **t_fields,
            }

        if entry_turn_id is None or self._active_capture_turn_id in (None, entry_turn_id):
            self._stop_event.set()
        if entry_turn_id is None or self._manual_turn_id in (None, entry_turn_id):
            self._manual_trigger_event.clear()
            self._resolve_manual_future({"ok": False, "interrupted": True})

        if not self._capture_idle.is_set() and (entry_turn_id is None or self._active_capture_turn_id in (None, entry_turn_id)):
            try:
                await asyncio.wait_for(self._capture_idle.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass

        if _newer_turn_started():
            # A newer turn began while waiting for cleanup — do NOT interrupt it or tag idle with its ID.
            return {
                "ok": True,
                "listening": self._listening,
                "released": not self._listening,
                "superseded": True,
                **t_fields,
            }

        if self._listening or not self._capture_idle.is_set():
            await asr_client.discard_prewarm()
            return {
                "ok": False,
                "listening": True,
                "released": False,
                "error": "停止录音超时，麦克风仍未释放，请稍后重试",
                **t_fields,
            }

        if entry_turn_id is None or self._active_response_turn_id in (None, entry_turn_id):
            await self.interrupt_active_response()

        if _newer_turn_started():
            return {
                "ok": True,
                "listening": self._listening,
                "released": not self._listening,
                "superseded": True,
                **t_fields,
            }

        await asr_client.discard_prewarm()

        # Re-verify AFTER final async prewarm cleanup in case a newer turn started during the await.
        if _newer_turn_started():
            return {
                "ok": True,
                "listening": self._listening,
                "released": not self._listening,
                "superseded": True,
                **t_fields,
            }
        if self._listening or not self._capture_idle.is_set():
            return {
                "ok": False,
                "listening": True,
                "released": False,
                "error": "停止录音超时，麦克风仍未释放，请稍后重试",
                **t_fields,
            }

        await ws_hub.broadcast("voice", {"state": "idle", "text": "", "reply": "", "actions": [], **t_fields})

        # Compute final return state AFTER the last await so a turn starting during broadcast is reported honestly.
        if _newer_turn_started():
            return {
                "ok": True,
                "listening": self._listening,
                "released": not self._listening,
                "superseded": True,
                **t_fields,
            }
        still_listening = self._listening or not self._capture_idle.is_set()
        if still_listening:
            return {
                "ok": False,
                "listening": True,
                "released": False,
                "error": "停止录音超时，麦克风仍未释放，请稍后重试",
                **t_fields,
            }
        return {"ok": True, "listening": False, "released": True, **t_fields}

    async def _dismiss_silently(
        self,
        turn_id: int | None = None,
        client_turn_id: str | None = None,
    ) -> dict[str, Any]:
        t_fields = self._turn_fields(turn_id, client_turn_id)
        await ws_hub.broadcast("voice", {"state": "idle", "text": "", "reply": "", "actions": [], **t_fields})
        await tts_service.play_dismiss_chime()
        return {"ok": False, "silent_dismiss": True, "text": "", "reply": "", "actions": [], **t_fields}

    async def _run_transcript_pipeline(
        self,
        text: str,
        play_asr_ack: bool = True,
        turn_id: int | None = None,
        client_turn_id: str | None = None,
    ) -> dict[str, Any]:
        """Shared post-ASR execution pipeline: fast-path direct run or parallel asr_ack + LLM + interruptible TTS."""
        prev_meta = current_voice_meta.get() or {}
        eff_turn_id = turn_id if turn_id is not None else prev_meta.get("turn_id", current_voice_turn_id.get())
        eff_client_turn_id = client_turn_id if client_turn_id is not None else prev_meta.get("client_turn_id")
        t_fields = self._turn_fields(eff_turn_id, eff_client_turn_id)

        cleaned = text.strip()
        if not cleaned or not _MEANINGFUL_TEXT_RE.search(cleaned):
            return await self._dismiss_silently(turn_id=eff_turn_id, client_turn_id=eff_client_turn_id)

        is_fast = capability_registry.match_fast_path(cleaned, ha_configured=ha_client.is_configured()) is not None
        asr_ack_task: asyncio.Task[None] | None = None
        if play_asr_ack and not is_fast:
            asr_ack_task = asyncio.create_task(tts_service.play_asr_ack())

        turn_token = current_voice_turn_id.set(eff_turn_id)
        meta_token = current_voice_meta.set(t_fields)
        try:
            result = await voice_agent.handle_text_command(cleaned)
            reply_text = str(result.get("reply", ""))
            # Overlap TTS HTTP request start with asr_ack_task completion (wait for asr_ack only before audio output).
            using_real_tts = (
                type(tts_service).speak_text is TtsService.speak_text
                and "speak_text" not in tts_service.__dict__
            )
            if asr_ack_task is not None and not asr_ack_task.done() and using_real_tts:
                async def _wait_asr_ack() -> None:
                    await asr_ack_task

                spoken = await tts_service.speak_text(reply_text, before_play=_wait_asr_ack)
                if not asr_ack_task.done():
                    await asr_ack_task
            else:
                if asr_ack_task is not None:
                    await asr_ack_task
                spoken = await tts_service.speak_text(reply_text)
            if spoken is False:
                result["tts_error"] = "语音播报失败"
                await ws_hub.broadcast(
                    "voice",
                    {
                        "state": "done",
                        "text": cleaned,
                        "reply": f"{result.get('reply', '')}（语音播报失败）",
                        "actions": result.get("actions", []),
                        **t_fields,
                    },
                )
            action_results = [a.get("result") or {} for a in result.get("actions", [])]
            ok = not result.get("error") and all(a.get("ok") is not False and not a.get("error") for a in action_results)
            return {"ok": ok, "text": cleaned, **t_fields, **result}
        except asyncio.CancelledError:
            tts_service.stop_playback()
            raise
        finally:
            current_voice_meta.reset(meta_token)
            current_voice_turn_id.reset(turn_token)
            if asr_ack_task and not asr_ack_task.done():
                asr_ack_task.cancel()
                await asyncio.gather(asr_ack_task, return_exceptions=True)

    async def _run_tracked_session(
        self,
        runner: Callable[[int | None], Awaitable[dict[str, Any]]],
        allocate_turn: bool = True,
        client_turn_id: str | None = None,
    ) -> dict[str, Any]:
        """Runs any non-KWS voice request under unified ducking and barge-in task tracking."""
        turn_id: int | None = None
        t_fields: dict[str, Any] = self._turn_fields(None, client_turn_id)
        ducked = False
        owner_registered = False
        task: asyncio.Task[dict[str, Any]] | None = None

        try:
            async with self._session_lock:
                if self._is_client_turn_cancelled(client_turn_id):
                    return {"ok": False, "reply": "", "actions": [], "interrupted": True, **t_fields}
                if not config_store.config.voice.enabled:
                    return {"ok": False, "error": "语音控制已禁用", **t_fields}
                if self._listening or self._manual_trigger_event.is_set():
                    return {"ok": False, "error": "设备正在聆听，请先结束当前录音", **t_fields}

                await mpv_player.duck()
                ducked = True

                # Re-verify cancellation & capture ownership BEFORE interrupting any active playback
                # so a cancelled/blocked request never kills an unrelated ongoing announcement.
                if self._is_client_turn_cancelled(client_turn_id):
                    return {"ok": False, "reply": "", "actions": [], "interrupted": True, **t_fields}
                if not config_store.config.voice.enabled:
                    return {"ok": False, "error": "语音控制已禁用", **t_fields}
                if self._listening or self._manual_trigger_event.is_set():
                    return {"ok": False, "error": "设备正在聆听，请先结束当前录音", **t_fields}

                await self.interrupt_active_response()

                # Re-verify cancellation & capture ownership AFTER interrupt await
                # before allocating a started turn or launching runner.
                if self._is_client_turn_cancelled(client_turn_id):
                    return {"ok": False, "reply": "", "actions": [], "interrupted": True, **t_fields}
                if not config_store.config.voice.enabled:
                    return {"ok": False, "error": "语音控制已禁用", **t_fields}
                if self._listening or self._manual_trigger_event.is_set():
                    return {"ok": False, "error": "设备正在聆听，请先结束当前录音", **t_fields}

                if allocate_turn:
                    turn_id = self._next_turn_id()
                    self._mark_turn_started(turn_id)
                t_fields = self._turn_fields(turn_id, client_turn_id)

                self._stop_event.clear()
                self._active_response_turn_id = turn_id
                self._active_response_client_turn_id = client_turn_id
                owner_registered = True
                task = asyncio.create_task(runner(turn_id))
                self._response_task = task

            try:
                return await task
            except asyncio.CancelledError:
                return {"ok": False, "reply": "", "actions": [], "interrupted": True, **t_fields}
        finally:
            if task is not None:
                if not task.done():
                    task.cancel()
                    try:
                        await asyncio.gather(task, return_exceptions=True)
                    except BaseException:
                        pass
                if self._response_task is task:
                    self._response_task = None
            if (
                owner_registered
                and self._active_response_turn_id == turn_id
                and self._active_response_client_turn_id == client_turn_id
            ):
                self._active_response_turn_id = None
                self._active_response_client_turn_id = None
            if ducked:
                await mpv_player.unduck()

    async def handle_text_command(self, text: str, client_turn_id: str | None = None) -> dict[str, Any]:
        """Unified entry for /api/voice/command."""
        return await self._run_tracked_session(
            lambda tid: self._run_transcript_pipeline(
                text, play_asr_ack=False, turn_id=tid, client_turn_id=client_turn_id
            ),
            allocate_turn=True,
            client_turn_id=client_turn_id,
        )

    async def regenerate_ack(self, kind: str, text: str | None, voice: str | None) -> dict[str, Any]:
        if not config_store.config.voice.enabled:
            return await tts_service.regenerate_ack(kind, text=text, voice=voice, preview=False)
        return await self._run_tracked_session(
            lambda _tid: tts_service.regenerate_ack(kind, text=text, voice=voice),
            allocate_turn=False,
        )

    async def start_local_listen(self, wake_label: str = "", client_turn_id: str | None = None) -> dict[str, Any]:
        """Trigger local host mic capture (reuses always-on stream when KWS is active, or opens one-shot stream)."""
        if self._is_client_turn_cancelled(client_turn_id):
            return {"ok": False, "interrupted": True, **self._turn_fields(None, client_turn_id)}
        if not config_store.config.voice.enabled:
            return {"ok": False, "error": "语音控制已禁用", **self._turn_fields(None, client_turn_id)}
        if not HAS_SOUNDDEVICE:
            return {
                "ok": False,
                "error": "本机未安装 sounddevice / numpy，请使用浏览器麦克风按钮或安装 voice 依赖。",
                **self._turn_fields(None, client_turn_id),
            }
        if self._listening or (self._manual_result_future is not None and not self._manual_result_future.done()):
            return {"ok": False, "error": "已经在聆听中", **self._turn_fields(None, client_turn_id)}

        if (self._kws_wants_input or self._kws_running) and self._kws_task and not self._kws_task.done():
            turn_id = self._next_turn_id()
            self._mark_turn_started(turn_id)
            fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self._manual_result_future = fut
            self._manual_turn_id = turn_id
            self._manual_client_turn_id = client_turn_id
            self._manual_trigger_event.set()
            return await fut

        # Reserve the request before waiting for native input. The turn ID is
        # assigned only after input is acquired and cancellation is checked.
        self._listening = True
        self._active_capture_client_turn_id = client_turn_id
        self._capture_idle.clear()
        self._stop_event.clear()
        turn_id = None
        t_fields = self._turn_fields(None, client_turn_id)
        input_acquired = False
        loop = asyncio.get_running_loop()
        audio_q: asyncio.Queue[Any] = asyncio.Queue(maxsize=40)

        async def _on_partial(partial_text: str) -> None:
            await ws_hub.broadcast(
                "voice", {"state": "listening", "text": partial_text, "reply": "", "actions": [], **t_fields}
            )

        def release_input() -> None:
            if input_acquired:
                self._input_lock.release()
            self._listening = False
            self._active_capture_turn_id = None
            self._active_capture_client_turn_id = None
            self._capture_idle.set()

        response_spawned = False
        capture_finished = False
        ducked = False
        response_cleanup: Callable[[], Awaitable[None]] | None = None
        response_task: asyncio.Task[dict[str, Any]] | None = None
        stream_task: asyncio.Task[str] | None = None
        prewarmed = False
        try:
            await self._input_lock.acquire()
            input_acquired = True
            async with self._session_lock:
                vc = config_store.config.voice
                if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id) or not vc.enabled:
                    return {"ok": False, "interrupted": True, **t_fields}
                turn_id = self._next_turn_id()
                self._mark_turn_started(turn_id)
                self._active_capture_turn_id = turn_id
                t_fields = self._turn_fields(turn_id, client_turn_id)
                await self.sync_frontend_config()
                if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                    return {"ok": False, "interrupted": True, **t_fields}
                await mpv_player.duck()
                ducked = True
                if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                    return {"ok": False, "interrupted": True, **t_fields}
                await self.interrupt_active_response()
                if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                    return {"ok": False, "interrupted": True, **t_fields}
                await asyncio.to_thread(self._frontend.start_asr_session, vc.beamforming_enabled, False)
            if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                return {"ok": False, "interrupted": True, **t_fields}
            if not self._barge_in_state()[0]:
                await tts_service.wait_for_echo_tail(self._stop_event)
            if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                return {"ok": False, "interrupted": True, **t_fields}
            input_dev, channels, _ = await _select_capture_device()
            if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                return {"ok": False, "interrupted": True, **t_fields}
            await ws_hub.broadcast(
                "voice",
                {"state": "listening", "text": "本机麦克风聆听中，请说话…", "reply": "", "actions": [], **t_fields},
            )
            asr_client.start_prewarm()
            prewarmed = True
            async with _open_input_stream(
                device=input_dev,
                samplerate=SAMPLE_RATE,
                channels=channels,
                dtype="float32",
                blocksize=BLOCK_SAMPLES,
                callback=_make_drop_oldest_callback(loop, audio_q, timestamped=True, on_overflow=self._note_capture_queue_drop),
            ):
                await hardware_service.ensure_builtin_microphone()
                self._capture_channels = channels
                self._next_aec_check = 0.0
                speech_started, stream_task = await self._capture_utterance(audio_q, _on_partial)
            await self._close_aec()
            if self._stop_event.is_set() or self._is_client_turn_cancelled(client_turn_id):
                return {"ok": False, "interrupted": True, **t_fields}
            release_input()
            capture_finished = True
            response_spawned = True
            response_task, response_cleanup = self._spawn_response_task(
                speech_started,
                stream_task,
                turn_id=turn_id,
                client_turn_id=client_turn_id,
                ducked=ducked,
            )
            return await response_task
        except asyncio.CancelledError:
            return {"ok": False, "interrupted": True, **t_fields}
        except Exception as exc:
            return await self._broadcast_failure(exc, turn_id=turn_id, client_turn_id=client_turn_id)
        finally:
            if not capture_finished:
                try:
                    if input_acquired:
                        await self._close_aec()
                    if stream_task is not None and not stream_task.done():
                        stream_task.cancel()
                        await asyncio.gather(stream_task, return_exceptions=True)
                    if prewarmed:
                        await asr_client.discard_prewarm()
                finally:
                    release_input()
            if response_spawned:
                if response_task is not None and not response_task.done():
                    response_task.cancel()
                    try:
                        await asyncio.gather(response_task, return_exceptions=True)
                    except BaseException:
                        pass
                if response_cleanup is not None:
                    await response_cleanup()
            elif ducked:
                await mpv_player.unduck()

    async def handle_uploaded_wav(self, wav_bytes: bytes, client_turn_id: str | None = None) -> dict[str, Any]:
        """Processes 16kHz WAV audio uploaded from the browser/phone microphone."""
        async def _run(turn_id: int | None) -> dict[str, Any]:
            t_fields = self._turn_fields(turn_id, client_turn_id)
            await ws_hub.broadcast(
                "voice", {"state": "thinking", "text": "正在语音识别…", "reply": "", "actions": [], **t_fields}
            )

            async def _on_partial(partial_text: str) -> None:
                await ws_hub.broadcast(
                    "voice", {"state": "thinking", "text": partial_text, "reply": "", "actions": [], **t_fields}
                )

            try:
                text = await asr_client.transcribe_wav(wav_bytes, on_partial=_on_partial)
                return await self._run_transcript_pipeline(text, turn_id=turn_id, client_turn_id=client_turn_id)
            except Exception as exc:
                return await self._broadcast_failure(exc, turn_id=turn_id, client_turn_id=client_turn_id)

        return await self._run_tracked_session(_run, allocate_turn=True, client_turn_id=client_turn_id)


voice_listener = VoiceListener()
config_store.subscribe(voice_listener.on_config_updated)
