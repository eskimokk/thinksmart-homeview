import asyncio
import base64
import json
import logging
import platform
import shutil
import tempfile
from pathlib import Path
from typing import Any

import httpx

from app.config import config_store
from app.services.asr_client import pcm16_to_wav

logger = logging.getLogger("thinksmart.tts")

DASHSCOPE_TTS_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
WAKE_ACK_WAV = Path(__file__).resolve().parent.parent.parent / "assets" / "wake_ack.wav"
ASR_ACK_WAV = Path(__file__).resolve().parent.parent.parent / "assets" / "asr_ack.wav"
DISMISS_CHIME_WAV = Path(__file__).resolve().parent.parent.parent / "assets" / "dismiss_chime.wav"
QWEN_TTS_SAMPLE_RATE = 24000


class TtsService:
    """High-fidelity low-latency neural TTS powered by Aliyun Bailian qwen3-tts-flash (inline SSE stream)."""

    def __init__(self) -> None:
        self._http: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(timeout=20.0)
        return self._http

    async def shutdown(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()

    async def synthesize_wav(self, text: str, voice: str | None = None) -> bytes:
        vc = config_store.config.voice
        api_key = vc.dashscope_api_key.strip()
        if not api_key:
            raise ValueError("请先填写阿里云百炼 DashScope API Key。")

        model = vc.tts_model.strip() or "qwen3-tts-flash"
        chosen_voice = (voice or vc.tts_voice or "Cherry").strip()

        # Use X-DashScope-SSE: enable so 24kHz PCM audio arrives inline in a single request (no OSS hop).
        pcm_parts: list[bytes] = []
        async with self._client().stream(
            "POST",
            DASHSCOPE_TTS_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "X-DashScope-SSE": "enable",
            },
            json={
                "model": model,
                "input": {
                    "text": text.strip()[:200],
                    "voice": chosen_voice,
                    "language_type": "Chinese",
                },
            },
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

        # DashScope qwen3-tts-flash SSE first chunk includes a 44-byte streaming RIFF/WAVE header.
        # Strip it before re-wrapping with exact WAV length so the header bytes aren't played as a "滋啦" click.
        if pcm_bytes.startswith(b"RIFF"):
            data_pos = pcm_bytes.find(b"data", 12, 128)
            if data_pos != -1:
                pcm_bytes = pcm_bytes[data_pos + 8 :]

        return pcm16_to_wav(pcm_bytes, sample_rate=QWEN_TTS_SAMPLE_RATE, channels=1)

    async def play_wav_file(self, path: Path) -> None:
        if not path.exists():
            return
        cmd: list[str] | None = None
        if platform.system() == "Darwin" and shutil.which("afplay"):
            cmd = ["afplay", str(path)]
        elif platform.system() == "Linux":
            for player in ("pw-play", "paplay", "aplay"):
                if shutil.which(player):
                    cmd = [player, str(path)]
                    break
        if not cmd:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=15.0)
        except Exception as exc:
            logger.warning("Audio playback failed (%s): %s", path, exc)

    async def play_wake_ack(self) -> None:
        await self.play_wav_file(WAKE_ACK_WAV)

    async def play_asr_ack(self) -> None:
        await self.play_wav_file(ASR_ACK_WAV)

    async def play_dismiss_chime(self) -> None:
        await self.play_wav_file(DISMISS_CHIME_WAV)

    async def regenerate_wake_ack(self, text: str | None = None, voice: str | None = None) -> dict[str, Any]:
        vc = config_store.config.voice
        phrase = (text or vc.wake_ack_text or "我在哦").strip()
        chosen_voice = (voice or vc.tts_voice or "Cherry").strip()
        wav_bytes = await self.synthesize_wav(phrase, voice=chosen_voice)
        WAKE_ACK_WAV.parent.mkdir(parents=True, exist_ok=True)
        WAKE_ACK_WAV.write_bytes(wav_bytes)
        await self.play_wav_file(WAKE_ACK_WAV)
        return {
            "ok": True,
            "text": phrase,
            "voice": chosen_voice,
            "size_bytes": len(wav_bytes),
        }

    async def regenerate_asr_ack(self, text: str | None = None, voice: str | None = None) -> dict[str, Any]:
        vc = config_store.config.voice
        phrase = (text or vc.asr_ack_text or "我看看！").strip()
        chosen_voice = (voice or vc.tts_voice or "Cherry").strip()
        wav_bytes = await self.synthesize_wav(phrase, voice=chosen_voice)
        ASR_ACK_WAV.parent.mkdir(parents=True, exist_ok=True)
        ASR_ACK_WAV.write_bytes(wav_bytes)
        await self.play_wav_file(ASR_ACK_WAV)
        return {
            "ok": True,
            "text": phrase,
            "voice": chosen_voice,
            "size_bytes": len(wav_bytes),
        }

    async def speak_text(self, text: str) -> None:
        vc = config_store.config.voice
        if not vc.tts_enabled or not text.strip():
            return
        if not vc.dashscope_api_key.strip():
            return
        tmp_path: Path | None = None
        try:
            wav_bytes = await self.synthesize_wav(text)
            with tempfile.NamedTemporaryFile(prefix="thinksmart-tts-", suffix=".wav", delete=False) as tf:
                tf.write(wav_bytes)
                tmp_path = Path(tf.name)
            await self.play_wav_file(tmp_path)
        except Exception as exc:
            logger.warning("Bailian TTS speak_text failed: %s", exc)
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)


tts_service = TtsService()
