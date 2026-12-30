"""Step 4 helper: Record real positive (`小喵小喵`) and background negative clips on ThinkSmart View.

Uses the EXACT same PortAudio/sounddevice PipeWire-ALSA capture path as backend/app/services/voice_listener.py
(avoids pw-record --rate 16000 triggering Qualcomm q6asm-dai ASoC -22 error!), restores TX1/TX2 gain=105,
and runs a mandatory 1-second live microphone self-test before asking the user to record.
"""

from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import time
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000

PROMPTS = [
    ("0.5m 近场正常音量", 3),
    ("1.5m 桌面距离正常音量", 4),
    ("3.0m 远场正常音量", 4),
    ("3.0m 远场轻声 / 偏侧面", 2),
    ("快速连读「小喵小喵」", 2),
    ("带指令连读（如「小喵小喵，今天天气怎么样」）", 3),
]


def restore_thinksmart_dmic_gain() -> None:
    if shutil.which("pactl"):
        try:
            out = subprocess.check_output(["pactl", "list", "short", "sources"], text=True, timeout=2)
            for line in out.splitlines():
                parts = line.split()
                if len(parts) > 1 and parts[1].startswith("alsa_input.platform-c051000") and not parts[1].endswith(".monitor"):
                    subprocess.run(["pactl", "set-default-source", parts[1]], check=False, timeout=2)
                    break
        except Exception:
            pass
    if shutil.which("amixer"):
        for ctrl in ("TX1 Digital Volume", "TX2 Digital Volume"):
            subprocess.run(
                ["amixer", "-c", "cd18781y", "cset", f"name={ctrl}", "105"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )


def select_pipewire_input() -> tuple[int | None, int]:
    devices = sd.query_devices()
    for preferred in ("pipewire", "pulse", "default"):
        for idx, dev in enumerate(devices):
            max_ch = int(dev.get("max_input_channels", 0))
            if max_ch > 0 and str(dev.get("name", "")).strip().lower() == preferred:
                for ch in (2, 1):
                    if max_ch < ch:
                        continue
                    try:
                        sd.check_input_settings(device=idx, channels=ch, samplerate=SAMPLE_RATE, dtype="float32")
                        return idx, ch
                    except Exception:
                        continue
    return None, 1


def record_block(stream: sd.InputStream, seconds: float) -> np.ndarray:
    """Drain queued frames then capture exact duration from the already-open stream (left channel)."""
    # Flush any stale buffered audio before starting the take
    while stream.read_available > 0:
        stream.read(min(stream.read_available, 1600))
    need = int(round(seconds * SAMPLE_RATE))
    chunks: list[np.ndarray] = []
    got = 0
    while got < need:
        n = min(1600, need - got)
        data, _ = stream.read(n)
        arr = np.asarray(data, dtype=np.float32)
        mono = arr[:, 0] if arr.ndim == 2 else arr
        chunks.append(mono.copy())
        got += mono.size
    return np.concatenate(chunks)


def save_mono_wav(path: Path, samples: np.ndarray) -> tuple[float, float]:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
    rms = float(math.sqrt(float(np.mean(samples * samples)))) if samples.size else 0.0
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    return rms, peak


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=str, default="kws_real_data")
    parser.add_argument("--pos-count", type=int, default=18)
    parser.add_argument("--neg-seconds", type=int, default=40)
    args = parser.parse_args()

    out_dir = Path(args.out).expanduser()
    pos_dir = out_dir / "pos"
    neg_dir = out_dir / "neg"
    pos_dir.mkdir(parents=True, exist_ok=True)
    neg_dir.mkdir(parents=True, exist_ok=True)

    dev_idx, channels = select_pipewire_input()
    print(f"采音设备: idx={dev_idx}, channels={channels}, sr={SAMPLE_RATE}Hz (与后端同款 sounddevice/pipewire 链路)")

    with sd.InputStream(device=dev_idx, samplerate=SAMPLE_RATE, channels=channels, dtype="float32", blocksize=1600) as stream:
        restore_thinksmart_dmic_gain()
        time.sleep(0.2)
        print("正在自检麦克风 1 秒...", end=" ", flush=True)
        test_audio = record_block(stream, 1.0)
        test_rms = float(np.sqrt(np.mean(test_audio * test_audio)))
        test_peak = float(np.max(np.abs(test_audio)))
        print(f"rms={test_rms:.5f}, peak={test_peak:.4f}")
        if test_rms < 1e-6 or test_peak < 1e-5:
            raise RuntimeError("麦克风自检失败：采音全为 0（请检查声卡/PipeWire 状态），已中止避免空录！")
        print("✓ 麦克风自检通过！每条按回车后立刻说「小喵小喵」（录 2.5 秒）。\n")

        idx = 0
        for desc, count in PROMPTS:
            k = 0
            while k < count and idx < args.pos_count:
                wav_path = pos_dir / f"real_pos_{idx:03d}.wav"
                ans = input(f"[{idx + 1}/{args.pos_count}] {desc} ({k + 1}/{count}) — 按回车开始录音 (s跳过): ").strip().lower()
                if ans == "s":
                    k += 1
                    idx += 1
                    continue
                print("  ● 录音中 (2.5s)，请说「小喵小喵」...", flush=True)
                audio = record_block(stream, 2.5)
                rms, peak = save_mono_wav(wav_path, audio)
                warn = " ⚠ 音量偏小，建议输 r 重录" if rms < 0.002 else (" ⚠ 削波" if peak > 0.98 else "")
                print(f"  ✓ {wav_path.name} ({wav_path.stat().st_size // 1024} KB, rms={rms:.4f}, peak={peak:.3f}){warn}")
                if input("    回车继续，输入 r 重录这条: ").strip().lower() == "r":
                    continue
                k += 1
                idx += 1

        if args.neg_seconds > 0:
            input(
                f"\n接下来录 {args.neg_seconds} 秒房间负样本（正常聊天/放歌/故意说「小喵」「小猫小猫」「小爱同学」「小妙小妙」，不要说「小喵小喵」）— 按回车开始..."
            )
            neg_path = neg_dir / "real_neg_room.wav"
            print(f"  ● 录音中 ({args.neg_seconds}s)...", flush=True)
            audio = record_block(stream, float(args.neg_seconds))
            rms, peak = save_mono_wav(neg_path, audio)
            print(f"  ✓ {neg_path.name} ({neg_path.stat().st_size // 1024} KB, rms={rms:.4f}, peak={peak:.3f})")

    print(f"\n全部录制完成！目录：{out_dir}")


if __name__ == "__main__":
    main()
