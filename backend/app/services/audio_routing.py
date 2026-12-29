from __future__ import annotations

import asyncio
import json
import logging
import platform
import re
import shutil
import time
from typing import Any, Callable

from app.config import config_store
from app.services.mpv_player import mpv_player as default_mpv_player
from app.services.wifi_service import RunCmdFn, default_run_cmd
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.audio_routing")

_UNNAMED_BT_RE = re.compile(r"^([0-9A-Fa-f]{2}[-:]){5}[0-9A-Fa-f]{2}$")
DMIC_GAIN = 105


class AudioRoutingService:
    """Coordinates PipeWire volume, Bluetooth A2DP speakers, Sink/Source routing, and DMIC capture gain."""

    BT_CACHE_TTL_SEC = 20.0

    def __init__(
        self,
        *,
        is_linux: Callable[[], bool] | None = None,
        run_cmd: RunCmdFn | None = None,
        which: Callable[[str], str | None] | None = None,
        get_mpv_player: Callable[[], Any] | None = None,
        on_activity: Callable[[], None] | None = None,
    ) -> None:
        self._is_linux = is_linux or (lambda: platform.system() == "Linux")
        self._run_cmd = run_cmd or default_run_cmd
        self._custom_which = which
        self._which_cache: dict[str, str | None] = {}
        self._get_mpv_player = get_mpv_player or (lambda: default_mpv_player)
        self._on_activity = on_activity or (lambda: None)

        self.volume: int = 60
        self.muted: bool = False
        self.default_sink: str = ""
        self._mock_bt_connected: set[str] = set()
        self._mock_active_sink: str = "builtin"
        self._bt_cache: list[dict[str, Any]] = []
        self._bt_cache_ts: float = 0.0
        self._bt_refresh_task: asyncio.Task[Any] | None = None
        self._audio_route_lock = asyncio.Lock()

    def _which(self, cmd: str) -> str | None:
        if self._custom_which is not None:
            return self._custom_which(cmd)
        if cmd not in self._which_cache:
            self._which_cache[cmd] = shutil.which(cmd)
        return self._which_cache[cmd]

    # --- PipeWire Master Volume ---

    async def read_wpctl_volume(self) -> tuple[int, bool]:
        """Reads current default sink volume (0-100) and mute state from PipeWire."""
        rc, stdout, _ = await self._run_cmd("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@")
        if rc == 0 and stdout:
            muted = "[MUTED]" in stdout
            m = re.search(r"Volume:\s*([0-9.]+)", stdout)
            if m:
                try:
                    pct = max(0, min(100, int(round(float(m.group(1)) * 100))))
                    self.volume = pct
                    self.muted = muted
                    return pct, muted
                except ValueError:
                    pass
        return self.volume, self.muted

    async def set_volume_async(self, percent: int) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        muted = self.muted
        error: str | None = None
        if self._is_linux():
            await self._run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0")
            rc, _, stderr = await self._run_cmd("wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{percent}%")
            if rc != 0:
                error = stderr.strip() or f"wpctl exited with {rc}"
                logger.warning("Volume set failed: %s", error)
            percent, muted = await self.read_wpctl_volume()
        else:
            self.volume = percent
            self.muted = muted = False
        await ws_hub.broadcast("volume", {"volume": percent, "muted": muted})
        return {"volume": percent, "muted": muted, "error": error}

    async def step_volume_async(self, delta: int = 0, toggle_mute: bool = False) -> dict[str, Any]:
        self._on_activity()
        error: str | None = None
        muted = False
        if self._is_linux():
            if toggle_mute:
                rc, _, stderr = await self._run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle")
            else:
                await self._run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0")
                op = f"{abs(delta)}%+" if delta >= 0 else f"{abs(delta)}%-"
                rc, _, stderr = await self._run_cmd("wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", op)
            if rc != 0:
                error = stderr.strip() or f"wpctl exited with {rc}"
                logger.warning("Volume step failed: %s", error)
            pct, muted = await self.read_wpctl_volume()
        else:
            if toggle_mute:
                self.muted = not self.muted
            else:
                self.volume = max(0, min(100, self.volume + delta))
                self.muted = False
            pct, muted = self.volume, self.muted
        await ws_hub.broadcast("volume", {"volume": pct, "muted": muted})
        return {"volume": pct, "muted": muted, "error": error}

    async def set_mute_async(self, muted: bool) -> dict[str, Any]:
        self._on_activity()
        error: str | None = None
        if self._is_linux():
            rc, _, stderr = await self._run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0")
            if rc != 0:
                error = stderr.strip() or f"wpctl exited with {rc}"
                logger.warning("Mute set failed: %s", error)
            pct, actual_muted = await self.read_wpctl_volume()
        else:
            self.muted = bool(muted)
            pct, actual_muted = self.volume, self.muted
        await ws_hub.broadcast("volume", {"volume": pct, "muted": actual_muted})
        return {"volume": pct, "muted": actual_muted, "error": error}

    # --- Bluetooth Speakers ---

    def _invalidate_bt_cache(self) -> None:
        self._bt_cache_ts = 0.0

    def get_cached_bluetooth_devices(self) -> list[dict[str, Any]]:
        """Non-blocking snapshot for latency-sensitive voice prompts; triggers background refresh if stale."""
        if not self._is_linux() or not self._which("bluetoothctl"):
            return [
                {
                    "mac": "AA:BB:CC:11:22:33",
                    "name": "Marshall Stanmore III (Mock)",
                    "paired": True,
                    "connected": "AA:BB:CC:11:22:33" in self._mock_bt_connected,
                    "trusted": True,
                },
            ]
        now = time.monotonic()
        if (now - self._bt_cache_ts) >= self.BT_CACHE_TTL_SEC:
            if self._bt_refresh_task is None or self._bt_refresh_task.done():
                try:
                    self._bt_refresh_task = asyncio.create_task(self.list_bluetooth_devices_async(use_cache=False))
                except RuntimeError:
                    pass
        return list(self._bt_cache)

    async def list_bluetooth_devices_async(self, use_cache: bool = False) -> list[dict[str, Any]]:
        if not self._is_linux() or not self._which("bluetoothctl"):
            return [
                {
                    "mac": "AA:BB:CC:11:22:33",
                    "name": "Marshall Stanmore III (Mock)",
                    "paired": True,
                    "connected": "AA:BB:CC:11:22:33" in self._mock_bt_connected,
                    "trusted": True,
                },
                {
                    "mac": "DD:EE:FF:44:55:66",
                    "name": "HomePod / BT Speaker (Mock)",
                    "paired": False,
                    "connected": "DD:EE:FF:44:55:66" in self._mock_bt_connected,
                    "trusted": False,
                },
            ]

        now = time.monotonic()
        if use_cache and self._bt_cache and (now - self._bt_cache_ts) < self.BT_CACHE_TTL_SEC:
            return list(self._bt_cache)

        _, stdout, _ = await self._run_cmd("bluetoothctl", "devices")
        pairs: list[tuple[str, str]] = []
        for line in stdout.splitlines():
            m = re.match(r"Device\s+([0-9A-Fa-f:]{17})\s+(.+)", line.strip())
            if m:
                mac, name = m.group(1), m.group(2).strip()
                # Skip unnamed raw-MAC BLE beacons to avoid spawning dozens of `bluetoothctl info` forks.
                if _UNNAMED_BT_RE.match(name):
                    continue
                pairs.append((mac, name))

        sem = asyncio.Semaphore(4)

        async def _inspect(mac: str, name: str) -> dict[str, Any]:
            async with sem:
                _, info, _ = await self._run_cmd("bluetoothctl", "info", mac)
            return {
                "mac": mac,
                "name": name,
                "paired": "Paired: yes" in info,
                "connected": "Connected: yes" in info,
                "trusted": "Trusted: yes" in info,
            }

        devices = list(await asyncio.gather(*(_inspect(mac, name) for mac, name in pairs)))
        self._bt_cache = devices
        self._bt_cache_ts = time.monotonic()
        return devices

    async def scan_bluetooth(self, duration: int = 5) -> list[dict[str, Any]]:
        if self._is_linux() and self._which("bluetoothctl"):
            sec = max(2, min(15, duration))
            await self._run_cmd("bluetoothctl", "--timeout", str(sec), "scan", "on", timeout=sec + 5.0)
        else:
            await asyncio.sleep(0.4)
        self._invalidate_bt_cache()
        return await self.list_bluetooth_devices_async()

    async def connect_bluetooth(self, mac: str) -> dict[str, Any]:
        async with self._audio_route_lock:
            self._invalidate_bt_cache()
            if not self._is_linux() or not self._which("bluetoothctl"):
                self._mock_bt_connected.add(mac)
                sink_name = f"bluez_output.{mac.replace(':', '_')}.a2dp-sink"
                routed = await self._set_default_sink_unlocked(sink_name, sink_name)
                return {"ok": True, "mac": mac, **routed, "note": "mock connected"}

            await self._run_cmd("bluetoothctl", "power", "on")
            _, info_out, _ = await self._run_cmd("bluetoothctl", "info", mac, timeout=5.0)
            if "Paired: yes" not in info_out:
                await self._run_cmd("bluetoothctl", "pair", mac, timeout=15.0)
            if "Trusted: yes" not in info_out:
                await self._run_cmd("bluetoothctl", "trust", mac)
            rc, stdout, stderr = await self._run_cmd("bluetoothctl", "connect", mac, timeout=15.0)
            ok = rc == 0 or "Connection successful" in stdout
            self._invalidate_bt_cache()
            if ok:
                bt_sink = None
                address = mac.replace(":", "_").lower()
                for _ in range(10):
                    sinks = await self.list_audio_sinks_async()
                    bt_sink = next((s for s in sinks if s["is_bluetooth"] and address in s["name"].lower()), None)
                    if bt_sink:
                        break
                    await asyncio.sleep(0.5)
                if bt_sink:
                    routed = await self._set_default_sink_unlocked(bt_sink["id"], bt_sink["name"], bt_sink["mpv_device"])
                    return {"ok": True, "mac": mac, **routed}
            return {
                "ok": False,
                "mac": mac,
                "stdout": stdout.strip(),
                "stderr": stderr.strip(),
                "error": "蓝牙连接或 A2DP 音频输出未就绪",
            }

    async def disconnect_bluetooth(self, mac: str) -> dict[str, Any]:
        async with self._audio_route_lock:
            self._invalidate_bt_cache()
            if not self._is_linux() or not self._which("bluetoothctl"):
                self._mock_bt_connected.discard(mac)
                routed = await self._set_default_sink_unlocked("builtin", "builtin", "pipewire")
                return {"ok": True, "mac": mac, **routed}

            address = mac.replace(":", "_").lower()
            sinks = await self.list_audio_sinks_async()
            configured = config_store.config.music.audio_device.lower()
            was_active = address in configured or any(
                s["is_default"] and address in s["name"].lower() for s in sinks
            )
            rc, _, stderr = await self._run_cmd("bluetoothctl", "disconnect", mac)
            self._invalidate_bt_cache()
            if rc != 0:
                return {"ok": False, "mac": mac, "error": stderr.strip() or "蓝牙断开失败"}
            if not was_active:
                return {"ok": True, "mac": mac}
            sinks = await self.list_audio_sinks_async()
            builtin = self.builtin_sink(sinks)
            if builtin:
                routed = await self._set_default_sink_unlocked(builtin["id"], builtin["name"], builtin["mpv_device"])
                return {"mac": mac, **routed}
            return {"ok": False, "mac": mac, "error": "蓝牙已断开，本机扬声器尚未就绪"}

    # --- PipeWire Sinks, Built-in DMIC, and Transactional Route Switching ---

    async def list_audio_sinks_async(self) -> list[dict[str, Any]]:
        if not self._is_linux():
            sinks: list[dict[str, Any]] = [
                {
                    "id": "builtin",
                    "name": "builtin",
                    "description": "本机扬声器",
                    "is_default": self._mock_active_sink == "builtin",
                    "is_bluetooth": False,
                    "mpv_device": "pipewire",
                }
            ]
            for mac in sorted(self._mock_bt_connected):
                sink_name = f"bluez_output.{mac.replace(':', '_')}.a2dp-sink"
                sinks.append(
                    {
                        "id": sink_name,
                        "name": sink_name,
                        "description": f"蓝牙音箱 ({mac}) · 直连 A2DP",
                        "is_default": self._mock_active_sink == sink_name,
                        "is_bluetooth": True,
                        "mpv_device": f"pipewire/{sink_name}",
                    }
                )
            return sinks

        if self._which("pactl"):
            _, default_out, _ = await self._run_cmd("pactl", "get-default-sink")
            default_name = default_out.strip()
            if default_name:
                self.default_sink = default_name
            rc, stdout, _ = await self._run_cmd("pactl", "-f", "json", "list", "sinks")
            if rc == 0 and stdout.strip():
                try:
                    sinks_out: list[dict[str, Any]] = []
                    for item in json.loads(stdout):
                        name = str(item.get("name", ""))
                        is_bt = "bluez_output" in name
                        sinks_out.append(
                            {
                                "id": str(item.get("index", name)),
                                "name": name,
                                "description": str(item.get("description") or name),
                                "is_default": name == default_name,
                                "is_bluetooth": is_bt,
                                "mpv_device": f"pipewire/{name}" if is_bt else "pipewire",
                            }
                        )
                    return sinks_out
                except json.JSONDecodeError:
                    pass

        return []

    @staticmethod
    def builtin_sink(sinks: list[dict[str, Any]]) -> dict[str, Any] | None:
        candidates = [s for s in sinks if not s["is_bluetooth"] and "aec" not in s["name"].lower()]
        return next((s for s in candidates if "platform-c051000" in s["name"]), None) or next(iter(candidates), None)

    async def reconcile_audio_output(self) -> None:
        """Keep the configured player route and PipeWire default in agreement."""
        async with self._audio_route_lock:
            sinks = await self.list_audio_sinks_async()
            if not sinks:
                return
            configured = config_store.config.music.audio_device
            default = next((s for s in sinks if s["is_default"]), None)
            if configured == "pipewire":
                selected = default or self.builtin_sink(sinks)
            else:
                selected = next(
                    (s for s in sinks if s["mpv_device"] == configured or f"pipewire/{s['name']}" == configured),
                    None,
                )
                selected = selected or self.builtin_sink(sinks) or default
            if selected and (not selected["is_default"] or selected["mpv_device"] != configured):
                result = await self._switch_sink(selected, default)
                if not result["ok"]:
                    logger.warning("Audio route reconciliation failed: %s", result.get("error"))

    async def ensure_builtin_microphone(self) -> None:
        """Keep the two built-in DMICs selected independently of Bluetooth playback."""
        if not self._is_linux():
            return
        if self._which("pactl"):
            rc, sources, _ = await self._run_cmd("pactl", "list", "short", "sources", timeout=2.0)
            if rc == 0:
                builtin = next(
                    (
                        parts[1]
                        for line in sources.splitlines()
                        if len(parts := line.split()) > 1
                        and parts[1].startswith("alsa_input.platform-c051000")
                        and not parts[1].endswith(".monitor")
                    ),
                    None,
                )
                if builtin:
                    _, current, _ = await self._run_cmd("pactl", "get-default-source", timeout=2.0)
                    if current.strip() != builtin:
                        await self._run_cmd("pactl", "set-default-source", builtin, timeout=2.0)
        await self.ensure_dmic_gain()

    async def ensure_dmic_gain(self) -> None:
        """Restore the CD-18781Y's paired digital capture gain after ALSA initializes the DMICs."""
        if not self._which("amixer"):
            return
        for control in ("TX1 Digital Volume", "TX2 Digital Volume"):
            rc, stdout, _ = await self._run_cmd("amixer", "-c", "cd18781y", "cget", f"name={control}", timeout=2.0)
            value = re.search(r": values=(\d+)\s*$", stdout, re.MULTILINE)
            if rc != 0 or value is None or int(value.group(1)) == DMIC_GAIN:
                continue
            rc, _, stderr = await self._run_cmd(
                "amixer", "-c", "cd18781y", "cset", f"name={control}", str(DMIC_GAIN), timeout=2.0
            )
            if rc != 0:
                logger.warning("Unable to restore %s: %s", control, stderr.strip())

    async def _set_default_sink_unlocked(self, sink_id: str, sink_name: str = "", mpv_device: str = "") -> dict[str, Any]:
        sinks = await self.list_audio_sinks_async()
        selected = (
            next((s for s in sinks if s["name"] == sink_name), None)
            if sink_name
            else next((s for s in sinks if s["id"] == sink_id), None)
        )
        default = next((s for s in sinks if s["is_default"]), None)
        if selected is None:
            return {"ok": False, "error": "目标音频输出不可用"}
        return await self._switch_sink(selected, default)

    async def set_default_sink_async(self, sink_id: str, sink_name: str = "", mpv_device: str = "") -> dict[str, Any]:
        async with self._audio_route_lock:
            return await self._set_default_sink_unlocked(sink_id, sink_name, mpv_device)

    async def _switch_sink(self, selected: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
        task = asyncio.create_task(self._apply_audio_route(selected, previous))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def _apply_audio_route(self, selected: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
        target = selected["name"]
        device = selected["mpv_device"]
        changed = not selected["is_default"]
        if changed and self._is_linux():
            rc, _, stderr = await self._run_cmd("pactl", "set-default-sink", target)
            if rc != 0:
                return {"ok": False, "error": stderr.strip() or "PipeWire 音频输出切换失败"}
        try:
            routed = await self._get_mpv_player().set_audio_device(device)
        except Exception as exc:
            routed = {"ok": False, "error": str(exc)}
        if not routed.get("ok"):
            error = routed.get("error") or "mpv 音频输出切换失败"
            if changed and self._is_linux() and previous:
                rc, _, _ = await self._run_cmd("pactl", "set-default-sink", previous["name"])
                if rc != 0:
                    error += "；原音频输出恢复失败"
            return {"ok": False, "error": error, "mpv_device": config_store.config.music.audio_device}
        if not self._is_linux():
            self._mock_active_sink = target
        else:
            self.default_sink = target
        return {"ok": True, "active_sink": target, "mpv_device": device}

    async def switch_audio_output(self, target: str) -> dict[str, Any]:
        """Unified built-in speaker / Bluetooth A2DP output switcher."""
        t = target.strip().lower()
        want_builtin = any(k in t for k in ("builtin", "本机", "内置", "自带", "本地", "扬声器", "喇叭")) and "蓝牙" not in t

        if want_builtin:
            sinks = await self.list_audio_sinks_async()
            builtin = self.builtin_sink(sinks)
            if not builtin:
                return {"ok": False, "spoken": "未检测到本机扬声器。"}
            routed = await self.set_default_sink_async(builtin["id"], builtin["name"], builtin["mpv_device"])
            return {
                **routed,
                "mode": "builtin",
                "device": builtin["description"],
                "spoken": "已切回本机扬声器播放。" if routed["ok"] else "切换本机扬声器失败。",
            }

        devices = await self.list_bluetooth_devices_async()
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
            return {
                "ok": False,
                "error": "没有找到已配对的蓝牙音箱，请先在设置里配对。",
                "spoken": "还没找到已配对的蓝牙音箱，请先在设置里配对哦。",
            }

        res = await self.connect_bluetooth(str(matched_dev["mac"]))
        mpv_dev = res.get("mpv_device")
        ok = bool(res.get("ok"))
        spoken = f"已切换到蓝牙音箱 {matched_dev['name']} 播放。" if ok else "切换蓝牙音箱失败，请检查音箱是否开机。"
        return {"ok": ok, "device": matched_dev["name"], "mac": matched_dev["mac"], "mpv_device": mpv_dev, "spoken": spoken}
