"""Offline-first multi-speaker Chinese TTS helper for KWS dataset & benchmark generation.

Primary engine: `vits-zh-hf-fanchen-C` (187 distinct 16 kHz full-band Chinese speakers, 100% offline).
Cross-engine eval voices: macOS `say` (`Tingting`, `Meijia`) + optional `edge-tts` Neural voices.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import sherpa_onnx
from scipy import signal

from audio_sim import load_wav_16k, trim_silence
from config import DATA_DIR, SAMPLE_RATE

FANCHEN_DIR = DATA_DIR / "tts_models" / "vits-zh-hf-fanchen-C"


def create_fanchen_tts(num_threads: int = 4) -> sherpa_onnx.OfflineTts:
    if not FANCHEN_DIR.exists():
        raise FileNotFoundError(f"Missing VITS model dir: {FANCHEN_DIR}")
    model_onnx = next(FANCHEN_DIR.glob("*.onnx"))
    lexicon = FANCHEN_DIR / "lexicon.txt"
    tokens = FANCHEN_DIR / "tokens.txt"
    dict_dir = FANCHEN_DIR / "dict"
    rule_fsts = ",".join(
        str(FANCHEN_DIR / name)
        for name in ("phone.fst", "date.fst", "number.fst")
        if (FANCHEN_DIR / name).exists()
    )
    vits_cfg = sherpa_onnx.OfflineTtsVitsModelConfig(
        model=str(model_onnx),
        lexicon=str(lexicon),
        tokens=str(tokens),
        dict_dir=str(dict_dir) if dict_dir.exists() else "",
    )
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=vits_cfg,
            num_threads=num_threads,
        ),
        rule_fsts=rule_fsts,
        max_num_sentences=1,
    )
    return sherpa_onnx.OfflineTts(cfg)


def synth_fanchen_16k(
    tts: sherpa_onnx.OfflineTts,
    text: str,
    sid: int,
    speed: float = 1.0,
    pad_samples: int = 800,
) -> np.ndarray:
    audio = tts.generate(text, sid=sid, speed=speed)
    wav = np.asarray(audio.samples, dtype=np.float32)
    sr = int(audio.sample_rate)
    if sr != SAMPLE_RATE and wav.size > 0:
        g = math.gcd(sr, SAMPLE_RATE)
        wav = signal.resample_poly(wav, SAMPLE_RATE // g, sr // g).astype(np.float32)
    return trim_silence(wav, pad_samples=pad_samples, thresh_ratio=0.025)


def synth_macos_16k(voice: str, text: str, rate_wpm: int = 190, pad_samples: int = 800) -> np.ndarray:
    with tempfile.NamedTemporaryFile(suffix=".aiff", delete=False) as tmp_a:
        aiff_path = Path(tmp_a.name)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_w:
        wav_path = Path(tmp_w.name)
    try:
        subprocess.run(
            ["say", "-v", voice, "-r", str(rate_wpm), "-o", str(aiff_path), text],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", str(aiff_path),
                "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
                str(wav_path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return trim_silence(load_wav_16k(wav_path), pad_samples=pad_samples, thresh_ratio=0.025)
    finally:
        aiff_path.unlink(missing_ok=True)
        wav_path.unlink(missing_ok=True)
