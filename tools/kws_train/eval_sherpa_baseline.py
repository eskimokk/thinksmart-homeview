"""Step 1: Evaluate the existing sherpa-onnx KWS engine on the held-out `小喵小喵` benchmark."""

from __future__ import annotations

import json
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import sherpa_onnx

from audio_sim import SoftFarFieldAGC, load_wav_16k
from config import (
    BLOCK_SAMPLES,
    DATA_DIR,
    SAMPLE_RATE,
    SHERPA_KWS_DIR,
    WAKE_WORD,
    WAKE_WORD_PINYIN,
)

EVAL_DIR = DATA_DIR / "eval_set"
MANIFEST_PATH = EVAL_DIR / "manifest.jsonl"


def build_sherpa_spotter(
    epoch: str,
    precision: str,
    keywords_score: float,
    keywords_threshold: float,
    kw_file: Path,
) -> sherpa_onnx.KeywordSpotter:
    suffix = ".int8.onnx" if precision == "int8" else ".onnx"
    if epoch == "epoch-12":
        tag = "epoch-12-avg-2-chunk-16-left-64"
    else:
        tag = "epoch-99-avg-1-chunk-16-left-64"
    return sherpa_onnx.KeywordSpotter(
        tokens=str(SHERPA_KWS_DIR / "tokens.txt"),
        encoder=str(SHERPA_KWS_DIR / f"encoder-{tag}{suffix}"),
        decoder=str(SHERPA_KWS_DIR / f"decoder-{tag}{suffix}"),
        joiner=str(SHERPA_KWS_DIR / f"joiner-{tag}{suffix}"),
        num_threads=1,
        max_active_paths=4,
        keywords_file=str(kw_file),
        keywords_score=keywords_score,
        keywords_threshold=keywords_threshold,
        provider="cpu",
    )


def eval_spotter(
    spotter: sherpa_onnx.KeywordSpotter,
    records: list[dict[str, Any]],
    wav_cache: dict[str, np.ndarray],
) -> dict[str, Any]:
    by_cat_hits: dict[str, int] = defaultdict(int)
    by_cat_total: dict[str, int] = defaultdict(int)
    false_alarms: list[dict[str, Any]] = []
    block_times_ms: list[float] = []
    tail_pad = np.zeros(int(0.4 * SAMPLE_RATE), dtype=np.float32)

    for rec in records:
        audio = wav_cache[rec["id"]]
        agc = SoftFarFieldAGC()
        stream = spotter.create_stream()
        triggered = False
        padded = np.concatenate([audio, tail_pad])
        for i in range(0, len(padded), BLOCK_SAMPLES):
            chunk = agc.process(padded[i : i + BLOCK_SAMPLES])
            t0 = time.perf_counter()
            stream.accept_waveform(SAMPLE_RATE, chunk)
            while spotter.is_ready(stream):
                spotter.decode_stream(stream)
            res = spotter.get_result(stream)
            block_times_ms.append((time.perf_counter() - t0) * 1000.0)
            if res:
                triggered = True
                spotter.reset_stream(stream)
                break

        cat = rec["category"]
        by_cat_total[cat] += 1
        if triggered:
            by_cat_hits[cat] += 1
            if rec["label"] == 0:
                false_alarms.append({"id": rec["id"], "cat": cat, "text": rec["text"], "voice": rec["voice"]})

    pos_total = sum(v for k, v in by_cat_total.items() if k.startswith("pos_"))
    pos_hits = sum(v for k, v in by_cat_hits.items() if k.startswith("pos_"))
    neg_total = sum(v for k, v in by_cat_total.items() if k.startswith("neg_"))
    neg_hits = sum(v for k, v in by_cat_hits.items() if k.startswith("neg_"))
    neg_hours = sum(r["duration_s"] for r in records if r["label"] == 0) / 3600.0

    return {
        "pos_recall": pos_hits / max(1, pos_total),
        "pos_hits": pos_hits,
        "pos_total": pos_total,
        "neg_far_clip": neg_hits / max(1, neg_total),
        "neg_hits": neg_hits,
        "neg_total": neg_total,
        "fa_per_hour": neg_hits / max(1e-6, neg_hours),
        "by_cat": {k: f"{by_cat_hits[k]}/{by_cat_total[k]} ({100.0 * by_cat_hits[k] / by_cat_total[k]:.1f}%)" for k in sorted(by_cat_total)},
        "p50_ms": float(np.percentile(block_times_ms, 50)),
        "p95_ms": float(np.percentile(block_times_ms, 95)),
        "false_alarms": false_alarms[:15],
    }


def main() -> None:
    records = [json.loads(line) for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    wav_cache = {rec["id"]: load_wav_16k(EVAL_DIR / rec["path"]) for rec in records}

    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as tmp:
        tmp.write(f"{WAKE_WORD_PINYIN} @{WAKE_WORD}\n")
        kw_file = Path(tmp.name)

    try:
        configs = [
            ("epoch-12", "int8", 1.5, 0.25),  # Exact current ThinkSmart default
            ("epoch-12", "int8", 1.5, 0.15),
            ("epoch-12", "int8", 1.5, 0.35),
            ("epoch-12", "int8", 1.5, 0.45),
            ("epoch-12", "fp32", 1.5, 0.25),
            ("epoch-99", "int8", 1.5, 0.25),
            ("epoch-99", "fp32", 1.5, 0.25),
        ]
        print(f"=== Step 1 Baseline: sherpa-onnx KWS on `{WAKE_WORD}` ({WAKE_WORD_PINYIN}) ===")
        print(f"{'Model':<16} {'Thr':>4} | {'PosRecall':>14} | {'NegFA':>12} | {'FA/hr':>6} | {'clean':>7} {'far':>7} {'music':>7} {'emb':>7} | {'hardFA':>7} {'genFA':>7} | {'P50ms':>5}")
        print("-" * 124)
        all_results = []
        for epoch, prec, score, thr in configs:
            spotter = build_sherpa_spotter(epoch, prec, score, thr, kw_file)
            r = eval_spotter(spotter, records, wav_cache)
            c = r["by_cat"]
            def _short(key: str) -> str:
                return c.get(key, "0/0").split(" ")[0]
            print(
                f"{epoch + '-' + prec:<16} {thr:>4.2f} | "
                f"{r['pos_hits']:>2}/{r['pos_total']:<2} ({r['pos_recall']*100:5.1f}%) | "
                f"{r['neg_hits']:>3}/{r['neg_total']:<3} ({r['neg_far_clip']*100:4.1f}%) | "
                f"{r['fa_per_hour']:>6.1f} | "
                f"{_short('pos_clean_near'):>7} {_short('pos_far_reverb'):>7} {_short('pos_noisy_music'):>7} {_short('pos_embedded'):>7} | "
                f"{_short('neg_hard'):>7} {_short('neg_general'):>7} | {r['p50_ms']:>5.2f}"
            )
            all_results.append({"model": f"{epoch}-{prec}", "score": score, "threshold": thr, **r})

        default_res = all_results[0]
        if default_res["false_alarms"]:
            print("\nSample false alarms (default epoch-12-int8 @ thr=0.25):")
            for fa in default_res["false_alarms"]:
                print(f"  - [{fa['cat']}] {fa['text']} ({fa['voice']})")

        out_json = EVAL_DIR / "sherpa_baseline.json"
        out_json.write_text(json.dumps(all_results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nSaved detailed baseline report to {out_json}")
    finally:
        kw_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
