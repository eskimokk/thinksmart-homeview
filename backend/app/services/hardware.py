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
from pathlib import Path
from typing import Any

from app.config import config_store
from app.services.mpv_player import mpv_player
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.hardware")

IS_LINUX = platform.system() == "Linux"
BACKLIGHT_DIR = Path("/sys/class/backlight")
IIO_DEVICES_DIR = Path("/sys/bus/iio/devices")


async def _run_cmd(*args: str, timeout: float = 10.0) -> tuple[int, str, str]:
    """Run an external command without blocking the asyncio event loop."""
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", "command timed out"
    return proc.returncode or 0, out.decode("utf-8", errors="ignore"), err.decode("utf-8", errors="ignore")


def compute_auto_brightness(lux: int) -> int:
    """Logarithmic ambient-light mapping for VCNL4200 raw illuminance -> [20, 100]%."""
    clamped = max(0, lux)
    # log1p(0)=0 -> 20%, log1p(50)~3.93 -> 52%, log1p(300)~5.7 -> 74%, log1p(1500)~7.3 -> 100%
    ratio = min(1.0, math.log1p(clamped) / math.log1p(1500))
    return max(20, min(100, round(20 + ratio * 80)))


class HardwareService:
    """Manages ThinkSmart View hardware: backlight, volume, Wi-Fi, Bluetooth, VCNL4200 (IIO/I2C), safe halt."""

    BT_CACHE_TTL_SEC = 20.0

    def __init__(self) -> None:
        self._proximity_task: asyncio.Task[None] | None = None
        self._screen_on: bool = True
        self._volume: int = 60
        self._last_proximity: int | None = None
        self._last_illuminance: int | None = None
        self._last_auto_brightness_ts: float = 0.0
        self._iio_device: Path | None = self._find_iio_proximity_device()
        self._mock_bt_connected: set[str] = set()
        self._mock_active_sink: str = "thinksmart_aec_sink"
        self._bt_cache: list[dict[str, Any]] = []
        self._bt_cache_ts: float = 0.0

    def _find_backlight_path(self) -> Path | None:
        if not IS_LINUX or not BACKLIGHT_DIR.exists():
            return None
        entries = sorted(BACKLIGHT_DIR.iterdir())
        return entries[0] if entries else None

    def _find_iio_proximity_device(self) -> Path | None:
        if not IS_LINUX or not IIO_DEVICES_DIR.exists():
            return None
        for dev in sorted(IIO_DEVICES_DIR.glob("iio:device*")):
            if (dev / "in_proximity_raw").exists():
                return dev
        return None

    def get_proximity_backend(self) -> str:
        if not IS_LINUX:
            return "mock"
        if self._iio_device and (self._iio_device / "in_proximity_raw").exists():
            return f"iio:{self._iio_device.name}"
        try:
            import smbus2  # noqa: F401

            return "smbus2:i2c-3"
        except ImportError:
            return "unavailable"

    def set_brightness(self, percent: int, persist: bool = True) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        config_store.config.screen.brightness = percent
        if persist:
            config_store.save(config_store.config)

        error: str | None = None
        bl = self._find_backlight_path()
        if bl:
            try:
                max_b = int((bl / "max_brightness").read_text().strip())
                (bl / "brightness").write_text(str(int(max_b * percent / 100)))
            except OSError as exc:
                error = f"Backlight write failed ({bl}): {exc}"
                logger.warning(error)

        self._screen_on = percent > 0
        return {"brightness": percent, "screen_on": self._screen_on, "error": error}

    def adjust_brightness(self, delta: int) -> dict[str, Any]:
        return self.set_brightness(config_store.config.screen.brightness + delta)

    async def set_brightness_async(self, percent: int) -> dict[str, Any]:
        res = self.set_brightness(percent, persist=False)
        await config_store.patch({"screen": {"brightness": res["brightness"]}})
        await ws_hub.broadcast("screen", {"screen_on": res["screen_on"], "brightness": res["brightness"]})
        return res

    async def adjust_brightness_async(self, delta: int) -> dict[str, Any]:
        return await self.set_brightness_async(config_store.config.screen.brightness + delta)

    async def wake_screen(self) -> dict[str, Any]:
        target = max(20, config_store.config.screen.brightness)
        res = self.set_brightness(target, persist=False)
        await ws_hub.broadcast("screen", {"screen_on": True, "brightness": res["brightness"]})
        return res

    async def sleep_screen(self) -> dict[str, Any]:
        error: str | None = None
        bl = self._find_backlight_path()
        if bl:
            try:
                (bl / "brightness").write_text("0")
            except OSError as exc:
                error = f"Backlight sleep write failed ({bl}): {exc}"
                logger.warning(error)
        self._screen_on = False
        await ws_hub.broadcast("screen", {"screen_on": False, "brightness": 0})
        return {"screen_on": False, "error": error}

    async def set_volume_async(self, percent: int) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        self._volume = percent
        error: str | None = None
        if IS_LINUX:
            rc, _, stderr = await _run_cmd("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{percent}%")
            if rc != 0:
                error = stderr.strip() or f"wpctl exited with {rc}"
                logger.warning("Volume set failed: %s", error)
        return {"volume": percent, "error": error}

    async def adjust_volume_async(self, delta: int) -> dict[str, Any]:
        return await self.set_volume_async(self._volume + delta)

    async def list_wifi_async(self) -> list[dict[str, Any]]:
        if not IS_LINUX:
            return [
                {"ssid": "Home-5G (Mock)", "signal": 92, "in_use": True},
                {"ssid": "Studio-WiFi (Mock)", "signal": 68, "in_use": False},
            ]
        rc, stdout, stderr = await _run_cmd("nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "dev", "wifi", "list")
        if rc != 0:
            logger.warning("nmcli list failed: %s", stderr.strip())
            return []
        networks: list[dict[str, Any]] = []
        seen: set[str] = set()
        for line in stdout.splitlines():
            parts = line.split(":")
            if len(parts) >= 3 and parts[1] and parts[1] not in seen:
                seen.add(parts[1])
                networks.append(
                    {
                        "in_use": parts[0].strip() == "*",
                        "ssid": parts[1],
                        "signal": int(parts[2]) if parts[2].isdigit() else 0,
                    }
                )
        return networks

    async def connect_wifi_async(self, ssid: str, password: str) -> dict[str, Any]:
        if not IS_LINUX:
            return {"ok": True, "ssid": ssid, "note": "mock on non-Linux host"}
        rc, stdout, stderr = await _run_cmd("nmcli", "dev", "wifi", "connect", ssid, "password", password, timeout=20.0)
        return {"ok": rc == 0, "stdout": stdout.strip(), "stderr": stderr.strip()}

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
            await asyncio.sleep(1.0)
            sinks = await self.list_audio_sinks_async()
            bt_sink = next((s for s in sinks if s["is_bluetooth"]), None)
            if bt_sink:
                routed = await self.set_default_sink_async(bt_sink["id"], bt_sink["name"], bt_sink["mpv_device"])
                return {"ok": True, "mac": mac, **routed}
        return {"ok": ok, "mac": mac, "stdout": stdout.strip(), "stderr": stderr.strip()}

    async def disconnect_bluetooth(self, mac: str) -> dict[str, Any]:
        self._invalidate_bt_cache()
        if not IS_LINUX or not shutil.which("bluetoothctl"):
            self._mock_bt_connected.discard(mac)
            routed = await self.set_default_sink_async("aec", "thinksmart_aec_sink", "pipewire/thinksmart_aec_sink")
            return {"ok": True, "mac": mac, **routed}

        rc, _, _ = await _run_cmd("bluetoothctl", "disconnect", mac)
        self._invalidate_bt_cache()
        sinks = await self.list_audio_sinks_async()
        aec_sink = next((s for s in sinks if "thinksmart_aec_sink" in s["name"]), None) or next(
            (s for s in sinks if not s.get("is_bluetooth")), None
        )
        if aec_sink:
            routed = await self.set_default_sink_async(aec_sink["id"], aec_sink["name"], aec_sink["mpv_device"])
            return {"ok": rc == 0, "mac": mac, **routed}
        await mpv_player.set_audio_device("pipewire/thinksmart_aec_sink")
        return {"ok": rc == 0, "mac": mac, "active_sink": "default", "mpv_device": "pipewire/thinksmart_aec_sink"}

    async def list_audio_sinks_async(self) -> list[dict[str, Any]]:
        if not IS_LINUX:
            sinks: list[dict[str, Any]] = [
                {
                    "id": "aec",
                    "name": "thinksmart_aec_sink",
                    "description": "本机扬声器（WebRTC AEC 回声消除）",
                    "is_default": self._mock_active_sink == "thinksmart_aec_sink",
                    "is_bluetooth": False,
                    "mpv_device": "pipewire/thinksmart_aec_sink",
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
                    return [
                        {
                            "id": str(item.get("index", item.get("name", ""))),
                            "name": str(item.get("name", "")),
                            "description": str(item.get("description") or item.get("name", "")),
                            "is_default": str(item.get("name", "")) == default_name,
                            "is_bluetooth": "bluez_output" in str(item.get("name", "")),
                            "mpv_device": f"pipewire/{item.get('name', '')}",
                        }
                        for item in json.loads(stdout)
                    ]
                except json.JSONDecodeError:
                    pass

        return [
            {
                "id": "default",
                "name": "thinksmart_aec_sink",
                "description": "本机扬声器（默认）",
                "is_default": True,
                "is_bluetooth": False,
                "mpv_device": config_store.config.music.audio_device,
            }
        ]

    async def set_default_sink_async(self, sink_id: str, sink_name: str = "", mpv_device: str = "") -> dict[str, Any]:
        target = sink_name or sink_id
        resolved_mpv = mpv_device or f"pipewire/{target}"
        if not IS_LINUX:
            self._mock_active_sink = target
            await mpv_player.set_audio_device(resolved_mpv)
            return {"ok": True, "active_sink": self._mock_active_sink, "mpv_device": resolved_mpv}

        if shutil.which("pactl") and sink_name:
            rc, _, _ = await _run_cmd("pactl", "set-default-sink", sink_name)
            ok = rc == 0
        elif shutil.which("wpctl"):
            rc, _, _ = await _run_cmd("wpctl", "set-default", sink_id)
            ok = rc == 0
        else:
            ok = False
        if ok:
            await mpv_player.set_audio_device(resolved_mpv)
        return {"ok": ok, "active_sink": target, "mpv_device": resolved_mpv}

    async def switch_audio_output(self, target: str) -> dict[str, Any]:
        """Unified built-in AEC / Bluetooth A2DP output switcher used by voice agent and API."""
        t = target.strip().lower()
        want_builtin = any(k in t for k in ("builtin", "本机", "内置", "自带", "本地", "扬声器", "喇叭")) and "蓝牙" not in t

        if want_builtin:
            sinks = await self.list_audio_sinks_async()
            aec = next((s for s in sinks if not s.get("is_bluetooth")), None)
            if aec:
                await self.set_default_sink_async(aec["id"], aec["name"], aec["mpv_device"])
                return {
                    "ok": True,
                    "mode": "builtin",
                    "device": aec["description"],
                    "mpv_device": aec["mpv_device"],
                    "spoken": "已切回本机扬声器播放。",
                }
            await mpv_player.set_audio_device("pipewire/thinksmart_aec_sink")
            return {
                "ok": True,
                "mode": "builtin",
                "device": "本机扬声器",
                "mpv_device": "pipewire/thinksmart_aec_sink",
                "spoken": "已切回本机扬声器播放。",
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
        if res.get("ok") and not mpv_dev:
            sinks = await self.list_audio_sinks_async()
            bt_sink = next((s for s in sinks if s.get("is_bluetooth")), None)
            if bt_sink:
                await self.set_default_sink_async(bt_sink["id"], bt_sink["name"], bt_sink["mpv_device"])
                mpv_dev = bt_sink["mpv_device"]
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
            "brightness": config_store.config.screen.brightness,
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

    def _read_vcnl4200(self) -> tuple[int | None, int | None]:
        if self._iio_device and (self._iio_device / "in_proximity_raw").exists():
            prox = int((self._iio_device / "in_proximity_raw").read_text().strip())
            lux_path = self._iio_device / "in_illuminance_raw"
            lux = int(lux_path.read_text().strip()) if lux_path.exists() else None
            return prox, lux

        from smbus2 import SMBus  # type: ignore

        with SMBus(3) as bus:
            return int(bus.read_word_data(0x51, 0x08)), int(bus.read_word_data(0x51, 0x09))

    async def start_proximity_watcher(self) -> None:
        if not IS_LINUX:
            return
        self._proximity_task = asyncio.create_task(self._proximity_loop())

    async def stop_proximity_watcher(self) -> None:
        if self._proximity_task:
            self._proximity_task.cancel()
            try:
                await self._proximity_task
            except asyncio.CancelledError:
                pass

    async def _proximity_loop(self) -> None:
        """Polls VCNL4200 (IIO preferred, smbus2 fallback) at 2 Hz for approach wake & smooth auto-brightness."""
        consecutive_errors = 0
        while True:
            try:
                cfg = config_store.config.screen
                if cfg.proximity_wake or cfg.auto_brightness:
                    prox, lux = await asyncio.to_thread(self._read_vcnl4200)
                    self._last_proximity = prox
                    self._last_illuminance = lux
                    consecutive_errors = 0

                    if cfg.proximity_wake and not self._screen_on and prox is not None and prox > cfg.proximity_threshold:
                        await self.wake_screen()
                    elif cfg.auto_brightness and self._screen_on and lux is not None:
                        now = time.monotonic()
                        target = compute_auto_brightness(lux)
                        if abs(target - cfg.brightness) >= 8 and (now - self._last_auto_brightness_ts) >= 5.0:
                            self._last_auto_brightness_ts = now
                            res = self.set_brightness(target, persist=False)
                            await ws_hub.broadcast("screen", {"screen_on": True, "brightness": res["brightness"]})
            except Exception as exc:
                consecutive_errors += 1
                if consecutive_errors in (1, 10):
                    logger.warning("VCNL4200 read error (#%d): %s", consecutive_errors, exc)
                if consecutive_errors >= 20:
                    await asyncio.sleep(5.0)
                    continue
            await asyncio.sleep(0.5)


hardware_service = HardwareService()
