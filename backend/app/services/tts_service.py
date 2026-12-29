import asyncio
import base64
import json
import logging
import os
import platform
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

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


def _strip_riff_header(chunk: bytes) -> bytes:
    if chunk.startswith(b"RIFF"):
        data_pos = chunk.find(b"data", 12, 128)
        if data_pos != -1:
            return chunk[data_pos + 8 :]
    return chunk


class TtsService:
    """High-fidelity low-latency neural TTS powered by Aliyun Bailian qwen3-tts-flash with race-free barge-in stop."""

    def __init__(self) -> None:
        self._active_procs: set[asyncio.subprocess.Process] = set()
        self._playback_gen: int = 0
        self._playbacks_in_flight = 0
        self._echo_until = 0.0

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
        except Exception:
            try:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass

    def stop_playback(self) -> bool:
        """Immediately terminate ALL active TTS/prompt audio playback processes (race-free barge-in)."""
        self._playback_gen += 1
        return any([self._terminate_proc(proc) for proc in list(self._active_procs)])

    async def synthesize_wav(self, text: str, voice: str | None = None) -> bytes:
        vc = config_store.config.voice
        api_key = vc.dashscope_api_key.strip()
        if not api_key:
            raise ValueError("请先填写阿里云百炼 API Key。")

        host = resolve_dashscope_host(vc)
        tts_url = f"https://{host}/api/v1/services/aigc/multimodal-generation/generation"
        model = vc.tts_model.strip() or "qwen3-tts-flash"
        chosen_voice = (voice or vc.tts_voice or "Cherry").strip()

        pcm_parts: list[bytes] = []
        async with get_http_client().stream(
            "POST",
            tts_url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "X-DashScope-SSE": "enable",
            },
            json={
                "model": model,
                "input": {"text": text.strip()[:200], "voice": chosen_voice, "language_type": "Chinese"},
            },
            timeout=20.0,
        ) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="ignore")
                raise RuntimeError(f"百炼 TTS 请求失败 ({resp.status_code}): {body[:240]}")

            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload_str = line[5:].strip()
                if not payload_str:
                    continue
                try:
                    chunk = json.loads(payload_str)
                except json.JSONDecodeError:
                    continue
                if chunk.get("code") and chunk.get("message"):
                    raise RuntimeError(f"百炼 TTS 报错 ({chunk['code']}): {chunk['message']}")
                b64 = ((chunk.get("output") or {}).get("audio") or {}).get("data")
                if b64:
                    pcm_parts.append(base64.b64decode(b64))

        pcm_bytes = b"".join(pcm_parts)
        if not pcm_bytes:
            raise RuntimeError("百炼 TTS 未返回有效音频数据")

        # Strip inner 44-byte streaming RIFF header from SSE chunk to eliminate startup click.
        if pcm_bytes.startswith(b"RIFF"):
            data_pos = pcm_bytes.find(b"data", 12, 128)
            if data_pos != -1:
                pcm_bytes = pcm_bytes[data_pos + 8 :]

        return pcm16_to_wav(pcm_bytes, sample_rate=QWEN_TTS_SAMPLE_RATE, channels=1)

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

    async def play_asr_ack(self) -> None:
        await self.play_wav_file(ASR_ACK_WAV)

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

    async def _stream_speak_pw_cat(
        self,
        text: str,
        gen: int,
        stream_cmd: list[str],
        before_play: Callable[[], Awaitable[None]] | None = None,
    ) -> bool | None:
        vc = config_store.config.voice
        api_key = vc.dashscope_api_key.strip()
        host = resolve_dashscope_host(vc)
        tts_url = f"https://{host}/api/v1/services/aigc/multimodal-generation/generation"
        model = vc.tts_model.strip() or "qwen3-tts-flash"
        chosen_voice = (vc.tts_voice or "Cherry").strip()

        proc: asyncio.subprocess.Process | None = None
        in_flight_counted = False
        got_audio = False
        first_chunk = True
        try:
            async with get_http_client().stream(
                "POST",
                tts_url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "X-DashScope-SSE": "enable",
                },
                json={
                    "model": model,
                    "input": {"text": text.strip()[:200], "voice": chosen_voice, "language_type": "Chinese"},
                },
                timeout=20.0,
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="ignore")
                    raise RuntimeError(f"百炼 TTS 请求失败 ({resp.status_code}): {body[:240]}")

                async for line in resp.aiter_lines():
                    if gen != self._playback_gen:
                        return None
                    if not line.startswith("data:"):
                        continue
                    payload_str = line[5:].strip()
                    if not payload_str:
                        continue
                    try:
                        chunk = json.loads(payload_str)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("code") and chunk.get("message"):
                        raise RuntimeError(f"百炼 TTS 报错 ({chunk['code']}): {chunk['message']}")
                    b64 = ((chunk.get("output") or {}).get("audio") or {}).get("data")
                    if not b64:
                        continue
                    pcm = base64.b64decode(b64)
                    if first_chunk:
                        pcm = _strip_riff_header(pcm)
                        first_chunk = False
                    if not pcm:
                        continue
                    if proc is None:
                        if before_play is not None:
                            await before_play()
                        if gen != self._playback_gen:
                            return None
                        self._playbacks_in_flight += 1
                        in_flight_counted = True
                        proc = await asyncio.create_subprocess_exec(
                            *stream_cmd,
                            stdin=asyncio.subprocess.PIPE,
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.PIPE,
                        )
                        self._active_procs.add(proc)
                        if gen != self._playback_gen:
                            await self._terminate_and_reap(proc, timeout=1.5)
                            return None
                    got_audio = True
                    assert proc.stdin is not None
                    if proc.returncode is not None:
                        break
                    try:
                        proc.stdin.write(pcm)
                        await proc.stdin.drain()
                    except (BrokenPipeError, ConnectionResetError, OSError, RuntimeError):
                        break

            if not got_audio or proc is None:
                raise RuntimeError("百炼 TTS 未返回有效音频数据")
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            stderr_bytes = b""
            if proc.stderr is not None:
                try:
                    stderr_bytes = await asyncio.wait_for(proc.stderr.read(), timeout=20.0)
                except asyncio.TimeoutError:
                    await self._terminate_and_reap(proc, timeout=1.5)
                    return False
            rc = await asyncio.wait_for(proc.wait(), timeout=20.0)
            if rc != 0 and gen == self._playback_gen:
                err_txt = stderr_bytes.decode("utf-8", errors="ignore").strip()
                logger.warning("Streaming TTS player exited with status %s (%s): %s", rc, stream_cmd[0], err_txt[:200])
            return None if gen != self._playback_gen else (rc == 0)
        except asyncio.CancelledError:
            await self._terminate_and_reap(proc, timeout=1.0)
            raise
        finally:
            if proc is not None:
                if proc.returncode is None:
                    await self._terminate_and_reap(proc, timeout=1.0)
                self._active_procs.discard(proc)
            if in_flight_counted:
                self._playbacks_in_flight -= 1
                self._echo_until = time.monotonic() + ECHO_SETTLE_SECONDS

    async def speak_text(
        self,
        text: str,
        *,
        before_play: Callable[[], Awaitable[None]] | None = None,
    ) -> bool | None:
        vc = config_store.config.voice
        if not vc.tts_enabled or not text.strip() or not vc.dashscope_api_key.strip():
            if before_play is not None:
                await before_play()
            return
        gen = self._playback_gen
        stream_cmd = _resolve_raw_stream_player_cmd()
        using_default_synth = (
            type(self).synthesize_wav is TtsService.synthesize_wav
            and type(self).play_wav_file is TtsService.play_wav_file
            and "synthesize_wav" not in self.__dict__
            and "play_wav_file" not in self.__dict__
        )
        if stream_cmd is not None and using_default_synth:
            try:
                return await self._stream_speak_pw_cat(text, gen, stream_cmd, before_play=before_play)
            except asyncio.CancelledError:
                self.stop_playback()
                raise
            except Exception as exc:
                logger.warning("Bailian streaming TTS failed: %s", exc)
                return False

        tmp_path: Path | None = None
        try:
            wav_bytes = await self.synthesize_wav(text)
            if before_play is not None:
                await before_play()
            if gen != self._playback_gen:
                return None
            with tempfile.NamedTemporaryFile(
                prefix="thinksmart-tts-", suffix=".wav", dir=_runtime_temp_dir(), delete=False
            ) as tf:
                tf.write(wav_bytes)
                tmp_path = Path(tf.name)
            played = await self.play_wav_file(tmp_path, expected_gen=gen)
            return None if (not played and gen != self._playback_gen) else played
        except asyncio.CancelledError:
            self.stop_playback()
            raise
        except Exception as exc:
            logger.warning("Bailian TTS speak_text failed: %s", exc)
            return False
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)


tts_service = TtsService()
