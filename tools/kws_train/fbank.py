"""Pure-NumPy Kaldi-compatible 40-dim log-Mel Fbank with optional Causal Sliding-Window CMN.

Causal CMN (`cmn_window=150` frames = 1.5 s) subtracts the causal per-bin running mean,
making features mathematically invariant to both microphone gain (50+ dB dynamic range on
ThinkSmart View far-field DMICs) and static microphone frequency-response coloration, while
matching batch training and chunk-by-chunk streaming bit-for-bit.
"""

from __future__ import annotations

import numpy as np

from config import (
    FBANK_FMAX,
    FBANK_FMIN,
    FBANK_FRAME_LEN,
    FBANK_FRAME_SHIFT,
    FBANK_N_FFT,
    FBANK_N_MELS,
    FBANK_PREEMPH,
    SAMPLE_RATE,
)

DEFAULT_CMN_WINDOW = 150  # 1.5 s causal sliding window @ 10 ms/frame


def _hz_to_mel(hz: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)


def _mel_to_hz(mel: np.ndarray | float) -> np.ndarray | float:
    return 700.0 * (np.power(10.0, np.asarray(mel, dtype=np.float64) / 2595.0) - 1.0)


def build_mel_filterbank(
    sample_rate: int = SAMPLE_RATE,
    n_fft: int = FBANK_N_FFT,
    n_mels: int = FBANK_N_MELS,
    fmin: float = FBANK_FMIN,
    fmax: float = FBANK_FMAX,
) -> np.ndarray:
    """Returns float32 Mel filterbank matrix of shape (n_fft // 2 + 1, n_mels)."""
    n_bins = n_fft // 2 + 1
    fft_freqs = np.linspace(0.0, sample_rate / 2.0, n_bins, dtype=np.float64)
    mel_low = float(_hz_to_mel(fmin))
    mel_high = float(_hz_to_mel(fmax))
    mel_points = np.linspace(mel_low, mel_high, n_mels + 2, dtype=np.float64)
    hz_points = _mel_to_hz(mel_points)

    fb = np.zeros((n_bins, n_mels), dtype=np.float64)
    for m in range(n_mels):
        left, center, right = hz_points[m], hz_points[m + 1], hz_points[m + 2]
        up = (fft_freqs - left) / max(1e-10, center - left)
        down = (right - fft_freqs) / max(1e-10, right - center)
        fb[:, m] = np.maximum(0.0, np.minimum(up, down))
    return fb.astype(np.float32)


def build_povey_window(frame_len: int = FBANK_FRAME_LEN) -> np.ndarray:
    """Kaldi Povey window: Hann(N)^0.85."""
    n = np.arange(frame_len, dtype=np.float64)
    hann = 0.5 - 0.5 * np.cos(2.0 * np.pi * n / (frame_len - 1))
    return np.power(np.maximum(hann, 0.0), 0.85).astype(np.float32)


_MEL_FB = build_mel_filterbank()
_POVEY_WIN = build_povey_window()


def frames_to_fbank(frames: np.ndarray) -> np.ndarray:
    """Convert raw PCM frames (N, 400) -> raw log-Mel Fbank (N, 40). Per-frame self-contained."""
    if frames.shape[0] == 0:
        return np.zeros((0, FBANK_N_MELS), dtype=np.float32)
    f = frames.astype(np.float32, copy=True)
    # Per-frame DC removal
    f -= np.mean(f, axis=1, keepdims=True)
    # Per-frame pre-emphasis (Kaldi style)
    f[:, 1:] -= FBANK_PREEMPH * f[:, :-1]
    f[:, 0] *= 1.0 - FBANK_PREEMPH
    # Window + FFT power spectrum
    f *= _POVEY_WIN[None, :]
    spec = np.fft.rfft(f, n=FBANK_N_FFT, axis=1)
    power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
    mel = np.matmul(power, _MEL_FB)
    return np.log(np.maximum(mel, 1e-16)).astype(np.float32)


def apply_causal_cmn(feats: np.ndarray, window: int = DEFAULT_CMN_WINDOW) -> np.ndarray:
    """Subtract causal sliding-window mean over [max(0, t-window+1) .. t] for each frame t."""
    n = feats.shape[0]
    if n == 0 or window <= 0:
        return feats
    f64 = feats.astype(np.float64, copy=False)
    csum = np.zeros((n + 1, feats.shape[1]), dtype=np.float64)
    np.cumsum(f64, axis=0, out=csum[1:])
    idx = np.arange(1, n + 1, dtype=np.int64)
    starts = np.maximum(0, idx - window)
    counts = (idx - starts)[:, None].astype(np.float64)
    means = (csum[idx] - csum[starts]) / counts
    return (f64 - means).astype(np.float32)


def extract_fbank_batch(audio: np.ndarray, cmn_window: int = DEFAULT_CMN_WINDOW) -> np.ndarray:
    """Extract (T, 40) log-Mel Fbank (with optional causal CMN) from a 1D 16 kHz float32 waveform."""
    wav = np.asarray(audio, dtype=np.float32).reshape(-1)
    if wav.size < FBANK_FRAME_LEN:
        return np.zeros((0, FBANK_N_MELS), dtype=np.float32)
    n_frames = 1 + (wav.size - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT
    idx = (
        np.arange(n_frames, dtype=np.int64)[:, None] * FBANK_FRAME_SHIFT
        + np.arange(FBANK_FRAME_LEN, dtype=np.int64)[None, :]
    )
    raw = frames_to_fbank(wav[idx])
    return apply_causal_cmn(raw, window=cmn_window) if cmn_window > 0 else raw


class StreamingFbank:
    """Chunk-by-chunk Fbank + Causal CMN extractor matching extract_fbank_batch() bit-for-bit."""

    def __init__(self, cmn_window: int = DEFAULT_CMN_WINDOW) -> None:
        self.cmn_window = int(cmn_window)
        self._buf = np.zeros(0, dtype=np.float32)
        self._cmn_ring = np.zeros((max(1, self.cmn_window), FBANK_N_MELS), dtype=np.float64)
        self._cmn_sum = np.zeros(FBANK_N_MELS, dtype=np.float64)
        self._cmn_pos = 0
        self._cmn_count = 0

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)
        self._cmn_ring.fill(0.0)
        self._cmn_sum.fill(0.0)
        self._cmn_pos = 0
        self._cmn_count = 0

    def accept_waveform(self, samples: np.ndarray) -> np.ndarray:
        wav = np.asarray(samples, dtype=np.float32).reshape(-1)
        if wav.size == 0:
            return np.zeros((0, FBANK_N_MELS), dtype=np.float32)
        buf = np.concatenate((self._buf, wav)) if self._buf.size else wav
        if buf.size < FBANK_FRAME_LEN:
            self._buf = buf.copy()
            return np.zeros((0, FBANK_N_MELS), dtype=np.float32)
        n_frames = 1 + (buf.size - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT
        idx = (
            np.arange(n_frames, dtype=np.int64)[:, None] * FBANK_FRAME_SHIFT
            + np.arange(FBANK_FRAME_LEN, dtype=np.int64)[None, :]
        )
        raw = frames_to_fbank(buf[idx])
        self._buf = buf[n_frames * FBANK_FRAME_SHIFT :].copy()
        if self.cmn_window <= 0:
            return raw

        out = np.empty_like(raw, dtype=np.float32)
        w = self.cmn_window
        for i in range(raw.shape[0]):
            row = raw[i].astype(np.float64)
            if self._cmn_count < w:
                self._cmn_ring[self._cmn_pos] = row
                self._cmn_sum += row
                self._cmn_count += 1
            else:
                self._cmn_sum += row - self._cmn_ring[self._cmn_pos]
                self._cmn_ring[self._cmn_pos] = row
            self._cmn_pos = (self._cmn_pos + 1) % w
            out[i] = (row - self._cmn_sum / self._cmn_count).astype(np.float32)
        return out
