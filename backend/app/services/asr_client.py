import asyncio
import base64
import io
import json
import logging
import urllib.parse
import uuid
import wave
from typing import Awaitable, Callable

from app.config import config_store, resolve_dashscope_host

logger = logging.getLogger("thinksmart.asr")
FINAL_RESULT_TIMEOUT = 8.0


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
        if (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) != (16000, 1, 2):
            raise ValueError("ASR 需要 16 kHz、单声道、16 位 PCM WAV 音频")
        return wf.readframes(wf.getnframes())


async def _run_stream(sender: Awaitable[None], receiver: Awaitable[None]) -> None:
    """Bound the wait for the final ASR event and always cancel sibling tasks."""
    send_task = asyncio.ensure_future(sender)
    receive_task = asyncio.ensure_future(receiver)
    try:
        # The receiver may fail before capture completes. Propagate that error immediately.
        done, _ = await asyncio.wait({send_task, receive_task}, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        if send_task in done:
            await asyncio.wait_for(receive_task, timeout=FINAL_RESULT_TIMEOUT)
    finally:
        for task in (send_task, receive_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(send_task, receive_task, return_exceptions=True)


class AsrClient:
    """Aliyun Bailian dual-protocol streaming ASR client (fun-asr-realtime & qwen3-asr-flash-realtime)."""

    async def shutdown(self) -> None:
        return None

    async def transcribe_wav(
        self,
        wav_bytes: bytes,
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        pcm = wav_to_pcm16(wav_bytes)
        q: asyncio.Queue[bytes | None] = asyncio.Queue()
        chunk_size = 3200  # 100ms of 16kHz 16-bit mono PCM
        for i in range(0, len(pcm), chunk_size):
            q.put_nowait(pcm[i : i + chunk_size])
        q.put_nowait(None)
        return await self.stream_pcm_dashscope(q, on_partial=on_partial)

    async def stream_pcm_dashscope(
        self,
        pcm_queue: asyncio.Queue[bytes | None],
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """Dispatches Bailian streaming ASR to qwen3-asr-flash-realtime or fun-asr-realtime."""
        vc = config_store.config.voice
        api_key = vc.dashscope_api_key.strip()
        if not api_key:
            raise ValueError("请先在「设置 → 语音与大模型」填写阿里云百炼 API Key。")

        host = resolve_dashscope_host(vc)
        model = vc.dashscope_model.strip() or "fun-asr-realtime"
        async with asyncio.timeout(35.0):
            try:
                if "qwen" in model.lower():
                    return await self._stream_qwen_realtime(host, api_key, model, pcm_queue, on_partial)
                return await self._stream_fun_asr(host, api_key, model, pcm_queue, on_partial)
            except TimeoutError as exc:
                raise RuntimeError("云端语音识别超时，请重试") from exc

    async def _stream_fun_asr(
        self,
        host: str,
        api_key: str,
        model: str,
        pcm_queue: asyncio.Queue[bytes | None],
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """Aliyun Bailian Inference WebSocket protocol (/api-ws/v1/inference, fun-asr-realtime)."""
        import websockets  # type: ignore

        url = f"wss://{host}/api-ws/v1/inference"
        task_id = uuid.uuid4().hex
        headers = {"Authorization": f"bearer {api_key}"}

        final_sentences: list[str] = []
        latest_partial = ""

        async with websockets.connect(url, additional_headers=headers, open_timeout=10) as ws:
            await ws.send(
                json.dumps(
                    {
                        "header": {"action": "run-task", "task_id": task_id, "streaming": "duplex"},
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
                )
            )

            started = json.loads(await asyncio.wait_for(ws.recv(), timeout=8.0))
            if (started.get("header") or {}).get("event") == "task-failed":
                msg = (started.get("header") or {}).get("error_message") or str(started)
                raise RuntimeError(f"Fun-ASR 启动失败：{msg}")

            async def _sender() -> None:
                while (chunk := await pcm_queue.get()) is not None:
                    await ws.send(chunk)
                await ws.send(
                    json.dumps(
                        {
                            "header": {"action": "finish-task", "task_id": task_id, "streaming": "duplex"},
                            "payload": {"input": {}},
                        }
                    )
                )

            finished = False

            async def _receiver() -> None:
                nonlocal latest_partial, finished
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
                        finished = True
                        break
                    elif event == "task-failed":
                        err = (data.get("header") or {}).get("error_message") or "unknown"
                        raise RuntimeError(f"Fun-ASR 识别异常：{err}")
                if not finished and not (final_sentences or latest_partial):
                    raise RuntimeError("Fun-ASR 连接提前断开")

            await _run_stream(_sender(), _receiver())

        return ("".join(final_sentences) + latest_partial).strip()

    async def _stream_qwen_realtime(
        self,
        host: str,
        api_key: str,
        model: str,
        pcm_queue: asyncio.Queue[bytes | None],
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """Aliyun Bailian Realtime WebSocket protocol (/api-ws/v1/realtime, qwen3-asr-flash-realtime)."""
        import websockets  # type: ignore

        url = f"wss://{host}/api-ws/v1/realtime?model={urllib.parse.quote(model, safe='')}"
        headers = {"Authorization": f"Bearer {api_key}", "OpenAI-Beta": "realtime=v1"}

        final_transcript = ""
        partial_buf = ""

        async with websockets.connect(url, additional_headers=headers, open_timeout=10) as ws:
            await ws.send(
                json.dumps(
                    {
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
                )
            )

            async def _sender() -> None:
                while (chunk := await pcm_queue.get()) is not None:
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

            finished = False

            async def _receiver() -> None:
                nonlocal final_transcript, partial_buf, finished
                async for raw_msg in ws:
                    if isinstance(raw_msg, bytes):
                        continue
                    ev = json.loads(raw_msg)
                    ev_type = ev.get("type", "")
                    if ev_type == "conversation.item.input_audio_transcription.text":
                        text = f"{ev.get('text') or ''}{ev.get('stash') or ''}".strip()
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
                        finished = True
                        break
                    elif ev_type == "session.finished":
                        finished = True
                        break
                    elif ev_type == "error":
                        err = (ev.get("error") or {}).get("message") or str(ev)
                        raise RuntimeError(f"Qwen3-ASR 识别异常：{err}")
                if not finished and not (final_transcript or partial_buf):
                    raise RuntimeError("Qwen3-ASR 连接提前断开")

            await _run_stream(_sender(), _receiver())

        return (final_transcript or partial_buf).strip()


asr_client = AsrClient()
