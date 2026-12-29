import asyncio
import base64
from contextlib import aclosing, suppress
import json
import logging
import os
import platform
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Literal

from app.config import config_store, resolve_dashscope_host
from app.http_client import get_http_client
from app.services.asr_client import pcm16_to_wav
from app.utils.fs import atomic_write_bytes

logger = logging.getLogger("thinksmart.tts")

ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "assets"
WAKE_ACK_WAV = ASSETS_DIR / "wake_ack.wav"
ASR_ACK_WAV = ASSETS_DIR / "asr_ack.wav"
DISMISS_CHIME_WAV = ASSETS_DIR / "dismiss_chime.wav"
QWEN_TTS_SAMPLE_RATE = 24000
ECHO_SETTLE_SECONDS = 0.35
TTS_TIMEOUT = 45.0
PLAYER_IO_TIMEOUT = 3.0
PLAYER_FINISH_TIMEOUT = 20.0


def _runtime_temp_dir() -> str | None:
    """Prefer systemd XDG_RUNTIME_DIR (tmpfs) on Linux to avoid eMMC wear for transient TTS WAVs."""
    if platform.system() == "Linux":
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "").strip()
        if runtime_dir and os.path.isdir(runtime_dir) and os.access(runtime_dir, os.W_OK):
            return runtime_dir
    return None


def _resolve_audio_player_cmd(path: Path) -> list[str] | None:
    if platform.system() == "Darwin" and shutil.which("afplay"):
        return ["afplay", str(path)]
    if platform.system() == "Linux":
        for player in ("pw-play", "paplay", "aplay"):
            if shutil.which(player):
                return [player, str(path)]
    return None


def _resolve_raw_stream_player_cmd() -> list[str] | None:
    """Pipe raw 24 kHz S16LE mono PCM directly into PipeWire (zero temp file I/O, low TTFB)."""
    if platform.system() == "Linux":
        if shutil.which("pw-cat"):
            return [
                "pw-cat",
                "-p",
                f"--rate={QWEN_TTS_SAMPLE_RATE}",
                "--channels=1",
                "--format=s16",
                "-",
            ]
        if shutil.which("paplay"):
            return [
                "paplay",
                "--raw",
                f"--rate={QWEN_TTS_SAMPLE_RATE}",
                "--channels=1",
                "--format=s16le",
            ]
    return None


def _wav_data_offset(prefix: bytes) -> int | None:
    """Return the first PCM byte once a raw/RIFF prefix is complete."""
    if len(prefix) < 4:
        return None
    if not prefix.startswith(b"RIFF"):
        return 0
    offset = 12
    while offset + 8 <= len(prefix):
        if prefix[offset:offset + 4] == b"data":
            return offset + 8
        size = int.from_bytes(prefix[offset + 4:offset + 8], "little")
        offset += 8 + size + (size % 2)
    if offset > 8192 or len(prefix) > 8192:
        raise ValueError("百炼 TTS 返回的 WAV 头过长或损坏")
    return None


class TtsService:
    """High-fidelity low-latency neural TTS powered by Aliyun Bailian qwen3-tts-flash with race-free barge-in stop."""

    def __init__(self) -> None:
        self._active_procs: set[asyncio.subprocess.Process] = set()
        self._playback_gen: int = 0
        self._playbacks_in_flight = 0
        self._echo_until = 0.0
        self.last_speech_timing: dict[str, Any] = {}

    async def shutdown(self) -> None:
        procs = list(self._active_procs)
        self.stop_playback()
        if procs:
            await asyncio.gather(*(self._terminate_and_reap(p, timeout=1.5) for p in procs), return_exceptions=True)

    def is_speaking(self) -> bool:
        return any(p.returncode is None for p in self._active_procs)

    def echo_guard_active(self) -> bool:
        return self._playbacks_in_flight > 0 or time.monotonic() < self._echo_until

    async def wait_for_echo_tail(self, stop_event: asyncio.Event | None = None) -> None:
        while self.echo_guard_active():
            if stop_event is not None and stop_event.is_set():
                return
            await asyncio.sleep(0.05)

    def _terminate_proc(self, proc: asyncio.subprocess.Process) -> bool:
        if proc.returncode is not None:
            return False
        try:
            proc.terminate()
            return True
        except ProcessLookupError:
            return False

    async def _terminate_and_reap(self, proc: asyncio.subprocess.Process | None, timeout: float = 1.5) -> None:
        if proc is None or proc.returncode is not None:
            return
        self._terminate_proc(proc)
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except (TimeoutError, ProcessLookupError):
            try:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=timeout)
            except (TimeoutError, ProcessLookupError):
                logger.warning("TTS player did not exit cleanly after termination")

    def stop_playback(self) -> bool:
        """Immediately terminate ALL active TTS/prompt audio playback processes (race-free barge-in)."""
        self._playback_gen += 1
        return any([self._terminate_proc(proc) for proc in list(self._active_procs)])

    async def _pcm_chunks(self, text: str, voice: str | None = None) -> AsyncIterator[bytes]:
        vc = config_store.config.voice
        api_key = vc.dashscope_api_key.strip()
        if not api_key:
            raise ValueError("请先填写阿里云百炼 API Key。")

        host = resolve_dashscope_host(vc)
        tts_url = f"https://{host}/api/v1/services/aigc/multimodal-generation/generation"
        prefix: bytes | None = b""
        received_pcm = False
        async with get_http_client().stream(
            "POST",
            tts_url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "X-DashScope-SSE": "enable",
            },
            json={
                "model": vc.tts_model.strip() or "qwen3-tts-flash",
                "input": {
                    "text": text.strip()[:200],
                    "voice": (voice or vc.tts_voice or "Cherry").strip(),
                    "language_type": "Chinese",
                },
            },
            timeout=20.0,
        ) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                raise RuntimeError(f"百炼 TTS 请求失败 ({resp.status_code}): {body[:240]}")
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                try:
                    chunk = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("code") and chunk.get("message"):
                    raise RuntimeError(f"百炼 TTS 报错 ({chunk['code']}): {chunk['message']}")
                b64 = ((chunk.get("output") or {}).get("audio") or {}).get("data")
                if not b64:
                    continue
                pcm = base64.b64decode(b64)
                if prefix is not None:
                    prefix += pcm
                    offset = _wav_data_offset(prefix)
                    if offset is None:
                        continue
                    pcm, prefix = prefix[offset:], None
                if pcm:
                    received_pcm = True
                    yield pcm
        if not received_pcm:
            raise RuntimeError("百炼 TTS 未返回有效音频数据")

    async def synthesize_wav(self, text: str, voice: str | None = None) -> bytes:
        async with asyncio.timeout(TTS_TIMEOUT):
            pcm = b"".join([chunk async for chunk in self._pcm_chunks(text, voice)])
        return pcm16_to_wav(pcm, sample_rate=QWEN_TTS_SAMPLE_RATE, channels=1)

    async def play_wav_file(self, path: Path, expected_gen: int | None = None) -> bool:
        """Plays a WAV file via the current PipeWire output or afplay (macOS)."""
        if not path.exists():
            logger.warning("Audio file missing: %s", path)
            return False

        if expected_gen is None:
            self.stop_playback()
            gen = self._playback_gen
        elif expected_gen != self._playback_gen:
            return False
        else:
            gen = expected_gen

        cmd = _resolve_audio_player_cmd(path)
        if not cmd:
            logger.warning("No audio player available for %s", path)
            return False

        proc: asyncio.subprocess.Process | None = None
        self._playbacks_in_flight += 1
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
            )
            self._active_procs.add(proc)
            if gen != self._playback_gen:
                await self._terminate_and_reap(proc, timeout=2.0)
                return False

            rc = await asyncio.wait_for(proc.wait(), timeout=20.0)
            if rc != 0 and gen == self._playback_gen:
                logger.warning("Audio playback exited with status %s (%s)", rc, path)
            return rc == 0 and gen == self._playback_gen
        except asyncio.TimeoutError:
            logger.warning("Audio playback timed out (%s), terminating process", path)
            await self._terminate_and_reap(proc, timeout=2.0)
            return False
        except asyncio.CancelledError:
            await self._terminate_and_reap(proc, timeout=1.0)
            raise
        except Exception as exc:
            logger.warning("Audio playback failed (%s): %s", path, exc)
            return False
        finally:
            if proc is not None:
                self._active_procs.discard(proc)
            self._playbacks_in_flight -= 1
            self._echo_until = time.monotonic() + ECHO_SETTLE_SECONDS

    async def play_wake_ack(self) -> None:
        await self.play_wav_file(WAKE_ACK_WAV)

    async def play_asr_ack(self, expected_gen: int | None = None) -> None:
        await self.play_wav_file(ASR_ACK_WAV, expected_gen=expected_gen)

    async def play_dismiss_chime(self) -> None:
        await self.play_wav_file(DISMISS_CHIME_WAV)

    async def regenerate_ack(
        self, kind: Literal["wake", "asr"], text: str | None = None, voice: str | None = None,
        preview: bool = True,
    ) -> dict[str, Any]:
        vc = config_store.config.voice
        target_path = WAKE_ACK_WAV if kind == "wake" else ASR_ACK_WAV
        default_text = vc.wake_ack_text or "我在哦" if kind == "wake" else vc.asr_ack_text or "我看看！"
        phrase = (text or default_text).strip()
        chosen_voice = (voice or vc.tts_voice or "Cherry").strip()

        wav_bytes = await self.synthesize_wav(phrase, voice=chosen_voice)
        atomic_write_bytes(target_path, wav_bytes)
        field = "wake_ack_text" if kind == "wake" else "asr_ack_text"
        await config_store.patch({"voice": {field: phrase}})
        preview_ok = await self.play_wav_file(target_path) if preview else None
        result = {"ok": True, "text": phrase, "voice": chosen_voice, "size_bytes": len(wav_bytes)}
        if preview_ok is False:
            result.update({"preview_ok": False, "error": "应答音频已保存，但试听播放失败"})
        return result

    async def _play_buffered(
        self, pcm_parts: list[bytes], gen: int, timing: dict[str, Any], started: float,
    ) -> bool:
        path = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="thinksmart-tts-", suffix=".wav", dir=_runtime_temp_dir(), delete=False
            ) as tf:
                path = Path(tf.name)
                tf.write(pcm16_to_wav(b"".join(pcm_parts), sample_rate=QWEN_TTS_SAMPLE_RATE, channels=1))
            timing["player_submit_ms"] = round((time.monotonic() - started) * 1000)
            return await self.play_wav_file(path, expected_gen=gen)
        finally:
            if path is not None:
                path.unlink(missing_ok=True)

    def begin_playback(self) -> int:
        """Reserve one playback generation before scheduling a prompt and its reply."""
        self.stop_playback()
        return self._playback_gen

    async def speak_text(
        self,
        text: str,
        *,
        before_play: Callable[[], Awaitable[None]] | None = None,
        expected_gen: int | None = None,
    ) -> bool | None:
        vc = config_store.config.voice
        if not vc.tts_enabled or not text.strip() or not vc.dashscope_api_key.strip():
            return None
        gen = self._playback_gen if expected_gen is None else expected_gen
        if gen != self._playback_gen:
            return None
        started = time.monotonic()
        timing: dict[str, Any] = {"player": "wav"}
        self.last_speech_timing = timing
        stream_cmd = _resolve_raw_stream_player_cmd()
        proc: asyncio.subprocess.Process | None = None
        pcm_parts: list[bytes] = []
        in_flight = False
        try:
            async with asyncio.timeout(TTS_TIMEOUT), aclosing(self._pcm_chunks(text)) as chunks:
                async for pcm in chunks:
                    if gen != self._playback_gen:
                        return None
                    timing.setdefault("first_pcm_ms", round((time.monotonic() - started) * 1000))
                    if stream_cmd is not None and proc is None:
                        if before_play is not None:
                            wait_for_prompt, before_play = before_play, None
                            await wait_for_prompt()
                        if gen != self._playback_gen:
                            return None
                        try:
                            self._playbacks_in_flight += 1
                            in_flight = True
                            proc = await asyncio.create_subprocess_exec(
                                *stream_cmd, stdin=asyncio.subprocess.PIPE,
                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                            )
                            self._active_procs.add(proc)
                            if gen != self._playback_gen:
                                return None
                            if proc.returncode is not None:
                                raise OSError(f"player exited before PCM ({proc.returncode})")
                            timing["player"] = stream_cmd[0]
                        except OSError as exc:
                            if proc is not None:
                                self._active_procs.discard(proc)
                                proc = None
                            self._playbacks_in_flight -= 1
                            in_flight = False
                            stream_cmd = None
                            logger.warning("Raw TTS player unavailable before playback, using WAV: %s", exc)
                    if proc is None:
                        pcm_parts.append(pcm)
                        continue

                    assert proc.stdin is not None
                    if proc.returncode is not None:
                        raise OSError(f"player exited during PCM ({proc.returncode})")
                    # Once write() accepts PCM, a replay could duplicate speech.
                    proc.stdin.write(pcm)
                    await asyncio.wait_for(proc.stdin.drain(), PLAYER_IO_TIMEOUT)
                    timing.setdefault("player_submit_ms", round((time.monotonic() - started) * 1000))

                if gen != self._playback_gen:
                    return None
                if proc is None:
                    if before_play is not None:
                        await before_play()
                    if gen != self._playback_gen:
                        return None
                    ok = await self._play_buffered(pcm_parts, gen, timing, started)
                else:
                    assert proc.stdin is not None
                    # Allow the native speaker path to drain the last syllable before EOF.
                    proc.stdin.write(b"\x00" * (QWEN_TTS_SAMPLE_RATE * 2 // 4))
                    await asyncio.wait_for(proc.stdin.drain(), PLAYER_IO_TIMEOUT)
                    proc.stdin.close()
                    ok = await asyncio.wait_for(proc.wait(), PLAYER_FINISH_TIMEOUT) == 0
                return ok if gen == self._playback_gen else None
        except Exception as exc:
            if gen != self._playback_gen:
                return None
            logger.warning("Bailian TTS playback failed: %s", str(exc) or type(exc).__name__)
            return False
        finally:
            if proc is not None:
                if proc.stdin is not None:
                    with suppress(OSError, RuntimeError):
                        proc.stdin.close()
                await self._terminate_and_reap(proc, timeout=1.0)
                self._active_procs.discard(proc)
            if in_flight:
                self._playbacks_in_flight -= 1
                self._echo_until = time.monotonic() + ECHO_SETTLE_SECONDS
            timing["total_ms"] = round((time.monotonic() - started) * 1000)


tts_service = TtsService()
