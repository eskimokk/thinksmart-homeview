"""Acoustic simulation utilities matching ThinkSmart View far-field KWS pipeline."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

from config import SAMPLE_RATE


class SoftFarFieldAGC:
    """Exact replica of backend/app/services/audio_frontend.py SoftFarFieldAGC for KWS."""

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


def apply_block_agc(audio: np.ndarray, block_samples: int = 1600) -> np.ndarray:
    agc = SoftFarFieldAGC()
    out = np.empty_like(audio, dtype=np.float32)
    n = len(audio)
    for i in range(0, n, block_samples):
        out[i : i + block_samples] = agc.process(audio[i : i + block_samples])
    return out


def load_wav_16k(path: Path) -> np.ndarray:
    audio, sr = sf.read(str(path), dtype="float32", always_2d=False)
    if audio.ndim == 2:
        audio = audio[:, 0]
    if sr != SAMPLE_RATE:
        g = math.gcd(sr, SAMPLE_RATE)
        audio = signal.resample_poly(audio, SAMPLE_RATE // g, sr // g).astype(np.float32)
    return np.asarray(audio, dtype=np.float32)


def trim_silence(audio: np.ndarray, pad_samples: int = 1600, thresh_ratio: float = 0.03) -> np.ndarray:
    if audio.size == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    if peak < 1e-5:
        return audio
    idx = np.where(np.abs(audio) > peak * thresh_ratio)[0]
    if idx.size == 0:
        return audio
    start = max(0, int(idx[0]) - pad_samples)
    end = min(audio.size, int(idx[-1]) + pad_samples)
    return audio[start:end].copy()


def synthesize_rir(rng: np.random.Generator, rt60: float = 0.4, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Synthetic room impulse response with direct path, early reflections, and exponential decay."""
    length = int(max(0.15, min(0.8, rt60)) * sr)
    rir = np.zeros(length, dtype=np.float32)
    rir[0] = 1.0
    # 4-8 early reflections (5 ms to 50 ms)
    n_early = int(rng.integers(4, 9))
    for _ in range(n_early):
        delay = int(rng.integers(int(0.005 * sr), min(length - 1, int(0.055 * sr))))
        amp = float(rng.uniform(0.12, 0.45)) * float(rng.choice([-1.0, 1.0]))
        rir[delay] += amp
    # Diffuse reverberant tail
    t = np.arange(length, dtype=np.float32) / sr
    decay = np.exp(-6.9078 * t / max(0.08, rt60))
    tail = rng.standard_normal(length).astype(np.float32) * decay * float(rng.uniform(0.06, 0.18))
    tail[: int(0.015 * sr)] *= np.linspace(0.0, 1.0, int(0.015 * sr), dtype=np.float32)
    rir += tail
    # Mild air absorption (high-freq roll-off in reverberant rooms)
    b, a = signal.butter(1, 0.75, btype="low")
    rir = signal.lfilter(b, a, rir).astype(np.float32)
    norm = float(np.sqrt(np.sum(rir * rir))) + 1e-8
    return rir / norm


def apply_reverb(audio: np.ndarray, rng: np.random.Generator, rt60: float) -> np.ndarray:
    rir = synthesize_rir(rng, rt60=rt60)
    wet = signal.fftconvolve(audio, rir, mode="full")[: len(audio)].astype(np.float32)
    # Match RMS to original so caller controls level explicitly
    rms_in = float(np.sqrt(np.mean(audio * audio))) + 1e-8
    rms_out = float(np.sqrt(np.mean(wet * wet))) + 1e-8
    return wet * (rms_in / rms_out)


def colored_noise(rng: np.random.Generator, length: int, color: str = "pink") -> np.ndarray:
    white = rng.standard_normal(length).astype(np.float32)
    if color == "white":
        out = white
    else:
        spec = np.fft.rfft(white)
        freqs = np.fft.rfftfreq(length, d=1.0 / SAMPLE_RATE)
        freqs[0] = 1.0
        exp = 0.5 if color == "pink" else 1.0
        spec /= np.power(freqs, exp)
        out = np.fft.irfft(spec, n=length).astype(np.float32)
    rms = float(np.sqrt(np.mean(out * out))) + 1e-8
    return out / rms


def synthetic_music_interference(rng: np.random.Generator, length: int) -> np.ndarray:
    """Rich harmonic + percussive-like music interference (simulates post-AEC speaker residual)."""
    t = np.arange(length, dtype=np.float32) / SAMPLE_RATE
    sig = np.zeros(length, dtype=np.float32)
    base_freqs = rng.choice([130.8, 146.8, 164.8, 196.0, 220.0, 261.6], size=3, replace=False)
    for f0 in base_freqs:
        for h in range(1, 7):
            if f0 * h < 6500:
                phase = float(rng.uniform(0, 2 * np.pi))
                amp = float(rng.uniform(0.3, 1.0)) / (h ** 0.8)
                sig += amp * np.sin(2 * np.pi * f0 * h * t + phase)
    # Slow chord/beat amplitude modulation (1.5 - 3.5 Hz)
    beat_hz = float(rng.uniform(1.5, 3.5))
    env = 0.55 + 0.45 * np.sin(2 * np.pi * beat_hz * t + float(rng.uniform(0, 6.28)))
    sig = sig * env + 0.25 * colored_noise(rng, length, "pink")
    rms = float(np.sqrt(np.mean(sig * sig))) + 1e-8
    return (sig / rms).astype(np.float32)


def mix_at_snr(clean: np.ndarray, noise: np.ndarray, snr_db: float) -> np.ndarray:
    if len(noise) < len(clean):
        reps = int(math.ceil(len(clean) / max(1, len(noise))))
        noise = np.tile(noise, reps)
    noise = noise[: len(clean)]
    # Measure active speech RMS (top 40% frame energy) so silence padding doesn't distort SNR
    abs_sq = clean * clean
    if len(clean) >= 320:
        frames = abs_sq[: (len(clean) // 320) * 320].reshape(-1, 320).mean(axis=1)
        active = frames[frames >= np.percentile(frames, 60)]
        sig_rms = float(np.sqrt(np.mean(active))) if active.size else float(np.sqrt(np.mean(abs_sq)))
    else:
        sig_rms = float(np.sqrt(np.mean(abs_sq)))
    noise_rms = float(np.sqrt(np.mean(noise * noise))) + 1e-8
    if sig_rms < 1e-6:
        return clean.copy()
    target_noise_rms = sig_rms / (10.0 ** (snr_db / 20.0))
    return (clean + noise * (target_noise_rms / noise_rms)).astype(np.float32)


def normalize_rms(audio: np.ndarray, target_rms: float) -> np.ndarray:
    rms = float(np.sqrt(np.mean(audio * audio))) + 1e-8
    out = audio * (target_rms / rms)
    return np.clip(out, -0.98, 0.98).astype(np.float32)
