"""Far-field dual-microphone acoustic front-end for ThinkSmart View (Linux 2ch PipeWire S16LE).

Pipeline (per DESIGN.md §3.4):
  1. PipeWire ALSA bridge captures 2ch (FL/FR) preserving inter-mic TDOA from the built-in DMICs
     (WirePlumber locks S16LE / 48 kHz / 2ch; legacy PipeWire echo-cancel is disabled on q6asm-dai; software AEC processes the raw frames
     with a native speaker-monitor reference before this frontend).
  2. Idle/KWS path: 1.0s 2ch ring buffer + light far-field AGC -> KWS (dual_channel / mono / broadside)
     WITHOUT adaptive beamforming or neural ENC (avoids cold-start mis-steering & idle CPU burn).
  3. On wake-word hit: Wake-Word DOA Lock runs GCC-PHAT on the 1.0s 2ch ring buffer snapshot to lock
     the speaker's exact inter-mic delay tau (manual UI trigger resets to broadside 0° instead of
     locking onto background noise).
  4. Active ASR listening path (only 3-10s per utterance):
     Integer-sample alignment + exact frequency-domain fractional phase shift (e^{-j*w*d_frac})
     Delay-and-Sum beamformer (with throttled slow tracking) -> Gentle STFT Coherence Post-Filter ->
     Far-field soft-limiting AGC -> GTCRN Streaming Neural ENC (sherpa-onnx) ->
     Silero VAD (sherpa-onnx, min_silence_duration=0.15s) -> Bailian Streaming ASR.
"""

from __future__ import annotations

import logging
import math
import threading
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger("thinksmart.audio_frontend")

MODELS_DIR = Path(__file__).resolve().parent.parent.parent / "models"
DEFAULT_GTCRN_MODEL = MODELS_DIR / "gtcrn_simple.onnx"
DEFAULT_SILERO_VAD_MODEL = MODELS_DIR / "silero_vad.onnx"

SAMPLE_RATE = 16000
SPEED_OF_SOUND = 343.0

try:
    import sherpa_onnx  # type: ignore

    HAS_SHERPA = True
except Exception:
    HAS_SHERPA = False


class RingBuffer2Ch:
    """Fixed-length 2-channel float32 circular buffer for Wake-Word DOA Lock."""

    def __init__(self, capacity_samples: int = SAMPLE_RATE) -> None:
        self.capacity = int(capacity_samples)
        self._buf = np.zeros((self.capacity, 2), dtype=np.float32)
        self._write_pos = 0
        self._filled = 0

    def reset(self) -> None:
        self._buf.fill(0.0)
        self._write_pos = 0
        self._filled = 0

    def push(self, frame: np.ndarray) -> None:
        arr = np.asarray(frame, dtype=np.float32)
        if arr.ndim == 1:
            arr = np.column_stack((arr, arr))
        elif arr.shape[1] == 1:
            arr = np.repeat(arr, 2, axis=1)
        else:
            arr = arr[:, :2]

        n = arr.shape[0]
        if n == 0:
            return
        if n >= self.capacity:
            self._buf[:] = arr[-self.capacity :]
            self._write_pos = 0
            self._filled = self.capacity
            return

        end = self._write_pos + n
        if end <= self.capacity:
            self._buf[self._write_pos : end] = arr
        else:
            first = self.capacity - self._write_pos
            self._buf[self._write_pos :] = arr[:first]
            self._buf[: n - first] = arr[first:]
        self._write_pos = end % self.capacity
        self._filled = min(self.capacity, self._filled + n)

    def snapshot(self) -> np.ndarray:
        if self._filled == 0:
            return np.zeros((0, 2), dtype=np.float32)
        if self._filled < self.capacity:
            return self._buf[: self._filled].copy()
        return np.concatenate((self._buf[self._write_pos :], self._buf[: self._write_pos]), axis=0)


class SoftFarFieldAGC:
    """Smooth far-field automatic gain control with noise-gate floor and tanh soft limiter."""

    def __init__(
        self,
        target_rms: float = 0.08,
        max_gain: float = 8.0,
        noise_floor: float = 0.0008,
        attack: float = 0.35,
        release: float = 0.08,
    ) -> None:
        self.target_rms = target_rms
        self.max_gain = max_gain
        self.noise_floor = noise_floor
        self.attack = attack
        self.release = release
        self._gain = 1.0

    def reset(self) -> None:
        self._gain = 1.0

    def process(self, x: np.ndarray) -> np.ndarray:
        samples = np.asarray(x, dtype=np.float32)
        if samples.size == 0:
            return samples
        rms = float(np.sqrt(np.mean(samples * samples)))
        if rms > self.noise_floor:
            desired = min(self.max_gain, max(0.5, self.target_rms / (rms + 1e-8)))
        else:
            desired = 1.0
        coeff = self.attack if desired < self._gain else self.release
        self._gain += coeff * (desired - self._gain)
        out = samples * self._gain
        peak = float(np.max(np.abs(out)))
        if peak > 0.92:
            out = np.tanh(out / 0.95) * 0.95
        return out.astype(np.float32, copy=False)


class DualMicBeamformer:
    """2-channel GCC-PHAT DOA lock + integer/phase-shift Delay-and-Sum + gentle STFT coherence post-filter."""

    MIN_ALIGNED_CORRELATION = 0.30

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        mic_distance_m: float = 0.07,
        coherence_min_gain: float = 0.25,
        coherence_beta: float = 0.6,
        fft_size: int = 256,
        tracking_stride: int = 4,
    ) -> None:
        self.sample_rate = sample_rate
        self.mic_distance_m = max(0.02, float(mic_distance_m))
        self.coherence_min_gain = coherence_min_gain
        self.coherence_beta = coherence_beta
        self.fft_size = fft_size
        self.hop_size = fft_size // 2
        self.tracking_stride = max(1, int(tracking_stride))
        # Periodic sqrt(Hann) satisfies exact COLA at 50% overlap (w^2[n] + w^2[n+hop] == 1.0),
        # eliminating the 6 dB 125 Hz AM ripple caused by Hann^2 analysis+synthesis.
        self._window = np.sqrt(np.hanning(fft_size + 1)[:-1]).astype(np.float32)
        self._ola_norm = 1.0
        self._stft_omega = (2.0 * np.pi * np.fft.rfftfreq(fft_size, d=1.0)).astype(np.float32)

        self.max_tau_samples = (self.mic_distance_m / SPEED_OF_SOUND) * self.sample_rate
        self.locked_delay_samples: float = 0.0
        self.locked_doa_deg: float = 0.0
        self.last_confidence: float = 0.0

        self._hist_len = int(math.ceil(self.max_tau_samples)) + 4
        self._chunk_counter = 0
        self.reset_stream_state()

    def reset_stream_state(self) -> None:
        self._align_hist = np.zeros((self._hist_len, 2), dtype=np.float32)
        self._stft_in_buf = np.zeros((0, 2), dtype=np.float32)
        self._ola_buf = np.zeros(self.fft_size, dtype=np.float32)
        self._chunk_counter = 0
        n_bins = self.fft_size // 2 + 1
        self._p00 = np.full(n_bins, 1e-6, dtype=np.float32)
        self._p11 = np.full(n_bins, 1e-6, dtype=np.float32)
        self._p01 = np.zeros(n_bins, dtype=np.complex64)

    def set_mic_distance(self, mic_distance_m: float) -> None:
        self.mic_distance_m = max(0.02, float(mic_distance_m))
        self.max_tau_samples = (self.mic_distance_m / SPEED_OF_SOUND) * self.sample_rate
        self._hist_len = int(math.ceil(self.max_tau_samples)) + 4
        self.reset_stream_state()

    def estimate_tdoa_gcc_phat(self, audio_2ch: np.ndarray, interp: int = 4) -> tuple[float, float]:
        """Estimate inter-mic delay (samples) via frame-averaged 512-pt STFT GCC-PHAT (~20x faster on A53)."""
        if audio_2ch.ndim != 2 or audio_2ch.shape[1] < 2 or audio_2ch.shape[0] < 256:
            return 0.0, 0.0

        x0 = audio_2ch[:, 0].astype(np.float32)
        x1 = audio_2ch[:, 1].astype(np.float32)
        x0 = x0 - float(np.mean(x0))
        x1 = x1 - float(np.mean(x1))
        if float(np.sqrt(np.mean(x0 * x0))) < 1e-4 or float(np.sqrt(np.mean(x1 * x1))) < 1e-4:
            return 0.0, 0.0

        # Frame-averaged STFT cross-spectrum (n_fft=512, hop=256) avoids 131k-point IFFT spikes on Cortex-A53.
        frame_len = 512 if x0.shape[0] >= 512 else 256
        hop = frame_len // 2
        n_fft = frame_len
        n_fft_interp = n_fft * interp
        win = np.hanning(frame_len).astype(np.float32)
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / self.sample_rate)
        band = (freqs >= 250.0) & (freqs <= 4200.0)

        acc_phat = np.zeros(n_fft // 2 + 1, dtype=np.complex64)
        frames = 0
        for start in range(0, x0.shape[0] - frame_len + 1, hop):
            s0 = x0[start : start + frame_len] * win
            s1 = x1[start : start + frame_len] * win
            X0 = np.fft.rfft(s0, n=n_fft)
            X1 = np.fft.rfft(s1, n=n_fft)
            R = X1 * np.conj(X0)
            acc_phat[band] += R[band] / (np.abs(R[band]) + 1e-8)
            frames += 1
        if frames == 0:
            return 0.0, 0.0
        acc_phat /= float(frames)

        cc = np.fft.irfft(acc_phat, n=n_fft_interp)
        max_shift = min(int(math.ceil(self.max_tau_samples * interp)), n_fft_interp // 2 - 1)
        if max_shift < 1:
            return 0.0, 0.0

        cc_window = np.concatenate((cc[-max_shift:], cc[: max_shift + 1]))
        peak_idx = int(np.argmax(cc_window))
        peak_val = float(cc_window[peak_idx])
        median_abs = float(np.median(np.abs(cc_window))) + 1e-8
        confidence = peak_val / median_abs

        shift_interp = float(peak_idx - max_shift)
        if 0 < peak_idx < len(cc_window) - 1:
            y0, y1, y2 = float(cc_window[peak_idx - 1]), peak_val, float(cc_window[peak_idx + 1])
            denom = y0 - 2.0 * y1 + y2
            if abs(denom) > 1e-12:
                shift_interp += 0.5 * (y0 - y2) / denom

        delay_samples = float(np.clip(shift_interp / interp, -self.max_tau_samples, self.max_tau_samples))
        # PHAT normalizes away spectral magnitude, so diffuse noise can still produce a sharp peak.
        # Validate the peak against the original mic signals at the nearest sample delay.
        shift = round(delay_samples)
        if shift > 0:
            x0, x1 = x0[:-shift], x1[shift:]
        elif shift < 0:
            x0, x1 = x0[-shift:], x1[:shift]
        correlation = float(np.dot(x0, x1) / (np.linalg.norm(x0) * np.linalg.norm(x1) + 1e-12))
        if correlation < self.MIN_ALIGNED_CORRELATION:
            return 0.0, 0.0
        return delay_samples, confidence

    def lock_doa(self, audio_2ch: np.ndarray, min_confidence: float = 1.4) -> dict[str, float]:
        """Lock speaker direction from the wake-word 2ch ring buffer snapshot."""
        delay, conf = self.estimate_tdoa_gcc_phat(audio_2ch, interp=4)
        self.last_confidence = conf
        self.locked_delay_samples = delay if conf >= min_confidence else 0.0
        sin_theta = max(-1.0, min(1.0, self.locked_delay_samples / max(self.max_tau_samples, 1e-6)))
        self.locked_doa_deg = round(math.degrees(math.asin(sin_theta)), 1)
        self.reset_stream_state()
        return {
            "delay_samples": round(self.locked_delay_samples, 2),
            "doa_deg": self.locked_doa_deg,
            "confidence": round(conf, 2),
        }

    def _integer_align_channels(self, frame_2ch: np.ndarray) -> tuple[np.ndarray, float]:
        """Exact integer-sample causal alignment (zero HF roll-off); returns (aligned_2ch, frac_delay)."""
        n = frame_2ch.shape[0]
        ext = np.concatenate((self._align_hist, frame_2ch), axis=0)
        self._align_hist = ext[-self._hist_len :].copy()

        d = self.locked_delay_samples
        int_d = int(round(d))
        frac_d = d - float(int_d)  # in [-0.5, 0.5], applied losslessly as e^{-j*omega*frac_d} in STFT

        start = self._hist_len
        if int_d >= 0:
            shift = min(int_d, start)
            c0 = ext[start - shift : start - shift + n, 0]
            c1 = ext[start : start + n, 1]
        else:
            shift = min(-int_d, start)
            c0 = ext[start : start + n, 0]
            c1 = ext[start - shift : start - shift + n, 1]

        return np.column_stack((c0, c1)).astype(np.float32, copy=False), frac_d

    def process_chunk(self, frame_2ch: np.ndarray, enable_tracking: bool = True) -> np.ndarray:
        """Apply exact phase-aligned Delay-and-Sum + gentle frequency-domain coherence post-filter."""
        arr = np.asarray(frame_2ch, dtype=np.float32)
        if arr.ndim == 1:
            return arr
        if arr.shape[1] == 1:
            return arr[:, 0]
        arr = arr[:, :2]

        # Throttled ARM64-friendly DOA tracking (every Nth chunk, interp=2 -> 16x cheaper than per-chunk interp=4)
        self._chunk_counter += 1
        if enable_tracking and arr.shape[0] >= 512 and (self._chunk_counter % self.tracking_stride == 0):
            d_est, conf = self.estimate_tdoa_gcc_phat(arr, interp=2)
            max_track_delta = min(2.5, max(1.0, 0.35 * self.max_tau_samples))
            if conf >= 4.0 and abs(d_est - self.locked_delay_samples) <= max_track_delta:
                self.locked_delay_samples = 0.88 * self.locked_delay_samples + 0.12 * d_est
                sin_theta = max(-1.0, min(1.0, self.locked_delay_samples / max(self.max_tau_samples, 1e-6)))
                self.locked_doa_deg = round(math.degrees(math.asin(sin_theta)), 1)

        aligned, frac_d = self._integer_align_channels(arr)
        # Apply lossless fractional delay phase factor e^{-j*omega*frac_d} to channel 0 in frequency domain
        phase_shift = np.exp(-1j * self._stft_omega * frac_d).astype(np.complex64)
        self._stft_in_buf = np.concatenate((self._stft_in_buf, aligned), axis=0)

        out_hops: list[np.ndarray] = []
        alpha = 0.65
        while self._stft_in_buf.shape[0] >= self.fft_size:
            seg = self._stft_in_buf[: self.fft_size]
            self._stft_in_buf = self._stft_in_buf[self.hop_size :]

            X0 = np.fft.rfft(seg[:, 0] * self._window) * phase_shift
            X1 = np.fft.rfft(seg[:, 1] * self._window)

            self._p00 = alpha * self._p00 + (1.0 - alpha) * (X0.real * X0.real + X0.imag * X0.imag)
            self._p11 = alpha * self._p11 + (1.0 - alpha) * (X1.real * X1.real + X1.imag * X1.imag)
            self._p01 = alpha * self._p01 + (1.0 - alpha) * (X0 * np.conj(X1))

            denom = np.sqrt(self._p00 * self._p11) + 1e-8
            gamma = np.clip(self._p01.real / denom, 0.0, 1.0)
            gain = np.maximum(self.coherence_min_gain, np.power(gamma, self.coherence_beta))

            Y = 0.5 * (X0 + X1) * gain
            y_time = np.fft.irfft(Y, n=self.fft_size).astype(np.float32) * self._window

            self._ola_buf += y_time
            out_hops.append((self._ola_buf[: self.hop_size] / self._ola_norm).copy())
            self._ola_buf[: -self.hop_size] = self._ola_buf[self.hop_size :]
            self._ola_buf[-self.hop_size :] = 0.0

        if not out_hops:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(out_hops, axis=0)


class StreamingGTCRNDenoiser:
    """Lazy-loaded wrapper over sherpa-onnx OnlineSpeechDenoiser (GTCRN, ~523 KB, RTF < 0.1 on ARM64)."""

    def __init__(self, model_path: Path = DEFAULT_GTCRN_MODEL) -> None:
        self._model_path = model_path
        self._model_available = bool(HAS_SHERPA and self._model_path.exists())
        self._denoiser: Any | None = None
        self._load_attempted = False
        self._error: str = ""

    def _ensure_loaded(self) -> Any | None:
        if self._denoiser is not None or self._load_attempted:
            return self._denoiser
        self._load_attempted = True
        if not self._model_available:
            return None
        try:
            cfg = sherpa_onnx.OnlineSpeechDenoiserConfig(
                model=sherpa_onnx.OfflineSpeechDenoiserModelConfig(
                    gtcrn=sherpa_onnx.OfflineSpeechDenoiserGtcrnModelConfig(model=str(self._model_path)),
                    num_threads=1,
                    debug=False,
                    provider="cpu",
                )
            )
            self._denoiser = sherpa_onnx.OnlineSpeechDenoiser(cfg)
            logger.info("Loaded GTCRN streaming ENC model: %s", self._model_path.name)
        except Exception as exc:
            self._error = str(exc)
            logger.warning("Failed to load GTCRN model (%s): %s", self._model_path, exc)
        return self._denoiser

    @property
    def ready(self) -> bool:
        if self._denoiser is not None:
            return True
        if self._load_attempted:
            return False
        return self._model_available

    @property
    def loaded(self) -> bool:
        return self._denoiser is not None

    def reset(self) -> None:
        if self._denoiser is not None:
            self._denoiser.reset()

    def process(self, mono_16k: np.ndarray) -> np.ndarray:
        denoiser = self._ensure_loaded()
        if denoiser is None or mono_16k.size == 0:
            return mono_16k
        res = denoiser.run(np.asarray(mono_16k, dtype=np.float32), SAMPLE_RATE)
        return np.asarray(res.samples, dtype=np.float32)

    def flush(self) -> np.ndarray:
        if self._denoiser is None:
            return np.zeros(0, dtype=np.float32)
        res = self._denoiser.flush()
        return np.asarray(res.samples, dtype=np.float32) if res is not None else np.zeros(0, dtype=np.float32)


class FarFieldVAD:
    """Silero VAD (sherpa-onnx, ~628 KB) with low hangover (0.15s) and atomic reload + adaptive energy fallback."""

    WINDOW_SAMPLES = 512  # 32 ms @ 16 kHz

    def __init__(self, model_path: Path = DEFAULT_SILERO_VAD_MODEL, threshold: float = 0.45) -> None:
        self._model_path = model_path
        self._threshold = float(threshold)
        self._vad: Any | None = self._build_vad(self._threshold)
        self._buf = np.zeros(0, dtype=np.float32)
        self._noise_rms = 0.003

    def _build_vad(self, threshold: float) -> Any | None:
        if not HAS_SHERPA or not self._model_path.exists():
            return None
        try:
            # Keep min_silence_duration short (0.15s) so outer voice_listener controls exact endpoint (~0.95s total)
            cfg = sherpa_onnx.VadModelConfig(
                silero_vad=sherpa_onnx.SileroVadModelConfig(
                    model=str(self._model_path),
                    threshold=threshold,
                    min_silence_duration=0.15,
                    min_speech_duration=0.064,  # two 32 ms windows for short commands
                    window_size=self.WINDOW_SAMPLES,
                ),
                sample_rate=SAMPLE_RATE,
                num_threads=1,
                provider="cpu",
            )
            vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=15)
            logger.info("Loaded Silero VAD model: %s (threshold=%.2f)", self._model_path.name, threshold)
            return vad
        except Exception as exc:
            logger.warning("Failed to load Silero VAD (%s): %s", self._model_path, exc)
            return None

    @property
    def backend_name(self) -> str:
        return "silero_vad" if self._vad is not None else "adaptive_energy"

    def prepare_reload(self, threshold: float) -> tuple[float, Any | None] | None:
        """Build new ONNX VAD session outside locks when threshold changed significantly."""
        t = max(0.1, min(0.95, float(threshold)))
        if abs(t - self._threshold) <= 0.01:
            return None
        return t, self._build_vad(t)

    def commit_reload(self, t: float, new_vad: Any | None) -> None:
        self._threshold = t
        if new_vad is not None:
            self._vad = new_vad
            self._buf = np.zeros(0, dtype=np.float32)

    def set_threshold(self, threshold: float) -> None:
        reloaded = self.prepare_reload(threshold)
        if reloaded is not None:
            self.commit_reload(*reloaded)

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)
        self._noise_rms = 0.003
        if self._vad is not None:
            self._vad.reset()

    def is_speech(self, mono_16k: np.ndarray) -> bool:
        samples = np.asarray(mono_16k, dtype=np.float32)
        if samples.size == 0:
            return False

        vad = self._vad
        if vad is not None:
            self._buf = np.concatenate((self._buf, samples))
            detected = False
            while self._buf.shape[0] >= self.WINDOW_SAMPLES:
                win = self._buf[: self.WINDOW_SAMPLES]
                self._buf = self._buf[self.WINDOW_SAMPLES :]
                vad.accept_waveform(win)
                if vad.is_speech_detected():
                    detected = True
                while not vad.empty():
                    vad.pop()
            return detected

        rms = float(np.sqrt(np.mean(samples * samples)))
        threshold = max(0.005, self._noise_rms * 2.8)
        speech = rms > threshold
        if not speech:
            self._noise_rms = 0.92 * self._noise_rms + 0.08 * rms
        return speech


class AudioFrontend:
    """Thread-safe unified far-field audio front-end: 2ch ring buffer, KWS prep, DOA lock, beamforming, GTCRN ENC, Silero VAD."""

    def __init__(
        self,
        mic_distance_m: float = 0.07,
        vad_threshold: float = 0.45,
        gtcrn_model: Path = DEFAULT_GTCRN_MODEL,
        vad_model: Path = DEFAULT_SILERO_VAD_MODEL,
    ) -> None:
        self._lock = threading.RLock()
        self.ring_buffer = RingBuffer2Ch(capacity_samples=SAMPLE_RATE)
        self.beamformer = DualMicBeamformer(sample_rate=SAMPLE_RATE, mic_distance_m=mic_distance_m)
        self.kws_agc_l = SoftFarFieldAGC(target_rms=0.07, max_gain=4.0, noise_floor=0.0008)
        self.kws_agc_r = SoftFarFieldAGC(target_rms=0.07, max_gain=4.0, noise_floor=0.0008)
        # Keep attack faster than release so loud speech onset clamps quickly without clipping,
        # while still lifting 5m quiet speech (rms ~0.001) at capture start for Silero VAD.
        self.asr_agc = SoftFarFieldAGC(target_rms=0.08, max_gain=16.0, noise_floor=0.0006, attack=0.65, release=0.45)
        self.denoiser = StreamingGTCRNDenoiser(model_path=gtcrn_model)
        self.vad = FarFieldVAD(model_path=vad_model, threshold=vad_threshold)

        self.input_channels: int = 1
        self._last_frame_speech: bool = False
        self.last_doa_info: dict[str, float] = {"delay_samples": 0.0, "doa_deg": 0.0, "confidence": 0.0}
        self._publish_status()

    def _publish_status(self) -> None:
        # Publish a complete snapshot from the DSP owner. HTTP never waits on its lock.
        self._status = {
            "input_channels": self.input_channels,
            "mic_distance_m": self.beamformer.mic_distance_m,
            "locked_doa_deg": self.last_doa_info["doa_deg"],
            "locked_delay_samples": self.last_doa_info["delay_samples"],
            "doa_confidence": self.last_doa_info["confidence"],
            "enc_model_ready": self.denoiser.ready,
            "enc_model_loaded": self.denoiser.loaded,
            "vad_backend": self.vad.backend_name,
        }

    def _set_input_channels(self, channels: int) -> None:
        if self.input_channels != channels:
            self.input_channels = channels
            self._publish_status()

    def configure(self, mic_distance_m: float, vad_threshold: float) -> None:
        # Load ONNX VAD outside self._lock so main-thread KWS & /api/voice/status never stall on disk/init
        reloaded_vad = self.vad.prepare_reload(vad_threshold)
        with self._lock:
            if abs(mic_distance_m - self.beamformer.mic_distance_m) > 1e-4:
                self.beamformer.set_mic_distance(mic_distance_m)
            if reloaded_vad is not None:
                self.vad.commit_reload(*reloaded_vad)
            self._publish_status()

    def prepare_kws_streams(self, frame: np.ndarray, mode: str = "dual_channel") -> list[np.ndarray]:
        """Push raw post-AEC frame into 1s ring buffer and return 1 or 2 clean streams for KWS."""
        with self._lock:
            arr = np.asarray(frame, dtype=np.float32)
            if arr.ndim == 1:
                self._set_input_channels(1)
                self.ring_buffer.push(arr)
                return [self.kws_agc_l.process(arr)]

            ch = arr.shape[1]
            self._set_input_channels(ch)
            self.ring_buffer.push(arr)
            if ch == 1 or mode == "mono":
                return [self.kws_agc_l.process(arr[:, 0])]
            if mode == "broadside":
                return [self.kws_agc_l.process(0.5 * (arr[:, 0] + arr[:, 1]))]
            return [self.kws_agc_l.process(arr[:, 0]), self.kws_agc_r.process(arr[:, 1])]

    def reset_kws_context(self) -> None:
        with self._lock:
            self.ring_buffer.reset()
            self.kws_agc_l.reset()
            self.kws_agc_r.reset()

    def start_asr_session(self, beamforming_enabled: bool = True, lock_from_wake: bool = True) -> dict[str, float]:
        """Reset ASR processors and lock speaker DOA only when triggered by wake word (not manual click on ambient noise)."""
        with self._lock:
            snap = self.ring_buffer.snapshot()
            if lock_from_wake and self.input_channels >= 2 and beamforming_enabled and snap.shape[0] >= 512:
                self.last_doa_info = self.beamformer.lock_doa(snap)
            else:
                self.beamformer.locked_delay_samples = 0.0
                self.beamformer.locked_doa_deg = 0.0
                self.beamformer.reset_stream_state()
                self.last_doa_info = {"delay_samples": 0.0, "doa_deg": 0.0, "confidence": 0.0}

            self.asr_agc.reset()
            self.denoiser.reset()
            self.vad.reset()
            self._last_frame_speech = False
            self._publish_status()
            return dict(self.last_doa_info)

    def process_asr_frame(
        self,
        frame: np.ndarray,
        beamforming_enabled: bool = True,
        enc_enabled: bool = True,
    ) -> tuple[np.ndarray, bool]:
        """Process one capture chunk through Dual-Mic Beamformer -> Far-Field AGC -> GTCRN ENC -> Silero VAD."""
        with self._lock:
            arr = np.asarray(frame, dtype=np.float32)
            self._set_input_channels(int(arr.shape[1]) if arr.ndim == 2 else 1)
            if arr.ndim == 2 and arr.shape[1] >= 2 and beamforming_enabled:
                mono = self.beamformer.process_chunk(arr[:, :2], enable_tracking=self._last_frame_speech)
                self.last_doa_info = {
                    "delay_samples": round(self.beamformer.locked_delay_samples, 2),
                    "doa_deg": self.beamformer.locked_doa_deg,
                    "confidence": round(self.beamformer.last_confidence, 2),
                }
            elif arr.ndim == 2:
                mono = arr[:, 0]
            else:
                mono = arr

            if mono.size == 0:
                return mono, False

            # Lift 5m weak speech into GTCRN/Silero operating range before optional neural denoising.
            leveled = self.asr_agc.process(mono)
            enhanced = self.denoiser.process(leveled) if (enc_enabled and self.denoiser.ready) else leveled
            speech = self.vad.is_speech(enhanced)
            self._last_frame_speech = speech
            self._publish_status()
            return enhanced, speech

    def flush_asr(self, enc_enabled: bool = True) -> np.ndarray:
        with self._lock:
            if enc_enabled and self.denoiser.ready:
                return self.denoiser.flush()
            return np.zeros(0, dtype=np.float32)

    def get_status(
        self,
        beamforming_enabled: bool,
        enc_enabled: bool,
        kws_input_mode: str,
        barge_in_enabled: bool,
        barge_in_active: bool = False,
        barge_in_suppressed_reason: str = "",
    ) -> dict[str, Any]:
        snapshot = self._status
        return {
            **snapshot,
            "beamforming_enabled": beamforming_enabled,
            "beamforming_active": beamforming_enabled and snapshot["input_channels"] >= 2,
            "enc_enabled": enc_enabled,
            "enc_active": enc_enabled and snapshot["enc_model_loaded"],
            "kws_input_mode": kws_input_mode,
            "barge_in_enabled": barge_in_enabled,
            "barge_in_active": barge_in_active,
            "barge_in_suppressed_reason": barge_in_suppressed_reason,
        }
