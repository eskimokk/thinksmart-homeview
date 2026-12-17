import type { Track } from "../api/client";

export interface LyricLine {
  time: number;
  text: string;
}

export interface DemoTrack extends Track {
  duration: number;
  tags?: string[];
  accentPrimary: string;
  accentSecondary: string;
  coverGradient: string;
  lyric: string;
}

export interface FeatureCardItem {
  id: string;
  badge: string;
  title: string;
  subtitle: string;
  coverGradient: string;
  footerBg: string;
  trackId: number;
}

export interface PlaylistCardItem {
  id: string;
  title: string;
  playCount: string;
  coverGradient: string;
  accentText: string;
  trackIds: number[];
}

export const DEMO_TRACKS: DemoTrack[] = [
  {
    id: 1001,
    name: "单车",
    artists: "陈奕迅",
    album: "Sound & Sight",
    duration: 208,
    tags: ["VIP", "SQ"],
    accentPrimary: "224, 114, 96",
    accentSecondary: "164, 94, 132",
    coverGradient: "linear-gradient(135deg, #fb7185 0%, #f59e0b 54%, #a855f7 100%)",
    lyric: `[00:00.00]单车 - 陈奕迅
[00:04.00]词：黄伟文 / 曲：柳重言
[00:10.00]不要不要假设我知道
[00:15.00]一切一切也都是为我而做
[00:20.00]为何这么伟大
[00:25.00]如此感觉不到
[00:30.00]不说一句的爱有多好
[00:36.00]只有一次记得实在接触到
[00:42.00]骑着单车的我俩
[00:47.00]怀紧贴背的拥抱
[00:53.00]难离难舍想抱紧些
[00:58.00]茫茫人生好像荒野
[01:04.00]如孩儿能伏于爸爸的肩膊
[01:09.00]谁要下车
[01:15.00]难离难舍总有一些
[01:21.00]常情如此不可推卸
[01:26.00]任世间再冷酷
[01:31.00]想起这单车 还有幸福可借`,
  },
  {
    id: 1002,
    name: "秋酿",
    artists: "房东的猫",
    album: "房东的猫",
    duration: 224,
    tags: ["SQ"],
    accentPrimary: "148, 163, 184",
    accentSecondary: "120, 113, 108",
    coverGradient: "linear-gradient(145deg, #e2e8f0 0%, #94a3b8 55%, #475569 100%)",
    lyric: `[00:00.00]秋酿 - 房东的猫
[00:05.00]那年他才十八
[00:11.00]你也正值美好年华
[00:17.00]每当桂花开放
[00:23.00]就会想起那年秋酿
[00:29.00]风吹过青石巷
[00:35.00]树影摇晃着夕阳
[00:41.00]时间慢得像一首民谣
[00:48.00]轻轻落在了心上`,
  },
  {
    id: 1003,
    name: "深夜派对",
    artists: "橘子海 Orange Ocean",
    album: "浪潮上岸",
    duration: 246,
    tags: ["VIP", "SQ"],
    accentPrimary: "59, 130, 246",
    accentSecondary: "139, 92, 246",
    coverGradient: "linear-gradient(135deg, #1e3a8a 0%, #4f46e5 55%, #06b6d4 100%)",
    lyric: `[00:00.00]深夜派对 - 橘子海
[00:06.00]城市在午夜亮起温柔的霓虹
[00:13.00]海风穿过窗台带来遥远的钟声
[00:20.00]放慢一点呼吸
[00:26.00]让旋律在房间里缓缓流动
[00:33.00]今晚不必赶路
[00:40.00]只留给音乐与安静的灯光`,
  },
  {
    id: 1004,
    name: "日落大道",
    artists: "梁博",
    album: "迷藏",
    duration: 282,
    tags: ["SQ"],
    accentPrimary: "190, 24, 93",
    accentSecondary: "217, 119, 6",
    coverGradient: "linear-gradient(145deg, #7f1d1d 0%, #b91c1c 50%, #f59e0b 100%)",
    lyric: `[00:00.00]日落大道 - 梁博
[00:07.00]我们奔跑着在这条路的中间
[00:14.00]我们哭泣着在这条路的两端
[00:21.00]每当黄昏阳光把所有都渲染
[00:28.00]你看那金黄多耀眼
[00:36.00]奔跑吧 趁着风还温暖
[00:44.00]直到夜色漫过地平线`,
  },
  {
    id: 1005,
    name: "杀死那个石家庄人",
    artists: "万能青年旅店",
    album: "万能青年旅店",
    duration: 344,
    tags: ["SQ"],
    accentPrimary: "161, 138, 66",
    accentSecondary: "82, 82, 91",
    coverGradient: "linear-gradient(145deg, #a18a42 0%, #715c26 55%, #27272a 100%)",
    lyric: `[00:00.00]杀死那个石家庄人 - 万能青年旅店
[00:08.00]傍晚六点下班
[00:14.00]换掉药厂的衣裳
[00:20.00]妻子在熬粥
[00:26.00]我去喝几瓶啤酒
[00:32.00]如此生活三十年
[00:39.00]直到大厦崩塌`,
  },
];

export const FEATURE_CARDS: FeatureCardItem[] = [
  {
    id: "daily",
    badge: "每日推荐",
    title: "房东的猫",
    subtitle: "每日推荐 | 从「秋酿」听起",
    coverGradient: "linear-gradient(180deg, #64748b 0%, #cbd5e1 52%, #f1f5f9 100%)",
    footerBg: "rgba(100, 116, 139, 0.9)",
    trackId: 1002,
  },
  {
    id: "heartbeat",
    badge: "心动模式",
    title: "Sound & Sight",
    subtitle: "你的红心歌曲和更多相似推荐",
    coverGradient: "linear-gradient(145deg, #d97706 0%, #92400e 52%, #451a03 100%)",
    footerBg: "rgba(108, 72, 52, 0.94)",
    trackId: 1001,
  },
  {
    id: "roam",
    badge: "私人漫游",
    title: "MIDNIGHT",
    subtitle: "从「深夜派对」开启无限漫游",
    coverGradient: "linear-gradient(145deg, #0f172a 0%, #1d4ed8 55%, #38bdf8 100%)",
    footerBg: "rgba(35, 54, 96, 0.94)",
    trackId: 1003,
  },
  {
    id: "radar",
    badge: "私人雷达",
    title: "日落大道",
    subtitle: "今天从《日落大道》听起",
    coverGradient: "linear-gradient(145deg, #450a0a 0%, #991b1b 55%, #ea580c 100%)",
    footerBg: "rgba(96, 36, 44, 0.95)",
    trackId: 1004,
  },
  {
    id: "similar",
    badge: "相似歌曲",
    title: "万能青年旅店",
    subtitle: "从你喜欢的歌听起",
    coverGradient: "linear-gradient(145deg, #a18a42 0%, #7c692f 55%, #3f381b 100%)",
    footerBg: "rgba(130, 114, 62, 0.94)",
    trackId: 1005,
  },
];

export const RECOMMEND_PLAYLISTS: PlaylistCardItem[] = [
  {
    id: "pl-folk",
    title: "[民谣] 民谣故事，理想、姑娘、诗和远方",
    playCount: "1106万",
    coverGradient: "linear-gradient(135deg, #cbd5e1 0%, #64748b 60%, #1e293b 100%)",
    accentText: "Min Yao 民谣",
    trackIds: [1002, 1005, 1001],
  },
  {
    id: "pl-liangbo",
    title: "如果你也喜欢梁博 · 现场摇滚精选",
    playCount: "158.5万",
    coverGradient: "linear-gradient(135deg, #be123c 0%, #7f1d1d 55%, #1c1917 100%)",
    accentText: "LIVE ROCK",
    trackIds: [1004, 1005, 1003],
  },
  {
    id: "pl-cantopop",
    title: "粤语经典夜听 · 骑着单车的温柔记忆",
    playCount: "81.2万",
    coverGradient: "linear-gradient(135deg, #0891b2 0%, #155e75 55%, #0f172a 100%)",
    accentText: "CANTOPOP",
    trackIds: [1001, 1003, 1002],
  },
  {
    id: "pl-desk",
    title: "桌面专注与晚风 · 不做 NPC 只做自己",
    playCount: "11.8万",
    coverGradient: "linear-gradient(135deg, #b45309 0%, #431407 60%, #09090b 100%)",
    accentText: "NIGHT DESK",
    trackIds: [1003, 1002, 1004],
  },
  {
    id: "pl-indie",
    title: "华语独立乐队 · 偏爱歌词的力量",
    playCount: "368.8万",
    coverGradient: "linear-gradient(135deg, #0284c7 0%, #1e3a8a 58%, #090d16 100%)",
    accentText: "INDIE BAND",
    trackIds: [1005, 1004, 1001],
  },
];

export function parseLrc(lrc: string): LyricLine[] {
  const lines: LyricLine[] = [];
  const regex = /\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\](.*)/;
  for (const raw of lrc.split("\n")) {
    const match = raw.match(regex);
    if (!match) continue;
    const min = Number(match[1]);
    const sec = Number(match[2]);
    const ms = match[3] ? Number(match[3].padEnd(3, "0")) : 0;
    const text = match[4].trim();
    if (!text) continue;
    lines.push({ time: min * 60 + sec + ms / 1000, text });
  }
  return lines.sort((a, b) => a.time - b.time);
}

export function findDemoTrack(id: number): DemoTrack | undefined {
  return DEMO_TRACKS.find((t) => t.id === id);
}
