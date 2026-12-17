import asyncio
import base64
import io
import json
import logging
import re
import uuid
import wave
from typing import Any, Awaitable, Callable

import httpx

from app.config import config_store

logger = logging.getLogger("thinksmart.asr")

DASHSCOPE_INFERENCE_WS_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
DASHSCOPE_REALTIME_WS_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
SENSEVOICE_TAG_RE = re.compile(r"<\|[^|]+\|>")


def clean_asr_text(raw: str) -> str:
    """Strip SenseVoice emotion/language markers like <|zh|><|NEUTRAL|><|Speech|>."""
    return SENSEVOICE_TAG_RE.sub("", raw or "").strip()


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def wav_to_pcm16(wav_bytes: bytes) -> bytes:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        return wf.readframes(wf.getnframes())


class AsrClient:
    """Multi-driver ASR client: SiliconFlow/OpenAI-compat + Aliyun DashScope (fun-asr-realtime & qwen3-asr-flash-realtime)."""

    def __init__(self) -> None:
        self._http: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(timeout=25.0)
        return self._http

    async def shutdown(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()

    async def transcribe_wav(
        self,
        wav_bytes: bytes,
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        vc = config_store.config.voice
        if vc.asr_provider == "dashscope_ws":
            pcm = wav_to_pcm16(wav_bytes)
            q: asyncio.Queue[bytes | None] = asyncio.Queue()
            chunk_size = 3200  # 100ms of 16kHz 16-bit mono PCM
            for i in range(0, len(pcm), chunk_size):
                q.put_nowait(pcm[i : i + chunk_size])
            q.put_nowait(None)
            return await self.stream_pcm_dashscope(q, on_partial=on_partial)

        return await self._transcribe_openai_compat(wav_bytes)

    async def _transcribe_openai_compat(self, wav_bytes: bytes) -> str:
        vc = config_store.config.voice
        api_key = vc.asr_api_key.strip() or vc.llm_api_key.strip()
        if not api_key:
            raise ValueError("请先在「设置 → 语音与大模型」填写硅基流动（或 OpenAI 兼容）ASR API Key。")
        base = vc.asr_base_url.rstrip("/")
        model = vc.asr_model.strip() or "FunAudioLLM/SenseVoiceSmall"

        resp = await self._client().post(
            f"{base}/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": model},
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"ASR 请求失败 ({resp.status_code}): {resp.text[:240]}")
        payload: dict[str, Any] = resp.json()
        return clean_asr_text(str(payload.get("text", "")))

    async def stream_pcm_dashscope(
        self,
        pcm_queue: asyncio.Queue[bytes | None],
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """Dispatches DashScope streaming ASR to either qwen3-asr-flash-realtime or fun-asr-realtime."""
        vc = config_store.config.voice
        api_key = vc.dashscope_api_key.strip()
        if not api_key:
            raise ValueError("请先在「设置 → 语音与大模型」填写阿里云百炼 DashScope API Key。")

        model = vc.dashscope_model.strip() or "fun-asr-realtime"
        if "qwen" in model.lower():
            return await self._stream_qwen_realtime(api_key, model, pcm_queue, on_partial)
        return await self._stream_fun_asr(api_key, model, pcm_queue, on_partial)

    async def _stream_fun_asr(
        self,
        api_key: str,
        model: str,
        pcm_queue: asyncio.Queue[bytes | None],
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """Aliyun DashScope Inference WebSocket protocol (fun-asr-realtime)."""
        import websockets  # type: ignore

        task_id = uuid.uuid4().hex
        headers = {"Authorization": f"bearer {api_key}"}

        final_sentences: list[str] = []
        latest_partial = ""

        async with websockets.connect(DASHSCOPE_INFERENCE_WS_URL, additional_headers=headers, open_timeout=10) as ws:
            run_task = {
                "header": {
                    "action": "run-task",
                    "task_id": task_id,
                    "streaming": "duplex",
                },
                "payload": {
                    "task_group": "audio",
                    "task": "asr",
                    "function": "recognition",
                    "model": model,
                    "parameters": {
                        "format": "pcm",
                        "sample_rate": 16000,
                        "language_hints": ["zh", "en"],
                    },
                    "input": {},
                },
            }
            await ws.send(json.dumps(run_task))

            started_raw = await asyncio.wait_for(ws.recv(), timeout=8.0)
            started = json.loads(started_raw)
            ev = (started.get("header") or {}).get("event")
            if ev == "task-failed":
                msg = (started.get("header") or {}).get("error_message") or str(started)
                raise RuntimeError(f"Fun-ASR 启动失败：{msg}")

            async def _sender() -> None:
                while True:
                    chunk = await pcm_queue.get()
                    if chunk is None:
                        break
                    await ws.send(chunk)
                finish_task = {
                    "header": {
                        "action": "finish-task",
                        "task_id": task_id,
                        "streaming": "duplex",
                    },
                    "payload": {"input": {}},
                }
                await ws.send(json.dumps(finish_task))

            async def _receiver() -> None:
                nonlocal latest_partial
                async for raw_msg in ws:
                    if isinstance(raw_msg, bytes):
                        continue
                    data = json.loads(raw_msg)
                    event = (data.get("header") or {}).get("event")
                    if event == "result-generated":
                        sentence = ((data.get("payload") or {}).get("output") or {}).get("sentence") or {}
                        text = str(sentence.get("text", "")).strip()
                        if text:
                            latest_partial = text
                            if sentence.get("sentence_end"):
                                final_sentences.append(text)
                                latest_partial = ""
                            if on_partial:
                                await on_partial("".join(final_sentences) + latest_partial)
                    elif event == "task-finished":
                        break
                    elif event == "task-failed":
                        err = (data.get("header") or {}).get("error_message") or "unknown"
                        raise RuntimeError(f"Fun-ASR 识别异常：{err}")

            await asyncio.gather(_sender(), _receiver())

        return clean_asr_text("".join(final_sentences) + latest_partial)

    async def _stream_qwen_realtime(
        self,
        api_key: str,
        model: str,
        pcm_queue: asyncio.Queue[bytes | None],
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """Aliyun DashScope OpenAI-style Realtime WebSocket protocol (qwen3-asr-flash-realtime)."""
        import websockets  # type: ignore

        url = f"{DASHSCOPE_REALTIME_WS_URL}?model={model}"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "OpenAI-Beta": "realtime=v1",
        }

        final_transcript = ""
        partial_buf = ""

        async with websockets.connect(url, additional_headers=headers, open_timeout=10) as ws:
            update_event = {
                "event_id": uuid.uuid4().hex,
                "type": "session.update",
                "session": {
                    "modalities": ["text"],
                    "input_audio_format": "pcm",
                    "sample_rate": 16000,
                    "input_audio_transcription": {"language": "zh"},
                    "turn_detection": None,
                },
            }
            await ws.send(json.dumps(update_event))

            async def _sender() -> None:
                while True:
                    chunk = await pcm_queue.get()
                    if chunk is None:
                        break
                    await ws.send(
                        json.dumps(
                            {
                                "event_id": uuid.uuid4().hex,
                                "type": "input_audio_buffer.append",
                                "audio": base64.b64encode(chunk).decode("ascii"),
                            }
                        )
                    )
                await ws.send(json.dumps({"event_id": uuid.uuid4().hex, "type": "input_audio_buffer.commit"}))
                await ws.send(json.dumps({"event_id": uuid.uuid4().hex, "type": "session.finish"}))

            async def _receiver() -> None:
                nonlocal final_transcript, partial_buf
                async for raw_msg in ws:
                    if isinstance(raw_msg, bytes):
                        continue
                    ev = json.loads(raw_msg)
                    ev_type = ev.get("type", "")
                    if ev_type == "conversation.item.input_audio_transcription.text":
                        text = str(ev.get("text") or ev.get("stash") or "").strip()
                        if text:
                            partial_buf = text
                            if on_partial:
                                await on_partial(partial_buf)
                    elif ev_type == "conversation.item.input_audio_transcription.delta":
                        delta = str(ev.get("delta", ""))
                        if delta:
                            partial_buf += delta
                            if on_partial:
                                await on_partial(partial_buf)
                    elif ev_type == "conversation.item.input_audio_transcription.completed":
                        final_transcript = str(ev.get("transcript", "")).strip() or partial_buf
                        break
                    elif ev_type == "session.finished":
                        break
                    elif ev_type == "error":
                        err = (ev.get("error") or {}).get("message") or str(ev)
                        raise RuntimeError(f"Qwen3-ASR 识别异常：{err}")

            await asyncio.gather(_sender(), _receiver())

        return clean_asr_text(final_transcript or partial_buf)


asr_client = AsrClient()
