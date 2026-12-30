"""Step 4 (v3 Quiet-Hardened): Fine-tune MDTC v2 against amplified ThinkSmart View quiet mic floor & step-jump noise.

Root cause of real-device quiet-room false wake-ups:
  - ThinkSmart View quiet mic floor sits at 0.00032-0.00064 RMS, above WideCausalAGC's 0.00015 floor.
  - WideCausalAGC amplifies continuous quiet room floor by up to 120x (+41.6 dB), and when room floor
    hovers near AudioFrontend's SoftFarFieldAGC noise_floor (0.0008), 1x <-> 4x gain steps create
    speech-like envelopes that v2 (never trained on amplified real quiet floor) scored up to 0.90.
  - This script fine-tunes from mdtc_v2_agc/best_v2.pt for 8 epochs, injecting spliced real-train quiet
    floor blocks (1x/2x/3x + per-block jitter + clicks/rustles) strictly from REAL_TRAIN_IDS / real_neg_train,
    and evaluates against held-out REAL_VAL_IDS + held-out quiet-val 1x/2x/3x stress streams.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch.utils.data import DataLoader

from audio_sim import (
    SoftFarFieldAGC,
    colored_noise,
    load_wav_16k,
    mix_at_snr,
    normalize_rms,
    synthetic_music_interference,
)
from config import BLOCK_SAMPLES, DATA_DIR, FBANK_FRAME_LEN, FBANK_FRAME_SHIFT, FBANK_N_MELS, RUNS_DIR, SAMPLE_RATE, WAKE_WORD
from fbank import extract_fbank_batch
from model_mdtc import StreamingMDTC
from step3_train_mdtc import (
    CLIP_FRAMES,
    CLIP_SAMPLES,
    EVAL_DIR,
    EVAL_MANIFEST,
    TRAIN_MANIFEST,
    TRAIN_RAW_DIR,
    compute_kws_loss,
    spec_augment,
    speed_perturb,
    summarize_at_threshold,
)
from step4_finetune_v2 import (
    REAL_DIR,
    REAL_TRAIN_IDS,
    REAL_VAL_IDS,
    WideCausalAGC,
    apply_thinksmart_agc_chain,
    detect_speech_span,
    eval_all,
    export_v2_onnx,
    score_clip_streaming,
)

V2_CKPT = RUNS_DIR / "mdtc_v2_agc" / "best_v2.pt"
OUT_DIR = RUNS_DIR / "mdtc_v3_quiet"


def extract_quiet_blocks(wavs: list[np.ndarray], max_rms: float = 0.00062) -> list[np.ndarray]:
    blocks: list[np.ndarray] = []
    for w in wavs:
        for i in range(0, len(w) - BLOCK_SAMPLES + 1, BLOCK_SAMPLES):
            b = w[i : i + BLOCK_SAMPLES]
            if float(np.sqrt(np.mean(b * b))) <= max_rms:
                blocks.append(b.astype(np.float32, copy=True))
    return blocks


def synthesize_quiet_stream(blocks: list[np.ndarray], n_blocks: int, rng: np.random.Generator, scale: float) -> np.ndarray:
    chunks = [
        blocks[int(rng.integers(0, len(blocks)))] * (scale * float(rng.uniform(0.65, 1.55)))
        for _ in range(n_blocks)
    ]
    return np.concatenate(chunks).astype(np.float32)


class QuietHardenedFineTuneDataset(torch.utils.data.Dataset):
    def __init__(
        self,
        pos_wavs: list[np.ndarray],
        hard_neg_wavs: list[np.ndarray],
        gen_neg_wavs: list[np.ndarray],
        real_pos_items: list[tuple[np.ndarray, int, int, bool]],
        real_neg_train: np.ndarray,
        real_quiet_train_blocks: list[np.ndarray],
        samples_per_epoch: int = 2400,
        seed: int = 909,
    ) -> None:
        self.pos_wavs = pos_wavs
        self.hard_neg_wavs = hard_neg_wavs
        self.gen_neg_wavs = gen_neg_wavs
        self.real_pos_items = real_pos_items
        self.real_neg_train = real_neg_train
        self.real_quiet_train_blocks = real_quiet_train_blocks
        self.samples_per_epoch = samples_per_epoch
        self.seed = seed
        self.epoch = 0

    def set_epoch(self, ep: int) -> None:
        self.epoch = ep

    def __len__(self) -> int:
        return self.samples_per_epoch

    def _pick(self, pool: list[Any], rng: np.random.Generator) -> Any:
        return pool[int(rng.integers(0, len(pool)))]

    def _place(self, wav: np.ndarray, rng: np.random.Generator) -> tuple[np.ndarray, int, int]:
        canvas = np.zeros(CLIP_SAMPLES, dtype=np.float32)
        if wav.size >= CLIP_SAMPLES - 1600:
            wav = wav[: CLIP_SAMPLES - 1600]
        max_s = max(1, CLIP_SAMPLES - wav.size - 1600)
        start = int(rng.integers(800, max(801, max_s)))
        canvas[start : start + wav.size] = wav
        return canvas, start, start + wav.size

    def _synth_channel(self, audio: np.ndarray, rng: np.random.Generator, is_pos: bool) -> np.ndarray:
        from audio_sim import apply_reverb
        from step3_train_mdtc import random_eq_tilt

        x = audio.copy()
        if rng.random() < 0.72:
            x = apply_reverb(x, rng, rt60=float(rng.uniform(0.14, 0.62)))
        if rng.random() < 0.60:
            x = random_eq_tilt(x, rng)
        x = normalize_rms(x, math.exp(float(rng.uniform(math.log(0.0008), math.log(0.18)))))
        if rng.random() < 0.85:
            u = float(rng.random())
            if u < 0.25 and self.real_neg_train.size >= CLIP_SAMPLES:
                off = int(rng.integers(0, self.real_neg_train.size - CLIP_SAMPLES + 1))
                noise = self.real_neg_train[off : off + CLIP_SAMPLES].copy()
            elif u < 0.60:
                noise = colored_noise(rng, CLIP_SAMPLES, str(rng.choice(["pink", "brown", "white"])))
            elif u < 0.85:
                noise = synthetic_music_interference(rng, CLIP_SAMPLES)
            else:
                bg = self._pick(self.gen_neg_wavs, rng)
                noise = np.tile(bg, int(math.ceil(CLIP_SAMPLES / max(1, bg.size))))[:CLIP_SAMPLES].copy()
            x = mix_at_snr(x, noise, snr_db=float(rng.uniform(1.0 if is_pos else -3.0, 26.0)))
        x = apply_thinksmart_agc_chain(x, include_backend_agc=(rng.random() < 0.80))
        return np.clip(x, -0.98, 0.98).astype(np.float32)

    def __getitem__(self, index: int) -> tuple[torch.Tensor, int, int, int, float]:
        rng = np.random.default_rng(self.seed + self.epoch * 100003 + index)
        u = float(rng.random())

        if u < 0.34:
            # 36% real ThinkSmart positives, 64% multi-speaker synthetic positives
            if rng.random() < 0.36:
                raw_w, s_s, e_s, is_emb = self._pick(self.real_pos_items, rng)
                factor = float(rng.uniform(0.93, 1.07))
                wav_s = speed_perturb(raw_w, factor)
                s_adj = int(round(s_s / factor))
                e_adj = int(round(e_s / factor))
                if is_emb:
                    e_adj = min(e_adj, s_adj + int(1.15 * SAMPLE_RATE))

                n_blocks = int(math.ceil(CLIP_SAMPLES / BLOCK_SAMPLES))
                if self.real_quiet_train_blocks and rng.random() < 0.50:
                    canvas = synthesize_quiet_stream(self.real_quiet_train_blocks, n_blocks, rng, scale=1.0)[:CLIP_SAMPLES]
                else:
                    floor_est = float(np.percentile(np.abs(wav_s), 20)) * 1.1 + 1e-4
                    canvas = colored_noise(rng, CLIP_SAMPLES, "pink") * floor_est
                if wav_s.size >= CLIP_SAMPLES:
                    off = max(0, min(s_adj - 2400, wav_s.size - CLIP_SAMPLES))
                    canvas = wav_s[off : off + CLIP_SAMPLES].copy()
                    start_s, end_s = max(0, s_adj - off), min(CLIP_SAMPLES - 1, e_adj - off)
                else:
                    pre = int(rng.integers(0, max(1, CLIP_SAMPLES - wav_s.size + 1)))
                    canvas[pre : pre + wav_s.size] = wav_s
                    start_s, end_s = pre + s_adj, pre + e_adj

                canvas *= float(rng.uniform(0.45, 2.5))
                if rng.random() < 0.45:
                    extra = synthetic_music_interference(rng, CLIP_SAMPLES) if rng.random() < 0.5 else colored_noise(rng, CLIP_SAMPLES, "pink")
                    canvas = mix_at_snr(canvas, extra, snr_db=float(rng.uniform(5.0, 20.0)))
                wav = apply_thinksmart_agc_chain(canvas, include_backend_agc=(rng.random() < 0.85))
                feats = extract_fbank_batch(wav, cmn_window=0)
                if rng.random() < 0.50:
                    feats = spec_augment(feats, rng)
                sf_i = max(0, (start_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT)
                ef_i = min(CLIP_FRAMES - 1, max(sf_i + 35, (end_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT))
                return torch.from_numpy(feats), 1, int(sf_i), int(ef_i), 1.6

            raw = self._pick(self.pos_wavs, rng)
            pos = normalize_rms(speed_perturb(raw, float(rng.uniform(0.86, 1.16))), 0.10)
            canvas, start_s, end_s = self._place(pos, rng)
            ctx = float(rng.random())
            if ctx < 0.30 and start_s > 4800:
                bg = normalize_rms(self._pick(self.gen_neg_wavs, rng), float(rng.uniform(0.05, 0.11)))
                avail = start_s - int(rng.integers(1200, 3200))
                if avail > 2400:
                    seg = bg[-avail:] if bg.size > avail else bg
                    canvas[avail - seg.size : avail] += seg
            elif ctx < 0.60 and (CLIP_SAMPLES - end_s) > 4800:
                cmd = normalize_rms(self._pick(self.gen_neg_wavs, rng), float(rng.uniform(0.06, 0.12)))
                gap = int(rng.integers(800, 3600))
                avail = CLIP_SAMPLES - (end_s + gap)
                if avail > 2400:
                    seg = cmd[:avail]
                    canvas[end_s + gap : end_s + gap + seg.size] += seg
            wav = self._synth_channel(canvas, rng, is_pos=True)
            feats = extract_fbank_batch(wav, cmn_window=0)
            if rng.random() < 0.60:
                feats = spec_augment(feats, rng)
            sf_i = max(0, (start_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT)
            ef_i = min(CLIP_FRAMES - 1, max(sf_i + 35, (end_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT))
            return torch.from_numpy(feats), 1, int(sf_i), int(ef_i), 1.0

        if u < 0.64:
            # Hard negatives (confusable Mandarin words)
            raw = self._pick(self.hard_neg_wavs, rng)
            neg = normalize_rms(speed_perturb(raw, float(rng.uniform(0.88, 1.14))), 0.10)
            canvas, _, end_s = self._place(neg, rng)
            if rng.random() < 0.25 and (CLIP_SAMPLES - end_s) > 6400:
                extra = normalize_rms(self._pick(self.gen_neg_wavs, rng), 0.09)
                seg = extra[: CLIP_SAMPLES - end_s - 1600]
                canvas[end_s + 1600 : end_s + 1600 + seg.size] += seg
            wav = self._synth_channel(canvas, rng, is_pos=False)
            feats = extract_fbank_batch(wav, cmn_window=0)
            if rng.random() < 0.45:
                feats = spec_augment(feats, rng)
            return torch.from_numpy(feats), 0, 0, 0, 2.0

        if u < 0.80:
            # General Mandarin speech + real room neg
            if rng.random() < 0.45 and self.real_neg_train.size >= CLIP_SAMPLES:
                off = int(rng.integers(0, self.real_neg_train.size - CLIP_SAMPLES + 1))
                seg = self.real_neg_train[off : off + CLIP_SAMPLES].copy() * float(rng.uniform(0.4, 2.5))
                wav = apply_thinksmart_agc_chain(seg, include_backend_agc=(rng.random() < 0.85))
                feats = extract_fbank_batch(wav, cmn_window=0)
                if rng.random() < 0.35:
                    feats = spec_augment(feats, rng)
                return torch.from_numpy(feats), 0, 0, 0, 2.0

            raw = self._pick(self.gen_neg_wavs, rng)
            neg = speed_perturb(raw, float(rng.uniform(0.90, 1.12)))
            if neg.size >= CLIP_SAMPLES:
                off = int(rng.integers(0, neg.size - CLIP_SAMPLES + 1))
                canvas = neg[off : off + CLIP_SAMPLES].copy()
            else:
                canvas, _, _ = self._place(neg, rng)
            wav = self._synth_channel(canvas, rng, is_pos=False)
            feats = extract_fbank_batch(wav, cmn_window=0)
            if rng.random() < 0.45:
                feats = spec_augment(feats, rng)
            return torch.from_numpy(feats), 0, 0, 0, 1.1

        # 20% Dedicated quiet-floor / step-jump / ambient-noise negatives (weight 2.5!)
        n_blocks = int(math.ceil(CLIP_SAMPLES / BLOCK_SAMPLES))
        mode = float(rng.random())
        if mode < 0.65 and self.real_quiet_train_blocks:
            # Splice real ThinkSmart View quiet blocks across 0.7x .. 3.5x (directly spanning SoftFarFieldAGC 0.0008 step!)
            scale = float(rng.choice([0.8, 1.0, 1.4, 2.0, 2.6, 3.2]))
            wav = synthesize_quiet_stream(self.real_quiet_train_blocks, n_blocks, rng, scale=scale)[:CLIP_SAMPLES]
            # Optional faint rustle / click / hum burst in 35% of clips
            if rng.random() < 0.35:
                burst_pos = int(rng.integers(0, max(1, CLIP_SAMPLES - 3200)))
                burst_len = int(rng.integers(800, 3200))
                burst = colored_noise(rng, burst_len, str(rng.choice(["white", "pink", "brown"])))
                wav[burst_pos : burst_pos + burst_len] += burst * float(rng.uniform(0.0004, 0.003))
        elif mode < 0.85:
            wav = colored_noise(rng, CLIP_SAMPLES, str(rng.choice(["white", "pink", "brown"]))) * float(rng.uniform(0.0002, 0.05))
        else:
            wav = synthetic_music_interference(rng, CLIP_SAMPLES) * float(rng.uniform(0.0008, 0.12))

        wav = apply_thinksmart_agc_chain(wav, include_backend_agc=(rng.random() < 0.90))
        feats = extract_fbank_batch(wav, cmn_window=0)
        if rng.random() < 0.30:
            feats = spec_augment(feats, rng)
        return torch.from_numpy(feats), 0, 0, 0, 2.5


def main() -> None:
    torch.manual_seed(42)
    np.random.seed(42)
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"=== Step 4 Fine-Tuning MDTC v3 (`{WAKE_WORD}`) Quiet-Hardened from {V2_CKPT.name} ===")

    train_recs = [json.loads(l) for l in TRAIN_MANIFEST.read_text(encoding="utf-8").splitlines() if l.strip()]
    pos_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "pos"]
    hard_neg_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "hard_neg"]
    gen_neg_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "gen_neg"]

    eval_records = [json.loads(l) for l in EVAL_MANIFEST.read_text(encoding="utf-8").splitlines() if l.strip()]
    eval_wavs = {r["id"]: load_wav_16k(EVAL_DIR / r["path"]) for r in eval_records}

    real_pos_train = []
    real_train_raw_wavs: list[np.ndarray] = []
    for cid in REAL_TRAIN_IDS:
        w = load_wav_16k(REAL_DIR / "pos" / f"{cid}.wav")
        real_train_raw_wavs.append(w)
        s, e = detect_speech_span(w)
        real_pos_train.append((w, s, e, cid == "real_pos_015"))

    real_pos_val = {cid: load_wav_16k(REAL_DIR / "pos" / f"{cid}.wav") for cid in REAL_VAL_IDS}
    real_pos_all = {cid: load_wav_16k(REAL_DIR / "pos" / f"{cid}.wav") for cid in REAL_TRAIN_IDS + REAL_VAL_IDS}

    real_neg_full = load_wav_16k(REAL_DIR / "neg" / "real_neg_room.wav")
    real_neg_train = real_neg_full[: int(25.0 * SAMPLE_RATE)]
    real_neg_val = real_neg_full[int(25.0 * SAMPLE_RATE) :]

    # Strictly separate train vs val quiet blocks!
    real_quiet_train_blocks = extract_quiet_blocks(real_train_raw_wavs + [real_neg_train])
    real_quiet_val_blocks = extract_quiet_blocks(list(real_pos_val.values()) + [real_neg_val])
    print(f"Extracted quiet blocks: train={len(real_quiet_train_blocks)}, val={len(real_quiet_val_blocks)}")

    val_rng = np.random.default_rng(2026)
    val_quiet_1x = synthesize_quiet_stream(real_quiet_val_blocks, 1800, val_rng, scale=1.0)  # 3 min
    val_quiet_2x = synthesize_quiet_stream(real_quiet_val_blocks, 1800, val_rng, scale=2.0)  # 3 min (hits SoftFarFieldAGC 0.0008!)
    val_quiet_3x = synthesize_quiet_stream(real_quiet_val_blocks, 1800, val_rng, scale=3.0)  # 3 min

    def eval_quiet_stress(m: StreamingMDTC) -> tuple[float, float, float]:
        m.eval()
        return (
            round(score_clip_streaming(m, val_quiet_1x, device), 4),
            round(score_clip_streaming(m, val_quiet_2x, device), 4),
            round(score_clip_streaming(m, val_quiet_3x, device), 4),
        )

    model = StreamingMDTC(in_dim=FBANK_N_MELS, hidden_dim=96).to(device)
    ckpt = torch.load(V2_CKPT, map_location=device, weights_only=True)
    model.load_state_dict(ckpt["state_dict"])

    s0, r0, n0 = eval_all(model, eval_records, eval_wavs, real_pos_val, real_neg_val, device)
    q0 = eval_quiet_stress(model)
    sum0 = summarize_at_threshold(s0, 0.55)
    print(
        f"Before FT (v2 @0.55): SynthVal Rec={sum0['pos_hits']}/{sum0['pos_total']} FA={sum0['neg_hits']}/{sum0['neg_total']} | "
        f"RealVal={sum(v>=0.55 for v in r0.values())}/{len(real_pos_val)} RealNegVal={n0:.3f} | "
        f"QuietVal3m (1x/2x/3x)={q0}"
    )

    ds = QuietHardenedFineTuneDataset(
        pos_wavs, hard_neg_wavs, gen_neg_wavs, real_pos_train, real_neg_train, real_quiet_train_blocks, samples_per_epoch=2400
    )
    loader = DataLoader(ds, batch_size=48, shuffle=True, num_workers=0, drop_last=True)
    opt = torch.optim.AdamW(model.parameters(), lr=2.5e-4, weight_decay=1e-4)
    epochs = 8
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs, eta_min=2.5e-5)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    best_path = OUT_DIR / "best_v3.pt"
    best_obj = -1e9

    for ep in range(1, epochs + 1):
        t0 = time.perf_counter()
        ds.set_epoch(ep)
        model.train()
        tot_loss, nb = 0.0, 0
        for fb, lb, sf_b, ef_b, wb in loader:
            opt.zero_grad(set_to_none=True)
            logits, _ = model.forward_logits(fb.to(device))
            loss = compute_kws_loss(logits, lb.to(device), sf_b.to(device), ef_b.to(device), wb.to(device))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()
            tot_loss += float(loss.item())
            nb += 1
        sched.step()
        avg_loss = tot_loss / max(1, nb)

        if ep in (2, 4, 6, 8):
            sc, r_sc, r_neg = eval_all(model, eval_records, eval_wavs, real_pos_val, real_neg_val, device)
            q_sc = eval_quiet_stress(model)
            s = summarize_at_threshold(sc, 0.55)
            rh = sum(v >= 0.55 for v in r_sc.values())
            q_max = max(q_sc)
            print(
                f"FT Ep {ep:02d}/{epochs} | loss={avg_loss:.4f} ({time.perf_counter()-t0:.1f}s) | "
                f"SynthVal@0.55: Rec={s['pos_hits']}/{s['pos_total']} ({s['pos_recall']*100:.1f}%) FA={s['neg_hits']}/{s['neg_total']} | "
                f"RealVal={rh}/{len(real_pos_val)} negVal={r_neg:.3f} | QuietVal3m(1x/2x/3x)={q_sc}"
            )
            quiet_pen = 2.0 * q_max + (2.0 if q_max >= 0.30 else 0.0)
            neg_pen = 1.0 if r_neg >= 0.40 else 0.0
            obj = 0.5 * s["pos_recall"] + 0.5 * (rh / len(real_pos_val)) - 3.5 * s["neg_far_clip"] - quiet_pen - neg_pen - 0.3 * r_neg
            if obj > best_obj:
                best_obj = obj
                torch.save({"epoch": ep, "state_dict": model.state_dict()}, best_path)
        else:
            print(f"FT Ep {ep:02d}/{epochs} | loss={avg_loss:.4f} ({time.perf_counter()-t0:.1f}s)")

    best_ckpt = torch.load(best_path, map_location=device, weights_only=True)
    model.load_state_dict(best_ckpt["state_dict"])
    sc, r_val, r_neg_val = eval_all(model, eval_records, eval_wavs, real_pos_val, real_neg_val, device)
    _, r_all, r_neg_all = eval_all(model, eval_records[:1], eval_wavs, real_pos_all, real_neg_full, device)
    q_final = eval_quiet_stress(model)

    print(f"\n=== Final Step 4 v3 VALIDATION Summary (mdtc_v3_quiet, best ep={best_ckpt['epoch']} — NOT blind test) ===")
    print(f"QuietVal 3-min stress (raw neural output, NO energy gate): 1x={q_final[0]:.4f}, 2x={q_final[1]:.4f}, 3x={q_final[2]:.4f}")
    sweep = []
    for thr in (0.45, 0.55, 0.65, 0.75):
        s = summarize_at_threshold(sc, thr)
        c = s["by_cat"]
        rh = sum(v >= thr for v in r_val.values())
        print(
            f"  thr={thr:.2f}: SynthVal={s['pos_hits']}/{s['pos_total']} ({s['pos_recall']*100:.1f}%) "
            f"FA={s['neg_hits']}/{s['neg_total']} [hard={c.get('neg_hard')}, gen={c.get('neg_general')}, noise={c.get('neg_noise')}] | "
            f"RealVal={rh}/{len(real_pos_val)} RealNegVal={r_neg_val:.3f}"
        )
        sweep.append({**s, "real_val_hits": rh, "real_val_total": len(real_pos_val), "real_val_neg_peak": r_neg_val})

    print(f"RealVal scores: {r_val}")
    print(f"RealNegVal 15s peak={r_neg_val:.3f} | Full 40s peak={r_neg_all:.3f}")

    out_onnx = OUT_DIR / "kws_mdtc_xiaomiao_v3.onnx"
    export_v2_onnx(model, out_onnx, real_pos_val["real_pos_012"])

    (OUT_DIR / "eval_v3_quiet_report.json").write_text(
        json.dumps(
            {
                "is_blind_test": False,
                "selection_role": "checkpoint_selection_validation",
                "quiet_val_3m_raw": {"1x": q_final[0], "2x": q_final[1], "3x": q_final[2]},
                "real_val": r_val,
                "real_neg_val_peak": r_neg_val,
                "real_neg_full_peak": r_neg_all,
                "real_all": r_all,
                "sweep": sweep,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
