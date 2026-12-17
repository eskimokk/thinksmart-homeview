import asyncio
import logging
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

from app.config import config_store
from app.services.asr_client import asr_client, pcm16_to_wav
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
WAKE_ACK_WAV = Path(__file__).resolve().parent.parent.parent / "assets" / "wake_ack.wav"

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

SAMPLE_RATE = 16000
BLOCK_SAMPLES = 1600  # 100 ms per chunk


def _find_preferred_input_device() -> int | None:
    """Prefer PipeWire `thinksmart_aec_mic` on Linux when present; otherwise default host mic."""
    if not HAS_SOUNDDEVICE:
        return None
    if platform.system() == "Linux":
        try:
            for idx, dev in enumerate(sd.query_devices()):
                name = str(dev.get("name", ""))
                if dev.get("max_input_channels", 0) > 0 and "thinksmart_aec_mic" in name:
                    return idx
        except Exception:
            pass
    return None


class VoiceListener:
    """Handles always-on sherpa-onnx KWS wake word, local VAD mic recording, streaming ASR, and browser uploads."""

    def __init__(self) -> None:
        self._listening: bool = False
        self._stop_event: asyncio.Event = asyncio.Event()
        self._kws_task: asyncio.Task[None] | None = None
        self._kws_running: bool = False
        self._kws_error: str = ""
        self._kws_pause_event: asyncio.Event = asyncio.Event()
        self._kws_pause_event.set()  # set == allowed to run

    def _resolve_kws_dir(self) -> Path | None:
        raw = config_store.config.voice.kws_model_dir.strip()
        if raw:
            p = Path(raw).expanduser()
            if p.exists():
                return p
        if DEFAULT_KWS_MODEL_DIR.exists():
            return DEFAULT_KWS_MODEL_DIR
        return None

    def _find_model_file(self, model_dir: Path, prefix: str) -> str:
        # Prefer int8 quantized ONNX for minimal RAM/CPU on APQ8053 and fast startup on macOS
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
            num_threads=2,
            max_active_paths=4,
            keywords_file=str(KEYWORDS_FILE),
            keywords_score=1.5,
            keywords_threshold=float(vc.kws_threshold or 0.25),
            provider="cpu",
        )

    async def start_kws_daemon(self) -> None:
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
        if self._kws_task:
            self._kws_task.cancel()
            try:
                await self._kws_task
            except asyncio.CancelledError:
                pass
            self._kws_task = None

    async def restart_kws_daemon(self) -> None:
        await self.stop_kws_daemon()
        await self.start_kws_daemon()

    async def _kws_loop(self) -> None:
        """Always-on low-CPU wake-word loop (sherpa-onnx KWS)."""
        try:
            spotter = await asyncio.to_thread(self._build_spotter)
        except Exception as exc:
            self._kws_error = str(exc)
            self._kws_running = False
            logger.warning("Failed to initialize sherpa-onnx KWS: %s", exc)
            return

        loop = asyncio.get_running_loop()
        input_dev = _find_preferred_input_device()
        logger.info("sherpa-onnx KWS started for wake word: %s", config_store.config.voice.wake_word)

        while True:
            await self._kws_pause_event.wait()
            stream = spotter.create_stream()
            audio_q: asyncio.Queue[Any] = asyncio.Queue(maxsize=32)

            def _cb(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
                try:
                    loop.call_soon_threadsafe(audio_q.put_nowait, indata[:, 0].copy())
                except asyncio.QueueFull:
                    pass

            detected_keyword = ""
            try:
                with sd.InputStream(
                    device=input_dev,
                    samplerate=SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=BLOCK_SAMPLES,
                    callback=_cb,
                ):
                    self._kws_running = True
                    while self._kws_pause_event.is_set():
                        try:
                            samples = await asyncio.wait_for(audio_q.get(), timeout=0.3)
                        except asyncio.TimeoutError:
                            continue
                        stream.accept_waveform(SAMPLE_RATE, samples)
                        while spotter.is_ready(stream):
                            spotter.decode_stream(stream)
                        result = spotter.get_result(stream)
                        if result:
                            detected_keyword = str(result).strip()
                            spotter.reset_stream(stream)
                            break
            except asyncio.CancelledError:
                self._kws_running = False
                raise
            except Exception as exc:
                self._kws_running = False
                self._kws_error = str(exc)
                logger.warning("KWS audio stream error: %s", exc)
                await asyncio.sleep(3.0)
                continue

            if detected_keyword:
                logger.info("Wake word detected: %s", detected_keyword)
                await self.start_local_listen(wake_label=detected_keyword)
                await asyncio.sleep(0.4)

    def get_status(self) -> dict[str, Any]:
        vc = config_store.config.voice
        return {
            "listening": self._listening,
            "mic_available": HAS_SOUNDDEVICE,
            "sherpa_available": HAS_SHERPA,
            "kws_enabled": vc.kws_enabled,
            "kws_model_ready": self._resolve_kws_dir() is not None,
            "kws_running": self._kws_running,
            "kws_error": self._kws_error,
            "wake_word": vc.wake_word,
            "asr_provider": vc.asr_provider,
            "asr_configured": bool(
                (vc.asr_provider == "dashscope_ws" and vc.dashscope_api_key.strip())
                or (vc.asr_provider == "openai_compat" and (vc.asr_api_key.strip() or vc.llm_api_key.strip()))
            ),
            "tts_enabled": vc.tts_enabled,
        }

    async def stop_listening(self) -> dict[str, Any]:
        self._stop_event.set()
        return {"listening": False}

    async def start_local_listen(self, wake_label: str = "") -> dict[str, Any]:
        """Captures 16kHz mono audio from the host mic with energy VAD auto-stop, transcribes, and executes."""
        if not HAS_SOUNDDEVICE:
            return {"ok": False, "error": "本机未安装 sounddevice / numpy，请使用浏览器麦克风按钮或安装 voice 依赖。"}
        if self._listening:
            return {"ok": False, "error": "已经在聆听中"}

        self._kws_pause_event.clear()
        self._listening = True
        self._stop_event.clear()
        await mpv_player.duck()
        if wake_label:
            ack_text = config_store.config.voice.wake_ack_text.strip() or "我在哦"
            await ws_hub.broadcast("voice", {"state": "listening", "text": ack_text, "reply": "", "actions": []})
            await tts_service.play_wake_ack()
        else:
            await ws_hub.broadcast("voice", {"state": "listening", "text": "本机麦克风聆听中，请说话…", "reply": "", "actions": []})

        loop = asyncio.get_running_loop()
        pcm_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        collected = bytearray()

        vc = config_store.config.voice
        use_streaming = vc.asr_provider == "dashscope_ws"

        async def _on_partial(partial_text: str) -> None:
            await ws_hub.broadcast("voice", {"state": "listening", "text": partial_text, "reply": "", "actions": []})

        stream_task: asyncio.Task[str] | None = None
        if use_streaming:
            stream_task = asyncio.create_task(asr_client.stream_pcm_dashscope(pcm_queue, on_partial=_on_partial))

        speech_started = False
        silence_blocks = 0
        total_blocks = 0
        max_blocks = 100  # 10 seconds hard cap
        end_silence_blocks = 9  # 0.9 seconds silence after speech
        start_timeout_blocks = 50  # 5 seconds waiting for user to start speaking
        rms_threshold = 0.015

        def _audio_callback(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
            nonlocal speech_started, silence_blocks, total_blocks
            if self._stop_event.is_set():
                return
            samples = indata[:, 0]
            rms = float(np.sqrt(np.mean(np.square(samples))))
            pcm_bytes = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()

            total_blocks += 1
            if rms > rms_threshold:
                speech_started = True
                silence_blocks = 0
            elif speech_started:
                silence_blocks += 1

            collected.extend(pcm_bytes)
            if use_streaming:
                loop.call_soon_threadsafe(pcm_queue.put_nowait, pcm_bytes)

            if (
                total_blocks >= max_blocks
                or (speech_started and silence_blocks >= end_silence_blocks)
                or (not speech_started and total_blocks >= start_timeout_blocks)
            ):
                loop.call_soon_threadsafe(self._stop_event.set)

        try:
            with sd.InputStream(
                device=_find_preferred_input_device(),
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=BLOCK_SAMPLES,
                callback=_audio_callback,
            ):
                await self._stop_event.wait()

            if not speech_started:
                if stream_task and not stream_task.done():
                    stream_task.cancel()
                await ws_hub.broadcast("voice", {"state": "idle", "text": "", "reply": "", "actions": []})
                await tts_service.play_dismiss_chime()
                return {"ok": False, "silent_dismiss": True, "text": "", "reply": "", "actions": []}

            if use_streaming and stream_task is not None:
                await pcm_queue.put(None)
                text = await stream_task
            else:
                await ws_hub.broadcast("voice", {"state": "thinking", "text": "正在语音识别…", "reply": "", "actions": []})
                wav_bytes = pcm16_to_wav(bytes(collected), sample_rate=SAMPLE_RATE, channels=1)
                text = await asr_client.transcribe_wav(wav_bytes)

            if not text:
                await ws_hub.broadcast("voice", {"state": "idle", "text": "", "reply": "", "actions": []})
                await tts_service.play_dismiss_chime()
                return {"ok": False, "silent_dismiss": True, "text": "", "reply": "", "actions": []}

            # Play fixed post-ASR ack ("我看看！") in parallel with LLM execution to mask thinking latency,
            # then await it before speaking the final reply so the two never overlap.
            asr_ack_task = asyncio.create_task(tts_service.play_asr_ack())
            result = await voice_agent.handle_text_command(text)
            await asr_ack_task
            await tts_service.speak_text(str(result.get("reply", "")))
            return {"ok": True, "text": text, **result}
        except Exception as exc:
            if stream_task and not stream_task.done():
                stream_task.cancel()
            reply = f"语音识别失败：{exc}"
            await ws_hub.broadcast("voice", {"state": "done", "text": "", "reply": reply, "actions": []})
            return {"ok": False, "error": str(exc), "reply": reply}
        finally:
            self._listening = False
            await mpv_player.unduck()
            self._kws_pause_event.set()

    async def handle_uploaded_wav(self, wav_bytes: bytes) -> dict[str, Any]:
        """Processes 16kHz WAV audio uploaded from the browser/phone microphone."""
        await mpv_player.duck()
        await ws_hub.broadcast("voice", {"state": "thinking", "text": "正在语音识别…", "reply": "", "actions": []})

        async def _on_partial(partial_text: str) -> None:
            await ws_hub.broadcast("voice", {"state": "thinking", "text": partial_text, "reply": "", "actions": []})

        try:
            text = await asr_client.transcribe_wav(wav_bytes, on_partial=_on_partial)
            if not text:
                await ws_hub.broadcast("voice", {"state": "idle", "text": "", "reply": "", "actions": []})
                await tts_service.play_dismiss_chime()
                return {"ok": False, "silent_dismiss": True, "text": "", "reply": "", "actions": []}

            # Play fixed post-ASR ack ("我看看！") in parallel with LLM execution to mask thinking latency,
            # then await it before speaking the final reply so the two never overlap.
            asr_ack_task = asyncio.create_task(tts_service.play_asr_ack())
            result = await voice_agent.handle_text_command(text)
            await asr_ack_task
            await tts_service.speak_text(str(result.get("reply", "")))
            return {"ok": True, "text": text, **result}
        except Exception as exc:
            reply = f"语音识别失败：{exc}"
            await ws_hub.broadcast("voice", {"state": "done", "text": "", "reply": reply, "actions": []})
            return {"ok": False, "error": str(exc), "reply": reply}
        finally:
            await mpv_player.unduck()


voice_listener = VoiceListener()
