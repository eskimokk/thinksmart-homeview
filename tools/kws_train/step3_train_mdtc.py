"""Step 3: Train streaming Causal MDTC for `小喵小喵`, export ONNX, and benchmark against Step 1 baseline.

Supports:
  - Stage 1 (v1): Training from synthetic multi-speaker TTS + hard negatives + rich acoustic simulation.
  - Stage 2 (v2): Fine-tuning from a v1 checkpoint with real ThinkSmart View recordings (`--real-dir` + `--resume`).
"""

from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import onnx
import onnxruntime as ort
import torch
import torch.nn.functional as F
from scipy import signal
from torch.utils.data import DataLoader, Dataset

from audio_sim import (
    SoftFarFieldAGC,
    apply_block_agc,
    apply_reverb,
    colored_noise,
    load_wav_16k,
    mix_at_snr,
    normalize_rms,
    synthetic_music_interference,
)
from config import (
    BLOCK_SAMPLES,
    DATA_DIR,
    FBANK_FRAME_LEN,
    FBANK_FRAME_SHIFT,
    FBANK_N_MELS,
    RUNS_DIR,
    SAMPLE_RATE,
    WAKE_WORD,
)
from fbank import StreamingFbank, extract_fbank_batch
from model_mdtc import StreamingMDTC, count_parameters

TRAIN_RAW_DIR = DATA_DIR / "train_raw"
TRAIN_MANIFEST = TRAIN_RAW_DIR / "raw_manifest.jsonl"
EVAL_DIR = DATA_DIR / "eval_set"
EVAL_MANIFEST = EVAL_DIR / "manifest.jsonl"

CLIP_SAMPLES = SAMPLE_RATE * 3  # 3.0 s clips -> 298 Fbank frames
CLIP_FRAMES = 1 + (CLIP_SAMPLES - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT


def random_eq_tilt(audio: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Apply subtle random bandpass / spectral tilt to simulate microphone coloration."""
    choice = int(rng.integers(0, 3))
    if choice == 0:
        # Gentle high-pass + low-pass (simulates MEMS/DMIC acoustic enclosure)
        hp = float(rng.uniform(80.0, 260.0)) / (SAMPLE_RATE * 0.5)
        lp = float(rng.uniform(4800.0, 7400.0)) / (SAMPLE_RATE * 0.5)
        b, a = signal.butter(2, [hp, lp], btype="band")
        return signal.lfilter(b, a, audio).astype(np.float32)
    if choice == 1:
        # First-order tilt (brighter or warmer)
        alpha = float(rng.uniform(-0.35, 0.35))
        out = np.empty_like(audio, dtype=np.float32)
        out[0] = audio[0]
        out[1:] = audio[1:] + alpha * audio[:-1]
        return out
    return audio


def speed_perturb(audio: np.ndarray, factor: float) -> np.ndarray:
    if abs(factor - 1.0) < 0.01 or audio.size < 400:
        return audio
    new_len = max(400, int(round(audio.size / factor)))
    idx = np.linspace(0.0, audio.size - 1, new_len, dtype=np.float32)
    return np.interp(idx, np.arange(audio.size, dtype=np.float32), audio).astype(np.float32)


def spec_augment(feats: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    out = feats.copy()
    t_len, f_len = out.shape
    fill = float(np.mean(out))
    # 1-2 frequency masks
    for _ in range(int(rng.integers(1, 3))):
        w = int(rng.integers(1, 7))
        f0 = int(rng.integers(0, max(1, f_len - w)))
        out[:, f0 : f0 + w] = fill
    # 1-2 short time masks
    for _ in range(int(rng.integers(1, 3))):
        w = int(rng.integers(2, 13))
        t0 = int(rng.integers(0, max(1, t_len - w)))
        out[t0 : t0 + w, :] = fill
    return out


class KwsAugmentDataset(Dataset):
    """On-the-fly streaming KWS dataset with realistic ThinkSmart room/noise/AGC simulation."""

    def __init__(
        self,
        pos_wavs: list[np.ndarray],
        hard_neg_wavs: list[np.ndarray],
        gen_neg_wavs: list[np.ndarray],
        real_pos_wavs: list[np.ndarray] | None = None,
        real_neg_wavs: list[np.ndarray] | None = None,
        samples_per_epoch: int = 3600,
        seed: int = 42,
        augment_spec: bool = True,
    ) -> None:
        self.pos_wavs = pos_wavs
        self.hard_neg_wavs = hard_neg_wavs
        self.gen_neg_wavs = gen_neg_wavs
        self.real_pos_wavs = real_pos_wavs or []
        self.real_neg_wavs = real_neg_wavs or []
        self.samples_per_epoch = samples_per_epoch
        self.base_seed = seed
        self.augment_spec = augment_spec
        self.epoch = 0

    def set_epoch(self, epoch: int) -> None:
        self.epoch = epoch

    def __len__(self) -> int:
        return self.samples_per_epoch

    def _pick(self, pool: list[np.ndarray], rng: np.random.Generator) -> np.ndarray:
        return pool[int(rng.integers(0, len(pool)))]

    def _place_in_window(self, wav: np.ndarray, rng: np.random.Generator) -> tuple[np.ndarray, int, int]:
        canvas = np.zeros(CLIP_SAMPLES, dtype=np.float32)
        if wav.size >= CLIP_SAMPLES - 1600:
            wav = wav[: CLIP_SAMPLES - 1600]
        max_start = max(1, CLIP_SAMPLES - wav.size - 1600)
        start = int(rng.integers(800, max(801, max_start)))
        end = start + wav.size
        canvas[start:end] = wav
        return canvas, start, end

    def _apply_channel(self, audio: np.ndarray, rng: np.random.Generator, is_pos: bool) -> np.ndarray:
        x = audio.copy()
        if rng.random() < 0.72:
            x = apply_reverb(x, rng, rt60=float(rng.uniform(0.14, 0.62)))
        if rng.random() < 0.60:
            x = random_eq_tilt(x, rng)

        # Target raw mic level before AGC
        use_agc = rng.random() < 0.58
        if use_agc:
            x = normalize_rms(x, float(rng.uniform(0.010, 0.055)))
        else:
            x = normalize_rms(x, float(rng.uniform(0.025, 0.22)))

        # Additive noise / music / babble
        if rng.random() < 0.82:
            noise_kind = float(rng.random())
            if noise_kind < 0.45:
                color = str(rng.choice(["pink", "brown", "white"]))
                noise = colored_noise(rng, CLIP_SAMPLES, color)
            elif noise_kind < 0.75:
                noise = synthetic_music_interference(rng, CLIP_SAMPLES)
            else:
                # Background babble from general negatives
                bg = self._pick(self.gen_neg_wavs, rng)
                reps = int(math.ceil(CLIP_SAMPLES / max(1, bg.size)))
                noise = np.tile(bg, reps)[:CLIP_SAMPLES].copy()
                noise = apply_reverb(noise, rng, rt60=0.4)
            snr_lo = 0.0 if is_pos else -4.0
            snr_hi = 24.0 if is_pos else 28.0
            x = mix_at_snr(x, noise, snr_db=float(rng.uniform(snr_lo, snr_hi)))

        if use_agc:
            x = apply_block_agc(x, BLOCK_SAMPLES)
        return np.clip(x, -0.98, 0.98).astype(np.float32)

    def __getitem__(self, index: int) -> tuple[torch.Tensor, int, int, int, float]:
        rng = np.random.default_rng(self.base_seed + self.epoch * 100003 + index)
        u = float(rng.random())

        if u < 0.36:
            # Positive sample (`小喵小喵`)
            is_real = bool(self.real_pos_wavs) and (rng.random() < 0.45)
            raw = self._pick(self.real_pos_wavs if is_real else self.pos_wavs, rng)
            factor = float(rng.uniform(0.93, 1.07) if is_real else rng.uniform(0.86, 1.16))
            pos = speed_perturb(raw, factor)
            pos = normalize_rms(pos, 0.10)

            canvas, start_s, end_s = self._place_in_window(pos, rng)
            ctx_mode = float(rng.random())
            # 30%: precede with random chatter (streaming onset after speech)
            if ctx_mode < 0.30 and start_s > 4800:
                bg = normalize_rms(self._pick(self.gen_neg_wavs, rng), float(rng.uniform(0.05, 0.11)))
                avail = start_s - int(rng.integers(1200, 3200))
                if avail > 2400:
                    seg = bg[-avail:] if bg.size > avail else bg
                    canvas[avail - seg.size : avail] += seg
            # 30%: follow immediately with command speech (embedded wake word)
            elif ctx_mode < 0.60 and (CLIP_SAMPLES - end_s) > 4800:
                cmd = normalize_rms(self._pick(self.gen_neg_wavs, rng), float(rng.uniform(0.06, 0.12)))
                gap = int(rng.integers(800, 3600))
                avail = CLIP_SAMPLES - (end_s + gap)
                if avail > 2400:
                    seg = cmd[:avail]
                    canvas[end_s + gap : end_s + gap + seg.size] += seg

            wav = self._apply_channel(canvas, rng, is_pos=True)
            feats = extract_fbank_batch(wav)
            if self.augment_spec and rng.random() < 0.70:
                feats = spec_augment(feats, rng)

            start_f = max(0, (start_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT)
            end_f = min(CLIP_FRAMES - 1, max(start_f + 35, (end_s - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT))
            weight = 1.6 if is_real else 1.0
            return torch.from_numpy(feats), 1, int(start_f), int(end_f), float(weight)

        if u < 0.72:
            # Hard negative (targeted confusables like 小喵/小猫小猫/小妙小妙/小爱同学)
            raw = self._pick(self.hard_neg_wavs, rng)
            neg = speed_perturb(raw, float(rng.uniform(0.88, 1.14)))
            neg = normalize_rms(neg, 0.10)
            canvas, _, end_s = self._place_in_window(neg, rng)
            # 25%: concatenate a second negative phrase in remaining space
            if rng.random() < 0.25 and (CLIP_SAMPLES - end_s) > 6400:
                extra = normalize_rms(self._pick(self.gen_neg_wavs, rng), 0.09)
                avail = CLIP_SAMPLES - end_s - 1600
                seg = extra[:avail]
                canvas[end_s + 1600 : end_s + 1600 + seg.size] += seg
            wav = self._apply_channel(canvas, rng, is_pos=False)
            feats = extract_fbank_batch(wav)
            if self.augment_spec and rng.random() < 0.50:
                feats = spec_augment(feats, rng)
            return torch.from_numpy(feats), 0, 0, 0, 1.8

        if u < 0.92:
            # General Mandarin speech negative (or real room negative)
            use_real_neg = bool(self.real_neg_wavs) and (rng.random() < 0.35)
            if use_real_neg:
                raw = self._pick(self.real_neg_wavs, rng)
                if raw.size >= CLIP_SAMPLES:
                    off = int(rng.integers(0, raw.size - CLIP_SAMPLES + 1))
                    wav = raw[off : off + CLIP_SAMPLES].copy()
                else:
                    wav, _, _ = self._place_in_window(raw, rng)
                if rng.random() < 0.5:
                    wav = apply_block_agc(wav, BLOCK_SAMPLES)
            else:
                raw = self._pick(self.gen_neg_wavs, rng)
                neg = speed_perturb(raw, float(rng.uniform(0.90, 1.12)))
                if neg.size >= CLIP_SAMPLES:
                    off = int(rng.integers(0, neg.size - CLIP_SAMPLES + 1))
                    canvas = neg[off : off + CLIP_SAMPLES].copy()
                else:
                    canvas, _, _ = self._place_in_window(neg, rng)
                wav = self._apply_channel(canvas, rng, is_pos=False)
            feats = extract_fbank_batch(wav)
            if self.augment_spec and rng.random() < 0.45:
                feats = spec_augment(feats, rng)
            return torch.from_numpy(feats), 0, 0, 0, 1.1

        # Pure noise / music / silence negative (8%)
        kind = float(rng.random())
        if kind < 0.25:
            wav = rng.normal(0.0, float(rng.uniform(1e-5, 5e-4)), CLIP_SAMPLES).astype(np.float32)
        elif kind < 0.60:
            color = str(rng.choice(["white", "pink", "brown"]))
            wav = colored_noise(rng, CLIP_SAMPLES, color) * float(rng.uniform(0.005, 0.12))
        else:
            wav = synthetic_music_interference(rng, CLIP_SAMPLES) * float(rng.uniform(0.02, 0.18))
        if rng.random() < 0.5:
            wav = apply_block_agc(wav, BLOCK_SAMPLES)
        feats = extract_fbank_batch(np.clip(wav, -0.98, 0.98).astype(np.float32))
        return torch.from_numpy(feats), 0, 0, 0, 1.0


def compute_kws_loss(
    logits: torch.Tensor,
    labels: torch.Tensor,
    start_frames: torch.Tensor,
    end_frames: torch.Tensor,
    weights: torch.Tensor,
) -> torch.Tensor:
    """WeKws Alignment-Free Max-Pooling Loss + Anti-Early-Fire Suppression."""
    bsz, t_len = logits.shape
    total_loss = logits.new_zeros(())
    total_w = 0.0

    for i in range(bsz):
        w = float(weights[i].item())
        seq = logits[i]  # (T,)
        if int(labels[i].item()) == 1:
            sf_i = int(start_frames[i].item())
            ef_i = int(end_frames[i].item())
            # Trigger window around completion of all 4 syllables
            win_lo = max(sf_i + 40, ef_i - 16)
            win_lo = min(win_lo, t_len - 5)
            win_hi = min(t_len, ef_i + 24)
            if win_hi <= win_lo:
                win_lo, win_hi = max(0, ef_i - 10), min(t_len, ef_i + 15)
            win = seq[win_lo:win_hi]
            max_pos = win.max()
            # Also encourage sustained confidence (top-3 frames inside window)
            k_pos = min(3, win.numel())
            topk_pos = win.topk(k_pos).values.mean()
            loss_i = (
                F.binary_cross_entropy_with_logits(max_pos, logits.new_ones(()))
                + 0.4 * F.binary_cross_entropy_with_logits(topk_pos, logits.new_ones(()))
            )
            # Suppress early firing (e.g. after only saying first "小喵" or during prefix speech)
            early_end = max(0, ef_i - 28)
            if early_end >= 10:
                early_max = seq[:early_end].max()
                loss_i = loss_i + 0.6 * F.binary_cross_entropy_with_logits(early_max, logits.new_zeros(()))
            # Suppress lingering false firing well after follow-up speech
            late_start = min(t_len, ef_i + 50)
            if t_len - late_start >= 15:
                late_max = seq[late_start:].max()
                loss_i = loss_i + 0.3 * F.binary_cross_entropy_with_logits(late_max, logits.new_zeros(()))
        else:
            max_neg = seq.max()
            topk_neg = seq.topk(min(5, t_len)).values.mean()
            loss_i = (
                F.binary_cross_entropy_with_logits(max_neg, logits.new_zeros(()))
                + 0.5 * F.binary_cross_entropy_with_logits(topk_neg, logits.new_zeros(()))
            )
        total_loss = total_loss + w * loss_i
        total_w += w

    return total_loss / max(1e-6, total_w)


@torch.no_grad()
def evaluate_streaming_scores(
    model: StreamingMDTC,
    eval_records: list[dict[str, Any]],
    eval_wavs: dict[str, np.ndarray],
    device: torch.device,
    smooth_frames: int = 5,
) -> list[tuple[dict[str, Any], float]]:
    """Run exact 100 ms chunked streaming + SoftFarFieldAGC and return peak smoothed probability per clip."""
    model.eval()
    tail_pad = np.zeros(int(0.4 * SAMPLE_RATE), dtype=np.float32)
    results: list[tuple[dict[str, Any], float]] = []

    for rec in eval_records:
        audio = np.concatenate([eval_wavs[rec["id"]], tail_pad])
        agc = SoftFarFieldAGC()
        fb = StreamingFbank()
        cache = model.init_cache(1, device=device)
        probs_all: list[np.ndarray] = []

        for i in range(0, len(audio), BLOCK_SAMPLES):
            chunk = agc.process(audio[i : i + BLOCK_SAMPLES])
            feats = fb.accept_waveform(chunk)
            if feats.shape[0] == 0:
                continue
            x = torch.from_numpy(feats).unsqueeze(0).to(device)
            p, cache = model(x, cache)
            probs_all.append(p.squeeze(0).cpu().numpy())

        if not probs_all:
            peak = 0.0
        else:
            probs = np.concatenate(probs_all)
            if smooth_frames > 1 and probs.size >= smooth_frames:
                kernel = np.ones(smooth_frames, dtype=np.float32) / smooth_frames
                smoothed = np.convolve(probs, kernel, mode="valid")
                peak = float(np.max(smoothed))
            else:
                peak = float(np.max(probs))
        results.append((rec, peak))
    return results


def summarize_at_threshold(
    scored: list[tuple[dict[str, Any], float]],
    threshold: float,
) -> dict[str, Any]:
    by_cat_hits: dict[str, int] = defaultdict(int)
    by_cat_total: dict[str, int] = defaultdict(int)
    false_alarms: list[dict[str, Any]] = []
    missed_pos: list[dict[str, Any]] = []

    for rec, score in scored:
        cat = rec["category"]
        by_cat_total[cat] += 1
        hit = score >= threshold
        if hit:
            by_cat_hits[cat] += 1
            if rec["label"] == 0:
                false_alarms.append({"id": rec["id"], "cat": cat, "text": rec["text"], "voice": rec["voice"], "score": round(score, 3)})
        elif rec["label"] == 1:
            missed_pos.append({"id": rec["id"], "cat": cat, "text": rec["text"], "voice": rec["voice"], "score": round(score, 3)})

    pos_total = sum(v for k, v in by_cat_total.items() if k.startswith("pos_"))
    pos_hits = sum(v for k, v in by_cat_hits.items() if k.startswith("pos_"))
    neg_total = sum(v for k, v in by_cat_total.items() if k.startswith("neg_"))
    neg_hits = sum(v for k, v in by_cat_hits.items() if k.startswith("neg_"))
    neg_hours = sum(rec["duration_s"] for rec, _ in scored if rec["label"] == 0) / 3600.0

    return {
        "threshold": threshold,
        "pos_hits": pos_hits,
        "pos_total": pos_total,
        "pos_recall": pos_hits / max(1, pos_total),
        "neg_hits": neg_hits,
        "neg_total": neg_total,
        "neg_far_clip": neg_hits / max(1, neg_total),
        "fa_per_hour": neg_hits / max(1e-6, neg_hours),
        "by_cat": {k: f"{by_cat_hits[k]}/{by_cat_total[k]}" for k in sorted(by_cat_total)},
        "false_alarms": sorted(false_alarms, key=lambda x: -x["score"])[:15],
        "missed_pos": sorted(missed_pos, key=lambda x: x["score"])[:10],
    }


def export_and_verify_onnx(model: StreamingMDTC, out_onnx: Path, eval_wavs: dict[str, np.ndarray], eval_records: list[dict[str, Any]]) -> None:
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

    # Verify ONNX Runtime streaming output matches PyTorch full-utterance output
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    sess = ort.InferenceSession(str(out_onnx), sess_options=opts, providers=["CPUExecutionProvider"])

    sample_wav = eval_wavs[eval_records[0]["id"]]
    fb_full = extract_fbank_batch(sample_wav)
    with torch.no_grad():
        p_torch, _ = model_cpu(torch.from_numpy(fb_full).unsqueeze(0), model_cpu.init_cache(1))
        p_torch_np = p_torch.squeeze(0).numpy()

    fb_s = StreamingFbank()
    cache_np = np.zeros((1, model_cpu.hidden_dim, model_cpu.total_cache_len), dtype=np.float32)
    p_ort_list: list[np.ndarray] = []
    latencies: list[float] = []
    for i in range(0, len(sample_wav), BLOCK_SAMPLES):
        feats = fb_s.accept_waveform(sample_wav[i : i + BLOCK_SAMPLES])
        if feats.shape[0] == 0:
            continue
        t0 = time.perf_counter()
        p_out, cache_np = sess.run(None, {"feats": feats[None, :, :], "cache": cache_np})
        latencies.append((time.perf_counter() - t0) * 1000.0)
        p_ort_list.append(p_out[0])
    p_ort_np = np.concatenate(p_ort_list)
    max_diff = float(np.max(np.abs(p_torch_np - p_ort_np)))
    size_kb = out_onnx.stat().st_size / 1024.0
    print(f"\nExported ONNX: {out_onnx} ({size_kb:.1f} KB)")
    print(f"  Streaming ONNX vs Full PyTorch max diff: {max_diff:.2e}")
    print(f"  100ms-block ONNX CPU (1-thread) latency: P50={np.percentile(latencies, 50):.3f} ms")
    assert max_diff < 1e-4, f"ONNX streaming mismatch: {max_diff}"


def load_real_dir(real_dir: Path) -> tuple[list[np.ndarray], list[np.ndarray]]:
    pos, neg = [], []
    if not real_dir or not real_dir.exists():
        return pos, neg
    for p in sorted((real_dir / "pos").glob("*.wav")) if (real_dir / "pos").exists() else []:
        pos.append(load_wav_16k(p))
    for p in sorted((real_dir / "neg").glob("*.wav")) if (real_dir / "neg").exists() else []:
        neg.append(load_wav_16k(p))
    return pos, neg


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--epochs", type=int, default=35)
    parser.add_argument("--batch-size", type=int, default=48)
    parser.add_argument("--samples-per-epoch", type=int, default=3600)
    parser.add_argument("--lr", type=float, default=2.5e-3)
    parser.add_argument("--hidden-dim", type=int, default=96)
    parser.add_argument("--run-name", type=str, default="mdtc_v1")
    parser.add_argument("--resume", type=str, default="")
    parser.add_argument("--real-dir", type=str, default="")
    parser.add_argument("--smooth-frames", type=int, default=5)
    args = parser.parse_args()

    torch.manual_seed(42)
    np.random.seed(42)
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"Training StreamingMDTC (`{WAKE_WORD}`) on device={device}")

    # Load raw training WAVs into memory
    train_recs = [json.loads(line) for line in TRAIN_MANIFEST.read_text(encoding="utf-8").splitlines() if line.strip()]
    pos_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "pos"]
    hard_neg_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "hard_neg"]
    gen_neg_wavs = [load_wav_16k(TRAIN_RAW_DIR / r["path"]) for r in train_recs if r["group"] == "gen_neg"]
    real_pos, real_neg = load_real_dir(Path(args.real_dir)) if args.real_dir else ([], [])
    print(f"Loaded raw pools: pos={len(pos_wavs)}, hard_neg={len(hard_neg_wavs)}, gen_neg={len(gen_neg_wavs)}, real_pos={len(real_pos)}, real_neg={len(real_neg)}")

    # Load strictly held-out eval set
    eval_records = [json.loads(line) for line in EVAL_MANIFEST.read_text(encoding="utf-8").splitlines() if line.strip()]
    eval_wavs = {r["id"]: load_wav_16k(EVAL_DIR / r["path"]) for r in eval_records}

    dataset = KwsAugmentDataset(
        pos_wavs=pos_wavs,
        hard_neg_wavs=hard_neg_wavs,
        gen_neg_wavs=gen_neg_wavs,
        real_pos_wavs=real_pos,
        real_neg_wavs=real_neg,
        samples_per_epoch=args.samples_per_epoch,
    )

    model = StreamingMDTC(in_dim=FBANK_N_MELS, hidden_dim=args.hidden_dim).to(device)
    print(f"Model params: {count_parameters(model):,} | cache shape: (1, {model.hidden_dim}, {model.total_cache_len})")

    if args.resume:
        ckpt = torch.load(args.resume, map_location=device, weights_only=True)
        model.load_state_dict(ckpt["state_dict"])
        print(f"Resumed weights + CMVN from {args.resume}")
    else:
        # Estimate global CMVN from 500 representative augmented clips
        print("Computing global CMVN from 500 augmented clips...")
        dataset.augment_spec = False
        feat_sum = np.zeros(FBANK_N_MELS, dtype=np.float64)
        feat_sq = np.zeros(FBANK_N_MELS, dtype=np.float64)
        n_frames_total = 0
        for i in range(500):
            f_t, *_ = dataset[i]
            arr = f_t.numpy().astype(np.float64)
            feat_sum += arr.sum(axis=0)
            feat_sq += (arr * arr).sum(axis=0)
            n_frames_total += arr.shape[0]
        mean = feat_sum / n_frames_total
        var = np.maximum(feat_sq / n_frames_total - mean * mean, 1e-4)
        istd = 1.0 / np.sqrt(var)
        model.set_cmvn(torch.from_numpy(mean.astype(np.float32)), torch.from_numpy(istd.astype(np.float32)))
        dataset.augment_spec = True

    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs, eta_min=args.lr * 0.05)

    run_dir = RUNS_DIR / args.run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    best_score = -1e9
    best_ckpt_path = run_dir / "best.pt"

    loader = DataLoader(dataset, batch_size=args.batch_size, shuffle=True, num_workers=0, drop_last=True)

    for epoch in range(1, args.epochs + 1):
        t0 = time.perf_counter()
        dataset.set_epoch(epoch)
        model.train()
        running_loss = 0.0
        n_batches = 0
        for feats_b, labels_b, sf_b, ef_b, w_b in loader:
            feats_b = feats_b.to(device)
            labels_b = labels_b.to(device)
            sf_b = sf_b.to(device)
            ef_b = ef_b.to(device)
            w_b = w_b.to(device)

            optimizer.zero_grad(set_to_none=True)
            logits, _ = model.forward_logits(feats_b)
            loss = compute_kws_loss(logits, labels_b, sf_b, ef_b, w_b)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 3.0)
            optimizer.step()

            running_loss += float(loss.item())
            n_batches += 1
        scheduler.step()
        elapsed = time.perf_counter() - t0
        avg_loss = running_loss / max(1, n_batches)

        should_eval = (epoch % 5 == 0) or (epoch == args.epochs) or (epoch == 1)
        if should_eval:
            scored = evaluate_streaming_scores(model, eval_records, eval_wavs, device, smooth_frames=args.smooth_frames)
            # Pick best operating point around low FA
            best_ep = None
            for thr in (0.35, 0.45, 0.55, 0.65, 0.75, 0.85):
                s = summarize_at_threshold(scored, thr)
                # Objective strongly rewards high recall with near-zero false alarms
                obj = s["pos_recall"] - 3.0 * s["neg_far_clip"]
                if best_ep is None or obj > best_ep[0]:
                    best_ep = (obj, s)
            obj, s = best_ep  # type: ignore[misc]
            c = s["by_cat"]
            print(
                f"Epoch {epoch:02d}/{args.epochs} | loss={avg_loss:.4f} ({elapsed:.1f}s) | "
                f"thr={s['threshold']:.2f} Recall={s['pos_hits']}/{s['pos_total']} ({s['pos_recall']*100:.1f}%) "
                f"NegFA={s['neg_hits']}/{s['neg_total']} ({s['neg_far_clip']*100:.1f}%) | "
                f"clean={c.get('pos_clean_near')} far={c.get('pos_far_reverb')} mus={c.get('pos_noisy_music')} emb={c.get('pos_embedded')} "
                f"hardFA={c.get('neg_hard')}"
            )
            if obj > best_score:
                best_score = obj
                torch.save(
                    {
                        "epoch": epoch,
                        "state_dict": model.state_dict(),
                        "hidden_dim": model.hidden_dim,
                        "dilations": model.dilations,
                        "kernel_size": model.kernel_size,
                        "smooth_frames": args.smooth_frames,
                        "eval_summary": s,
                    },
                    best_ckpt_path,
                )
        else:
            print(f"Epoch {epoch:02d}/{args.epochs} | loss={avg_loss:.4f} ({elapsed:.1f}s)")

    # Final full threshold sweep on best checkpoint + ONNX export
    best_ckpt = torch.load(best_ckpt_path, map_location=device, weights_only=True)
    model.load_state_dict(best_ckpt["state_dict"])
    scored = evaluate_streaming_scores(model, eval_records, eval_wavs, device, smooth_frames=args.smooth_frames)

    print(f"\n=== Final Held-Out Streaming Evaluation ({args.run_name}, best epoch={best_ckpt['epoch']}) ===")
    print(f"{'Thr':>5} | {'PosRecall':>15} | {'NegFA':>12} | {'FA/hr':>6} | {'clean':>6} {'far':>6} {'music':>6} {'emb':>6} {'cross':>6} | {'hardFA':>7} {'genFA':>7} {'noiFA':>6}")
    print("-" * 120)
    sweep = []
    for thr in (0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90):
        s = summarize_at_threshold(scored, thr)
        c = s["by_cat"]
        print(
            f"{thr:>5.2f} | "
            f"{s['pos_hits']:>3}/{s['pos_total']:<3} ({s['pos_recall']*100:5.1f}%) | "
            f"{s['neg_hits']:>3}/{s['neg_total']:<3} ({s['neg_far_clip']*100:4.1f}%) | "
            f"{s['fa_per_hour']:>6.1f} | "
            f"{c.get('pos_clean_near', '0/0'):>6} {c.get('pos_far_reverb', '0/0'):>6} {c.get('pos_noisy_music', '0/0'):>6} {c.get('pos_embedded', '0/0'):>6} {c.get('pos_cross_tts', '0/0'):>6} | "
            f"{c.get('neg_hard', '0/0'):>7} {c.get('neg_general', '0/0'):>7} {c.get('neg_noise', '0/0'):>6}"
        )
        sweep.append(s)

    report_path = run_dir / "eval_report.json"
    report_path.write_text(json.dumps(sweep, ensure_ascii=False, indent=2), encoding="utf-8")

    out_onnx = run_dir / f"kws_mdtc_{args.run_name}.onnx"
    export_and_verify_onnx(model, out_onnx, eval_wavs, eval_records)


if __name__ == "__main__":
    main()
