"""Capture-clock boundary between a local playback prompt and command audio."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple


class CapturedAudio(NamedTuple):
    samples: Any
    received_at: float  # Monotonic clock at callback entry, also used for AEC.
    capture_end_at: float | None = None  # ADC timestamp mapped to the monotonic clock.

    @property
    def end_at(self) -> float:
        return self.received_at if self.capture_end_at is None else self.capture_end_at


class PromptCaptureWindow:
    def __init__(self, queue: asyncio.Queue[Any], starts_at: float, first_frame: Any = None) -> None:
        self._queue = queue
        self.starts_at = starts_at
        self._first_frame = first_frame

    async def get(self) -> Any:
        frame, self._first_frame = self._first_frame, None
        while True:
            if frame is None:
                frame = await self._queue.get()
            if not isinstance(frame, CapturedAudio) or frame.end_at > self.starts_at:
                return frame
            frame = None

    def command_samples(self, frame: CapturedAudio, cleaned: Any, sample_rate: int) -> Any:
        # AEC gets the complete block. Only the command DSP sees the trimmed samples.
        kept = min(len(cleaned), round(max(0.0, frame.end_at - self.starts_at) * sample_rate))
        return cleaned[len(cleaned) - kept:]


async def play_capture_prompt(
    queue: asyncio.Queue[Any],
    play: Callable[[], Awaitable[None]],
    feed_echo: Callable[[Any], Awaitable[Any]] | None,
    stop_event: asyncio.Event,
) -> PromptCaptureWindow | None:

    async def play_until_boundary() -> float:
        await play()
        return time.monotonic()

    playback = asyncio.create_task(play_until_boundary())
    stop = asyncio.create_task(stop_event.wait())
    read: asyncio.Task[Any] | None = None
    first_frame = None
    try:
        while not playback.done():
            read = asyncio.create_task(queue.get()) if feed_echo is not None else None
            waiting = (playback, stop, read) if read is not None else (playback, stop)
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            if stop_event.is_set():
                return None
            if read is None or not read.done():
                break
            frame, read = read.result(), None
            if playback.done():
                first_frame = frame
                break
            await feed_echo(frame)
        cutoff = await playback
        return None if stop_event.is_set() else PromptCaptureWindow(queue, cutoff, first_frame)
    finally:
        tasks = [task for task in (read, playback, stop) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
