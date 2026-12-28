import asyncio
from datetime import datetime
import json
from typing import Any, Awaitable, Callable

from app.config import config_store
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
        if "vinyl_open" in args:
            payload["vinyl_open"] = bool(args["vinyl_open"])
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
        await ws_hub.broadcast("ui", {"tab": "standby"})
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
            raw_pct = args.get("percent")
            res = await hardware_service.set_brightness_async(int(raw_pct if raw_pct is not None else 70))
        return {**res, "spoken": "亮度调整失败。" if res.get("error") else f"亮度已调至 {res['brightness']}%。"}

    async def _tool_display_sleep(self, _args: dict[str, Any]) -> dict[str, Any]:
        res = await hardware_service.sleep_screen()
        return {**res, "spoken": "关闭屏幕失败。" if res.get("error") else "已关闭屏幕。"}

    async def _tool_display_wake(self, _args: dict[str, Any]) -> dict[str, Any]:
        res = await hardware_service.wake_screen()
        return {**res, "spoken": "点亮屏幕失败。" if res.get("error") else "屏幕已点亮。"}

    async def _tool_audio_set_volume(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("delta") is not None:
            res = await hardware_service.adjust_volume_async(int(args["delta"]))
        else:
            raw_pct = args.get("percent")
            res = await hardware_service.set_volume_async(int(raw_pct if raw_pct is not None else 50))
        return {**res, "spoken": "音量调整失败。" if res.get("error") else f"音量已调至 {res['volume']}%。"}

    async def _tool_audio_switch_output(self, args: dict[str, Any]) -> dict[str, Any]:
        return await hardware_service.switch_audio_output(str(args.get("target", "bluetooth")))

    async def _tool_audio_list_devices(self, _args: dict[str, Any]) -> dict[str, Any]:
        bt, sinks = await asyncio.gather(
            hardware_service.list_bluetooth_devices_async(),
            hardware_service.list_audio_sinks_async(),
        )
        return {"bluetooth_devices": bt, "audio_sinks": sinks}

    async def _tool_music_play(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "请提供要播放的歌名或歌手", "spoken": "您想听哪首歌呢？"}
        songs = await asyncio.to_thread(netease_service.search, query, 1)
        if not songs:
            return {"ok": False, "error": f"未在网易云音乐找到「{query}」", "spoken": f"没有找到{query}。"}
        url = await asyncio.to_thread(netease_service.get_track_url, songs[0]["id"])
        if not url:
            return {
                "ok": False,
                "error": f"找到《{songs[0]['name']}》，但无法获取播放音源",
                "spoken": "找到这首歌了，但暂时无法获取音源。",
            }
        res = await mpv_player.play_url(url, songs[0])
        return {**res, "spoken": "这首歌暂时无法播放。" if res.get("ok") is False else f"好的，正在播放{songs[0]['artists']}的{songs[0]['name']}。"}

    async def _tool_music_toggle_pause(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action") or "toggle").strip().lower()
        if action == "pause":
            if not mpv_player.is_playing:
                return {**mpv_player.status(), "ok": True, "spoken": "当前已经暂停播放了。"}
            res = await mpv_player.toggle_pause()
            return {**res, "spoken": "暂停播放失败。" if res.get("ok") is False else "已暂停播放。"}
        if action == "resume":
            if mpv_player.is_playing:
                return {**mpv_player.status(), "ok": True, "spoken": "当前已经在播放了。"}
            res = await mpv_player.toggle_pause()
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
        return await ha_client.call_service(domain, service, entity_id)

    async def _tool_system_get_info(self, _args: dict[str, Any]) -> dict[str, Any]:
        return hardware_service.get_system_info()

    async def _tool_voice_set_ack_phrase(self, args: dict[str, Any]) -> dict[str, Any]:
        kind = "wake" if str(args.get("kind", "asr")) == "wake" else "asr"
        phrase = str(args.get("text", "")).strip()
        if not phrase:
            return {"ok": False, "error": "应答词不能为空"}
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

        # Query cached BT & HA contexts concurrently with tight HA timeout so prompt building never stalls voice
        bt_coro = hardware_service.list_bluetooth_devices_async(use_cache=True)
        ha_coro = ha_client.get_entities(use_cache=True, timeout=1.5) if ha_ready else asyncio.sleep(0, result=[])
        bt_devs, entities = await asyncio.gather(bt_coro, ha_coro)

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

    async def handle_text_command(self, text: str) -> dict[str, Any]:
        """Executes transcribed voice text via metadata fast-path or LLM Function Calling."""
        await ws_hub.broadcast("voice", {"state": "thinking", "text": text})
        try:
            ha_ready = ha_client.is_configured()
            fast = capability_registry.match_fast_path(text, ha_configured=ha_ready)
            if fast is not None:
                cap_id, cap_args = fast
                result = await self.execute_tool(cap_id, cap_args)
                reply = str(result.get("spoken") or result.get("error") or "已完成。")
                actions = [{"tool": cap_id, "args": cap_args, "result": result}]
                await ws_hub.broadcast("voice", {"state": "done", "text": text, "reply": reply, "actions": actions})
                return {"reply": reply, "actions": actions, "fast_path": True}

            vc = config_store.config.voice
            llm_key = self._resolve_llm_key()
            if not vc.llm_base_url or not llm_key or not vc.llm_model:
                reply = "未命中本地快捷指令，请在「设置 → 语音与大模型」配置大模型地址与 Key。"
                await ws_hub.broadcast("voice", {"state": "done", "text": text, "reply": reply, "actions": []})
                return {"reply": reply, "actions": []}

            client = get_http_client()
            chat_url = f"{vc.llm_base_url.rstrip('/')}/chat/completions"
            headers = {"Authorization": f"Bearer {llm_key}"}
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": await self._build_system_prompt()},
                {"role": "user", "content": text},
            ]
            resp = await client.post(
                chat_url,
                headers=headers,
                json={"model": vc.llm_model, "messages": messages, "tools": self.get_tool_schemas()},
                timeout=25.0,
            )
            resp.raise_for_status()
            msg = resp.json()["choices"][0]["message"]

            actions: list[dict[str, Any]] = []
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                messages.append(msg)
                for tc in tool_calls:
                    fn_name = tc["function"]["name"]
                    try:
                        parsed_args = json.loads(tc["function"].get("arguments") or "{}")
                        fn_args = parsed_args if isinstance(parsed_args, dict) else {}
                    except json.JSONDecodeError:
                        fn_args = {}
                    result = await self.execute_tool(fn_name, fn_args)
                    actions.append({"tool": fn_name, "args": fn_args, "result": result})
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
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
                if len(actions) == 1 and actions[0]["result"].get("spoken") and not needs_llm_summary:
                    reply = str(actions[0]["result"]["spoken"])
                else:
                    reply = ""
                    try:
                        follow = await client.post(
                            chat_url,
                            headers=headers,
                            json={"model": vc.llm_model, "messages": messages},
                            timeout=25.0,
                        )
                        if follow.status_code < 400:
                            reply = str(follow.json()["choices"][0]["message"].get("content") or "").strip()
                    except Exception as follow_exc:
                        logger.warning("2nd-turn LLM summary failed after tool execution: %s", follow_exc)
                    if not reply:
                        reply = str(actions[-1]["result"].get("spoken") or "已经帮您处理好了。")
            else:
                reply = str(msg.get("content") or "").strip() or "没听明白，请再说一次。"

            await ws_hub.broadcast("voice", {"state": "done", "text": text, "reply": reply, "actions": actions})
            return {"reply": reply, "actions": actions}
        except Exception as exc:
            reply = f"执行失败：{exc}"
            await ws_hub.broadcast("voice", {"state": "done", "text": text, "reply": reply, "actions": []})
            return {"reply": reply, "actions": [], "error": str(exc)}


voice_agent = VoiceAgent()
