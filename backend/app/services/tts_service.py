import asyncio
import base64
import json
import logging
import platform
import shutil
import tempfile
from pathlib import Path
from typing import Any, Literal

from app.config import config_store, resolve_dashscope_host
from app.http_client import get_http_client
from app.services.asr_client import pcm16_to_wav

logger = logging.getLogger("thinksmart.tts")

ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "assets"
WAKE_ACK_WAV = ASSETS_DIR / "wake_ack.wav"
ASR_ACK_WAV = ASSETS_DIR / "asr_ack.wav"
DISMISS_CHIME_WAV = ASSETS_DIR / "dismiss_chime.wav"
QWEN_TTS_SAMPLE_RATE = 24000


def _resolve_audio_player_cmd(path: Path) -> list[str] | None:
    if platform.system() == "Darwin" and shutil.which("afplay"):
        return ["afplay", str(path)]
    if platform.system() == "Linux":
        for player in ("pw-play", "paplay", "aplay"):
            if shutil.which(player):
                return [player, str(path)]
    return None


class TtsService:
    """High-fidelity low-latency neural TTS powered by Aliyun Bailian qwen3-tts-flash with race-free barge-in stop."""

    def __init__(self) -> None:
        self._active_procs: set[asyncio.subprocess.Process] = set()
        self._playback_gen: int = 0

    async def shutdown(self) -> None:
        self.stop_playback()

    def is_speaking(self) -> bool:
        return any(p.returncode is None for p in self._active_procs)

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
        """Plays a WAV file via PipeWire (Linux AEC sink) or afplay (macOS). Race-free against stop_playback()."""
        if not path.exists():
            return True

        if expected_gen is None:
            self.stop_playback()
            gen = self._playback_gen
        elif expected_gen != self._playback_gen:
            return False
        else:
            gen = expected_gen

        cmd = _resolve_audio_player_cmd(path)
        if not cmd:
            return True

        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
            )
            self._active_procs.add(proc)
            if gen != self._playback_gen:
                await self._terminate_and_reap(proc, timeout=2.0)
                return False

            await asyncio.wait_for(proc.wait(), timeout=20.0)
            return gen == self._playback_gen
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

    async def play_wake_ack(self) -> None:
        await self.play_wav_file(WAKE_ACK_WAV)

    async def play_asr_ack(self) -> None:
        await self.play_wav_file(ASR_ACK_WAV)

    async def play_dismiss_chime(self) -> None:
        await self.play_wav_file(DISMISS_CHIME_WAV)

    async def regenerate_ack(
        self, kind: Literal["wake", "asr"], text: str | None = None, voice: str | None = None
    ) -> dict[str, Any]:
        vc = config_store.config.voice
        target_path = WAKE_ACK_WAV if kind == "wake" else ASR_ACK_WAV
        default_text = vc.wake_ack_text or "我在哦" if kind == "wake" else vc.asr_ack_text or "我看看！"
        phrase = (text or default_text).strip()
        chosen_voice = (voice or vc.tts_voice or "Cherry").strip()

        wav_bytes = await self.synthesize_wav(phrase, voice=chosen_voice)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(wav_bytes)
        await self.play_wav_file(target_path)
        return {"ok": True, "text": phrase, "voice": chosen_voice, "size_bytes": len(wav_bytes)}

    async def speak_text(self, text: str) -> None:
        vc = config_store.config.voice
        if not vc.tts_enabled or not text.strip() or not vc.dashscope_api_key.strip():
            return
        gen = self._playback_gen
        tmp_path: Path | None = None
        try:
            wav_bytes = await self.synthesize_wav(text)
            if gen != self._playback_gen:
                return
            with tempfile.NamedTemporaryFile(prefix="thinksmart-tts-", suffix=".wav", delete=False) as tf:
                tf.write(wav_bytes)
                tmp_path = Path(tf.name)
            await self.play_wav_file(tmp_path, expected_gen=gen)
        except asyncio.CancelledError:
            self.stop_playback()
            raise
        except Exception as exc:
            logger.warning("Bailian TTS speak_text failed: %s", exc)
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)


tts_service = TtsService()
