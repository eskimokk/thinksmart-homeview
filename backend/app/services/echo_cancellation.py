"""Software AEC for the native ThinkSmart DMIC and speaker monitor."""

import asyncio
import ctypes
from collections import deque
import logging
import time
import numpy as np

from app.services.voice_capture import CapturedAudio

logger = logging.getLogger("thinksmart.aec")
RATE = 16000
FRAME = 320
FILTER_TAIL_MS = 240  # 12 Speex partitions at 20 ms
HISTORY = RATE * 4
PCM_POINTER = ctypes.POINTER(ctypes.c_int16)


class SpeexEchoCanceller:
    """Two microphone channels, mono speaker reference (ThinkSmart View single speaker), 20 ms blocks."""

    def __init__(self, channels: int, ref_channels: int = 1):
        self.channels = channels
        self.ref_channels = ref_channels
        self.lib = ctypes.CDLL("libspeexdsp.so.1")
        self.lib.speex_echo_state_init_mc.argtypes = [ctypes.c_int] * 4
        self.lib.speex_echo_state_init_mc.restype = ctypes.c_void_p
        self.lib.speex_echo_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        self.lib.speex_echo_cancellation.argtypes = [ctypes.c_void_p, PCM_POINTER, PCM_POINTER, PCM_POINTER]
        self.lib.speex_echo_cancellation.restype = None
        self.lib.speex_echo_state_reset.argtypes = [ctypes.c_void_p]
        self.lib.speex_echo_state_reset.restype = None
        self.lib.speex_echo_state_destroy.argtypes = [ctypes.c_void_p]
        self.lib.speex_echo_state_destroy.restype = None
        self.state = self.lib.speex_echo_state_init_mc(
            FRAME, RATE * FILTER_TAIL_MS // 1000, channels, ref_channels,
        )
        if not self.state:
            raise RuntimeError("SpeexDSP echo state allocation failed")
        rate = ctypes.c_int(RATE)
        if self.lib.speex_echo_ctl(self.state, 24, ctypes.byref(rate)) != 0:
            raise RuntimeError("SpeexDSP sample rate configuration failed")

    def __del__(self):
        if getattr(self, "state", None):
            self.lib.speex_echo_state_destroy(self.state)

    def process(self, samples: np.ndarray, reference: np.ndarray, reset: bool = False) -> np.ndarray:
        if reset:
            self.lib.speex_echo_state_reset(self.state)
        if len(samples) % FRAME:
            return samples
        mic = np.ascontiguousarray(np.clip(samples * 32768, -32768, 32767), dtype=np.int16)
        if self.ref_channels == 1 and reference.ndim == 2 and reference.shape[1] > 1:
            ref = np.ascontiguousarray(np.round(reference.mean(axis=1)), dtype=np.int16)
        else:
            ref = np.ascontiguousarray(reference, dtype=np.int16)
        out = np.empty_like(mic)
        for i in range(0, len(mic), FRAME):
            self.lib.speex_echo_cancellation(
                self.state,
                mic[i:i + FRAME].ctypes.data_as(PCM_POINTER),
                ref[i:i + FRAME].ctypes.data_as(PCM_POINTER),
                out[i:i + FRAME].ctypes.data_as(PCM_POINTER),
            )
        return out.astype(np.float32) / 32768


class SpeakerEchoCancellation:
    """Subscribe to the native mono speaker monitor without creating or reconfiguring audio devices."""

    def __init__(self, sink: str, channels: int, ref_channels: int = 1):
        self.sink = sink
        self.ref_channels = ref_channels
        self.canceller = SpeexEchoCanceller(channels, ref_channels=ref_channels)
        self.reference = np.zeros((HISTORY, ref_channels), dtype=np.int16)
        self.written = 0
        self.last_reference_at = 0.0
        self._missing_render_since: float | None = None
        self.cursor: int | None = None
        self.last_capture_at = 0.0
        self.reference_delay = 0.080
        self.calibration_frames: deque[np.ndarray] = deque(maxlen=20)
        self.calibration_at = 0.0
        self.echo_lag_samples: int | None = None
        self.echo_correlation: float | None = None
        self.previous_lag: int | None = None
        self.active = False
        self.task: asyncio.Task | None = None
        self.process: asyncio.subprocess.Process | None = None
        self.raw_energy = 0.0
        self.clean_energy = 0.0
        self.energy_frames = 0
        self.last_log_at = time.monotonic()
        self.last_energy_ratio_db: float | None = None
        self.processed_blocks = 0
        self.alignment_resets = 0
        self.processing_ms = 0.0
        self.silent_samples = 0
        self.reset_pending = True

    def start(self) -> None:
        self.task = asyncio.create_task(self._read_reference())

    @property
    def reference_connected(self) -> bool:
        return (
            self.task is not None and not self.task.done()
            and self.process is not None and self.process.returncode is None
        )

    @property
    def reference_fresh(self) -> bool:
        return self.task is not None and not self.task.done() and time.monotonic() - self.last_reference_at <= 0.5

    def reference_stalled(self, rendering: bool) -> bool:
        if not rendering or self.reference_fresh:
            self._missing_render_since = None
            return False
        now = time.monotonic()
        if self._missing_render_since is None:
            self._missing_render_since = now
        return now - self._missing_render_since >= 2.0

    def _write_ring(self, samples: np.ndarray) -> None:
        n = len(samples)
        pos = self.written % HISTORY
        first = min(n, HISTORY - pos)
        self.reference[pos:pos + first] = samples[:first]
        if first < n:
            self.reference[:n - first] = samples[first:]
        self.written += n

    def _read_ring(self, start: int, end: int) -> np.ndarray:
        n = end - start
        pos = start % HISTORY
        first = min(n, HISTORY - pos)
        if first == n:
            return self.reference[pos:pos + n].copy()
        return np.concatenate((self.reference[pos:HISTORY], self.reference[:n - first]), axis=0)

    async def _read_reference(self) -> None:
        try:
            self.process = await asyncio.create_subprocess_exec(
                "parec", "--raw", f"--device={self.sink}.monitor", "--rate=16000",
                f"--channels={self.ref_channels}", "--format=s16le", "--latency-msec=40",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            assert self.process.stdout is not None
            chunk_bytes = FRAME * 2 * self.ref_channels
            while True:
                data = await self.process.stdout.readexactly(chunk_bytes)
                samples = np.frombuffer(data, dtype="<i2").reshape(-1, self.ref_channels)
                self._write_ring(samples)
                self.last_reference_at = time.monotonic()
        except (OSError, asyncio.IncompleteReadError) as exc:
            logger.warning("Speaker monitor unavailable: %s", exc)
        finally:
            self.active = False
            if self.process is not None and self.process.returncode is None:
                try:
                    self.process.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(self.process.wait(), timeout=1.5)
                except asyncio.TimeoutError:
                    try:
                        self.process.kill()
                        await self.process.wait()
                    except ProcessLookupError:
                        pass

    async def close(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.active = False

    def _measure_echo_lag(
        self, anchor: int, ref_slice: np.ndarray | None = None, mic_frames: list[np.ndarray] | None = None,
    ) -> tuple[int, float] | None:
        """Estimate residual acoustic lag via FFT cross-correlation (~50x faster than time-domain)."""
        frames = mic_frames if mic_frames is not None else list(self.calibration_frames)
        if not frames:
            return None
        mic = np.concatenate(frames)[:-RATE // 5]
        if len(mic) < RATE:
            return None
        anchor -= RATE // 5
        max_lag, min_lag = RATE * 300 // 1000, -RATE // 10
        if ref_slice is None:
            start = anchor - len(mic) - max_lag
            end = anchor - min_lag
            if start < max(0, self.written - HISTORY) or end > self.written:
                return None
            ref_slice = self._read_ring(start, end)
        ref = ref_slice.astype(np.float32).mean(axis=1) if ref_slice.ndim == 2 else ref_slice.astype(np.float32)
        # Decimate to 4 kHz for a cheap broadband correlation search.
        ref = ref.reshape(-1, 4).mean(axis=1)
        mic = mic.reshape(-1, 4).mean(axis=1)
        mic -= mic.mean()
        ref -= ref.mean()
        if np.mean(ref * ref) < 10000 or np.mean(mic * mic) < 1e-8:
            return None
        m_len = len(mic)
        r_len = len(ref)
        valid_len = r_len - m_len + 1
        if valid_len <= 0:
            return None
        power = np.concatenate(([0.0], np.cumsum(ref.astype(np.float64) ** 2)))
        energy = power[m_len:] - power[:-m_len]
        # FFT-based valid cross-correlation: correlate(ref, mic)[k] = sum_j ref[k+j]*mic[j]
        n_fft = 1 << int(np.ceil(np.log2(r_len + m_len - 1)))
        xc = np.fft.irfft(np.fft.rfft(ref, n=n_fft) * np.conj(np.fft.rfft(mic, n=n_fft)), n=n_fft)[:valid_len]
        corr = np.abs(xc) / np.sqrt(np.maximum(energy * float(np.sum(mic * mic)), 1e-9))
        offset = int(np.argmax(corr))
        return max_lag - offset * 4, float(corr[offset])

    async def clean(self, capture: CapturedAudio) -> np.ndarray:
        samples, received_at = capture.samples, capture.received_at
        now = time.monotonic()
        if self.task is None or self.task.done() or len(samples) % FRAME:
            self.cursor = None
            self.active = False
            return samples
        # An idle monitor can stop delivering data. Keep the monitor attached,
        # but never advertise a raw mic block as protected by AEC.
        if not self.reference_fresh:
            self.cursor = None
            self.silent_samples = max(self.silent_samples, RATE // 2)
            self.active = False
            return samples

        # Give the adaptive filter a causal render reference. Both streams
        # share the native PipeWire clock; keep advancing by sample count so
        # scheduling jitter does not shift the adaptive filter every callback.
        estimated_end = self.written + round((received_at - self.last_reference_at - self.reference_delay) * RATE)
        reset = (
            self.cursor is None
            or received_at - self.last_capture_at > 0.18
            or abs(self.cursor + len(samples) - estimated_end) > RATE * 0.15
        )
        end = estimated_end if reset else self.cursor + len(samples)
        start = end - len(samples)
        if start < max(0, self.written - HISTORY) or end > self.written:
            self.cursor = None
            self.active = False
            return samples
        if reset:
            self.calibration_frames.clear()
            self.previous_lag = None
        self.calibration_frames.append(samples[:, 0].copy() if samples.ndim == 2 else samples.copy())
        if len(self.calibration_frames) == self.calibration_frames.maxlen and now >= self.calibration_at:
            self.calibration_at = now + 3.0
            # Snapshot ring buffer + calibration frames on the event loop to avoid concurrent mutation.
            mic_snap = list(self.calibration_frames)
            mic_total = sum(len(f) for f in mic_snap) - RATE // 5
            cal_anchor = end - RATE // 5
            cal_start = cal_anchor - mic_total - (RATE * 300 // 1000)
            cal_end = cal_anchor + (RATE // 10)
            result = None
            if mic_total >= RATE and cal_start >= max(0, self.written - HISTORY) and cal_end <= self.written:
                ref_snap = self._read_ring(cal_start, cal_end)
                result = await asyncio.to_thread(self._measure_echo_lag, end, ref_snap, mic_snap)
            if result is not None:
                lag, confidence = result
                self.echo_lag_samples = lag
                self.echo_correlation = confidence
                if confidence >= 0.20:
                    # Retain a causal margin. Two consistent observations
                    # avoid realigning on unrelated near-end speech.
                    if self.previous_lag is not None and abs(lag - self.previous_lag) < RATE * 0.02:
                        if lag < RATE * 0.015 or lag > RATE * 0.080:
                            shift = RATE * 40 // 1000 - lag
                            if end + shift <= self.written and start + shift >= max(0, self.written - HISTORY):
                                self.reference_delay -= shift / RATE
                                start += shift
                                end += shift
                                reset = True
                                self.calibration_frames.clear()
                                logger.info("Aligned speaker reference: acoustic lag %.1f ms", lag * 1000 / RATE)
                    self.previous_lag = None if reset else lag
                else:
                    self.previous_lag = None
        reference = self._read_ring(start, end)
        self.cursor = end
        self.last_capture_at = received_at
        self.reset_pending |= reset
        self.alignment_resets += int(reset)
        render_energy = float(np.mean(reference.astype(np.float32) ** 2))
        if render_energy < 1.0:
            self.silent_samples += len(samples)
        else:
            self.silent_samples = 0
        # Once the filter tail has drained, idle digital silence needs no
        # cancellation. Keep the monitor and sample clock alive for playback.
        if self.silent_samples >= RATE // 2:
            self.active = True
            self.processing_ms *= 0.95
            if now - self.last_log_at >= 15:
                self.last_energy_ratio_db = None
                self.last_log_at = now
                self.raw_energy = self.clean_energy = 0.0
                self.energy_frames = 0
            return samples
        started = time.monotonic()
        try:
            output = await asyncio.to_thread(self.canceller.process, samples, reference, self.reset_pending)
            self.reset_pending = False
        except Exception:
            logger.exception("Software AEC failed; using raw microphones")
            self.active = False
            self.cursor = None
            return samples
        self.active = True
        self.processed_blocks += 1
        self.processing_ms = self.processing_ms * 0.95 + (time.monotonic() - started) * 50
        if render_energy > 10000:
            self.raw_energy += float(np.sum(samples * samples))
            self.clean_energy += float(np.sum(output * output))
            self.energy_frames += 1
        if now - self.last_log_at >= 15:
            self.last_energy_ratio_db = None
            if self.energy_frames and self.clean_energy > 0 and self.raw_energy > 0:
                self.last_energy_ratio_db = round(float(10 * np.log10(self.raw_energy / self.clean_energy)), 2)
                logger.info("Speaker AEC: %.1f dB input/output energy ratio (%d render-active blocks)",
                            self.last_energy_ratio_db, self.energy_frames)
            self.last_log_at = now
            self.raw_energy = self.clean_energy = 0.0
            self.energy_frames = 0
        return output
