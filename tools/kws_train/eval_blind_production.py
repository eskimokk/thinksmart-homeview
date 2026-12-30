"""Production-path KWS evaluator strictly separating historical validation replay from untouched blind tests.

Unlike training-loop evaluators, this script imports the actual production `VoiceListener._process_kws_frame`
and `VoiceListener._build_spotter` (so AudioFrontend, SoftFarFieldAGC, and KWS engine behavior match runtime 1:1).

Two strictly separated modes:
  1. `--mode validation-replay`:
     Replays the historical validation datasets (`data/eval_set` + `data/real_device` validation split).
     Explicitly flagged as NOT a blind test because those splits participated in checkpoint selection.
  2. `--mode blind --blind-dir <dir>`:
     Evaluates a newly collected, strictly untouched blind directory containing `<dir>/pos/*.wav`
     and `<dir>/neg/*.wav` (e.g., fresh human recordings and multi-hour room/music false-alarm audio).
     Refuses any directory overlapping `data/eval_set`, `data/real_device`, or `data/train_raw`.
     Uses the frozen default threshold (no post-hoc threshold tuning on blind data).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import patch

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import DEFAULT_MDTC_THRESHOLD, DEFAULT_SHERPA_THRESHOLD, VoiceConfig, config_store  # noqa: E402
from app.services.voice_listener import BLOCK_SAMPLES, SAMPLE_RATE, VoiceListener  # noqa: E402

DATA_DIR = ROOT / "data"
FORBIDDEN_BLIND_DIRS = (
    (DATA_DIR / "eval_set").resolve(),
    (DATA_DIR / "real_device").resolve(),
    (DATA_DIR / "train_raw").resolve(),
)
REAL_VAL_IDS = [5, 8, 10, 12, 16, 17]


def _load_16k_mono(path: Path, pad_tail_s: float = 0.4) -> np.ndarray:
    audio, sr = sf.read(str(path), dtype="float32", always_2d=True)
    if sr != SAMPLE_RATE:
        raise ValueError(f"Expected {SAMPLE_RATE} Hz WAV, got {sr} Hz: {path}")
    samples = audio[:, 0]
    if pad_tail_s > 0:
        samples = np.pad(samples, (0, int(round(pad_tail_s * SAMPLE_RATE))))
    return samples.astype(np.float32, copy=False)


def _stream_production_clip(
    listener: VoiceListener,
    spotter: Any,
    samples: np.ndarray,
    *,
    mode: str = "mono",
    stop_on_first: bool = True,
) -> tuple[int, list[float]]:
    listener._frontend.reset_kws_context()
    streams = [spotter.create_stream(), spotter.create_stream()]
    hits = 0
    elapsed_ms: list[float] = []
    for i in range(0, len(samples), BLOCK_SAMPLES):
        chunk = samples[i : i + BLOCK_SAMPLES]
        if chunk.size == 0:
            continue
        frame = np.column_stack((chunk, chunk))
        t0 = perf_counter()
        label = listener._process_kws_frame(frame, mode, spotter, streams)
        elapsed_ms.append((perf_counter() - t0) * 1000.0)
        if label:
            hits += 1
            if stop_on_first:
                return hits, elapsed_ms
    return hits, elapsed_ms


def _is_subpath(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def run_validation_replay(engine: str, threshold: float | None, mode: str) -> dict[str, Any]:
    eval_dir = DATA_DIR / "eval_set"
    real_dir = DATA_DIR / "real_device"
    records = [json.loads(line) for line in (eval_dir / "manifest.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]

    orig_cfg = config_store.config.model_copy(deep=True)
    try:
        if engine == "mdtc":
            thr = DEFAULT_MDTC_THRESHOLD if threshold is None else threshold
            config_store.config.voice = VoiceConfig(mdtc_threshold=thr)
            patch_ctx = patch("app.services.voice_listener.HAS_ONNXRUNTIME", True)
        else:
            thr = DEFAULT_SHERPA_THRESHOLD if threshold is None else threshold
            config_store.config.voice = VoiceConfig(sherpa_threshold=thr)
            patch_ctx = patch("app.services.voice_listener.HAS_ONNXRUNTIME", False)

        listener = VoiceListener()
        with patch_ctx:
            spotter = listener._build_spotter()

        counts: Counter[tuple[int, str]] = Counter()
        totals: Counter[tuple[int, str]] = Counter()
        elapsed: list[float] = []
        for rec in records:
            wav = _load_16k_mono(eval_dir / rec["path"], pad_tail_s=0.4)
            hits, ms = _stream_production_clip(listener, spotter, wav, mode=mode, stop_on_first=True)
            key = (int(rec["label"]), str(rec["category"]))
            counts[key] += int(hits > 0)
            totals[key] += 1
            elapsed.extend(ms)

        real_val_hits = 0
        for idx in REAL_VAL_IDS:
            wav = _load_16k_mono(real_dir / "pos" / f"real_pos_{idx:03d}.wav", pad_tail_s=0.4)
            hits, _ = _stream_production_clip(listener, spotter, wav, mode=mode, stop_on_first=True)
            real_val_hits += int(hits > 0)

        room_wav = _load_16k_mono(real_dir / "neg" / "real_neg_room.wav", pad_tail_s=0.0)
        room_hits, _ = _stream_production_clip(listener, spotter, room_wav, mode=mode, stop_on_first=False)

        pos_hits = sum(counts[k] for k in totals if k[0] == 1)
        pos_tot = sum(totals[k] for k in totals if k[0] == 1)
        neg_hits = sum(counts[k] for k in totals if k[0] == 0)
        neg_tot = sum(totals[k] for k in totals if k[0] == 0)
        return {
            "is_blind_test": False,
            "warning": "Historical validation replay (participated in checkpoint selection; NOT a blind test).",
            "engine": engine,
            "threshold": thr,
            "input_mode": mode,
            "synth_pos": f"{pos_hits}/{pos_tot}",
            "synth_neg_fa": f"{neg_hits}/{neg_tot}",
            "by_category": {k[1]: f"{counts[k]}/{totals[k]}" for k in sorted(totals)},
            "real_val_6clips": f"{real_val_hits}/{len(REAL_VAL_IDS)}",
            "real_room_40s_triggers": room_hits,
            "ms_per_block_p50": round(float(np.percentile(elapsed, 50)), 3),
            "ms_per_block_p95": round(float(np.percentile(elapsed, 95)), 3),
        }
    finally:
        config_store.config = orig_cfg


def run_blind_eval(blind_dir: Path, engine: str, mode: str) -> dict[str, Any]:
    resolved = blind_dir.resolve()
    for forbidden in FORBIDDEN_BLIND_DIRS:
        if _is_subpath(resolved, forbidden) or _is_subpath(forbidden, resolved):
            raise SystemExit(
                f"Refusing to run blind evaluation on historical train/validation path `{resolved}` "
                f"(overlaps `{forbidden}`). Use `--mode validation-replay` for historical validation data, "
                "or pass a fresh untouched recording directory."
            )
    pos_files = sorted((resolved / "pos").glob("*.wav")) if (resolved / "pos").is_dir() else []
    neg_files = sorted((resolved / "neg").glob("*.wav")) if (resolved / "neg").is_dir() else []
    if not pos_files and not neg_files:
        raise SystemExit(f"No WAV files found under `{resolved}/pos` or `{resolved}/neg`.")

    orig_cfg = config_store.config.model_copy(deep=True)
    try:
        # Blind evaluation strictly uses frozen default thresholds (no threshold tuning on blind data).
        config_store.config.voice = VoiceConfig()
        listener = VoiceListener()
        patch_ctx = patch("app.services.voice_listener.HAS_ONNXRUNTIME", engine == "mdtc")
        with patch_ctx:
            spotter = listener._build_spotter()
        thr = DEFAULT_MDTC_THRESHOLD if engine == "mdtc" else DEFAULT_SHERPA_THRESHOLD

        pos_hits = 0
        elapsed: list[float] = []
        for p in pos_files:
            wav = _load_16k_mono(p, pad_tail_s=0.4)
            hits, ms = _stream_production_clip(listener, spotter, wav, mode=mode, stop_on_first=True)
            pos_hits += int(hits > 0)
            elapsed.extend(ms)

        neg_triggers = 0
        neg_seconds = 0.0
        for p in neg_files:
            wav = _load_16k_mono(p, pad_tail_s=0.0)
            neg_seconds += len(wav) / SAMPLE_RATE
            hits, ms = _stream_production_clip(listener, spotter, wav, mode=mode, stop_on_first=False)
            neg_triggers += hits
            elapsed.extend(ms)

        neg_hours = neg_seconds / 3600.0
        return {
            "is_blind_test": True,
            "blind_dir": str(resolved),
            "engine": engine,
            "frozen_threshold": thr,
            "input_mode": mode,
            "pos_recall": f"{pos_hits}/{len(pos_files)}",
            "neg_triggers": neg_triggers,
            "neg_duration_min": round(neg_seconds / 60.0, 2),
            "fa_per_hour": round(neg_triggers / neg_hours, 2) if neg_hours > 0 else None,
            "ms_per_block_p50": round(float(np.percentile(elapsed, 50)), 3) if elapsed else None,
            "ms_per_block_p95": round(float(np.percentile(elapsed, 95)), 3) if elapsed else None,
        }
    finally:
        config_store.config = orig_cfg


def main() -> None:
    parser = argparse.ArgumentParser(description="Production-path KWS evaluator (validation-replay vs strict blind).")
    parser.add_argument("--mode", choices=("validation-replay", "blind"), required=True)
    parser.add_argument("--engine", choices=("mdtc", "sherpa"), default="mdtc")
    parser.add_argument("--threshold", type=float, default=None, help="Only honored in validation-replay mode.")
    parser.add_argument("--input-mode", choices=("mono", "dual_channel", "broadside"), default="mono")
    parser.add_argument("--blind-dir", type=str, default="", help="Required for --mode blind (pos/*.wav, neg/*.wav).")
    args = parser.parse_args()

    if args.mode == "validation-replay":
        res = run_validation_replay(args.engine, args.threshold, args.input_mode)
    else:
        if not args.blind_dir:
            raise SystemExit("--blind-dir is required for --mode blind")
        if args.threshold is not None:
            raise SystemExit("Threshold tuning is disallowed in --mode blind; frozen default threshold is enforced.")
        res = run_blind_eval(Path(args.blind_dir), args.engine, args.input_mode)

    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
