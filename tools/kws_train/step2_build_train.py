"""Step 2: Generate strictly disjoint offline multi-speaker TTS raw pool for `小喵小喵` training.

Training speakers: `vits-zh-hf-fanchen-C` sid 0..154 (155 distinct full-band 16 kHz Chinese speakers),
strictly disjoint from the held-out eval speakers (sid 160..175 + macOS Tingting/Meijia).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from config import (
    DATA_DIR,
    GENERAL_SPEECH_PHRASES,
    HARD_NEGATIVE_PHRASES,
    SAMPLE_RATE,
    WAKE_WORD,
)
from tts_engine import create_fanchen_tts, synth_fanchen_16k

TRAIN_RAW_DIR = DATA_DIR / "train_raw"
TRAIN_MANIFEST = TRAIN_RAW_DIR / "raw_manifest.jsonl"

TRAIN_VITS_SIDS: list[int] = list(range(0, 155))  # 155 distinct speakers (disjoint from eval 160..175)

EXTRA_TRAIN_NEGATIVE_PHRASES: list[str] = [
    "早上好今天精力充沛",
    "外面好像下起小雨了",
    "麻烦帮我定个十分钟后的闹钟",
    "明天上午九点半提醒我开会",
    "把客厅的空调调低两度",
    "晚饭想吃番茄炒蛋和青菜",
    "这首老歌的旋律特别温暖",
    "把音量稍微调小一点点",
    "今天的工作终于全部完成了",
    "我们周末开车去郊外露营吧",
    "桌上的蓝牙音箱需要充电了",
    "刚才有人敲门你去看看吧",
    "这杯拿铁的拉花做得真好看",
    "最近晚上睡得比以前香多了",
    "新买的机械键盘手感非常清脆",
    "地铁早高峰人实在太多了",
    "记得带伞下午可能会有阵雨",
    "小猫咪在阳台上晒太阳真惬意",
    "我家猫天天早上喵喵叫着要吃的",
    "这只橘猫长得圆滚滚的很可爱",
    "听见外面有猫叫声你听到了吗",
    "小朋友们排好队准备出发啦",
    "这个小技巧真的帮了我大忙",
    "他说话的时候总喜欢笑眯眯的",
    "时间过得真快转眼又到年底了",
    "把房间里的灯全部关掉吧",
    "帮我查一下明天去北京的高铁票",
    "这个周末天气晴朗适合洗被子",
    "冰箱里的西瓜冰镇好了可以吃了",
    "电脑风扇突然转得好响啊",
    "帮我找一首轻音乐助眠用",
    "屏幕太暗了稍微调亮一些",
    "无线网络信号今天怎么这么弱",
    "重启一下路由器应该就好了",
    "我先把这份报告发到你邮箱里",
    "中午点一份麻辣香锅或者盖浇饭",
    "公园里的樱花已经全部盛开了",
    "跑步机上的速度调到八公里每小时",
    "这条围巾的颜色特别衬肤色",
    "刚洗完的衣服记得挂到阳台晾干",
    "今晚的晚霞染红了半边天空",
    "看书的时候把台灯打开保护眼睛",
    "这个电影的结局完全出乎意料",
    "明天一早还要赶最早那班飞机",
    "把闹钟关掉我想再睡五分钟",
    "手机放到哪里去了帮我找一下",
    "刚才那首歌叫什么名字来着",
    "我想听一点安静的钢琴独奏",
    "今天空气质量不错可以开窗通风",
    "谢谢你帮我处理了这么多事情",
    "小猫跑进卧室里去了",
    "小苗需要每天浇一点水",
    "小鸟在树枝上叽叽喳喳地叫",
    "小妙招分享给大家参考",
    "小宝快过来吃饭了",
    "小高今天请假没来上班",
    "小刘把快递放在门口了",
    "小度音箱放在客厅电视旁边",
    "小爱同学帮我把窗帘拉上",
    "小美和朋友去逛街买衣服了",
    "小明这次考试拿了第一名",
    "喵星人又把水杯推下桌子了",
    "猫咪打呼噜的声音很治愈",
    "小喵好像饿了给它倒点猫粮",
    "你看那只小喵跑得多快呀",
    "好笑极了这个段子太逗了",
    "秒针一格一格地往前走",
    "票据已经全部整理归档完毕",
    "桥下的河水清澈见底",
]

POSITIVE_TEXT_VARIANTS: list[tuple[str, str]] = [
    ("plain", WAKE_WORD),
    ("comma", "小喵，小喵"),
    ("excl", "小喵小喵！"),
]


def build_train_raw() -> None:
    t0 = time.perf_counter()
    tts = create_fanchen_tts(num_threads=4)
    print(f"Loaded offline VITS TTS: num_speakers={tts.num_speakers}, sample_rate={tts.sample_rate}")
    assert tts.num_speakers > max(TRAIN_VITS_SIDS)

    pos_dir = TRAIN_RAW_DIR / "pos"
    hn_dir = TRAIN_RAW_DIR / "hard_neg"
    gen_dir = TRAIN_RAW_DIR / "gen_neg"
    for d in (pos_dir, hn_dir, gen_dir):
        d.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []

    def save_if_valid(wav: np.ndarray, out_wav: Path, meta: dict[str, Any]) -> None:
        if wav.size < int(0.18 * SAMPLE_RATE):
            return
        sf.write(str(out_wav), wav, SAMPLE_RATE, subtype="PCM_16")
        meta["duration_s"] = round(wav.size / SAMPLE_RATE, 3)
        records.append(meta)

    # 1. Positives: 155 speakers x 3 speeds x plain + 155 speakers x comma + subset excl -> ~680 rich raw positive anchors
    print("Synthesizing positive pool across 155 distinct Chinese speakers...")
    for sid in TRAIN_VITS_SIDS:
        for t_name, text in POSITIVE_TEXT_VARIANTS:
            speeds = (0.85, 1.0, 1.18) if t_name == "plain" else ((0.96,) if t_name == "comma" else (1.06,))
            if t_name == "excl" and sid % 2 == 1:
                continue
            for sp_idx, speed in enumerate(speeds):
                out_wav = pos_dir / f"pos_s{sid:03d}_{t_name}_{sp_idx}.wav"
                if out_wav.exists() and out_wav.stat().st_size > 1000:
                    info = sf.info(str(out_wav))
                    records.append({
                        "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                        "label": 1, "group": "pos", "voice": f"vits:{sid}", "text": text,
                        "duration_s": round(info.frames / info.samplerate, 3),
                    })
                    continue
                wav = synth_fanchen_16k(tts, text, sid=sid, speed=speed)
                save_if_valid(wav, out_wav, {
                    "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                    "label": 1, "group": "pos", "voice": f"vits:{sid}", "text": text,
                })

    # 2. Hard negatives: 56 confusable phrases x 8 diverse speakers each = 448 clips
    print("Synthesizing targeted hard negatives (56 confusable phrases x 8 speakers)...")
    for p_idx, phrase in enumerate(HARD_NEGATIVE_PHRASES):
        for k in range(8):
            sid = TRAIN_VITS_SIDS[(p_idx * 7 + k * 19) % len(TRAIN_VITS_SIDS)]
            speed = (0.90, 1.0, 1.12)[(p_idx + k) % 3]
            out_wav = hn_dir / f"hn_p{p_idx:03d}_s{sid:03d}_{k}.wav"
            if out_wav.exists() and out_wav.stat().st_size > 1000:
                info = sf.info(str(out_wav))
                records.append({
                    "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                    "label": 0, "group": "hard_neg", "voice": f"vits:{sid}", "text": phrase,
                    "duration_s": round(info.frames / info.samplerate, 3),
                })
                continue
            wav = synth_fanchen_16k(tts, phrase, sid=sid, speed=speed)
            save_if_valid(wav, out_wav, {
                "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                "label": 0, "group": "hard_neg", "voice": f"vits:{sid}", "text": phrase,
            })

    # 3. General Mandarin speech negatives: ~100 sentences x 5 diverse speakers = ~500 clips
    print("Synthesizing general Mandarin speech negatives...")
    all_gen = EXTRA_TRAIN_NEGATIVE_PHRASES + GENERAL_SPEECH_PHRASES[:30]
    for p_idx, phrase in enumerate(all_gen):
        for k in range(5):
            sid = TRAIN_VITS_SIDS[(p_idx * 11 + k * 29) % len(TRAIN_VITS_SIDS)]
            speed = (0.92, 1.0, 1.10)[(p_idx + k) % 3]
            out_wav = gen_dir / f"gen_p{p_idx:03d}_s{sid:03d}_{k}.wav"
            if out_wav.exists() and out_wav.stat().st_size > 1000:
                info = sf.info(str(out_wav))
                records.append({
                    "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                    "label": 0, "group": "gen_neg", "voice": f"vits:{sid}", "text": phrase,
                    "duration_s": round(info.frames / info.samplerate, 3),
                })
                continue
            wav = synth_fanchen_16k(tts, phrase, sid=sid, speed=speed)
            save_if_valid(wav, out_wav, {
                "id": out_wav.stem, "path": str(out_wav.relative_to(TRAIN_RAW_DIR)),
                "label": 0, "group": "gen_neg", "voice": f"vits:{sid}", "text": phrase,
            })

    with TRAIN_MANIFEST.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    counts = {g: sum(1 for r in records if r["group"] == g) for g in ("pos", "hard_neg", "gen_neg")}
    print(f"Raw train pool ready in {time.perf_counter() - t0:.1f}s: {len(records)} clips -> {counts}")


if __name__ == "__main__":
    build_train_raw()
