from datetime import datetime
import json
from typing import Any
import httpx

from app.config import config_store
from app.services.capability_registry import capability_registry
from app.services.ha_client import ha_client
from app.services.hardware import hardware_service
from app.services.mpv_player import mpv_player
from app.services.netease import netease_service
from app.services.tts_service import tts_service
from app.services.weather_service import fetch_weather, geocode_city
from app.ws_hub import ws_hub


class VoiceAgent:
    """Metadata-driven voice agent powered by backend/voice_capabilities.yaml."""

    def __init__(self) -> None:
        self._http: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(timeout=25.0)
        return self._http

    async def shutdown(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return capability_registry.build_tool_schemas(ha_configured=ha_client.is_configured())

    def list_capabilities(self) -> dict[str, Any]:
        meta = capability_registry.get_meta()
        return {
            **meta,
            "capabilities": capability_registry.list_capabilities(ha_configured=ha_client.is_configured()),
        }

    async def _switch_audio_output(self, target: str) -> dict[str, Any]:
        t = target.strip().lower()
        want_builtin = any(k in t for k in ("builtin", "本机", "内置", "自带", "本地", "扬声器", "喇叭")) and "蓝牙" not in t

        if want_builtin:
            sinks = hardware_service.list_audio_sinks()
            aec = next((s for s in sinks if not s.get("is_bluetooth")), None)
            if aec:
                hardware_service.set_default_sink(aec["id"], aec["name"])
                await mpv_player.set_audio_device(aec["mpv_device"])
                return {"ok": True, "mode": "builtin", "device": aec["description"], "spoken": "已切回本机扬声器播放。"}
            await mpv_player.set_audio_device("pipewire/thinksmart_aec_sink")
            return {"ok": True, "mode": "builtin", "device": "本机扬声器", "spoken": "已切回本机扬声器播放。"}

        devices = hardware_service.list_bluetooth_devices()
        matched_dev = None
        if t not in ("bluetooth", "bt", "蓝牙", "蓝牙音箱", "音箱"):
            matched_dev = next((d for d in devices if t in str(d.get("name", "")).lower()), None)
        if not matched_dev:
            matched_dev = (
                next((d for d in devices if d.get("connected")), None)
                or next((d for d in devices if d.get("paired")), None)
                or (devices[0] if devices else None)
            )
        if not matched_dev:
            return {"ok": False, "error": "没有找到已配对的蓝牙音箱，请先在设置里配对。", "spoken": "还没找到已配对的蓝牙音箱，请先在设置里配对哦。"}

        res = await hardware_service.connect_bluetooth(str(matched_dev["mac"]))
        if res.get("ok") and res.get("mpv_device"):
            await mpv_player.set_audio_device(str(res["mpv_device"]))
        elif res.get("ok"):
            sinks = hardware_service.list_audio_sinks()
            bt_sink = next((s for s in sinks if s.get("is_bluetooth")), None)
            if bt_sink:
                hardware_service.set_default_sink(bt_sink["id"], bt_sink["name"])
                await mpv_player.set_audio_device(bt_sink["mpv_device"])
        ok = bool(res.get("ok"))
        spoken = f"已切换到蓝牙音箱 {matched_dev['name']} 播放。" if ok else "切换蓝牙音箱失败，请检查音箱是否开机。"
        return {"ok": ok, "device": matched_dev["name"], "mac": matched_dev["mac"], "spoken": spoken}

    async def execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "weather_get":
            w = await fetch_weather(args.get("city"))
            if not w.get("error") and w.get("temp") is not None:
                spoken = f"{w['city']}现在{w['condition']}，气温 {round(w['temp'])} 度"
                if w.get("temp_min") is not None and w.get("temp_max") is not None:
                    spoken += f"，今天 {round(w['temp_min'])} 到 {round(w['temp_max'])} 度"
                spoken += "。"
                w["spoken"] = spoken
            return w

        if name == "weather_set_city":
            city = str(args.get("city", "")).strip()
            geo = await geocode_city(city)
            if not geo:
                return {"ok": False, "error": f"未找到城市 {city}", "spoken": f"没有找到城市{city}。"}
            display_city, lat, lon = geo
            config_store.config.weather.city = display_city
            config_store.config.weather.latitude = lat
            config_store.config.weather.longitude = lon
            saved = config_store.save(config_store.config)
            await ws_hub.broadcast("config", saved.model_dump())
            return {"ok": True, "city": display_city, "spoken": f"已将默认天气城市切换为{display_city}。"}

        if name == "system_get_time":
            now = datetime.now()
            weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
            t_str = now.strftime("%H:%M")
            d_str = f"{now.year}年{now.month}月{now.day}日"
            wd = weekdays[now.weekday()]
            return {"date": d_str, "weekday": wd, "time": t_str, "spoken": f"现在是{d_str}{wd} {t_str}。"}

        if name == "ui_navigate":
            payload: dict[str, Any] = {}
            if "tab" in args:
                payload["tab"] = args["tab"]
            if "settings_section" in args:
                payload["settings_section"] = args["settings_section"]
            if "vinyl_open" in args:
                payload["vinyl_open"] = bool(args["vinyl_open"])
            await ws_hub.broadcast("ui", payload)
            return {"ok": True, **payload, "spoken": "已为您切换界面。"}

        if name == "ui_set_theme_mode":
            mode = str(args.get("mode", "ambient"))
            if mode not in ("ambient", "auto_day_night"):
                return {"ok": False, "error": f"不支持的主题模式: {mode}"}
            config_store.config.ui.theme_mode = mode  # type: ignore[assignment]
            saved = config_store.save(config_store.config)
            await ws_hub.broadcast("config", saved.model_dump())
            label = "专辑封面氛围光" if mode == "ambient" else "日夜自动切换"
            return {"ok": True, "theme_mode": mode, "spoken": f"已切换为{label}模式。"}

        if name == "display_set_brightness":
            if "delta" in args and args["delta"] is not None:
                res = hardware_service.adjust_brightness(int(args["delta"]))
            else:
                res = hardware_service.set_brightness(int(args.get("percent", 70)))
            await ws_hub.broadcast("screen", {"screen_on": res["screen_on"], "brightness": res["brightness"]})
            return {**res, "spoken": f"亮度已调至 {res['brightness']}%。"}

        if name == "display_sleep":
            res = await hardware_service.sleep_screen()
            return {**res, "spoken": "已关闭屏幕。"}

        if name == "display_wake":
            res = await hardware_service.wake_screen()
            return {**res, "spoken": "屏幕已点亮。"}

        if name == "audio_set_volume":
            if "delta" in args and args["delta"] is not None:
                res = hardware_service.adjust_volume(int(args["delta"]))
            else:
                res = hardware_service.set_volume(int(args.get("percent", 50)))
            return {**res, "spoken": f"音量已调至 {res['volume']}%。"}

        if name == "audio_switch_output":
            return await self._switch_audio_output(str(args.get("target", "bluetooth")))

        if name == "audio_list_devices":
            return {
                "bluetooth_devices": hardware_service.list_bluetooth_devices(),
                "audio_sinks": hardware_service.list_audio_sinks(),
            }

        if name == "music_play":
            songs = netease_service.search(str(args["query"]), limit=1)
            if not songs:
                return {"ok": False, "error": f"未在网易云音乐找到「{args['query']}」", "spoken": f"没有找到{args['query']}。"}
            url = netease_service.get_track_url(songs[0]["id"])
            if not url:
                return {"ok": False, "error": f"找到《{songs[0]['name']}》，但无法获取播放音源", "spoken": "找到这首歌了，但暂时无法获取音源。"}
            res = await mpv_player.play_url(url, songs[0])
            return {**res, "spoken": f"好的，正在播放{songs[0]['artists']}的{songs[0]['name']}。"}

        if name == "music_toggle_pause":
            res = await mpv_player.toggle_pause()
            return {**res, "spoken": "已切换播放状态。"}

        if name == "music_next":
            res = await mpv_player.next_track()
            return {**res, "spoken": "已切到下一首。"}

        if name == "music_prev":
            res = await mpv_player.prev_track()
            return {**res, "spoken": "已切到上一首。"}

        if name == "music_stop":
            res = await mpv_player.stop()
            return {**res, "spoken": "已停止播放。"}

        if name == "ha_call_service":
            return await ha_client.call_service(args["domain"], args["service"], args["entity_id"])

        if name == "system_get_info":
            return hardware_service.get_system_info()

        if name == "voice_set_ack_phrase":
            kind = str(args.get("kind", "asr"))
            phrase = str(args.get("text", "")).strip()
            if not phrase:
                return {"ok": False, "error": "应答词不能为空"}
            if kind == "wake":
                config_store.config.voice.wake_ack_text = phrase
                saved = config_store.save(config_store.config)
                await ws_hub.broadcast("config", saved.model_dump())
                res = await tts_service.regenerate_wake_ack(text=phrase)
                return {**res, "spoken": f"已把唤醒应答词更新为{phrase}。"}
            config_store.config.voice.asr_ack_text = phrase
            saved = config_store.save(config_store.config)
            await ws_hub.broadcast("config", saved.model_dump())
            res = await tts_service.regenerate_asr_ack(text=phrase)
            return {**res, "spoken": f"已把识别后应答词更新为{phrase}。"}

        return {"ok": False, "error": f"Unknown capability: {name}"}

    async def _build_system_prompt(self) -> str:
        ha_ready = ha_client.is_configured()
        meta = capability_registry.get_meta()
        cap_summary = capability_registry.build_capability_summary(ha_configured=ha_ready)
        info = hardware_service.get_system_info()
        track = mpv_player.current_track
        track_desc = f"{track.get('name')} - {track.get('artists')}" if track else "无"
        bt_devs = hardware_service.list_bluetooth_devices()
        bt_summary = ", ".join(
            f"{d['name']}({'已连' if d.get('connected') else '已配对' if d.get('paired') else '未配对'})"
            for d in bt_devs[:6]
        ) or "无"

        lines = [
            f"你是 ThinkSmart View 桌面智能屏的语音助手「{meta['assistant_name']}」。",
            meta["reply_style"],
            "你必须严格依据以下能力清单优先调用工具执行用户需求，绝不要在已支持的能力上回复不支持：",
            cap_summary,
            f"本机当前状态：默认城市 {config_store.config.weather.city}，主题 {config_store.config.ui.theme_mode}，亮度 {info['brightness']}%，音量 {info['volume']}%，正在播放：{track_desc}，已知蓝牙设备：{bt_summary}。",
        ]
        if ha_ready:
            entities = await ha_client.get_entities()
            if entities:
                summary = "; ".join(f"{e['name']}({e['entity_id']}={e['state']})" for e in entities[:20])
                lines.append(f"可控 Home Assistant 实体：{summary}")
        return "\n".join(lines)

    async def handle_text_command(self, text: str) -> dict[str, Any]:
        """Executes transcribed voice text via metadata fast-path or 2-step LLM Function Calling."""
        await mpv_player.duck()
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
            llm_key = (
                vc.llm_api_key.strip()
                or (vc.asr_api_key.strip() if "siliconflow" in vc.llm_base_url.lower() else "")
                or (vc.dashscope_api_key.strip() if "dashscope" in vc.llm_base_url.lower() else "")
            )
            if not vc.llm_base_url or not llm_key or not vc.llm_model:
                reply = "未命中本地快捷指令，请在「设置 → 语音与大模型」配置大模型 Key。"
                await ws_hub.broadcast("voice", {"state": "done", "text": text, "reply": reply, "actions": []})
                return {"reply": reply, "actions": []}

            system_prompt = await self._build_system_prompt()
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text},
            ]

            resp = await self._client().post(
                f"{vc.llm_base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {llm_key}"},
                json={
                    "model": vc.llm_model,
                    "messages": messages,
                    "tools": self.get_tool_schemas(),
                },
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
                        fn_args = json.loads(tc["function"].get("arguments") or "{}")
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

                follow = await self._client().post(
                    f"{vc.llm_base_url.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {llm_key}"},
                    json={"model": vc.llm_model, "messages": messages},
                )
                reply = (
                    str(follow.json()["choices"][0]["message"].get("content") or "").strip()
                    if follow.status_code < 400
                    else ""
                )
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
        finally:
            await mpv_player.unduck()


voice_agent = VoiceAgent()
