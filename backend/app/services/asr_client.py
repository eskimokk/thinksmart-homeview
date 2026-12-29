import asyncio
import base64
from contextlib import asynccontextmanager
import io
import json
import logging
import time
import urllib.parse
import uuid
import wave
from typing import Any, AsyncIterator, Awaitable, Callable

from app.config import config_store, resolve_dashscope_host

logger = logging.getLogger("thinksmart.asr")
FINAL_RESULT_TIMEOUT = 8.0
PREWARM_TTL_SEC = 15.0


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


def _is_ws_open(ws: Any) -> bool:
    state = getattr(ws, "state", None)
    if state is not None:
        return getattr(state, "name", "") == "OPEN"
    return not bool(getattr(ws, "closed", False))


class AsrClient:
    """Aliyun Bailian dual-protocol streaming ASR client (fun-asr-realtime & qwen3-asr-flash-realtime)."""

    def __init__(self) -> None:
        self._prewarm_key: tuple[str, str] | None = None
        self._prewarm_task: asyncio.Task[tuple[Any, Any] | None] | None = None
        self._prewarm_created_at: float = 0.0
        self._prewarm_expiry_handle: asyncio.TimerHandle | None = None

    def _cancel_expiry_timer(self) -> None:
        handle, self._prewarm_expiry_handle = self._prewarm_expiry_handle, None
        if handle is not None:
            handle.cancel()

    def _resolve_endpoint(self) -> tuple[str, dict[str, str], str] | None:
        vc = config_store.config.voice
        api_key = vc.dashscope_api_key.strip()
        if not api_key:
            return None
        host = resolve_dashscope_host(vc)
        model = vc.dashscope_model.strip() or "fun-asr-realtime"
        if "qwen" in model.lower():
            url = f"wss://{host}/api-ws/v1/realtime?model={urllib.parse.quote(model, safe='')}"
            headers = {"Authorization": f"Bearer {api_key}", "OpenAI-Beta": "realtime=v1"}
        else:
            url = f"wss://{host}/api-ws/v1/inference"
            headers = {"Authorization": f"bearer {api_key}"}
        return url, headers, api_key

    async def _close_pair(self, pair: tuple[Any, Any] | None) -> None:
        if pair is None:
            return
        ctx, ws = pair
        try:
            await ctx.__aexit__(None, None, None)
        except Exception:
            try:
                close_fn = getattr(ws, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res
            except Exception:
                pass

    def start_prewarm(self) -> None:
        """Pre-open raw TLS/WebSocket connection on wake-word hit without starting a billable ASR task."""
        resolved = self._resolve_endpoint()
        if resolved is None:
            return
        url, headers, api_key = resolved
        key = (url, api_key)
        now = time.monotonic()
        loop = asyncio.get_running_loop()

        if self._prewarm_task is not None:
            same_loop = self._prewarm_task.get_loop() is loop
            fresh = (now - self._prewarm_created_at) < PREWARM_TTL_SEC
            if same_loop and self._prewarm_key == key and fresh:
                if not self._prewarm_task.done():
                    return
                if not self._prewarm_task.cancelled() and self._prewarm_task.exception() is None:
                    pair = self._prewarm_task.result()
                    if pair is not None and _is_ws_open(pair[1]):
                        return
            old_task = self._prewarm_task
            self._prewarm_task = None
            self._prewarm_key = None
            self._cancel_expiry_timer()
            if same_loop:
                asyncio.create_task(self._cleanup_prewarm_task(old_task))

        async def _connect() -> tuple[Any, Any] | None:
            import websockets  # type: ignore

            ctx = websockets.connect(url, additional_headers=headers, open_timeout=8)
            try:
                ws = await ctx.__aenter__()
                return (ctx, ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("ASR WebSocket prewarm skipped: %s", exc)
                return None

        self._cancel_expiry_timer()
        self._prewarm_key = key
        self._prewarm_created_at = now
        task = asyncio.create_task(_connect())
        self._prewarm_task = task

        def _expire_if_unused() -> None:
            if self._prewarm_task is task:
                self._prewarm_task = None
                self._prewarm_key = None
                self._prewarm_expiry_handle = None
                asyncio.create_task(self._cleanup_prewarm_task(task))

        self._prewarm_expiry_handle = loop.call_later(PREWARM_TTL_SEC, _expire_if_unused)

    async def _cleanup_prewarm_task(self, task: asyncio.Task[tuple[Any, Any] | None]) -> None:
        if not task.done():
            task.cancel()
        try:
            pair = await task
        except (asyncio.CancelledError, Exception):
            return
        await self._close_pair(pair)

    async def discard_prewarm(self) -> None:
        self._cancel_expiry_timer()
        task, self._prewarm_task = self._prewarm_task, None
        self._prewarm_key = None
        if task is not None and task.get_loop() is asyncio.get_running_loop():
            await self._cleanup_prewarm_task(task)

    async def shutdown(self) -> None:
        await self.discard_prewarm()

    async def _take_prewarmed(self, url: str, api_key: str) -> tuple[Any, Any] | None:
        task = self._prewarm_task
        if task is None:
            return None
        key = self._prewarm_key
        age = time.monotonic() - self._prewarm_created_at
        self._prewarm_task = None
        self._prewarm_key = None
        self._cancel_expiry_timer()
        if task.get_loop() is not asyncio.get_running_loop():
            return None
        if key != (url, api_key) or age >= PREWARM_TTL_SEC:
            await self._cleanup_prewarm_task(task)
            return None
        try:
            pair = await asyncio.wait_for(asyncio.shield(task), timeout=10.0)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            outer_cancelled = (current is not None and current.cancelling() > 0) or not task.cancelled()
            await self._cleanup_prewarm_task(task)
            if outer_cancelled:
                raise
            return None
        except Exception:
            await self._cleanup_prewarm_task(task)
            return None
        if pair is None or not _is_ws_open(pair[1]):
            await self._close_pair(pair)
            return None
        return pair

    @asynccontextmanager
    async def _open_ws(
        self,
        url: str,
        headers: dict[str, str],
        api_key: str,
        *,
        allow_prewarm: bool = True,
    ) -> AsyncIterator[tuple[Any, bool]]:
        """Yields (ws, used_prewarm), reusing a matching pre-warmed socket when ready."""
        import websockets  # type: ignore

        pair = await self._take_prewarmed(url, api_key) if allow_prewarm else None
        if pair is not None:
            try:
                yield pair[1], True
            finally:
                await self._close_pair(pair)
            return

        async with websockets.connect(url, additional_headers=headers, open_timeout=10) as ws:
            yield ws, False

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
            raise ValueError("请先在「设置 → 语音助手」填写阿里云百炼 API Key。")

        host = resolve_dashscope_host(vc)
        model = vc.dashscope_model.strip() or "fun-asr-realtime"
        try:
            async with asyncio.timeout(35.0):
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
        url = f"wss://{host}/api-ws/v1/inference"
        headers = {"Authorization": f"bearer {api_key}"}

        final_sentences: list[str] = []
        latest_partial = ""

        async def _run_once(allow_prewarm: bool) -> bool:
            nonlocal latest_partial
            task_id = uuid.uuid4().hex
            async with self._open_ws(url, headers, api_key, allow_prewarm=allow_prewarm) as (ws, used_prewarm):
                try:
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
                except Exception:
                    if used_prewarm:
                        return False
                    raise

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
                    if not finished:
                        raise RuntimeError("Fun-ASR 连接提前断开")
                    if latest_partial:
                        raise RuntimeError("Fun-ASR 未返回最终转写")

                await _run_stream(_sender(), _receiver())
                return True

        if not await _run_once(allow_prewarm=True):
            await _run_once(allow_prewarm=False)

        return "".join(final_sentences).strip()

    async def _stream_qwen_realtime(
        self,
        host: str,
        api_key: str,
        model: str,
        pcm_queue: asyncio.Queue[bytes | None],
        on_partial: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """Aliyun Bailian Realtime WebSocket protocol (/api-ws/v1/realtime, qwen3-asr-flash-realtime)."""
        url = f"wss://{host}/api-ws/v1/realtime?model={urllib.parse.quote(model, safe='')}"
        headers = {"Authorization": f"Bearer {api_key}", "OpenAI-Beta": "realtime=v1"}

        final_transcript = ""
        partial_buf = ""

        async def _run_once(allow_prewarm: bool) -> bool:
            nonlocal final_transcript, partial_buf
            async with self._open_ws(url, headers, api_key, allow_prewarm=allow_prewarm) as (ws, used_prewarm):
                prefetched_events: list[dict[str, Any]] = []
                ws_iter: Any = None
                try:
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
                    if used_prewarm:
                        # Strictly wait for session.updated BEFORE consuming any PCM from pcm_queue.
                        ws_iter = aiter(ws)
                        confirmed = False
                        for _ in range(4):
                            raw_ack = await asyncio.wait_for(anext(ws_iter), timeout=4.0)
                            if isinstance(raw_ack, bytes):
                                continue
                            ack_ev = json.loads(raw_ack)
                            ack_type = ack_ev.get("type", "")
                            if ack_type == "error":
                                err = (ack_ev.get("error") or {}).get("message") or str(ack_ev)
                                raise RuntimeError(f"Qwen3-ASR 识别异常：{err}")
                            if ack_type == "session.updated":
                                confirmed = True
                                break
                            if ack_type == "session.created":
                                continue
                            if ack_type == "session.finished":
                                return False
                            prefetched_events.append(ack_ev)
                        if not confirmed:
                            return False
                except RuntimeError:
                    raise
                except (StopAsyncIteration, Exception):
                    if used_prewarm:
                        return False
                    raise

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

                async def _handle_event(ev: dict[str, Any]) -> bool:
                    nonlocal final_transcript, partial_buf, finished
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
                        final_transcript = str(ev.get("transcript") or "").strip()
                        if "transcript" not in ev or ev["transcript"] is None:
                            raise RuntimeError("Qwen3-ASR 未返回最终转写")
                        finished = True
                        return True
                    elif ev_type == "session.finished":
                        if not final_transcript and partial_buf:
                            raise RuntimeError("Qwen3-ASR 未返回最终转写")
                        finished = True
                        return True
                    elif ev_type == "error":
                        err = (ev.get("error") or {}).get("message") or str(ev)
                        raise RuntimeError(f"Qwen3-ASR 识别异常：{err}")
                    return False

                async def _receiver() -> None:
                    for ev in prefetched_events:
                        if await _handle_event(ev):
                            break
                    if not finished:
                        source = ws_iter if ws_iter is not None else ws
                        async for raw_msg in source:
                            if isinstance(raw_msg, bytes):
                                continue
                            if await _handle_event(json.loads(raw_msg)):
                                break
                    if not finished:
                        raise RuntimeError("Qwen3-ASR 连接提前断开")

                await _run_stream(_sender(), _receiver())
                return True

        if not await _run_once(allow_prewarm=True):
            await _run_once(allow_prewarm=False)

        return final_transcript


asr_client = AsrClient()
