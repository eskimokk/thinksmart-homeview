"""Shared configuration for the `小喵小喵` KWS benchmark, dataset, training, and export."""

from __future__ import annotations

from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT_DIR.parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
DATA_DIR = ROOT_DIR / "data"
RUNS_DIR = ROOT_DIR / "runs"
SHERPA_KWS_DIR = BACKEND_DIR / "models" / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"

WAKE_WORD = "小喵小喵"
WAKE_WORD_PINYIN = "x iǎo m iāo x iǎo m iāo"

SAMPLE_RATE = 16000
BLOCK_SAMPLES = 1600  # 100 ms chunks, identical to backend/app/services/voice_listener.py

# Streaming Fbank parameters (Kaldi / WeKws style, replicated in pure NumPy at runtime)
FBANK_N_MELS = 40
FBANK_FRAME_LEN = 400    # 25 ms
FBANK_FRAME_SHIFT = 160  # 10 ms
FBANK_N_FFT = 512
FBANK_PREEMPH = 0.97
FBANK_FMIN = 20.0
FBANK_FMAX = 7600.0

# Hard negatives specifically targeting `小喵小喵` (xiǎo miāo xiǎo miāo)
HARD_NEGATIVE_PHRASES: list[str] = [
    # Partial / incomplete wake word
    "小喵",
    "小喵呀",
    "小喵呢",
    "小喵同学",
    "你好小喵",
    "喵喵",
    "喵喵喵",
    "喵喵叫",
    "小小",
    # Direct phonetic neighbors (repeated 4-syllable & near-homophones)
    "小猫小猫",
    "小妙小妙",
    "小苗小苗",
    "小鸟小鸟",
    "小宝小宝",
    "小草小草",
    "小高小高",
    "小刘小刘",
    "小智小智",
    "小度小度",
    "小云小云",
    "小爱小爱",
    "小爱同学",
    "小美小美",
    "小明小明",
    "小表小表",
    "小票小票",
    "小调小调",
    "小妖小妖",
    "小腰小腰",
    "小桥小桥",
    "小赵小赵",
    "小曹小曹",
    "小桃小桃",
    "小毛小毛",
    "小帽小帽",
    "小马小马",
    "小梅小梅",
    "小牛小牛",
    "小六小六",
    # Confusable idioms / phrases with similar vowels/rhythm
    "小猫喵喵叫",
    "小苗苗长得快",
    "生活小妙招",
    "好笑好笑真好笑",
    "巧妙巧妙太巧妙",
    "秒表计时开始",
    "逍遥自在",
    "悄悄地说",
    "笑一笑十年少",
    "飘呀飘呀飘",
    "摇呀摇呀摇",
    "聊一聊今天的事",
    "挑一挑喜欢的歌",
    "苗条的身材",
    "小小鸟儿飞",
    "小桥流水人家",
]

# General Mandarin sentences for realistic non-wake everyday speech / smart speaker commands
GENERAL_SPEECH_PHRASES: list[str] = [
    "今天上海天气怎么样",
    "明天会下雨吗",
    "帮我把屏幕亮度调到五十",
    "声音大一点",
    "声音小一点",
    "静音",
    "下一首歌",
    "上一首",
    "暂停播放",
    "继续播放音乐",
    "放一首周杰伦的晴天",
    "播放每日推荐",
    "切换到蓝牙音箱",
    "打开电子相框",
    "切回时钟待机",
    "打开客厅主灯",
    "关闭书桌台灯",
    "现在几点了",
    "设置明天早上七点半亮屏",
    "把天气城市改成杭州",
    "今天晚上吃什么好呢",
    "周末打算去公园散步",
    "这本书写得非常有意思",
    "请把窗户稍微打开透透气",
    "刚泡好的咖啡有点烫",
    "外面风很大记得多穿件衣服",
    "最近工作节奏特别紧张",
    "我们下周二上午十点开会",
    "快递好像已经送到楼下了",
    "手机电量快耗尽了找一下充电器",
    "昨天那场电影的配乐真好听",
    "超市里的草莓看起来很新鲜",
    "记得把空调温度调到二十六度",
    "这条路上早高峰经常堵车",
    "家里的小猫正在沙发上打盹",
    "窗台上的绿植需要浇水了",
    "今晚月色很美适合出去走走",
    "刚下完雨空气里都是泥土的味道",
    "把桌上的文件整理一下吧",
    "冰箱里还有半瓶牛奶和鸡蛋",
    "这个算法在嵌入式设备上跑得很快",
    "人工智能语音交互越来越自然了",
    "每天坚持运动半小时对身体很好",
    "火车将在十分钟后检票进站",
    "请确认您的网络连接是否正常",
    "厨房里的水壶好像烧开了",
    "周末一起去看一场话剧怎么样",
    "这道菜的味道咸淡刚刚好",
    "电脑屏幕太亮了看久了眼睛酸",
    "晚上十一点以后尽量不要喝茶",
]

# Embedded wake-word utterances (wake word + natural follow-up command)
EMBEDDED_POSITIVE_PHRASES: list[str] = [
    "小喵小喵，今天天气怎么样",
    "小喵小喵，放一首晴天",
    "小喵小喵，下一首",
    "小喵小喵，声音大一点",
    "小喵小喵，亮度调到五十",
    "小喵小喵，打开电子相框",
    "小喵小喵，现在几点了",
    "小喵小喵，暂停播放",
]
