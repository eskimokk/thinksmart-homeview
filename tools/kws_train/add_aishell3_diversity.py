"""Add a second independent TTS engine (`vits-icefall-zh-aishell3`, 174 speakers) to break vocoder overfitting.

- Training additions: sid 0..79 (disjoint from eval sid 120..165) -> pos, hard_neg, gen_neg
- Eval additions: remove any empty macOS sandbox clips and add cross-engine `pos_cross_tts` + `neg_cross_tts`
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
import sherpa_onnx
import soundfile as sf
from scipy import signal

from audio_sim import apply_reverb, colored_noise, mix_at_snr, normalize_rms, trim_silence
from config import (
    DATA_DIR,
    GENERAL_SPEECH_PHRASES,
    HARD_NEGATIVE_PHRASES,
    SAMPLE_RATE,
    WAKE_WORD,
)

AISHELL3_DIR = DATA_DIR / "tts_models" / "vits-icefall-zh-aishell3"
TRAIN_RAW_DIR = DATA_DIR / "train_raw"
TRAIN_MANIFEST = TRAIN_RAW_DIR / "raw_manifest.jsonl"
EVAL_DIR = DATA_DIR / "eval_set"
EVAL_WAV_DIR = EVAL_DIR / "wavs"
EVAL_MANIFEST = EVAL_DIR / "manifest.jsonl"


def create_aishell3_tts(num_threads: int = 4) -> sherpa_onnx.OfflineTts:
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=str(AISHELL3_DIR / "model.onnx"),
                lexicon=str(AISHELL3_DIR / "lexicon.txt"),
                tokens=str(AISHELL3_DIR / "tokens.txt"),
            ),
            num_threads=num_threads,
        ),
        rule_fsts=f"{AISHELL3_DIR}/phone.fst,{AISHELL3_DIR}/date.fst,{AISHELL3_DIR}/number.fst",
        max_num_sentences=1,
    )
    return sherpa_onnx.OfflineTts(cfg)


def synth_aishell3_16k(tts: sherpa_onnx.OfflineTts, text: str, sid: int, speed: float = 1.0) -> np.ndarray:
    a = tts.generate(text, sid=sid, speed=speed)
    wav = np.asarray(a.samples, dtype=np.float32)
    sr = int(a.sample_rate)
    if sr != SAMPLE_RATE and wav.size > 0:
        g = math.gcd(sr, SAMPLE_RATE)
        wav = signal.resample_poly(wav, SAMPLE_RATE // g, sr // g).astype(np.float32)
    return trim_silence(wav, pad_samples=800, thresh_ratio=0.025)


def pad_clip(audio: np.ndarray, pre_sec: float, post_sec: float) -> np.ndarray:
    return np.concatenate([
        np.zeros(int(pre_sec * SAMPLE_RATE), dtype=np.float32),
        audio,
        np.zeros(int(post_sec * SAMPLE_RATE), dtype=np.float32),
    ])


def main() -> None:
    t0 = time.perf_counter()
    tts = create_aishell3_tts(num_threads=4)
    rng = np.random.default_rng(20261231)

    # --- 1. Append AISHELL3 diversity to training pool (sid 0..79) ---
    existing = [json.loads(l) for l in TRAIN_MANIFEST.read_text(encoding="utf-8").splitlines() if l.strip()]
    existing = [r for r in existing if not str(r.get("voice", "")).startswith("aishell3:")]

    pos_dir = TRAIN_RAW_DIR / "pos"
    hn_dir = TRAIN_RAW_DIR / "hard_neg"
    gen_dir = TRAIN_RAW_DIR / "gen_neg"

    added = 0
    for sid in range(0, 80):
        for sp_idx, speed in enumerate((0.92, 1.08)):
            wav = synth_aishell3_16k(tts, WAKE_WORD, sid=sid, speed=speed)
            if wav.size < int(0.30 * SAMPLE_RATE):
                continue
            out_wav = pos_dir / f"pos_ai3_s{sid:03d}_{sp_idx}.wav"
            sf.write(str(out_wav), wav, SAMPLE_RATE, subtype="PCM_16")
            existing.append({
                "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                "label": 1, "group": "pos", "voice": f"aishell3:{sid}", "text": WAKE_WORD,
                "duration_s": round(wav.size / SAMPLE_RATE, 3),
            })
            added += 1

    for p_idx, phrase in enumerate(HARD_NEGATIVE_PHRASES):
        for k in range(3):
            sid = (p_idx * 5 + k * 23) % 80
            wav = synth_aishell3_16k(tts, phrase, sid=sid, speed=(0.95, 1.05)[(p_idx + k) % 2])
            if wav.size < int(0.18 * SAMPLE_RATE):
                continue
            out_wav = hn_dir / f"hn_ai3_p{p_idx:03d}_s{sid:03d}_{k}.wav"
            sf.write(str(out_wav), wav, SAMPLE_RATE, subtype="PCM_16")
            existing.append({
                "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                "label": 0, "group": "hard_neg", "voice": f"aishell3:{sid}", "text": phrase,
                "duration_s": round(wav.size / SAMPLE_RATE, 3),
            })
            added += 1

    for p_idx, phrase in enumerate(GENERAL_SPEECH_PHRASES):
        for k in range(2):
            sid = (p_idx * 3 + k * 31) % 80
            wav = synth_aishell3_16k(tts, phrase, sid=sid, speed=1.0)
            if wav.size < int(0.25 * SAMPLE_RATE):
                continue
            out_wav = gen_dir / f"gen_ai3_p{p_idx:03d}_s{sid:03d}_{k}.wav"
            sf.write(str(out_wav), wav, SAMPLE_RATE, subtype="PCM_16")
            existing.append({
                "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                "label": 0, "group": "gen_neg", "voice": f"aishell3:{sid}", "text": phrase,
                "duration_s": round(wav.size / SAMPLE_RATE, 3),
            })
            added += 1

    with TRAIN_MANIFEST.open("w", encoding="utf-8") as fh:
        for rec in existing:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"Added {added} AISHELL3 clips to train pool -> total {len(existing)} clips")

    # --- 2. Clean empty macOS sandbox clips from eval_set & add cross-engine AISHELL3 eval (sid 120..159) ---
    eval_recs = [json.loads(l) for l in EVAL_MANIFEST.read_text(encoding="utf-8").splitlines() if l.strip()]
    eval_recs = [
        r for r in eval_recs
        if not str(r.get("voice", "")).startswith("macos:")
        and not str(r.get("voice", "")).startswith("aishell3:")
    ]

    for idx, sid in enumerate(range(120, 144)):  # 24 unseen AISHELL3 speakers
        base = synth_aishell3_16k(tts, WAKE_WORD, sid=sid, speed=float(rng.choice([0.95, 1.05])))
        clip = pad_clip(base, 0.5, 0.6)
        clip = apply_reverb(clip, rng, rt60=float(rng.uniform(0.22, 0.48)))
        clip = normalize_rms(clip, float(rng.uniform(0.02, 0.08)))
        clip = mix_at_snr(clip, colored_noise(rng, len(clip), "pink"), snr_db=float(rng.uniform(10.0, 20.0)))
        clip = np.clip(clip, -0.98, 0.98).astype(np.float32)
        out_p = EVAL_WAV_DIR / f"pos_ai3_{idx:03d}.wav"
        sf.write(str(out_p), clip, SAMPLE_RATE, subtype="PCM_16")
        eval_recs.append({
            "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
            "label": 1, "category": "pos_cross_tts", "text": WAKE_WORD,
            "voice": f"aishell3:{sid}", "duration_s": round(len(clip) / SAMPLE_RATE, 2),
        })

    for idx, phrase in enumerate(HARD_NEGATIVE_PHRASES[:24]):
        sid = 144 + (idx % 20)
        base = synth_aishell3_16k(tts, phrase, sid=sid, speed=1.0)
        clip = pad_clip(base, 0.35, 0.45)
        clip = normalize_rms(clip, float(rng.uniform(0.03, 0.10)))
        out_p = EVAL_WAV_DIR / f"neg_ai3_hard_{idx:03d}.wav"
        sf.write(str(out_p), clip, SAMPLE_RATE, subtype="PCM_16")
        eval_recs.append({
            "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
            "label": 0, "category": "neg_hard", "text": phrase,
            "voice": f"aishell3:{sid}", "duration_s": round(len(clip) / SAMPLE_RATE, 2),
        })

    with EVAL_MANIFEST.open("w", encoding="utf-8") as fh:
        for rec in eval_recs:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    n_pos = sum(1 for r in eval_recs if r["label"] == 1)
    n_neg = sum(1 for r in eval_recs if r["label"] == 0)
    print(f"Updated eval set in {time.perf_counter() - t0:.1f}s -> pos={n_pos}, neg={n_neg}")


if __name__ == "__main__":
    main()
