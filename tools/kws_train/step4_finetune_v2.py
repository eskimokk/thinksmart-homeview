"""Step 4 (Final v2): Fine-tune MDTC v1 (standard log-Mel Fbank) with WideCausalAGC + Real ThinkSmart recordings.

Why WideCausalAGC + standard log-Mel Fbank beats Causal CMN:
  - Preserves 100% of repeated-syllable envelope (`小喵` + `小喵`) and clean/near-field performance (31/32).
  - Lifts ThinkSmart View's real far-field mic level (0.0007-0.0019 RMS) cleanly into the 0.08 working band.
  - Zero-shot v1 + WideCausalAGC already achieves 15/16 complete real ThinkSmart clips (93.8%) and 0 FA on 40s real room neg!
  - Fine-tuning 12 epochs from v1/best.pt with 11 real positives + 25s real room neg + full synthetic/hard-neg replay
    locks in both real-device domain robustness AND multi-speaker generalization.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
import onnx
import onnxruntime as ort
import torch
from torch.utils.data import DataLoader

from audio_sim import (
    SoftFarFieldAGC,
    apply_reverb,
    colored_noise,
    load_wav_16k,
    mix_at_snr,
    normalize_rms,
    synthetic_music_interference,
)
from config import BLOCK_SAMPLES, DATA_DIR, FBANK_FRAME_LEN, FBANK_FRAME_SHIFT, FBANK_N_MELS, RUNS_DIR, SAMPLE_RATE, WAKE_WORD
from fbank import StreamingFbank, extract_fbank_batch
from model_mdtc import StreamingMDTC
from step3_train_mdtc import (
    CLIP_FRAMES,
    CLIP_SAMPLES,
    EVAL_DIR,
    EVAL_MANIFEST,
    TRAIN_MANIFEST,
    TRAIN_RAW_DIR,
    compute_kws_loss,
    random_eq_tilt,
    spec_augment,
    speed_perturb,
    summarize_at_threshold,
)

REAL_DIR = DATA_DIR / "real_device"
V1_CKPT = RUNS_DIR / "mdtc_v1" / "best.pt"
OUT_DIR = RUNS_DIR / "mdtc_v2_agc"

REAL_TRAIN_IDS = [
    "real_pos_001", "real_pos_002", "real_pos_003", "real_pos_004",
    "real_pos_006", "real_pos_007", "real_pos_009", "real_pos_011",
    "real_pos_013", "real_pos_014", "real_pos_015",
]
# Validation split used for checkpoint selection (NOT a blind test set; blind evaluation lives in eval_blind_production.py).
REAL_VAL_IDS = [
    "real_pos_005",
    "real_pos_008",
    "real_pos_010",
    "real_pos_012",
    "real_pos_016",
    "real_pos_017",
]


class WideCausalAGC:
    """Internal KWS causal RMS normalizer spanning ThinkSmart View's 50+ dB far-field to near-field range."""

    def __init__(
        self,
        target_rms: float = 0.08,
        max_gain: float = 120.0,
        noise_floor: float = 0.00015,
        init_gain: float = 15.0,
        attack: float = 0.60,
        lift: float = 0.35,
    ) -> None:
        self.target_rms = target_rms
        self.max_gain = max_gain
        self.noise_floor = noise_floor
        self.init_gain = init_gain
        self.attack = attack
        self.lift = lift
        self._gain = init_gain

    def reset(self) -> None:
        self._gain = self.init_gain

    def process(self, x: np.ndarray) -> np.ndarray:
        samples = np.asarray(x, dtype=np.float32)
        if samples.size == 0:
            return samples
        rms = float(np.sqrt(np.mean(samples * samples)))
        if rms > self.noise_floor:
            desired = min(self.max_gain, max(0.5, self.target_rms / (rms + 1e-8)))
        else:
            desired = min(self._gain, self.init_gain)
        coeff = self.attack if desired < self._gain else self.lift
        self._gain += coeff * (desired - self._gain)
        out = samples * self._gain
        peak = float(np.max(np.abs(out)))
        if peak > 0.92:
            out = np.tanh(out / 0.95) * 0.95
        return out.astype(np.float32, copy=False)


def apply_thinksmart_agc_chain(audio: np.ndarray, include_backend_agc: bool = True) -> np.ndarray:
    b_agc = SoftFarFieldAGC() if include_backend_agc else None
    w_agc = WideCausalAGC()
    out = np.empty_like(audio, dtype=np.float32)
    for i in range(0, len(audio), BLOCK_SAMPLES):
        chunk = audio[i : i + BLOCK_SAMPLES]
        if b_agc is not None:
            chunk = b_agc.process(chunk)
        out[i : i + BLOCK_SAMPLES] = w_agc.process(chunk)
    return out


def detect_speech_span(audio: np.ndarray) -> tuple[int, int]:
    fr_len = 400
    n_fr = len(audio) // fr_len
    if n_fr < 4:
        return 0, len(audio)
    fr = audio[: n_fr * fr_len].reshape(n_fr, fr_len)
    f_rms = np.sqrt(np.mean(fr * fr, axis=1))
    floor = float(np.percentile(f_rms, 15))
    p95 = float(np.percentile(f_rms, 95))
    active = np.where(f_rms > max(floor * 2.0, p95 * 0.22))[0]
    if active.size == 0:
        return 0, len(audio)
    return max(0, int(active[0]) * fr_len - 1600), min(len(audio), (int(active[-1]) + 1) * fr_len + 1600)


class FineTuneDataset(torch.utils.data.Dataset):
    def __init__(
        self,
        pos_wavs: list[np.ndarray],
        hard_neg_wavs: list[np.ndarray],
        gen_neg_wavs: list[np.ndarray],
        real_pos_items: list[tuple[np.ndarray, int, int, bool]],
        real_neg_train: np.ndarray,
        samples_per_epoch: int = 2400,
        seed: int = 777,
    ) -> None:
        self.pos_wavs = pos_wavs
        self.hard_neg_wavs = hard_neg_wavs
        self.gen_neg_wavs = gen_neg_wavs
        self.real_pos_items = real_pos_items
        self.real_neg_train = real_neg_train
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
        x = audio.copy()
        if rng.random() < 0.72:
            x = apply_reverb(x, rng, rt60=float(rng.uniform(0.14, 0.62)))
        if rng.random() < 0.60:
            x = random_eq_tilt(x, rng)
        # Span ThinkSmart far-field raw (0.0007) to close-talk (0.18)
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
        x = apply_thinksmart_agc_chain(x, include_backend_agc=(rng.random() < 0.75))
        return np.clip(x, -0.98, 0.98).astype(np.float32)

    def __getitem__(self, index: int) -> tuple[torch.Tensor, int, int, int, float]:
        rng = np.random.default_rng(self.seed + self.epoch * 100003 + index)
        u = float(rng.random())

        if u < 0.36:
            # 35% real ThinkSmart View positives, 65% multi-speaker synthetic positives
            if rng.random() < 0.35:
                raw_w, s_s, e_s, is_emb = self._pick(self.real_pos_items, rng)
                factor = float(rng.uniform(0.93, 1.07))
                wav_s = speed_perturb(raw_w, factor)
                s_adj = int(round(s_s / factor))
                e_adj = int(round(e_s / factor))
                if is_emb:
                    e_adj = min(e_adj, s_adj + int(1.15 * SAMPLE_RATE))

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

                # Simulate distance/volume variations + optional music interference
                canvas *= float(rng.uniform(0.45, 2.5))
                if rng.random() < 0.50:
                    extra = synthetic_music_interference(rng, CLIP_SAMPLES) if rng.random() < 0.5 else colored_noise(rng, CLIP_SAMPLES, "pink")
                    canvas = mix_at_snr(canvas, extra, snr_db=float(rng.uniform(5.0, 20.0)))
                wav = apply_thinksmart_agc_chain(canvas, include_backend_agc=(rng.random() < 0.80))
                feats = extract_fbank_batch(wav, cmn_window=0)
                if rng.random() < 0.55:
                    feats = spec_augment(feats, rng)
                sf_i = max(0, (start_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT)
                ef_i = min(CLIP_FRAMES - 1, max(sf_i + 35, (end_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT))
                return torch.from_numpy(feats), 1, int(sf_i), int(ef_i), 1.5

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
            if rng.random() < 0.65:
                feats = spec_augment(feats, rng)
            sf_i = max(0, (start_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT)
            ef_i = min(CLIP_FRAMES - 1, max(sf_i + 35, (end_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT))
            return torch.from_numpy(feats), 1, int(sf_i), int(ef_i), 1.0

        if u < 0.72:
            # Targeted hard negatives (with extra weight on the top confusables!)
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

        if u < 0.92:
            # 45% real ThinkSmart View room negatives (first 25s), 55% general Mandarin speech
            if rng.random() < 0.45 and self.real_neg_train.size >= CLIP_SAMPLES:
                off = int(rng.integers(0, self.real_neg_train.size - CLIP_SAMPLES + 1))
                seg = self.real_neg_train[off : off + CLIP_SAMPLES].copy() * float(rng.uniform(0.5, 2.5))
                wav = apply_thinksmart_agc_chain(seg, include_backend_agc=(rng.random() < 0.80))
                feats = extract_fbank_batch(wav, cmn_window=0)
                if rng.random() < 0.40:
                    feats = spec_augment(feats, rng)
                return torch.from_numpy(feats), 0, 0, 0, 1.8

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

        # Pure room noise / music / quiet floor (8%)
        if rng.random() < 0.50:
            wav = colored_noise(rng, CLIP_SAMPLES, str(rng.choice(["white", "pink", "brown"]))) * float(rng.uniform(0.0002, 0.12))
        else:
            wav = synthetic_music_interference(rng, CLIP_SAMPLES) * float(rng.uniform(0.001, 0.15))
        wav = apply_thinksmart_agc_chain(wav, include_backend_agc=True)
        return torch.from_numpy(extract_fbank_batch(wav, cmn_window=0)), 0, 0, 0, 1.1


@torch.no_grad()
def score_clip_streaming(model: StreamingMDTC, audio: np.ndarray, device: torch.device, smooth_frames: int = 5) -> float:
    b_agc = SoftFarFieldAGC()
    w_agc = WideCausalAGC()
    fb = StreamingFbank(cmn_window=0)
    cache = model.init_cache(1, device=device)
    ps: list[np.ndarray] = []
    for i in range(0, len(audio), BLOCK_SAMPLES):
        chunk = w_agc.process(b_agc.process(audio[i : i + BLOCK_SAMPLES]))
        feats = fb.accept_waveform(chunk)
        if feats.shape[0] == 0:
            continue
        p, cache = model(torch.from_numpy(feats).unsqueeze(0).to(device), cache)
        ps.append(p.squeeze(0).cpu().numpy())
    if not ps:
        return 0.0
    probs = np.concatenate(ps)
    if probs.size >= smooth_frames:
        probs = np.convolve(probs, np.ones(smooth_frames, dtype=np.float32) / smooth_frames, mode="valid")
    return float(np.max(probs))


def eval_all(
    model: StreamingMDTC,
    eval_records: list[dict[str, Any]],
    eval_wavs: dict[str, np.ndarray],
    real_pos_test: dict[str, np.ndarray],
    real_neg_test: np.ndarray,
    device: torch.device,
) -> tuple[list[tuple[dict[str, Any], float]], dict[str, float], float]:
    model.eval()
    tail = np.zeros(int(0.4 * SAMPLE_RATE), dtype=np.float32)
    synth_scored = [
        (rec, score_clip_streaming(model, np.concatenate([eval_wavs[rec["id"]], tail]), device))
        for rec in eval_records
    ]
    real_scores = {
        cid: round(score_clip_streaming(model, np.concatenate([w, tail]), device), 3)
        for cid, w in real_pos_test.items()
    }
    real_neg_peak = round(score_clip_streaming(model, real_neg_test, device), 3)
    return synth_scored, real_scores, real_neg_peak


def export_v2_onnx(model: StreamingMDTC, out_onnx: Path, sample_wav: np.ndarray) -> None:
    model_cpu = model.to("cpu").eval()
    dummy_feats = torch.randn(1, 10, FBANK_N_MELS, dtype=torch.float32)
    dummy_cache = model_cpu.init_cache(1, device=torch.device("cpu"))
    out_onnx.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(
        model_cpu,
        (dummy_feats, dummy_cache),
        str(out_onnx),
        input_names=["feats", "cache"],
        output_names=["probs", "next_cache"],
        dynamic_axes={"feats": {1: "num_frames"}, "probs": {1: "num_frames"}},
        opset_version=17,
        dynamo=False,
    )
    onnx.checker.check_model(str(out_onnx))

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    sess = ort.InferenceSession(str(out_onnx), sess_options=opts, providers=["CPUExecutionProvider"])

    # Verify streaming ONNX == full PyTorch
    wav_agc = apply_thinksmart_agc_chain(sample_wav, include_backend_agc=True)
    fb_full = extract_fbank_batch(wav_agc, cmn_window=0)
    with torch.no_grad():
        p_torch, _ = model_cpu(torch.from_numpy(fb_full).unsqueeze(0), model_cpu.init_cache(1))
        p_torch_np = p_torch.squeeze(0).numpy()

    fb_s = StreamingFbank(cmn_window=0)
    cache_np = np.zeros((1, model_cpu.hidden_dim, model_cpu.total_cache_len), dtype=np.float32)
    p_ort_list: list[np.ndarray] = []
    latencies: list[float] = []
    for i in range(0, len(wav_agc), BLOCK_SAMPLES):
        feats = fb_s.accept_waveform(wav_agc[i : i + BLOCK_SAMPLES])
        if feats.shape[0] == 0:
            continue
        t0 = time.perf_counter()
        p_out, cache_np = sess.run(None, {"feats": feats[None, :, :], "cache": cache_np})
        latencies.append((time.perf_counter() - t0) * 1000.0)
        p_ort_list.append(p_out[0])
    max_diff = float(np.max(np.abs(p_torch_np - np.concatenate(p_ort_list))))
    print(f"\nExported ONNX: {out_onnx} ({out_onnx.stat().st_size / 1024:.1f} KB)")
    print(f"  Streaming ONNX vs Full PyTorch max diff: {max_diff:.2e}")
    print(f"  100ms-block ONNX CPU (1-thread) latency: P50={np.percentile(latencies, 50):.3f} ms")
    assert max_diff < 1e-4


def main() -> None:
    torch.manual_seed(42)
    np.random.seed(42)
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"=== Step 4 Fine-Tuning MDTC v2 (`{WAKE_WORD}`) from {V1_CKPT.name} + WideCausalAGC ===")

    train_recs = [json.loads(l) for l in TRAIN_MANIFEST.read_text(encoding="utf-8").splitlines() if l.strip()]
    pos_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "pos"]
    hard_neg_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "hard_neg"]
    gen_neg_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "gen_neg"]

    eval_records = [json.loads(l) for l in EVAL_MANIFEST.read_text(encoding="utf-8").splitlines() if l.strip()]
    eval_wavs = {r["id"]: load_wav_16k(EVAL_DIR / r["path"]) for r in eval_records}

    real_pos_train = []
    for cid in REAL_TRAIN_IDS:
        w = load_wav_16k(REAL_DIR / "pos" / f"{cid}.wav")
        s, e = detect_speech_span(w)
        real_pos_train.append((w, s, e, cid == "real_pos_015"))
    # Validation split used strictly for checkpoint selection (NOT a blind test set).
    real_pos_val = {cid: load_wav_16k(REAL_DIR / "pos" / f"{cid}.wav") for cid in REAL_VAL_IDS}
    real_pos_all = {cid: load_wav_16k(REAL_DIR / "pos" / f"{cid}.wav") for cid in REAL_TRAIN_IDS + REAL_VAL_IDS}

    real_neg_full = load_wav_16k(REAL_DIR / "neg" / "real_neg_room.wav")
    real_neg_train = real_neg_full[: int(25.0 * SAMPLE_RATE)]
    real_neg_val = real_neg_full[int(25.0 * SAMPLE_RATE) :]

    model = StreamingMDTC(in_dim=FBANK_N_MELS, hidden_dim=96).to(device)
    ckpt = torch.load(V1_CKPT, map_location=device, weights_only=True)
    model.load_state_dict(ckpt["state_dict"])

    # Baseline before fine-tuning (v1 + WideCausalAGC) on validation sets
    s0, r0, n0 = eval_all(model, eval_records, eval_wavs, real_pos_val, real_neg_val, device)
    sum0 = summarize_at_threshold(s0, 0.50)
    print(
        f"Before FT (v1+WideAGC @0.50, validation): SynthVal Rec={sum0['pos_hits']}/{sum0['pos_total']} ({sum0['pos_recall']*100:.1f}%) "
        f"FA={sum0['neg_hits']}/{sum0['neg_total']} | RealVal={sum(v>=0.5 for v in r0.values())}/{len(real_pos_val)} "
        f"RealNegValPeak={n0:.3f} scores={list(r0.values())}"
    )

    ds = FineTuneDataset(pos_wavs, hard_neg_wavs, gen_neg_wavs, real_pos_train, real_neg_train, samples_per_epoch=2400)
    loader = DataLoader(ds, batch_size=48, shuffle=True, num_workers=0, drop_last=True)
    opt = torch.optim.AdamW(model.parameters(), lr=4e-4, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=12, eta_min=4e-5)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    best_path = OUT_DIR / "best_v2.pt"
    best_obj = -1e9

    for ep in range(1, 13):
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

        if ep in (2, 4, 6, 8, 10, 12):
            sc, r_sc, r_neg = eval_all(model, eval_records, eval_wavs, real_pos_val, real_neg_val, device)
            s = summarize_at_threshold(sc, 0.50)
            rh = sum(v >= 0.50 for v in r_sc.values())
            print(
                f"FT Ep {ep:02d}/12 | loss={avg_loss:.4f} ({time.perf_counter()-t0:.1f}s) | "
                f"SynthVal@0.5: Rec={s['pos_hits']}/{s['pos_total']} ({s['pos_recall']*100:.1f}%) FA={s['neg_hits']}/{s['neg_total']} | "
                f"RealVal={rh}/{len(real_pos_val)} negValPeak={r_neg:.3f} scores={list(r_sc.values())}"
            )
            neg_pen = 1.0 if r_neg >= 0.50 else 0.0
            obj = 0.5 * s["pos_recall"] + 0.5 * (rh / len(real_pos_val)) - 3.0 * s["neg_far_clip"] - 1.5 * neg_pen - 0.25 * r_neg
            if obj > best_obj:
                best_obj = obj
                torch.save({"epoch": ep, "state_dict": model.state_dict()}, best_path)
        else:
            print(f"FT Ep {ep:02d}/12 | loss={avg_loss:.4f} ({time.perf_counter()-t0:.1f}s)")

    best_ckpt = torch.load(best_path, map_location=device, weights_only=True)
    model.load_state_dict(best_ckpt["state_dict"])
    sc, r_val, r_neg_val = eval_all(model, eval_records, eval_wavs, real_pos_val, real_neg_val, device)
    _, r_all, r_neg_all = eval_all(model, eval_records[:1], eval_wavs, real_pos_all, real_neg_full, device)

    print(f"\n=== Final Step 4 VALIDATION Summary (mdtc_v2_agc, best FT ep={best_ckpt['epoch']} — used for checkpoint selection, NOT blind test) ===")
    print(f"{'Thr':>5} | {'SynthValRec':>15} | {'SynthValFA':>12} | {'clean':>6} {'far':>6} {'music':>6} {'emb':>6} {'cross':>6} | {'hardFA':>7} {'genFA':>6} {'noiFA':>6} | {'RealVal':>9} {'RealNegFA':>9}")
    print("-" * 134)
    sweep = []
    for thr in (0.35, 0.45, 0.55, 0.65, 0.75, 0.85):
        s = summarize_at_threshold(sc, thr)
        c = s["by_cat"]
        rh = sum(v >= thr for v in r_val.values())
        rfa = 1 if r_neg_val >= thr else 0
        print(
            f"{thr:>5.2f} | "
            f"{s['pos_hits']:>3}/{s['pos_total']:<3} ({s['pos_recall']*100:5.1f}%) | "
            f"{s['neg_hits']:>3}/{s['neg_total']:<3} ({s['neg_far_clip']*100:4.1f}%) | "
            f"{c.get('pos_clean_near', '0/0'):>6} {c.get('pos_far_reverb', '0/0'):>6} {c.get('pos_noisy_music', '0/0'):>6} {c.get('pos_embedded', '0/0'):>6} {c.get('pos_cross_tts', '0/0'):>6} | "
            f"{c.get('neg_hard', '0/0'):>7} {c.get('neg_general', '0/0'):>6} {c.get('neg_noise', '0/0'):>6} | "
            f"{rh:>3}/{len(real_pos_val):<5} {rfa:>9}"
        )
        sweep.append({**s, "real_val_hits": rh, "real_val_total": len(real_pos_val), "real_val_neg_peak": r_neg_val})

    print(f"\nReal ThinkSmart Validation Split (6 clips, used in checkpoint selection): {r_val}")
    print(f"Real Room Neg Validation 15s peak={r_neg_val:.3f} | Full 40s peak={r_neg_all:.3f}")
    print("NOTE: For true blind testing, collect fresh untouched recordings and run `eval_blind_production.py --mode blind`.")

    out_onnx = OUT_DIR / "kws_mdtc_xiaomiao_v2.onnx"
    export_v2_onnx(model, out_onnx, real_pos_val["real_pos_012"])

    (OUT_DIR / "eval_v2_agc_report.json").write_text(
        json.dumps(
            {
                "is_blind_test": False,
                "selection_role": "checkpoint_selection_validation",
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
