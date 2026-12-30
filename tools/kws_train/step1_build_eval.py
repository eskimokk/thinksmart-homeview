"""Step 1: Build a strictly held-out evaluation benchmark for `小喵小喵`.

Held-out voices (NEVER used in Step 2 training):
  - 16 held-out offline VITS speakers (`vits-zh-hf-fanchen-C`, sid 160..175)
  - 2 completely different TTS engine voices (macOS `Tingting` zh_CN, `Meijia` zh_TW)
Total: 18 unseen speakers across 2 independent TTS engines.
"""

from __future__ import annotations

import json
import time
from typing import Any

import numpy as np
import soundfile as sf

from audio_sim import (
    apply_reverb,
    colored_noise,
    mix_at_snr,
    normalize_rms,
    synthetic_music_interference,
)
from config import (
    DATA_DIR,
    EMBEDDED_POSITIVE_PHRASES,
    GENERAL_SPEECH_PHRASES,
    HARD_NEGATIVE_PHRASES,
    SAMPLE_RATE,
    WAKE_WORD,
)
from tts_engine import create_fanchen_tts, synth_fanchen_16k, synth_macos_16k

EVAL_DIR = DATA_DIR / "eval_set"
WAV_DIR = EVAL_DIR / "wavs"
MANIFEST_PATH = EVAL_DIR / "manifest.jsonl"

EVAL_VITS_SIDS: list[int] = list(range(160, 176))  # 16 held-out speakers
EVAL_MACOS_VOICES: list[str] = ["Tingting", "Meijia"]


def pad_clip(audio: np.ndarray, pre_sec: float, post_sec: float) -> np.ndarray:
    pre = np.zeros(int(pre_sec * SAMPLE_RATE), dtype=np.float32)
    post = np.zeros(int(post_sec * SAMPLE_RATE), dtype=np.float32)
    return np.concatenate([pre, audio, post])


def build_eval_set() -> None:
    t0 = time.perf_counter()
    WAV_DIR.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(20261230)
    tts = create_fanchen_tts(num_threads=4)
    print(f"Loaded offline VITS TTS: num_speakers={tts.num_speakers}, sample_rate={tts.sample_rate}")
    assert tts.num_speakers > max(EVAL_VITS_SIDS), f"Expected >{max(EVAL_VITS_SIDS)} speakers, got {tts.num_speakers}"

    eval_voices: list[tuple[str, Any]] = [("vits", sid) for sid in EVAL_VITS_SIDS] + [
        ("macos", v) for v in EVAL_MACOS_VOICES
    ]
    records: list[dict[str, Any]] = []

    def synth_one(engine: str, vid: Any, text: str, speed: float = 1.0) -> np.ndarray:
        if engine == "vits":
            return synth_fanchen_16k(tts, text, sid=int(vid), speed=speed, pad_samples=1200)
        return synth_macos_16k(str(vid), text, rate_wpm=int(round(190 * speed)), pad_samples=1200)

    print(f"Synthesizing strictly held-out eval set for `{WAKE_WORD}` ({len(eval_voices)} unseen speakers)...")

    # 1. Positives: 18 unseen speakers x 2 speeds = 36 utterances -> 3 acoustic conditions (108 clips)
    pos_idx = 0
    for engine, vid in eval_voices:
        v_label = f"{engine}:{vid}"
        for speed in (0.95, 1.12):
            base = synth_one(engine, vid, WAKE_WORD, speed=speed)
            if base.size < int(0.35 * SAMPLE_RATE):
                continue

            # (a) clean_near
            clean = pad_clip(normalize_rms(base, float(rng.uniform(0.06, 0.14))), 0.4, 0.5)
            out_p = WAV_DIR / f"pos_clean_{pos_idx:03d}.wav"
            sf.write(str(out_p), clean, SAMPLE_RATE, subtype="PCM_16")
            records.append({
                "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
                "label": 1, "category": "pos_clean_near", "text": WAKE_WORD,
                "voice": v_label, "duration_s": round(len(clean) / SAMPLE_RATE, 2),
            })

            # (b) far_reverb (2-4m ThinkSmart View far-field weak speech + room reverb + HVAC noise)
            far = pad_clip(base, float(rng.uniform(0.5, 0.9)), float(rng.uniform(0.5, 0.9)))
            far = apply_reverb(far, rng, rt60=float(rng.uniform(0.30, 0.58)))
            far = normalize_rms(far, float(rng.uniform(0.012, 0.035)))
            noise = colored_noise(rng, len(far), color=str(rng.choice(["pink", "brown"])))
            far = mix_at_snr(far, noise, snr_db=float(rng.uniform(8.0, 15.0)))
            far = np.clip(far, -0.98, 0.98).astype(np.float32)
            out_p = WAV_DIR / f"pos_far_{pos_idx:03d}.wav"
            sf.write(str(out_p), far, SAMPLE_RATE, subtype="PCM_16")
            records.append({
                "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
                "label": 1, "category": "pos_far_reverb", "text": WAKE_WORD,
                "voice": v_label, "duration_s": round(len(far) / SAMPLE_RATE, 2),
            })

            # (c) noisy_music (speaker playback residual after AEC)
            mus = pad_clip(base, float(rng.uniform(0.5, 0.9)), float(rng.uniform(0.5, 0.9)))
            mus = apply_reverb(mus, rng, rt60=float(rng.uniform(0.25, 0.50)))
            mus = normalize_rms(mus, float(rng.uniform(0.02, 0.06)))
            interf = synthetic_music_interference(rng, len(mus))
            mus = mix_at_snr(mus, interf, snr_db=float(rng.uniform(3.0, 10.0)))
            mus = np.clip(mus, -0.98, 0.98).astype(np.float32)
            out_p = WAV_DIR / f"pos_music_{pos_idx:03d}.wav"
            sf.write(str(out_p), mus, SAMPLE_RATE, subtype="PCM_16")
            records.append({
                "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
                "label": 1, "category": "pos_noisy_music", "text": WAKE_WORD,
                "voice": v_label, "duration_s": round(len(mus) / SAMPLE_RATE, 2),
            })
            pos_idx += 1

    # 2. Embedded positive phrases (wake word + follow-up command, 24 clips)
    emb_idx = 0
    for p_idx, phrase in enumerate(EMBEDDED_POSITIVE_PHRASES):
        for k in range(3):
            engine, vid = eval_voices[(p_idx * 3 + k) % len(eval_voices)]
            base = synth_one(engine, vid, phrase, speed=1.0)
            clip = pad_clip(base, 0.4, 0.5)
            clip = apply_reverb(clip, rng, rt60=float(rng.uniform(0.20, 0.42)))
            clip = normalize_rms(clip, float(rng.uniform(0.025, 0.08)))
            clip = mix_at_snr(clip, colored_noise(rng, len(clip), "pink"), snr_db=float(rng.uniform(12.0, 22.0)))
            clip = np.clip(clip, -0.98, 0.98).astype(np.float32)
            out_p = WAV_DIR / f"pos_emb_{emb_idx:03d}.wav"
            sf.write(str(out_p), clip, SAMPLE_RATE, subtype="PCM_16")
            records.append({
                "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
                "label": 1, "category": "pos_embedded", "text": phrase,
                "voice": f"{engine}:{vid}", "duration_s": round(len(clip) / SAMPLE_RATE, 2),
            })
            emb_idx += 1

    # 3. Hard negative confusable phrases (56 phrases x 2 unseen voices = 112 clips)
    hn_idx = 0
    for p_idx, phrase in enumerate(HARD_NEGATIVE_PHRASES):
        for k in range(2):
            engine, vid = eval_voices[(p_idx * 2 + k) % len(eval_voices)]
            speed = float(rng.choice([0.92, 1.0, 1.10]))
            base = synth_one(engine, vid, phrase, speed=speed)
            clip = pad_clip(base, 0.35, 0.45)
            if hn_idx % 2 == 1:
                clip = apply_reverb(clip, rng, rt60=float(rng.uniform(0.20, 0.45)))
                clip = mix_at_snr(clip, colored_noise(rng, len(clip), "pink"), snr_db=float(rng.uniform(10.0, 20.0)))
            clip = normalize_rms(clip, float(rng.uniform(0.03, 0.10)))
            out_p = WAV_DIR / f"neg_hard_{hn_idx:03d}.wav"
            sf.write(str(out_p), clip, SAMPLE_RATE, subtype="PCM_16")
            records.append({
                "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
                "label": 0, "category": "neg_hard", "text": phrase,
                "voice": f"{engine}:{vid}", "duration_s": round(len(clip) / SAMPLE_RATE, 2),
            })
            hn_idx += 1

    # 4. General Mandarin speech negatives (50 phrases x 2 unseen voices = 100 clips)
    gen_idx = 0
    for p_idx, phrase in enumerate(GENERAL_SPEECH_PHRASES):
        for k in range(2):
            engine, vid = eval_voices[(p_idx + k * 5) % len(eval_voices)]
            base = synth_one(engine, vid, phrase, speed=1.0)
            clip = pad_clip(base, 0.3, 0.4)
            if gen_idx % 3 == 0:
                clip = apply_reverb(clip, rng, rt60=float(rng.uniform(0.25, 0.50)))
                clip = mix_at_snr(clip, synthetic_music_interference(rng, len(clip)), snr_db=float(rng.uniform(6.0, 15.0)))
            clip = normalize_rms(clip, float(rng.uniform(0.03, 0.10)))
            out_p = WAV_DIR / f"neg_gen_{gen_idx:03d}.wav"
            sf.write(str(out_p), clip, SAMPLE_RATE, subtype="PCM_16")
            records.append({
                "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
                "label": 0, "category": "neg_general", "text": phrase,
                "voice": f"{engine}:{vid}", "duration_s": round(len(clip) / SAMPLE_RATE, 2),
            })
            gen_idx += 1

    # 5. Pure noise / music / silence negatives (30 clips x 3s = 90s)
    for idx in range(30):
        length = SAMPLE_RATE * 3
        if idx < 5:
            clip = rng.normal(0.0, 1e-4, length).astype(np.float32)
            kind = "silence"
        elif idx < 15:
            clip = colored_noise(rng, length, str(rng.choice(["white", "pink", "brown"]))) * float(rng.uniform(0.005, 0.08))
            kind = "room_noise"
        else:
            clip = synthetic_music_interference(rng, length) * float(rng.uniform(0.02, 0.12))
            kind = "music_only"
        clip = np.clip(clip, -0.98, 0.98).astype(np.float32)
        out_p = WAV_DIR / f"neg_noise_{idx:03d}.wav"
        sf.write(str(out_p), clip, SAMPLE_RATE, subtype="PCM_16")
        records.append({
            "id": out_p.stem, "path": str(out_p.relative_to(EVAL_DIR)),
            "label": 0, "category": "neg_noise", "text": kind,
            "voice": "synthetic", "duration_s": 3.0,
        })

    with MANIFEST_PATH.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    n_pos = sum(1 for r in records if r["label"] == 1)
    n_neg = sum(1 for r in records if r["label"] == 0)
    neg_sec = sum(r["duration_s"] for r in records if r["label"] == 0)
    print(f"Done in {time.perf_counter() - t0:.1f}s! Eval set -> {MANIFEST_PATH}")
    print(f"  Positives: {n_pos} clips | Negatives: {n_neg} clips ({neg_sec / 60:.1f} min)")


if __name__ == "__main__":
    build_eval_set()
