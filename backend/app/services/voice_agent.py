import asyncio
from contextvars import ContextVar
from datetime import datetime
import json
import re
from typing import Any, Awaitable, Callable
import unicodedata

from app.config import config_store, normalize_hhmm
from app.http_client import get_http_client
from app.services.capability_registry import capability_registry
from app.services.ha_client import ha_client
from app.services.hardware import hardware_service
from app.services.mpv_player import mpv_player
from app.services.netease import netease_service
from app.services.photo_service import photo_service
from app.services.tts_service import tts_service
from app.services.weather_service import fetch_weather, geocode_city
from app.ws_hub import ws_hub

PLAY_MODE_LABELS = {"list": "列表循环", "single": "单曲循环", "shuffle": "随机播放"}
current_voice_turn_id: ContextVar[int | None] = ContextVar("voice_turn_id", default=None)
current_voice_meta: ContextVar[dict[str, Any] | None] = ContextVar("voice_turn_meta", default=None)

_NORM_PUNCT_RE = re.compile(r"[\s\-_·•.,!?;:'\"`~()（）\[\]【】《》<>、，。！？：；“”‘’]+")
_PAREN_SUFFIX_RE = re.compile(r"\s*[\(（\[【][^\)）\]】]*[\)）\]】]")
_ARTIST_SPLIT_RE = re.compile(r"[,/、&]+")
_COUNTERFEIT_ARTIST_RE = re.compile(r"(?:[.\-_~]+$|[♚♛★☆♪♫♬♡♥❤✦✧🔥🎵🎶])")
_ALT_VERSION_KEYWORDS = (
    "dj", "remix", "伴奏", "纯音乐", "钢琴版", "吉他版", "翻唱",
    "治愈版", "女声版", "男声版", "卡拉ok", "铃声", "片段", "串烧", "cover",
)
_LIVE_KEYWORDS = ("live", "现场")
_NON_ARTIST_DE_PREFIXES = {"我", "你", "他", "她", "它", "我们", "你们", "他们", "她们", "这", "那", "谁", "最", "爱"}


def _norm_music_text(text: str) -> str:
    return _NORM_PUNCT_RE.sub("", unicodedata.normalize("NFKC", text or "").strip().lower())


def _split_song_artists(raw: str) -> list[str]:
    return [part.strip() for part in _ARTIST_SPLIT_RE.split(raw or "") if part.strip()]


def _artist_matches(song_artists_raw: str, wanted_artist: str) -> bool:
    wanted_norm = _norm_music_text(wanted_artist)
    if not wanted_norm:
        return True
    wanted_has_symbol = bool(_COUNTERFEIT_ARTIST_RE.search(wanted_artist.strip()))
    for raw_part in _split_song_artists(song_artists_raw):
        if not wanted_has_symbol and _COUNTERFEIT_ARTIST_RE.search(raw_part):
            continue
        base_part = _PAREN_SUFFIX_RE.sub("", raw_part).strip()
        if _norm_music_text(raw_part) == wanted_norm or _norm_music_text(base_part) == wanted_norm:
            return True
    return False


def _title_match_score(song_name_raw: str, wanted_title: str) -> int:
    wanted_norm = _norm_music_text(wanted_title)
    if not wanted_norm:
        return 1
    full_norm = _norm_music_text(song_name_raw)
    base_norm = _norm_music_text(_PAREN_SUFFIX_RE.sub("", song_name_raw))
    if base_norm == wanted_norm or full_norm == wanted_norm:
        return 100
    if len(wanted_norm) >= 2 and (base_norm.startswith(wanted_norm) or wanted_norm in base_norm):
        return 60
    return 0


def _rank_music_candidates(
    songs: list[dict[str, Any]],
    *,
    query: str,
    artist: str,
    title: str,
    inferred_from_de: bool = False,
) -> list[dict[str, Any]]:
    """Filter and rank NetEase search results strictly against requested artist/title."""
    req_lower = unicodedata.normalize("NFKC", f"{query} {artist} {title}").lower()
    wants_live = any(k in req_lower for k in _LIVE_KEYWORDS)
    wants_alt = any(k in req_lower for k in _ALT_VERSION_KEYWORDS)
    tokens = [tok for tok in re.split(r"\s+", query.strip()) if tok]

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, song in enumerate(songs):
        name = str(song.get("name") or "")
        artists_str = str(song.get("artists") or "")
        score = 0

        if artist and title:
            if _artist_matches(artists_str, artist) and (t_score := _title_match_score(name, title)) > 0:
                score = 200 + t_score
            elif inferred_from_de and _title_match_score(name, query) >= 100:
                # Preserve real song titles containing "的" (e.g. "隐形的翅膀", "你的答案").
                score = 250
            else:
                continue
        elif artist:
            if not _artist_matches(artists_str, artist):
                continue
            score = 180
        elif title:
            t_score = _title_match_score(name, title)
            if t_score <= 0:
                continue
            score = 100 + t_score
        elif len(tokens) >= 2:
            # Multi-token raw query (e.g. "周杰伦 双截棍", "任贤齐 大海"): every token must match artist or title.
            if not all(_artist_matches(artists_str, tok) or _title_match_score(name, tok) > 0 for tok in tokens):
                continue
            score = 160
        else:
            if not (_artist_matches(artists_str, query) or _title_match_score(name, query) > 0):
                continue
            score = 140

        # Penalize counterfeit artist accounts when artist wasn't explicitly constrained.
        raw_artists = _split_song_artists(artists_str)
        if raw_artists and all(_COUNTERFEIT_ARTIST_RE.search(a) for a in raw_artists):
            score -= 80

        name_lower = unicodedata.normalize("NFKC", name).lower()
        if not wants_alt and any(k in name_lower for k in _ALT_VERSION_KEYWORDS):
            score -= 50
        if not wants_live and any(k in name_lower for k in _LIVE_KEYWORDS):
            score -= 20

        scored.append((score, -idx, song))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [song for _, _, song in scored]


class VoiceAgent:
    """Stateless metadata-driven intent executor powered by backend/voice_capabilities.yaml.

    Audio lifecycle (mpv ducking, barge-in task cancellation, and TTS playback) is owned exclusively
    by VoiceListener so layers never duplicate side effects.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
            "weather_get": self._tool_weather_get,
            "weather_set_city": self._tool_weather_set_city,
            "system_get_time": self._tool_system_get_time,
            "ui_navigate": self._tool_ui_navigate,
            "ui_set_theme_mode": self._tool_ui_set_theme_mode,
            "ui_set_standby_mode": self._tool_ui_set_standby_mode,
            "photo_frame_control": self._tool_photo_frame_control,
            "display_set_brightness": self._tool_display_set_brightness,
            "display_sleep": self._tool_display_sleep,
            "display_wake": self._tool_display_wake,
            "display_set_schedule": self._tool_display_set_schedule,
            "audio_set_volume": self._tool_audio_set_volume,
            "audio_switch_output": self._tool_audio_switch_output,
            "audio_list_devices": self._tool_audio_list_devices,
            "music_play": self._tool_music_play,
            "music_toggle_pause": self._tool_music_toggle_pause,
            "music_next": self._tool_music_next,
            "music_prev": self._tool_music_prev,
            "music_stop": self._tool_music_stop,
            "music_set_play_mode": self._tool_music_set_play_mode,
            "music_set_favorite": self._tool_music_set_favorite,
            "ha_call_service": self._tool_ha_call_service,
            "system_get_info": self._tool_system_get_info,
            "system_set_debug_log": self._tool_system_set_debug_log,
            "voice_set_ack_phrase": self._tool_voice_set_ack_phrase,
            "voice_set_audio_options": self._tool_voice_set_audio_options,
        }

    async def shutdown(self) -> None:
        return None

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return capability_registry.build_tool_schemas(ha_configured=ha_client.is_configured())

    def list_capabilities(self) -> dict[str, Any]:
        return {
            **capability_registry.get_meta(),
            "capabilities": capability_registry.list_capabilities(ha_configured=ha_client.is_configured()),
        }

    async def _tool_weather_get(self, args: dict[str, Any]) -> dict[str, Any]:
        w = await fetch_weather(args.get("city"))
        day = str(args.get("day", "today")).strip().lower()
        if not w.get("error") and w.get("temp") is not None:
            prefix = "上次获取的天气显示，" if w.get("stale") else ""
            if day == "tomorrow" and isinstance(w.get("tomorrow"), dict):
                tmr = w["tomorrow"]
                spoken = f"{prefix}{w['city']}明天{tmr.get('condition') or '天气暂不可用'}"
                if tmr.get("temp_min") is not None and tmr.get("temp_max") is not None:
                    spoken += f"，气温 {round(tmr['temp_min'])} 到 {round(tmr['temp_max'])} 度"
                w["spoken"] = spoken + "。"
            elif day != "tomorrow":
                spoken = f"{prefix}{w['city']}{w['condition']}，气温 {round(w['temp'])} 度"
                if w.get("temp_min") is not None and w.get("temp_max") is not None:
                    spoken += f"，今天 {round(w['temp_min'])} 到 {round(w['temp_max'])} 度"
                w["spoken"] = spoken + "。"
        elif not w.get("error"):
            w["error"] = "暂时无法获取天气数据"
        return w

    async def _tool_weather_set_city(self, args: dict[str, Any]) -> dict[str, Any]:
        city = str(args.get("city", "")).strip()
        geo = await geocode_city(city)
        if not geo:
            return {"ok": False, "error": f"未找到城市 {city}", "spoken": f"没有找到城市{city}。"}
        display_city, lat, lon = geo
        await config_store.patch({"weather": {"city": display_city, "latitude": lat, "longitude": lon}})
        return {"ok": True, "city": display_city, "spoken": f"已将默认天气城市切换为{display_city}。"}

    async def _tool_system_get_time(self, _args: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now()
        weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        t_str, d_str, wd = now.strftime("%H:%M"), f"{now.year}年{now.month}月{now.day}日", weekdays[now.weekday()]
        return {"date": d_str, "weekday": wd, "time": t_str, "spoken": f"现在是{d_str}{wd} {t_str}。"}

    async def _tool_ui_navigate(self, args: dict[str, Any]) -> dict[str, Any]:
        valid_tabs = {"standby", "music", "settings"}
        valid_sections = {"appearance", "standby", "network", "audio", "netease", "weather", "home_assistant", "voice", "system"}
        payload: dict[str, Any] = {}
        if "tab" in args:
            tab = str(args["tab"])
            if tab not in valid_tabs:
                return {"ok": False, "error": f"不支持的页面: {tab}"}
            payload["tab"] = tab
        if "settings_section" in args:
            section = str(args["settings_section"])
            if section not in valid_sections:
                return {"ok": False, "error": f"不支持的设置分栏: {section}"}
            payload["settings_section"] = section
            payload.setdefault("tab", "settings")
        if "vinyl_open" in args:
            payload["vinyl_open"] = bool(args["vinyl_open"])
        elif "tab" in payload:
            payload["vinyl_open"] = False
        await ws_hub.broadcast("ui", payload)
        return {"ok": True, **payload, "spoken": "已为您切换界面。"}

    async def _tool_ui_set_theme_mode(self, args: dict[str, Any]) -> dict[str, Any]:
        mode = str(args.get("mode", "ambient"))
        if mode not in ("ambient", "auto_day_night"):
            return {"ok": False, "error": f"不支持的主题模式: {mode}"}
        await config_store.patch({"ui": {"theme_mode": mode}})
        label = "专辑封面氛围光" if mode == "ambient" else "日夜自动切换"
        return {"ok": True, "theme_mode": mode, "spoken": f"已切换为{label}模式。"}

    async def _tool_ui_set_standby_mode(self, args: dict[str, Any]) -> dict[str, Any]:
        mode = str(args.get("mode", "photo_frame"))
        if mode not in ("clock", "photo_frame"):
            return {"ok": False, "error": f"不支持的待机模式: {mode}"}
        await config_store.patch({"ui": {"standby_mode": mode}})
        await ws_hub.broadcast("ui", {"tab": "standby", "vinyl_open": False})
        label = "电子相框" if mode == "photo_frame" else "时钟与天气"
        return {"ok": True, "standby_mode": mode, "spoken": f"已切换为{label}待机模式。"}

    async def _tool_photo_frame_control(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action", "next"))
        if action not in ("next", "prev"):
            return {"ok": False, "error": f"不支持的相框操作: {action}"}
        result = await photo_service.control(action)
        if not result["ok"]:
            return result
        spoken = "已切换到下一张照片。" if action == "next" else "已切换到上一张照片。"
        return {**result, "spoken": spoken}

    async def _tool_display_set_brightness(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("delta") is not None:
            res = await hardware_service.adjust_brightness_async(int(args["delta"]))
        else:
            res = await hardware_service.set_brightness_async(args["percent"])
        return {**res, "spoken": "亮度调整失败。" if res.get("error") else f"亮度已调至 {res['brightness']}%。"}

    async def _tool_display_sleep(self, _args: dict[str, Any]) -> dict[str, Any]:
        res = await hardware_service.sleep_screen()
        return {**res, "spoken": "关闭屏幕失败。" if res.get("error") else "已关闭屏幕。"}

    async def _tool_display_wake(self, _args: dict[str, Any]) -> dict[str, Any]:
        res = await hardware_service.wake_screen()
        return {**res, "spoken": "点亮屏幕失败。" if res.get("error") else "屏幕已点亮。"}

    async def _tool_display_set_schedule(self, args: dict[str, Any]) -> dict[str, Any]:
        screen_patch: dict[str, Any] = {}
        try:
            if args.get("on_time") is not None:
                screen_patch["schedule_on_time"] = normalize_hhmm(str(args["on_time"]))
            if args.get("off_time") is not None:
                screen_patch["schedule_off_time"] = normalize_hhmm(str(args["off_time"]))
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "spoken": "时间格式不对，请说明几点几分。"}
        if args.get("enabled") is not None:
            screen_patch["schedule_enabled"] = bool(args["enabled"])
        elif screen_patch:
            screen_patch["schedule_enabled"] = True
        if not screen_patch:
            return {"ok": False, "error": "未指定定时开关屏参数", "spoken": "请告诉我开启还是关闭，或指定亮屏与息屏时间。"}

        cur = config_store.config.screen
        next_enabled = bool(screen_patch.get("schedule_enabled", cur.schedule_enabled))
        next_on = str(screen_patch.get("schedule_on_time", cur.schedule_on_time))
        next_off = str(screen_patch.get("schedule_off_time", cur.schedule_off_time))
        if next_enabled and next_on == next_off:
            return {
                "ok": False,
                "error": "亮屏时间与息屏时间不能相同",
                "spoken": "亮屏时间和息屏时间不能相同，请设置不同的时间。",
            }

        saved = await config_store.patch({"screen": screen_patch})
        sc = saved.screen
        if sc.schedule_enabled:
            spoken = f"已开启定时开关屏，每天 {sc.schedule_on_time} 亮屏，{sc.schedule_off_time} 息屏，期间不再自动息屏。"
        else:
            spoken = "已关闭定时开关屏。"
        return {
            "ok": True,
            "schedule_enabled": sc.schedule_enabled,
            "schedule_on_time": sc.schedule_on_time,
            "schedule_off_time": sc.schedule_off_time,
            "spoken": spoken,
        }

    async def _tool_audio_set_volume(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("mute") is not None:
            want_mute = bool(args["mute"])
            res = await hardware_service.set_mute_async(want_mute)
            if res.get("error"):
                return {**res, "spoken": "静音切换失败。"}
            return {**res, "spoken": "已静音。" if res["muted"] else f"已取消静音，当前音量 {res['volume']}%。"}
        if args.get("delta") is not None:
            res = await hardware_service.adjust_volume_async(int(args["delta"]))
        else:
            res = await hardware_service.set_volume_async(args["percent"])
        return {**res, "spoken": "音量调整失败。" if res.get("error") else f"音量已调至 {res['volume']}%。"}

    async def _tool_audio_switch_output(self, args: dict[str, Any]) -> dict[str, Any]:
        return await hardware_service.switch_audio_output(str(args.get("target", "bluetooth")))

    async def _tool_audio_list_devices(self, _args: dict[str, Any]) -> dict[str, Any]:
        bt, sinks = await asyncio.gather(
            hardware_service.list_bluetooth_devices_async(),
            hardware_service.list_audio_sinks_async(),
        )
        active = next((s["description"] for s in sinks if s.get("is_default")), "本机扬声器")
        bt_names = [d["name"] for d in bt[:4]]
        if bt_names:
            spoken = f"当前音频输出为{active}，附近已知蓝牙设备有{'、'.join(bt_names)}。"
        else:
            spoken = f"当前音频输出为{active}，暂未发现已配对的蓝牙音箱。"
        return {"bluetooth_devices": bt, "audio_sinks": sinks, "spoken": spoken}

    async def _tool_music_play(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        artist = str(args.get("artist") or "").strip()
        title = str(args.get("title") or "").strip()
        if title in ("歌", "歌曲", "一首歌", "音乐"):
            title = ""

        inferred_from_de = False
        if not artist and not title and query:
            m = re.fullmatch(r"(.+?)的(.+)", query)
            if m:
                left, right = m.group(1).strip(), m.group(2).strip()
                if len(left) >= 2 and left not in _NON_ARTIST_DE_PREFIXES and right:
                    artist = left
                    title = "" if right in ("歌", "歌曲", "一首歌", "音乐") else right
                    inferred_from_de = True

        search_q = f"{artist} {title}".strip() if (artist or title) else query
        if not search_q:
            return {"ok": False, "error": "请提供要播放的歌名或歌手", "spoken": "您想听哪首歌呢？"}

        songs = await asyncio.to_thread(netease_service.search, search_q, 10)
        if inferred_from_de and query != search_q and not songs:
            songs = await asyncio.to_thread(netease_service.search, query, 10)
        candidates = _rank_music_candidates(
            songs,
            query=query or search_q,
            artist=artist,
            title=title,
            inferred_from_de=inferred_from_de,
        )
        if not candidates:
            if artist and title:
                msg = f"网易云音乐没有找到{artist}的《{title}》，可能没有这首歌或暂无版权。"
            elif title:
                msg = f"网易云音乐没有找到《{title}》。"
            elif artist:
                msg = f"网易云音乐暂未找到{artist}的歌曲。"
            else:
                msg = f"网易云音乐没有找到与「{search_q}」匹配的歌曲。"
            return {"ok": False, "error": msg, "spoken": msg}

        last_res: dict[str, Any] = {"ok": False, "error": "这首歌暂时无法播放。"}
        for song in candidates[:5]:
            res = await mpv_player.play_from_queue(song)
            if res.get("superseded"):
                return {**res, "ok": False, "error": "播放请求已取消", "spoken": "这次播放已取消。"}
            if res.get("ok") is not False:
                return {**res, "spoken": f"好的，正在播放{song['artists']}的{song['name']}。"}
            last_res = res
        return {**last_res, "spoken": f"找到匹配歌曲，但暂时无法获取音源（可能需要 VIP 或版权受限）。"}

    async def _tool_music_toggle_pause(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action") or "toggle").strip().lower()
        if action == "pause":
            res = await mpv_player.toggle_pause(playing=False)
            if res.get("playback_changed") is False:
                return {**res, "ok": True, "spoken": "当前已经暂停播放了。"}
            return {**res, "spoken": "暂停播放失败。" if res.get("ok") is False else "已暂停播放。"}
        if action == "resume":
            res = await mpv_player.toggle_pause(playing=True)
            if res.get("playback_changed") is False:
                return {**res, "ok": True, "spoken": "当前已经在播放了。"}
            return {**res, "spoken": "继续播放失败。" if res.get("ok") is False else "已继续播放。"}
        res = await mpv_player.toggle_pause()
        return {**res, "spoken": "切换播放状态失败。" if res.get("ok") is False else "已切换播放状态。"}

    async def _tool_music_next(self, _args: dict[str, Any]) -> dict[str, Any]:
        res = await mpv_player.next_track()
        return {**res, "spoken": "切换下一首失败。" if res.get("ok") is False else "已切到下一首。"}

    async def _tool_music_prev(self, _args: dict[str, Any]) -> dict[str, Any]:
        res = await mpv_player.prev_track()
        return {**res, "spoken": "切换上一首失败。" if res.get("ok") is False else "已切到上一首。"}

    async def _tool_music_stop(self, _args: dict[str, Any]) -> dict[str, Any]:
        res = await mpv_player.stop()
        return {**res, "spoken": "停止播放失败。" if res.get("ok") is False else "已停止播放。"}

    async def _tool_music_set_play_mode(self, args: dict[str, Any]) -> dict[str, Any]:
        mode = str(args.get("mode", "")).strip()
        res = await (mpv_player.set_play_mode(mode) if mode in PLAY_MODE_LABELS else mpv_player.cycle_play_mode())
        label = PLAY_MODE_LABELS.get(res.get("play_mode", "list"), "列表循环")
        return {**res, "spoken": f"已切换为{label}。"}

    async def _tool_music_set_favorite(self, args: dict[str, Any]) -> dict[str, Any]:
        track = mpv_player.current_track
        if not track:
            return {"ok": False, "spoken": "当前没有播放曲目。"}
        liked = bool(args.get("liked", True))
        await mpv_player.set_favorite(track, liked)
        return {"ok": True, "spoken": "已收藏当前歌曲。" if liked else "已取消收藏当前歌曲。"}

    async def _tool_ha_call_service(self, args: dict[str, Any]) -> dict[str, Any]:
        domain = str(args.get("domain") or "").strip()
        service = str(args.get("service") or "").strip()
        entity_id = str(args.get("entity_id") or "").strip()
        if not (domain and service and entity_id):
            return {"ok": False, "error": "缺少智能家居设备或服务参数", "spoken": "缺少要控制的设备信息。"}
        res = await ha_client.call_service(domain, service, entity_id)
        if not res.get("ok"):
            return {**res, "spoken": "智能家居控制失败，请检查 Home Assistant 连接。"}
        friendly = next(
            (e["name"] for e in ha_client.get_cached_entities_nonblocking() if e.get("entity_id") == entity_id),
            entity_id,
        )
        svc_labels = {"turn_on": "已打开", "turn_off": "已关闭", "toggle": "已切换"}
        verb = svc_labels.get(service, "已操作")
        return {**res, "spoken": f"{verb}{friendly}。"}

    async def _tool_system_get_info(self, _args: dict[str, Any]) -> dict[str, Any]:
        info = hardware_service.get_system_info()
        free_mb = (info.get("storage") or {}).get("free_mb")
        storage_str = f"，剩余存储 {round(free_mb / 1024, 1)} GB" if isinstance(free_mb, (int, float)) else ""
        spoken = f"本机 IP 为 {info['ip']}，当前亮度 {info['brightness']}%，音量 {info['volume']}%{storage_str}。"
        return {**info, "spoken": spoken}

    async def _tool_system_set_debug_log(self, args: dict[str, Any]) -> dict[str, Any]:
        enabled = bool(args.get("enabled", False))
        await config_store.patch({"server": {"debug_log_to_disk": enabled}})
        spoken = "已临时开启调试日志写入本地存储，排查完成后记得关闭。" if enabled else "已关闭调试日志写盘，日志仅留存内存。"
        return {"ok": True, "debug_log_to_disk": enabled, "spoken": spoken}

    async def _tool_voice_set_ack_phrase(self, args: dict[str, Any]) -> dict[str, Any]:
        kind = "wake" if str(args.get("kind", "asr")) == "wake" else "asr"
        phrase = str(args.get("text", "")).strip()
        if not phrase:
            return {"ok": False, "error": "应答词不能为空"}
        # The command's spoken confirmation owns playback. Settings provides a separate preview.
        res = await tts_service.regenerate_ack(kind, text=phrase, preview=False)
        label = "唤醒应答词" if kind == "wake" else "识别后应答词"
        return {**res, "spoken": f"已把{label}更新为{phrase}。"}

    async def _tool_voice_set_audio_options(self, args: dict[str, Any]) -> dict[str, Any]:
        option_labels = {
            "aec_enabled": ("开启回声消除", "关闭回声消除"),
            "enc_enabled": ("开启背景降噪", "关闭背景降噪"),
            "barge_in_enabled": ("开启语音打断", "关闭语音打断"),
            "beamforming_enabled": ("开启双麦波束成形", "关闭双麦波束成形"),
        }
        voice_patch: dict[str, bool | str] = {}
        changes: list[str] = []
        for key, (on_label, off_label) in option_labels.items():
            if args.get(key) is not None:
                val = bool(args[key])
                voice_patch[key] = val
                changes.append(on_label if val else off_label)
        modes = {"mono": "切换左麦单路唤醒", "dual_channel": "切换双麦独立唤醒", "broadside": "切换双麦混合唤醒"}
        mode = args.get("kws_input_mode")
        if isinstance(mode, str) and mode in modes:
            voice_patch["kws_input_mode"] = mode
            changes.append(modes[mode])
        if not voice_patch:
            return {"ok": False, "error": "未指定要修改的语音前端开关"}

        saved = await config_store.patch({"voice": voice_patch})
        vc = saved.voice
        return {
            "ok": True,
            "enc_enabled": vc.enc_enabled,
            "aec_enabled": vc.aec_enabled,
            "barge_in_enabled": vc.barge_in_enabled,
            "beamforming_enabled": vc.beamforming_enabled,
            "kws_input_mode": vc.kws_input_mode,
            "spoken": f"已为您{'并'.join(changes)}。",
        }

    async def execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        handler = self._handlers.get(name)
        if not handler:
            return {"ok": False, "error": f"Unknown capability: {name}"}
        if error := capability_registry.validate_arguments(name, args, ha_configured=ha_client.is_configured()):
            return {"ok": False, "error": error, "spoken": f"{error}。"}
        return await handler(args)

    def _resolve_llm_key(self) -> str:
        vc = config_store.config.voice
        if vc.llm_api_key.strip():
            return vc.llm_api_key.strip()
        url_l = vc.llm_base_url.lower()
        if "maas.aliyuncs.com" in url_l or "dashscope" in url_l:
            return vc.dashscope_api_key.strip()
        return ""

    async def _build_system_prompt(self) -> str:
        ha_ready = ha_client.is_configured()
        meta = capability_registry.get_meta()
        cap_summary = capability_registry.build_capability_summary(ha_configured=ha_ready)
        info = hardware_service.get_system_info()
        track = mpv_player.current_track
        track_desc = f"{track.get('name')} - {track.get('artists')}" if track else "无"

        # Stale-while-revalidate snapshots for BT & HA; only await HA on cold boot so first voice turn has entities.
        bt_devs = hardware_service.audio.get_cached_bluetooth_devices()
        if not ha_ready:
            entities: list[dict[str, Any]] = []
        elif ha_client.has_cached_entities():
            entities = ha_client.get_cached_entities_nonblocking()
        else:
            entities = await ha_client.get_entities(use_cache=True, timeout=1.5)

        bt_summary = (
            ", ".join(
                f"{d['name']}({'已连' if d.get('connected') else '已配对' if d.get('paired') else '未配对'})"
                for d in bt_devs[:6]
            )
            or "无"
        )
        lines = [
            f"你是 ThinkSmart View 桌面智能屏的语音助手「{meta['assistant_name']}」。",
            meta["reply_style"],
            "你必须严格依据以下能力清单优先调用工具执行用户需求，绝不要在已支持的能力上回复不支持：",
            cap_summary,
            f"本机当前状态：默认城市 {config_store.config.weather.city}，主题 {config_store.config.ui.theme_mode}，亮度 {info['brightness']}%，音量 {info['volume']}%，正在播放：{track_desc}，播放模式：{PLAY_MODE_LABELS.get(mpv_player.play_mode, '列表循环')}，已知蓝牙设备：{bt_summary}。",
        ]
        if entities:
            summary = "; ".join(f"{e['name']}({e['entity_id']}={e['state']})" for e in entities[:20])
            lines.append(f"可控 Home Assistant 实体：{summary}")
        return "\n".join(lines)

    async def handle_text_command(self, text: str, turn_id: int | None = None) -> dict[str, Any]:
        """Executes transcribed voice text via metadata fast-path or LLM Function Calling."""
        meta = dict(current_voice_meta.get() or {})
        eff_turn_id = turn_id if turn_id is not None else meta.get("turn_id", current_voice_turn_id.get())
        if eff_turn_id is not None:
            meta["turn_id"] = eff_turn_id

        def _payload(**fields: Any) -> dict[str, Any]:
            if meta:
                for k, v in meta.items():
                    if v is not None and k not in fields:
                        fields[k] = v
            return fields

        await ws_hub.broadcast("voice", _payload(state="thinking", text=text))
        try:
            ha_ready = ha_client.is_configured()
            fast = capability_registry.match_fast_path(text, ha_configured=ha_ready)
            if fast is not None:
                cap_id, cap_args = fast
                result = await self.execute_tool(cap_id, cap_args)
                reply = str(result.get("spoken") or result.get("error") or "已完成。")
                actions = [{"tool": cap_id, "args": cap_args, "result": result}]
                await ws_hub.broadcast("voice", _payload(state="done", text=text, reply=reply, actions=actions))
                return _payload(reply=reply, actions=actions, fast_path=True)

            vc = config_store.config.voice
            llm_key = self._resolve_llm_key()
            if not vc.llm_base_url or not llm_key or not vc.llm_model:
                reply = "未命中本地快捷指令，请在「设置 → 语音助手」配置大模型地址与 Key。"
                await ws_hub.broadcast("voice", _payload(state="done", text=text, reply=reply, actions=[]))
                return _payload(reply=reply, actions=[])

            client = get_http_client()
            chat_url = f"{vc.llm_base_url.rstrip('/')}/chat/completions"
            headers = {"Authorization": f"Bearer {llm_key}"}
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": await self._build_system_prompt()},
                {"role": "user", "content": text},
            ]
            req_body: dict[str, Any] = {
                "model": vc.llm_model,
                "messages": messages,
                "tools": self.get_tool_schemas(),
            }
            resp = await client.post(
                chat_url,
                headers=headers,
                json=req_body,
                timeout=25.0,
            )
            resp.raise_for_status()
            msg = resp.json()["choices"][0]["message"]

            actions: list[dict[str, Any]] = []
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                messages.append(msg)
                for tc in tool_calls:
                    function = tc.get("function", {}) if isinstance(tc, dict) else {}
                    fn_name = function.get("name", "") if isinstance(function, dict) else ""
                    try:
                        if not isinstance(fn_name, str) or not fn_name:
                            raise ValueError("invalid tool name")
                        raw_args = function.get("arguments", "")
                        if isinstance(raw_args, str) and not raw_args.strip():
                            raw_args = "{}"
                        fn_args = json.loads(raw_args)
                        if not isinstance(fn_args, dict):
                            raise ValueError("invalid tool call")
                    except (TypeError, ValueError):
                        fn_name = fn_name if isinstance(fn_name, str) else ""
                        fn_args = {}
                        result = {"ok": False, "error": "工具参数无法解析", "spoken": "没能确认要执行的操作，请再说一次。"}
                    else:
                        result = await self.execute_tool(fn_name, fn_args)
                    actions.append({"tool": fn_name, "args": fn_args, "result": result})
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.get("id", "") if isinstance(tc, dict) else "",
                            "name": fn_name,
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )

                needs_llm_summary = (
                    len(actions) == 1
                    and actions[0]["tool"] == "weather_get"
                    and any(k in text for k in ("明", "后天", "下雨", "穿"))
                    and actions[0]["args"].get("day") != "tomorrow"
                )
                failures = [a["result"] for a in actions if a["result"].get("ok") is False or a["result"].get("error")]
                if len(failures) == len(actions):
                    reply = " ".join(dict.fromkeys(
                        str(result.get("spoken") or result.get("error") or "操作失败。") for result in failures
                    ))
                elif len(actions) == 1 and actions[0]["result"].get("spoken") and not needs_llm_summary:
                    reply = str(actions[0]["result"]["spoken"])
                else:
                    reply = ""
                    try:
                        follow_body: dict[str, Any] = {"model": vc.llm_model, "messages": messages}
                        follow = await client.post(
                            chat_url,
                            headers=headers,
                            json=follow_body,
                            timeout=25.0,
                        )
                        if follow.status_code < 400:
                            reply = str(follow.json()["choices"][0]["message"].get("content") or "").strip()
                    except Exception:
                        pass
                    if not reply:
                        reply = str(actions[-1]["result"].get("spoken") or
                                    ("部分操作失败，请查看结果。" if failures else "已经帮您处理好了。"))
            else:
                reply = str(msg.get("content") or "").strip() or "没听明白，请再说一次。"

            await ws_hub.broadcast("voice", _payload(state="done", text=text, reply=reply, actions=actions))
            return _payload(reply=reply, actions=actions)
        except Exception as exc:
            reply = f"执行失败：{exc}"
            await ws_hub.broadcast("voice", _payload(state="done", text=text, reply=reply, actions=[]))
            return _payload(reply=reply, actions=[], error=str(exc))


voice_agent = VoiceAgent()
