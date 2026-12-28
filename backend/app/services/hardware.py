from __future__ import annotations

import asyncio
import logging
import math
import platform
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from app.config import config_store
from app.services.audio_routing import AudioRoutingService, DMIC_GAIN
from app.services.mpv_player import mpv_player
from app.services.vcnl4200 import Vcnl4200
from app.services.wifi_service import WifiService, default_run_cmd, split_nmcli_terse
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.hardware")

IS_LINUX = platform.system() == "Linux"
BACKLIGHT_DIR = Path("/sys/class/backlight")
BLANK_BRIGHTNESS = 10

_run_cmd = default_run_cmd
_split_nmcli_terse = split_nmcli_terse


def compute_auto_brightness(lux: int) -> int:
    """Logarithmic ambient-light mapping for VCNL4200 raw illuminance -> [20, 100]%."""
    clamped = max(0, lux)
    ratio = min(1.0, math.log1p(clamped) / math.log1p(1500))
    return max(20, min(100, round(20 + ratio * 80)))


class HardwareService:
    """ThinkSmart View hardware facade: display/VCNL4200/power + delegated Wi-Fi & audio routing."""

    BT_CACHE_TTL_SEC = AudioRoutingService.BT_CACHE_TTL_SEC

    def __init__(self) -> None:
        self._proximity_task: asyncio.Task[None] | None = None
        self._audio_task: asyncio.Task[None] | None = None
        self._screen_on: bool = True
        self._brightness = config_store.config.screen.brightness
        self._last_activity = time.monotonic()
        self._last_proximity: int | None = None
        self._last_illuminance: int | None = None
        self._last_auto_brightness_ts: float = 0.0
        self._sensor = Vcnl4200()
        self._sensor_error = ""

        # Bind runtime helpers dynamically so monkeypatching module globals in tests stays seamless.
        self.wifi = WifiService(
            is_linux=lambda: IS_LINUX,
            run_cmd=lambda *a, **kw: _run_cmd(*a, **kw),
            get_local_ip=self.get_local_ip,
        )
        self.audio = AudioRoutingService(
            is_linux=lambda: IS_LINUX,
            run_cmd=lambda *a, **kw: _run_cmd(*a, **kw),
            which=lambda cmd: shutil.which(cmd),
            get_mpv_player=lambda: mpv_player,
            on_activity=self.note_activity,
        )

    @property
    def _mock_bt_connected(self) -> set[str]:
        return self.audio._mock_bt_connected

    @property
    def _mock_active_sink(self) -> str:
        return self.audio._mock_active_sink

    @_mock_active_sink.setter
    def _mock_active_sink(self, value: str) -> None:
        self.audio._mock_active_sink = value

    # --- Display Backlight, VCNL4200 Proximity & Ambient Light ---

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
        auto_disabled = prev.screen.auto_brightness and not saved.screen.auto_brightness
        if prev.screen.brightness != saved.screen.brightness or auto_disabled:
            target = max(1, saved.screen.brightness)
            already_applied = self._screen_on and self._brightness == target and not auto_disabled
            self._brightness = target
            if self._screen_on and not already_applied:
                res = self._apply_brightness(self._brightness, True)
                await self._broadcast_screen(res)
        if prev.screen.auto_sleep_seconds != saved.screen.auto_sleep_seconds:
            self.note_activity()

    # --- Delegated Volume, Wi-Fi, Bluetooth & Audio Routing ---

    async def set_volume_async(self, percent: int) -> dict[str, Any]:
        return await self.audio.set_volume_async(percent)

    async def step_volume_async(self, delta: int = 0, toggle_mute: bool = False) -> dict[str, Any]:
        return await self.audio.step_volume_async(delta=delta, toggle_mute=toggle_mute)

    async def adjust_volume_async(self, delta: int) -> dict[str, Any]:
        return await self.audio.step_volume_async(delta=delta)

    async def list_wifi_async(self, rescan: bool = False) -> list[dict[str, Any]]:
        return await self.wifi.list_wifi_async(rescan=rescan)

    async def connect_wifi_async(self, ssid: str, password: str = "", hidden: bool = False) -> dict[str, Any]:
        return await self.wifi.connect_wifi_async(ssid, password, hidden=hidden)

    async def list_bluetooth_devices_async(self, use_cache: bool = False) -> list[dict[str, Any]]:
        return await self.audio.list_bluetooth_devices_async(use_cache=use_cache)

    async def scan_bluetooth(self, duration: int = 5) -> list[dict[str, Any]]:
        return await self.audio.scan_bluetooth(duration=duration)

    async def connect_bluetooth(self, mac: str) -> dict[str, Any]:
        return await self.audio.connect_bluetooth(mac)

    async def disconnect_bluetooth(self, mac: str) -> dict[str, Any]:
        return await self.audio.disconnect_bluetooth(mac)

    async def list_audio_sinks_async(self) -> list[dict[str, Any]]:
        return await self.audio.list_audio_sinks_async()

    async def reconcile_audio_output(self) -> None:
        await self.audio.reconcile_audio_output()

    async def ensure_builtin_microphone(self) -> None:
        await self.audio.ensure_builtin_microphone()

    async def _ensure_dmic_gain(self) -> None:
        await self.audio.ensure_dmic_gain()

    async def set_default_sink_async(self, sink_id: str, sink_name: str = "", mpv_device: str = "") -> dict[str, Any]:
        return await self.audio.set_default_sink_async(sink_id, sink_name, mpv_device)

    async def switch_audio_output(self, target: str) -> dict[str, Any]:
        return await self.audio.switch_audio_output(target)

    # --- System Info & Safe Power Control ---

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
            "muted": self.audio.muted,
            "sensor_error": self._sensor_error,
            "volume": self.audio.volume,
            "screen_on": self._screen_on,
            "proximity_backend": self.get_proximity_backend(),
            "proximity_raw": self._last_proximity,
            "illuminance_raw": self._last_illuminance,
            "storage": self.get_storage_usage(),
        }

    def safe_halt(self) -> dict[str, Any]:
        """ThinkSmart View has no power button: use `systemctl halt` instead of `poweroff`."""
        if IS_LINUX:
            try:
                subprocess.Popen(["sudo", "-n", "systemctl", "halt"])
            except OSError as exc:
                logger.error("Failed to invoke systemctl halt: %s", exc)
                return {"ok": False, "action": "halt", "error": str(exc)}
        return {"ok": True, "action": "halt", "note": "屏幕完全黑屏后请等待 10 秒再拔除电源。"}

    def reboot(self) -> dict[str, Any]:
        if IS_LINUX:
            try:
                subprocess.Popen(["sudo", "-n", "systemctl", "reboot"])
            except OSError as exc:
                logger.error("Failed to invoke systemctl reboot: %s", exc)
                return {"ok": False, "action": "reboot", "error": str(exc)}
        return {"ok": True, "action": "reboot"}

    # --- Background Watchers ---

    async def start_proximity_watcher(self) -> None:
        self._brightness = max(1, config_store.config.screen.brightness)
        backlight = self._find_backlight_path()
        try:
            self._screen_on = not backlight or int((backlight / "brightness").read_text()) != BLANK_BRIGHTNESS
        except (OSError, ValueError):
            self._screen_on = True
        self._apply_brightness(self._brightness, self._screen_on)
        if IS_LINUX and shutil.which("wpctl"):
            await self.audio.read_wpctl_volume()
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
                        self._sensor.read,
                        cfg.proximity_wake and not self._screen_on,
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
                    before = (self.audio.volume, self.audio.muted)
                    volume, muted = await self.audio.read_wpctl_volume()
                    if before != (volume, muted):
                        await ws_hub.broadcast("volume", {"volume": volume, "muted": muted})
                await self.reconcile_audio_output()
                await self.ensure_builtin_microphone()
            except Exception as exc:
                logger.warning("Audio status refresh failed: %s", exc)
            await asyncio.sleep(5.0)


__all__ = ["DMIC_GAIN", "HardwareService", "compute_auto_brightness", "hardware_service"]

hardware_service = HardwareService()
config_store.subscribe(hardware_service.on_config_updated)
