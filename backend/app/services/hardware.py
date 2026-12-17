import asyncio
import json
import logging
import platform
import re
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

from app.config import config_store
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.hardware")

IS_LINUX = platform.system() == "Linux"
BACKLIGHT_DIR = Path("/sys/class/backlight")
IIO_DEVICES_DIR = Path("/sys/bus/iio/devices")


class HardwareService:
    """Manages ThinkSmart View hardware: backlight, volume, Wi-Fi, VCNL4200 (IIO/I2C), safe halt."""

    def __init__(self) -> None:
        self._proximity_task: asyncio.Task[None] | None = None
        self._screen_on: bool = True
        self._volume: int = 60
        self._last_proximity: int | None = None
        self._last_illuminance: int | None = None
        self._iio_device: Path | None = self._find_iio_proximity_device()
        self._mock_bt_connected: set[str] = set()
        self._mock_active_sink: str = "thinksmart_aec_sink"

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

    def set_brightness(self, percent: int) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        config_store.config.screen.brightness = percent
        config_store.save(config_store.config)

        error: str | None = None
        bl = self._find_backlight_path()
        if bl:
            try:
                max_b = int((bl / "max_brightness").read_text().strip())
                target = int(max_b * percent / 100)
                (bl / "brightness").write_text(str(target))
            except OSError as exc:
                error = f"Backlight write failed ({bl}): {exc}"
                logger.warning(error)

        self._screen_on = percent > 0
        return {"brightness": percent, "screen_on": self._screen_on, "error": error}

    async def wake_screen(self) -> dict[str, Any]:
        target = max(20, config_store.config.screen.brightness)
        res = self.set_brightness(target)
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

    def set_volume(self, percent: int) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        self._volume = percent
        error: str | None = None
        if IS_LINUX:
            res = subprocess.run(
                ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{percent}%"],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode != 0:
                error = res.stderr.strip() or f"wpctl exited with {res.returncode}"
                logger.warning("Volume set failed: %s", error)
        return {"volume": percent, "error": error}

    def adjust_volume(self, delta: int) -> dict[str, Any]:
        return self.set_volume(self._volume + delta)

    def adjust_brightness(self, delta: int) -> dict[str, Any]:
        return self.set_brightness(config_store.config.screen.brightness + delta)

    def list_wifi(self) -> list[dict[str, Any]]:
        if not IS_LINUX:
            return [
                {"ssid": "Home-5G (Mock)", "signal": 92, "in_use": True},
                {"ssid": "Studio-WiFi (Mock)", "signal": 68, "in_use": False},
            ]
        res = subprocess.run(
            ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "dev", "wifi", "list"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            logger.warning("nmcli list failed: %s", res.stderr.strip())
            return []
        networks: list[dict[str, Any]] = []
        seen: set[str] = set()
        for line in res.stdout.splitlines():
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

    def connect_wifi(self, ssid: str, password: str) -> dict[str, Any]:
        if not IS_LINUX:
            return {"ok": True, "ssid": ssid, "note": "mock on non-Linux host"}
        res = subprocess.run(
            ["nmcli", "dev", "wifi", "connect", ssid, "password", password],
            capture_output=True,
            text=True,
            check=False,
        )
        return {"ok": res.returncode == 0, "stdout": res.stdout.strip(), "stderr": res.stderr.strip()}

    # --- Bluetooth Speaker & Audio Output Routing ---

    def list_bluetooth_devices(self) -> list[dict[str, Any]]:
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

        res = subprocess.run(["bluetoothctl", "devices"], capture_output=True, text=True, check=False)
        devices: list[dict[str, Any]] = []
        for line in res.stdout.splitlines():
            m = re.match(r"Device\s+([0-9A-Fa-f:]{17})\s+(.+)", line.strip())
            if not m:
                continue
            mac, name = m.group(1), m.group(2).strip()
            info = subprocess.run(["bluetoothctl", "info", mac], capture_output=True, text=True, check=False).stdout
            devices.append(
                {
                    "mac": mac,
                    "name": name,
                    "paired": "Paired: yes" in info,
                    "connected": "Connected: yes" in info,
                    "trusted": "Trusted: yes" in info,
                }
            )
        return devices

    async def scan_bluetooth(self, duration: int = 5) -> list[dict[str, Any]]:
        if IS_LINUX and shutil.which("bluetoothctl"):
            await asyncio.to_thread(
                subprocess.run,
                ["bluetoothctl", "--timeout", str(max(2, min(15, duration))), "scan", "on"],
                capture_output=True,
                text=True,
                check=False,
            )
        else:
            await asyncio.sleep(0.4)
        return self.list_bluetooth_devices()

    async def connect_bluetooth(self, mac: str) -> dict[str, Any]:
        if not IS_LINUX or not shutil.which("bluetoothctl"):
            self._mock_bt_connected.add(mac)
            self._mock_active_sink = f"bluez_output.{mac.replace(':', '_')}.a2dp-sink"
            return {"ok": True, "mac": mac, "active_sink": self._mock_active_sink, "note": "mock connected"}

        def _do_connect() -> subprocess.CompletedProcess[str]:
            subprocess.run(["bluetoothctl", "power", "on"], capture_output=True, text=True, check=False)
            subprocess.run(["bluetoothctl", "pair", mac], capture_output=True, text=True, check=False)
            subprocess.run(["bluetoothctl", "trust", mac], capture_output=True, text=True, check=False)
            return subprocess.run(["bluetoothctl", "connect", mac], capture_output=True, text=True, check=False)

        res = await asyncio.to_thread(_do_connect)
        ok = res.returncode == 0 or "Connection successful" in res.stdout
        if ok:
            await asyncio.sleep(1.0)
            sinks = self.list_audio_sinks()
            bt_sink = next((s for s in sinks if s["is_bluetooth"]), None)
            if bt_sink:
                self.set_default_sink(bt_sink["id"], bt_sink["name"])
                return {"ok": True, "mac": mac, "active_sink": bt_sink["name"], "mpv_device": bt_sink["mpv_device"]}
        return {"ok": ok, "mac": mac, "stdout": res.stdout.strip(), "stderr": res.stderr.strip()}

    async def disconnect_bluetooth(self, mac: str) -> dict[str, Any]:
        if not IS_LINUX or not shutil.which("bluetoothctl"):
            self._mock_bt_connected.discard(mac)
            self._mock_active_sink = "thinksmart_aec_sink"
            return {"ok": True, "mac": mac, "active_sink": self._mock_active_sink}

        res = await asyncio.to_thread(
            subprocess.run,
            ["bluetoothctl", "disconnect", mac],
            capture_output=True,
            text=True,
            check=False,
        )
        sinks = self.list_audio_sinks()
        aec_sink = next((s for s in sinks if "thinksmart_aec_sink" in s["name"]), None)
        if aec_sink:
            self.set_default_sink(aec_sink["id"], aec_sink["name"])
        return {"ok": res.returncode == 0, "mac": mac, "active_sink": aec_sink["name"] if aec_sink else "default"}

    def list_audio_sinks(self) -> list[dict[str, Any]]:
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
            default_name = subprocess.run(
                ["pactl", "get-default-sink"], capture_output=True, text=True, check=False
            ).stdout.strip()
            res = subprocess.run(["pactl", "-f", "json", "list", "sinks"], capture_output=True, text=True, check=False)
            if res.returncode == 0 and res.stdout.strip():
                try:
                    raw = json.loads(res.stdout)
                    out: list[dict[str, Any]] = []
                    for item in raw:
                        name = str(item.get("name", ""))
                        is_bt = "bluez_output" in name
                        out.append(
                            {
                                "id": str(item.get("index", name)),
                                "name": name,
                                "description": str(item.get("description") or name),
                                "is_default": name == default_name,
                                "is_bluetooth": is_bt,
                                "mpv_device": f"pipewire/{name}",
                            }
                        )
                    return out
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

    def set_default_sink(self, sink_id: str, sink_name: str = "") -> dict[str, Any]:
        if not IS_LINUX:
            self._mock_active_sink = sink_name or sink_id
            return {"ok": True, "active_sink": self._mock_active_sink, "mpv_device": f"pipewire/{self._mock_active_sink}"}

        target = sink_name or sink_id
        if shutil.which("pactl") and sink_name:
            res = subprocess.run(["pactl", "set-default-sink", sink_name], capture_output=True, text=True, check=False)
            ok = res.returncode == 0
        elif shutil.which("wpctl"):
            res = subprocess.run(["wpctl", "set-default", sink_id], capture_output=True, text=True, check=False)
            ok = res.returncode == 0
        else:
            ok = False
        return {"ok": ok, "active_sink": target, "mpv_device": f"pipewire/{target}"}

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
        # Prefer kernel IIO driver (vcnl4000) to avoid EBUSY conflicts with raw I2C.
        if self._iio_device and (self._iio_device / "in_proximity_raw").exists():
            prox = int((self._iio_device / "in_proximity_raw").read_text().strip())
            lux_path = self._iio_device / "in_illuminance_raw"
            lux = int(lux_path.read_text().strip()) if lux_path.exists() else None
            return prox, lux

        from smbus2 import SMBus  # type: ignore

        with SMBus(3) as bus:
            prox = int(bus.read_word_data(0x51, 0x08))
            lux = int(bus.read_word_data(0x51, 0x09))
            return prox, lux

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
        """Polls VCNL4200 (IIO preferred, smbus2 fallback) at 2 Hz for approach wake & ambient light."""
        consecutive_errors = 0
        while True:
            try:
                cfg = config_store.config.screen
                if cfg.proximity_wake or cfg.auto_brightness:
                    prox, lux = await asyncio.to_thread(self._read_vcnl4200)
                    self._last_proximity = prox
                    self._last_illuminance = lux
                    consecutive_errors = 0

                    if cfg.proximity_wake and not self._screen_on and prox is not None:
                        if prox > cfg.proximity_threshold:
                            await self.wake_screen()
            except Exception as exc:
                consecutive_errors += 1
                if consecutive_errors in (1, 10):
                    logger.warning("VCNL4200 read error (#%d): %s", consecutive_errors, exc)
                if consecutive_errors >= 20:
                    await asyncio.sleep(5.0)
                    continue
            await asyncio.sleep(0.5)


hardware_service = HardwareService()
