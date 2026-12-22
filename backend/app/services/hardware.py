import asyncio
import json
import logging
import math
import platform
import re
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from app.config import config_store
from app.services.mpv_player import mpv_player
from app.services.vcnl4200 import Vcnl4200
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.hardware")

IS_LINUX = platform.system() == "Linux"
BACKLIGHT_DIR = Path("/sys/class/backlight")
BLANK_BRIGHTNESS = 10
DMIC_GAIN = 105  # +21 dB; Rickx initializes TX1/TX2 to 115, but that can clip near-field speech.


async def _run_cmd(*args: str, timeout: float = 10.0) -> tuple[int, str, str]:
    """Run an external command without blocking the asyncio event loop."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except OSError as exc:
        return -1, "", str(exc)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return -1, "", "command timed out"
    return proc.returncode or 0, out.decode("utf-8", errors="ignore"), err.decode("utf-8", errors="ignore")


def _split_nmcli_terse(line: str) -> list[str]:
    """Split an `nmcli -t` line on unescaped `:` and unescape `\\:` / `\\\\`."""
    fields: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in line:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            fields.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if escaped:
        buf.append("\\")
    fields.append("".join(buf))
    return fields


def compute_auto_brightness(lux: int) -> int:
    """Logarithmic ambient-light mapping for VCNL4200 raw illuminance -> [20, 100]%."""
    clamped = max(0, lux)
    # Preserve the useful lower end of the brightness range in dim rooms.
    ratio = min(1.0, math.log1p(clamped) / math.log1p(1500))
    return max(20, min(100, round(20 + ratio * 80)))


class HardwareService:
    """Manages ThinkSmart View hardware: backlight, volume, Wi-Fi, Bluetooth, VCNL4200 (IIO/I2C), safe halt."""

    BT_CACHE_TTL_SEC = 20.0

    def __init__(self) -> None:
        self._proximity_task: asyncio.Task[None] | None = None
        self._audio_task: asyncio.Task[None] | None = None
        self._screen_on: bool = True
        self._brightness = config_store.config.screen.brightness
        self._last_activity = time.monotonic()
        self._volume: int = 60
        self._muted = False
        self._last_proximity: int | None = None
        self._last_illuminance: int | None = None
        self._last_auto_brightness_ts: float = 0.0
        self._sensor = Vcnl4200()
        self._sensor_error = ""
        self._mock_bt_connected: set[str] = set()
        self._mock_active_sink: str = "builtin"
        self._bt_cache: list[dict[str, Any]] = []
        self._bt_cache_ts: float = 0.0
        self._audio_route_lock = asyncio.Lock()
        self._wifi_lock = asyncio.Lock()

    def _find_backlight_path(self) -> Path | None:
        if not IS_LINUX or not BACKLIGHT_DIR.exists():
            return None
        entries = sorted(BACKLIGHT_DIR.iterdir())
        return entries[0] if entries else None

    def get_proximity_backend(self) -> str:
        return self._sensor.backend if IS_LINUX else "mock"

    def note_activity(self) -> None:
        self._last_activity = time.monotonic()

    def _apply_brightness(self, percent: int, screen_on: bool) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        bl = self._find_backlight_path()
        error = None
        if IS_LINUX and bl is None:
            error = "Backlight device unavailable"
        elif bl:
            try:
                max_b = int((bl / "max_brightness").read_text().strip())
                # Rickx's dark-but-awake WLED setting keeps the DSI panel usable.
                value = max(BLANK_BRIGHTNESS + 1, int(max_b * percent / 100)) if screen_on else BLANK_BRIGHTNESS
                (bl / "brightness").write_text(str(min(max_b, value)))
            except OSError as exc:
                error = str(exc)
                logger.warning("Backlight write failed: %s", error)
        if not error:
            self._screen_on = screen_on
            if screen_on:
                self._brightness = percent
                self.note_activity()
        return {"screen_on": self._screen_on, "brightness": self._brightness if self._screen_on else 0, "error": error}

    async def _broadcast_screen(self, result: dict[str, Any]) -> None:
        await ws_hub.broadcast("screen", result)

    async def set_brightness_async(self, percent: int) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        if percent == 0:
            return await self.sleep_screen()
        res = self._apply_brightness(percent, True)
        if not res["error"]:
            await config_store.patch({"screen": {"brightness": percent}})
        await self._broadcast_screen(res)
        return res

    async def adjust_brightness_async(self, delta: int) -> dict[str, Any]:
        return await self.set_brightness_async(self._brightness + delta)

    async def wake_screen(self) -> dict[str, Any]:
        res = self._apply_brightness(max(1, self._brightness), True)
        await self._broadcast_screen(res)
        return res

    async def sleep_screen(self) -> dict[str, Any]:
        res = self._apply_brightness(0, False)
        await self._broadcast_screen(res)
        return res

    async def on_config_updated(self, prev, saved) -> None:
        if prev.screen.brightness != saved.screen.brightness or (prev.screen.auto_brightness and not saved.screen.auto_brightness):
            self._brightness = max(1, saved.screen.brightness)
            if self._screen_on:
                res = self._apply_brightness(self._brightness, True)
                await self._broadcast_screen(res)
        if prev.screen.auto_sleep_seconds != saved.screen.auto_sleep_seconds:
            self.note_activity()

    async def _read_wpctl_volume(self) -> tuple[int, bool]:
        """Reads current default sink volume (0-100) and mute state from PipeWire."""
        rc, stdout, _ = await _run_cmd("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@")
        if rc == 0 and stdout:
            muted = "[MUTED]" in stdout
            m = re.search(r"Volume:\s*([0-9.]+)", stdout)
            if m:
                try:
                    pct = max(0, min(100, int(round(float(m.group(1)) * 100))))
                    self._volume = pct
                    self._muted = muted
                    return pct, muted
                except ValueError:
                    pass
        return self._volume, self._muted

    async def set_volume_async(self, percent: int) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        muted = self._muted
        error: str | None = None
        if IS_LINUX:
            await _run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0")
            rc, _, stderr = await _run_cmd("wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{percent}%")
            if rc != 0:
                error = stderr.strip() or f"wpctl exited with {rc}"
                logger.warning("Volume set failed: %s", error)
            percent, muted = await self._read_wpctl_volume()
        else:
            self._volume = percent
            self._muted = muted = False
        await ws_hub.broadcast("volume", {"volume": percent, "muted": muted})
        return {"volume": percent, "muted": muted, "error": error}

    async def step_volume_async(self, delta: int = 0, toggle_mute: bool = False) -> dict[str, Any]:
        self.note_activity()
        error: str | None = None
        muted = False
        if IS_LINUX:
            if toggle_mute:
                rc, _, stderr = await _run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle")
            else:
                await _run_cmd("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0")
                op = f"{abs(delta)}%+" if delta >= 0 else f"{abs(delta)}%-"
                rc, _, stderr = await _run_cmd("wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", op)
            if rc != 0:
                error = stderr.strip() or f"wpctl exited with {rc}"
                logger.warning("Volume step failed: %s", error)
            pct, muted = await self._read_wpctl_volume()
        else:
            if toggle_mute:
                self._muted = not self._muted
            else:
                self._volume = max(0, min(100, self._volume + delta))
                self._muted = False
            pct, muted = self._volume, self._muted
        await ws_hub.broadcast("volume", {"volume": pct, "muted": muted})
        return {"volume": pct, "muted": muted, "error": error}

    async def adjust_volume_async(self, delta: int) -> dict[str, Any]:
        return await self.step_volume_async(delta=delta)

    @staticmethod
    def _parse_wifi_list(stdout: str) -> list[dict[str, Any]]:
        by_ssid: dict[str, dict[str, Any]] = {}
        for line in stdout.splitlines():
            parts = _split_nmcli_terse(line)
            if len(parts) < 3:
                continue
            in_use = parts[0].strip() == "*"
            ssid = parts[1]
            if not ssid:
                continue
            signal = int(parts[2]) if parts[2].isdigit() else 0
            security = parts[3].strip() if len(parts) >= 4 else ""
            if security == "--":
                security = ""
            freq_raw = parts[4].strip() if len(parts) >= 5 else ""
            m_freq = re.search(r"(\d+)", freq_raw)
            freq_mhz = int(m_freq.group(1)) if m_freq else 0
            band = "5 GHz" if freq_mhz >= 4900 else ("2.4 GHz" if 2000 <= freq_mhz < 4900 else "")
            entry = {
                "in_use": in_use,
                "ssid": ssid,
                "signal": signal,
                "security": security,
                "open": not security,
                "band": band,
                "freq_mhz": freq_mhz,
            }
            prev = by_ssid.get(ssid)
            if prev is None:
                by_ssid[ssid] = entry
            elif in_use and not prev["in_use"]:
                by_ssid[ssid] = entry
            elif in_use == prev["in_use"] and (signal, freq_mhz >= 4900) > (prev["signal"], prev["freq_mhz"] >= 4900):
                by_ssid[ssid] = entry
        return sorted(by_ssid.values(), key=lambda x: (not x["in_use"], -x["signal"], x["ssid"]))

    async def list_wifi_async(self, rescan: bool = False) -> list[dict[str, Any]]:
        if not IS_LINUX:
            return [
                {"ssid": "Home-5G (Mock)", "signal": 92, "in_use": True, "security": "WPA2", "open": False, "band": "5 GHz", "freq_mhz": 5200},
                {"ssid": "Studio-WiFi (Mock)", "signal": 68, "in_use": False, "security": "WPA2 WPA3", "open": False, "band": "5 GHz", "freq_mhz": 5745},
                {"ssid": "Cafe-Open (Mock)", "signal": 54, "in_use": False, "security": "", "open": True, "band": "2.4 GHz", "freq_mhz": 2437},
            ]

        mode = "no" if self._wifi_lock.locked() else ("yes" if rescan else "auto")
        rc, stdout, stderr = await _run_cmd(
            "nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ",
            "dev", "wifi", "list", "--rescan", mode,
            timeout=15.0,
        )
        if rc != 0 and mode != "no":
            # Fallback to cached list if hardware is busy scanning
            rc, stdout, stderr = await _run_cmd(
                "nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ",
                "dev", "wifi", "list", "--rescan", "no",
                timeout=10.0,
            )
        if rc != 0:
            logger.warning("nmcli list failed: %s", stderr.strip())
            raise RuntimeError(stderr.strip() or "Wi-Fi 扫描失败")

        networks = self._parse_wifi_list(stdout)
        # On first open, NM cache may only contain the currently associated AP; force one active scan
        if mode == "auto" and len(networks) <= 1:
            rc2, stdout2, _ = await _run_cmd(
                "nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ",
                "dev", "wifi", "list", "--rescan", "yes",
                timeout=15.0,
            )
            if rc2 == 0 and stdout2.strip():
                rescanned = self._parse_wifi_list(stdout2)
                if len(rescanned) >= len(networks):
                    networks = rescanned
        return networks

    async def _saved_wifi_profiles(self) -> list[tuple[str, str, bool]]:
        """Return the actual SSID, UUID and active state of saved Wi-Fi profiles."""
        rc, stdout, _ = await _run_cmd("nmcli", "-t", "-f", "UUID,TYPE,DEVICE", "con", "show", timeout=5.0)
        if rc != 0:
            return []
        profiles: list[tuple[str, str, bool]] = []
        for line in stdout.splitlines():
            parts = _split_nmcli_terse(line)
            if len(parts) < 3 or parts[1] not in ("802-11-wireless", "wifi"):
                continue
            profile_id = parts[0]
            rc, value, _ = await _run_cmd("nmcli", "-e", "no", "-g", "802-11-wireless.ssid", "con", "show", "uuid", profile_id, timeout=5.0)
            if rc == 0:
                profiles.append((value.removesuffix("\n"), profile_id, parts[2] == "wlan0"))
        return profiles

    async def _active_wifi_uuid(self) -> str | None:
        rc, stdout, _ = await _run_cmd("nmcli", "-t", "-f", "UUID,DEVICE", "con", "show", "--active", timeout=5.0)
        if rc == 0:
            for line in stdout.splitlines():
                parts = _split_nmcli_terse(line)
                if len(parts) >= 2 and parts[1] == "wlan0" and parts[0]:
                    return parts[0]
        return None

    async def _persist_wifi_profile(self, profile_id: str, has_password: bool) -> str | None:
        args = ["nmcli", "con", "mod", "uuid", profile_id, "connection.permissions", "", "connection.autoconnect", "yes"]
        if has_password:
            args += ["802-11-wireless-security.psk-flags", "0"]
        rc, _, stderr = await _run_cmd(*args, timeout=5.0)
        if rc != 0:
            return stderr.strip() or "自动重连配置保存失败"
        if not has_password:
            rc, flags, _ = await _run_cmd("nmcli", "-g", "802-11-wireless-security.psk-flags", "con", "show", "uuid", profile_id, timeout=5.0)
            if rc == 0 and re.match(r"[1-9]", flags.strip()):
                return "已保存的密码依赖外部密码管理器，请重新输入密码以便重启后自动连接"
        return None

    async def connect_wifi_async(self, ssid: str, password: str = "", hidden: bool = False) -> dict[str, Any]:
        if not ssid:
            return {"ok": False, "ssid": "", "ip": self.get_local_ip(), "stderr": "Wi-Fi 名称不能为空"}
        if not IS_LINUX:
            return {"ok": True, "ssid": ssid, "ip": self.get_local_ip(), "note": "mock on non-Linux host"}

        async with self._wifi_lock:
            task = asyncio.create_task(self._connect_wifi(ssid, password, hidden))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise

    async def _connect_wifi(self, ssid: str, password: str, hidden: bool) -> dict[str, Any]:
        profiles = await self._saved_wifi_profiles()
        previous_uuid = await self._active_wifi_uuid()
        existing = [profile_id for name, profile_id, _ in profiles if name == ssid]
        candidate_name = None
        if not password and existing:
            target_uuid = previous_uuid if previous_uuid in existing else existing[0]
            rc, stdout, stderr = await _run_cmd("nmcli", "--wait", "25", "con", "up", "uuid", target_uuid, "ifname", "wlan0", timeout=30.0)
        else:
            cmd = ["nmcli", "--wait", "25", "dev", "wifi", "connect", ssid, "ifname", "wlan0"]
            if password:
                # An explicit fresh profile name prevents nmcli from reusing a stale saved password.
                candidate_name = f"{ssid} (ThinkSmart {uuid.uuid4().hex[:8]})"
                cmd += ["password", password, "name", candidate_name]
            if hidden:
                cmd += ["hidden", "yes"]
            if candidate_name and previous_uuid in existing:
                # Preserve any custom IP, DNS and band configuration on the active profile.
                rc, stdout, stderr = await _run_cmd("nmcli", "con", "clone", "uuid", previous_uuid, candidate_name, timeout=5.0)
                if rc == 0:
                    rc, stdout, stderr = await _run_cmd(
                        "nmcli", "con", "mod", "id", candidate_name,
                        "802-11-wireless-security.psk", password, "802-11-wireless-security.psk-flags", "0",
                        "connection.permissions", "", "connection.autoconnect", "no", timeout=5.0,
                    )
                if rc == 0:
                    rc, stdout, stderr = await _run_cmd("nmcli", "--wait", "25", "con", "up", "id", candidate_name, "ifname", "wlan0", timeout=30.0)
            else:
                rc, stdout, stderr = await _run_cmd(*cmd, timeout=30.0)

        warning = None
        if rc != 0:
            if candidate_name:
                await _run_cmd("nmcli", "con", "delete", "id", candidate_name, timeout=5.0)
            if previous_uuid and await self._active_wifi_uuid() != previous_uuid:
                await _run_cmd("nmcli", "--wait", "25", "con", "up", "uuid", previous_uuid, "ifname", "wlan0", timeout=30.0)
        else:
            active_uuid = await self._active_wifi_uuid()
            confirmed_profiles = await self._saved_wifi_profiles() if active_uuid else []
            confirmed = any(name == ssid and profile_id == active_uuid and active for name, profile_id, active in confirmed_profiles)
            if candidate_name and confirmed:
                name_rc, value, _ = await _run_cmd("nmcli", "-g", "connection.uuid", "con", "show", "id", candidate_name, timeout=5.0)
                confirmed = name_rc == 0 and value.strip() == active_uuid
            if active_uuid and confirmed:
                warning = await self._persist_wifi_profile(active_uuid, bool(password))
            else:
                warning = "无法确认当前 Wi-Fi 配置是否已保存"
            if candidate_name and active_uuid and not warning:
                for old_uuid in existing:
                    if old_uuid != active_uuid:
                        await _run_cmd("nmcli", "con", "delete", "uuid", old_uuid, timeout=5.0)
        return {
            "ok": rc == 0,
            "ssid": ssid,
            "ip": self.get_local_ip(),
            "stdout": stdout.strip(),
            "stderr": stderr.strip(),
            "warning": warning,
        }

    # --- Bluetooth Speaker & Audio Output Routing (Single Coordinator) ---

    def _invalidate_bt_cache(self) -> None:
        self._bt_cache_ts = 0.0

    async def list_bluetooth_devices_async(self, use_cache: bool = False) -> list[dict[str, Any]]:
        if not IS_LINUX or not shutil.which("bluetoothctl"):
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

        _, stdout, _ = await _run_cmd("bluetoothctl", "devices")
        pairs: list[tuple[str, str]] = []
        for line in stdout.splitlines():
            m = re.match(r"Device\s+([0-9A-Fa-f:]{17})\s+(.+)", line.strip())
            if m:
                pairs.append((m.group(1), m.group(2).strip()))

        async def _inspect(mac: str, name: str) -> dict[str, Any]:
            _, info, _ = await _run_cmd("bluetoothctl", "info", mac)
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
        if IS_LINUX and shutil.which("bluetoothctl"):
            sec = max(2, min(15, duration))
            await _run_cmd("bluetoothctl", "--timeout", str(sec), "scan", "on", timeout=sec + 5.0)
        else:
            await asyncio.sleep(0.4)
        self._invalidate_bt_cache()
        return await self.list_bluetooth_devices_async()

    async def connect_bluetooth(self, mac: str) -> dict[str, Any]:
        self._invalidate_bt_cache()
        if not IS_LINUX or not shutil.which("bluetoothctl"):
            self._mock_bt_connected.add(mac)
            sink_name = f"bluez_output.{mac.replace(':', '_')}.a2dp-sink"
            routed = await self.set_default_sink_async(sink_name, sink_name)
            return {"ok": True, "mac": mac, **routed, "note": "mock connected"}

        await _run_cmd("bluetoothctl", "power", "on")
        await _run_cmd("bluetoothctl", "pair", mac, timeout=15.0)
        await _run_cmd("bluetoothctl", "trust", mac)
        rc, stdout, stderr = await _run_cmd("bluetoothctl", "connect", mac, timeout=15.0)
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
                routed = await self.set_default_sink_async(bt_sink["id"], bt_sink["name"], bt_sink["mpv_device"])
                return {"ok": True, "mac": mac, **routed}
        return {"ok": False, "mac": mac, "stdout": stdout.strip(), "stderr": stderr.strip(),
                "error": "蓝牙连接或 A2DP 音频输出未就绪"}

    async def disconnect_bluetooth(self, mac: str) -> dict[str, Any]:
        self._invalidate_bt_cache()
        if not IS_LINUX or not shutil.which("bluetoothctl"):
            self._mock_bt_connected.discard(mac)
            routed = await self.set_default_sink_async("builtin", "builtin", "pipewire")
            return {"ok": True, "mac": mac, **routed}

        address = mac.replace(":", "_").lower()
        sinks = await self.list_audio_sinks_async()
        configured = config_store.config.music.audio_device.lower()
        was_active = address in configured or any(
            s["is_default"] and address in s["name"].lower() for s in sinks
        )
        rc, _, stderr = await _run_cmd("bluetoothctl", "disconnect", mac)
        self._invalidate_bt_cache()
        if rc != 0:
            return {"ok": False, "mac": mac, "error": stderr.strip() or "蓝牙断开失败"}
        if not was_active:
            return {"ok": True, "mac": mac}
        sinks = await self.list_audio_sinks_async()
        builtin = self._builtin_sink(sinks)
        if builtin:
            routed = await self.set_default_sink_async(builtin["id"], builtin["name"], builtin["mpv_device"])
            return {"mac": mac, **routed}
        return {"ok": False, "mac": mac, "error": "蓝牙已断开，本机扬声器尚未就绪"}

    async def list_audio_sinks_async(self) -> list[dict[str, Any]]:
        if not IS_LINUX:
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

        if shutil.which("pactl"):
            _, default_out, _ = await _run_cmd("pactl", "get-default-sink")
            default_name = default_out.strip()
            rc, stdout, _ = await _run_cmd("pactl", "-f", "json", "list", "sinks")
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
    def _builtin_sink(sinks: list[dict[str, Any]]) -> dict[str, Any] | None:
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
                selected = default or self._builtin_sink(sinks)
            else:
                selected = next((s for s in sinks if s["mpv_device"] == configured or f"pipewire/{s['name']}" == configured), None)
                selected = selected or self._builtin_sink(sinks) or default
            if selected and (not selected["is_default"] or selected["mpv_device"] != configured):
                result = await self._switch_sink(selected, default)
                if not result["ok"]:
                    logger.warning("Audio route reconciliation failed: %s", result.get("error"))

    async def ensure_builtin_microphone(self) -> None:
        """Keep the two built-in DMICs selected independently of Bluetooth playback."""
        if not IS_LINUX or not shutil.which("pactl"):
            return
        rc, sources, _ = await _run_cmd("pactl", "list", "short", "sources", timeout=2.0)
        if rc != 0:
            return
        builtin = next(
            (parts[1] for line in sources.splitlines() if len(parts := line.split()) > 1
             and parts[1].startswith("alsa_input.platform-c051000") and not parts[1].endswith(".monitor")),
            None,
        )
        if builtin:
            _, current, _ = await _run_cmd("pactl", "get-default-source", timeout=2.0)
            if current.strip() != builtin:
                await _run_cmd("pactl", "set-default-source", builtin, timeout=2.0)
            await self._ensure_dmic_gain()

    async def _ensure_dmic_gain(self) -> None:
        """Restore the CD-18781Y's paired digital capture gain after ALSA initializes the DMICs."""
        if not shutil.which("amixer"):
            return
        for control in ("TX1 Digital Volume", "TX2 Digital Volume"):
            rc, stdout, _ = await _run_cmd("amixer", "-c", "cd18781y", "cget", f"name={control}", timeout=2.0)
            value = re.search(r": values=(\d+)\s*$", stdout, re.MULTILINE)
            if rc != 0 or value is None or int(value.group(1)) == DMIC_GAIN:
                continue
            rc, _, stderr = await _run_cmd("amixer", "-c", "cd18781y", "cset", f"name={control}", str(DMIC_GAIN), timeout=2.0)
            if rc != 0:
                logger.warning("Unable to restore %s: %s", control, stderr.strip())

    async def set_default_sink_async(self, sink_id: str, sink_name: str = "", mpv_device: str = "") -> dict[str, Any]:
        async with self._audio_route_lock:
            sinks = await self.list_audio_sinks_async()
            selected = next((s for s in sinks if s["name"] == sink_name), None) if sink_name else next(
                (s for s in sinks if s["id"] == sink_id), None
            )
            default = next((s for s in sinks if s["is_default"]), None)
            if selected is None:
                return {"ok": False, "error": "目标音频输出不可用"}
            return await self._switch_sink(selected, default)

    async def _switch_sink(self, selected: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
        # Keep the transaction running if its caller (e.g. a voice command) is interrupted.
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
        if changed and IS_LINUX:
            rc, _, stderr = await _run_cmd("pactl", "set-default-sink", target)
            if rc != 0:
                return {"ok": False, "error": stderr.strip() or "PipeWire 音频输出切换失败"}
        try:
            routed = await mpv_player.set_audio_device(device)
        except Exception as exc:
            routed = {"ok": False, "error": str(exc)}
        if not routed.get("ok"):
            error = routed.get("error") or "mpv 音频输出切换失败"
            if changed and IS_LINUX and previous:
                rc, _, _ = await _run_cmd("pactl", "set-default-sink", previous["name"])
                if rc != 0:
                    error += "；原音频输出恢复失败"
            return {"ok": False, "error": error, "mpv_device": config_store.config.music.audio_device}
        if not IS_LINUX:
            self._mock_active_sink = target
        return {"ok": True, "active_sink": target, "mpv_device": device}

    async def switch_audio_output(self, target: str) -> dict[str, Any]:
        """Unified built-in speaker / Bluetooth A2DP output switcher."""
        t = target.strip().lower()
        want_builtin = any(k in t for k in ("builtin", "本机", "内置", "自带", "本地", "扬声器", "喇叭")) and "蓝牙" not in t

        if want_builtin:
            sinks = await self.list_audio_sinks_async()
            builtin = self._builtin_sink(sinks)
            if not builtin:
                return {"ok": False, "spoken": "未检测到本机扬声器。"}
            routed = await self.set_default_sink_async(builtin["id"], builtin["name"], builtin["mpv_device"])
            return {**routed, "mode": "builtin", "device": builtin["description"],
                    "spoken": "已切回本机扬声器播放。" if routed["ok"] else "切换本机扬声器失败。"}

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

    def get_local_ip(self) -> str:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"

    def get_storage_usage(self) -> dict[str, int]:
        usage = shutil.disk_usage("/")
        return {
            "total_mb": usage.total // (1024 * 1024),
            "used_mb": usage.used // (1024 * 1024),
            "free_mb": usage.free // (1024 * 1024),
        }

    def get_system_info(self) -> dict[str, Any]:
        return {
            "ip": self.get_local_ip(),
            "port": config_store.config.server.port,
            "platform": platform.system(),
            "brightness": self._brightness if self._screen_on else 0,
            "muted": self._muted,
            "sensor_error": self._sensor_error,
            "volume": self._volume,
            "screen_on": self._screen_on,
            "proximity_backend": self.get_proximity_backend(),
            "proximity_raw": self._last_proximity,
            "illuminance_raw": self._last_illuminance,
            "storage": self.get_storage_usage(),
        }

    def safe_halt(self) -> dict[str, Any]:
        """ThinkSmart View has no power button: use `systemctl halt` instead of `poweroff`."""
        if IS_LINUX:
            subprocess.Popen(["sudo", "-n", "systemctl", "halt"])
        return {"action": "halt", "note": "屏幕完全黑屏后请等待 10 秒再拔除电源。"}

    def reboot(self) -> dict[str, Any]:
        if IS_LINUX:
            subprocess.Popen(["sudo", "-n", "systemctl", "reboot"])
        return {"action": "reboot"}

    async def start_proximity_watcher(self) -> None:
        self._brightness = max(1, config_store.config.screen.brightness)
        backlight = self._find_backlight_path()
        try:
            self._screen_on = not backlight or int((backlight / "brightness").read_text()) != BLANK_BRIGHTNESS
        except (OSError, ValueError):
            self._screen_on = True
        self._apply_brightness(self._brightness, self._screen_on)
        if IS_LINUX and shutil.which("wpctl"):
            await self._read_wpctl_volume()
        await self.ensure_builtin_microphone()
        self._proximity_task = asyncio.create_task(self._proximity_loop())
        if IS_LINUX:
            self._audio_task = asyncio.create_task(self._audio_loop())

    async def stop_proximity_watcher(self) -> None:
        if self._proximity_task:
            self._proximity_task.cancel()
            await asyncio.gather(self._proximity_task, return_exceptions=True)
            self._proximity_task = None
        if self._audio_task:
            self._audio_task.cancel()
            await asyncio.gather(self._audio_task, return_exceptions=True)
            self._audio_task = None
        if IS_LINUX:
            try:
                await asyncio.to_thread(self._sensor.shutdown)
            except OSError as exc:
                logger.warning("VCNL4200 shutdown failed: %s", exc)

    async def _proximity_loop(self) -> None:
        """The backend owns screen idleness; only the sleeping panel enables IR."""
        next_sensor_poll = 0.0
        while True:
            cfg = config_store.config.screen
            now = time.monotonic()
            if self._screen_on and cfg.auto_sleep_seconds and now - self._last_activity >= cfg.auto_sleep_seconds:
                await self.sleep_screen()
            if IS_LINUX and now >= next_sensor_poll:
                next_sensor_poll = now + 0.5
                try:
                    prox, lux = await asyncio.to_thread(
                        self._sensor.read, cfg.proximity_wake and not self._screen_on,
                        cfg.auto_brightness and self._screen_on,
                    )
                    self._last_proximity, self._last_illuminance = prox, lux
                    self._sensor_error = ""
                    if not self._screen_on and prox is not None and prox > cfg.proximity_threshold:
                        await self.wake_screen()
                    elif self._screen_on and lux is not None:
                        target = compute_auto_brightness(lux)
                        if abs(target - self._brightness) >= 8 and now - self._last_auto_brightness_ts >= 5.0:
                            self._last_auto_brightness_ts = now
                            last_activity = self._last_activity
                            res = self._apply_brightness(target, True)
                            self._last_activity = last_activity
                            await self._broadcast_screen(res)
                except (OSError, ImportError, ValueError) as exc:
                    if self._sensor_error != str(exc):
                        logger.warning("VCNL4200 read failed: %s", exc)
                    self._sensor_error = str(exc)
                    self._last_proximity = self._last_illuminance = None
                    next_sensor_poll = now + 5.0
            await asyncio.sleep(0.5)

    async def _audio_loop(self) -> None:
        """Refresh PipeWire separately from latency-sensitive proximity polling."""
        while True:
            try:
                if shutil.which("wpctl"):
                    before = (self._volume, self._muted)
                    volume, muted = await self._read_wpctl_volume()
                    if before != (volume, muted):
                        await ws_hub.broadcast("volume", {"volume": volume, "muted": muted})
                await self.reconcile_audio_output()
                await self.ensure_builtin_microphone()
            except Exception as exc:
                logger.warning("Audio status refresh failed: %s", exc)
            await asyncio.sleep(5.0)


hardware_service = HardwareService()
config_store.subscribe(hardware_service.on_config_updated)
