from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import math
import os
import platform
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from app.config import config_store, is_valid_screen_schedule
from app.services.audio_routing import AudioRoutingService, DMIC_GAIN
from app.services.mpv_player import mpv_player
from app.services.vcnl4200 import Vcnl4200
from app.services.wifi_service import WifiService, default_run_cmd, split_nmcli_terse
from app.utils.process import get_local_ip as _default_local_ip
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.hardware")

IS_LINUX = platform.system() == "Linux"
BACKLIGHT_DIR = Path("/sys/class/backlight")
BLANK_BRIGHTNESS = 10

_run_cmd = default_run_cmd
_split_nmcli_terse = split_nmcli_terse


def parse_hhmm_minutes(value: str) -> int | None:
    """Convert 'HH:MM' to minutes since midnight [0, 1439], or None if invalid."""
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour * 60 + minute
    return None


def is_in_schedule_on_window(now_minutes: int, on_minutes: int, off_minutes: int) -> bool | None:
    """Return True if now_minutes is inside [on, off) (supports overnight windows), or None if on == off."""
    if on_minutes == off_minutes:
        return None
    if on_minutes < off_minutes:
        return on_minutes <= now_minutes < off_minutes
    return now_minutes >= on_minutes or now_minutes < off_minutes


def has_effective_screen_schedule(cfg: Any) -> bool:
    """Shared guard: schedule suppresses idle auto-sleep only when enabled with distinct valid times."""
    return is_valid_screen_schedule(
        bool(getattr(cfg, "schedule_enabled", False)),
        str(getattr(cfg, "schedule_on_time", "")),
        str(getattr(cfg, "schedule_off_time", "")),
    )


def compute_auto_brightness(lux: int) -> int:
    """Logarithmic ambient-light mapping for VCNL4200 raw illuminance -> [20, 100]%."""
    clamped = max(0, lux)
    ratio = min(1.0, math.log1p(clamped) / math.log1p(1500))
    return max(20, min(100, round(20 + ratio * 80)))


class HardwareService:
    """ThinkSmart View hardware facade: display/VCNL4200/power + delegated Wi-Fi & audio routing."""

    BT_CACHE_TTL_SEC = AudioRoutingService.BT_CACHE_TTL_SEC
    SCHEDULE_MAX_RETRIES = 3
    SCHEDULE_RETRY_INTERVAL_SEC = 5.0
    BRIGHTNESS_RETRY_INTERVAL_SEC = 5.0
    BRIGHTNESS_MAX_ATTEMPTS = 3

    def __init__(self) -> None:
        self._proximity_task: asyncio.Task[None] | None = None
        self._audio_task: asyncio.Task[None] | None = None
        self._screen_on: bool = True
        self._brightness = config_store.config.screen.brightness
        self._configured_brightness = self._brightness
        self._brightness_lock = asyncio.Lock()
        self._pending_brightness: int | None = None
        self._brightness_attempts = 0
        self._next_brightness_attempt = 0.0
        self._last_activity = time.monotonic()
        self._last_proximity: int | None = None
        self._last_illuminance: int | None = None
        self._last_auto_brightness_ts: float = 0.0
        self._last_schedule_in_on_window: bool | None = None
        self._pending_schedule_action: str | None = None
        self._pending_schedule_retries: int = 0
        self._pending_schedule_next_retry_at: float = 0.0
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
            except (OSError, ValueError) as exc:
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

    async def set_brightness_async(self, percent: int, *, preview: bool = False) -> dict[str, Any]:
        async with self._brightness_lock:
            return await self._set_brightness(percent, preview=preview)

    async def _set_brightness(self, percent: int, *, preview: bool = False) -> dict[str, Any]:
        percent = max(0, min(100, percent))
        if preview:
            res = self._apply_brightness(max(1, percent), True)
            if self._pending_brightness is not None:
                self._next_brightness_attempt = time.monotonic() + self.BRIGHTNESS_RETRY_INTERVAL_SEC
            await self._broadcast_screen(res)
            return res
        if percent == 0:
            return await self._sleep_screen_unlocked()
        res = self._apply_brightness(percent, True)
        if not res["error"]:
            if config_store.config.screen.brightness != percent:
                await config_store.patch({"screen": {"brightness": percent}}, wait_for_notifications=False)
            self._configured_brightness = percent
            self._pending_brightness = None
        await self._broadcast_screen(res)
        return res

    async def adjust_brightness_async(self, delta: int) -> dict[str, Any]:
        async with self._brightness_lock:
            return await self._set_brightness(self._brightness + delta)

    def _clear_pending_schedule_action(self) -> None:
        self._pending_schedule_action = None
        self._pending_schedule_retries = 0
        self._pending_schedule_next_retry_at = 0.0

    async def _wake_screen_unlocked(self, *, _from_schedule: bool = False) -> dict[str, Any]:
        if not _from_schedule:
            self._clear_pending_schedule_action()
        cfg = config_store.config.screen
        if cfg.auto_brightness:
            self._pending_brightness = None
        target = max(1, cfg.brightness) if self._pending_brightness is not None else None
        res = self._apply_brightness(max(1, target if target is not None else self._brightness), True)
        if target is not None and not res["error"]:
            self._configured_brightness = target
            self._pending_brightness = None
        await self._broadcast_screen(res)
        return res

    async def wake_screen(self, *, _from_schedule: bool = False) -> dict[str, Any]:
        async with self._brightness_lock:
            return await self._wake_screen_unlocked(_from_schedule=_from_schedule)

    async def _sleep_screen_unlocked(self, *, _from_schedule: bool = False) -> dict[str, Any]:
        if not _from_schedule:
            self._clear_pending_schedule_action()
        res = self._apply_brightness(0, False)
        await self._broadcast_screen(res)
        return res

    async def sleep_screen(self, *, _from_schedule: bool = False) -> dict[str, Any]:
        async with self._brightness_lock:
            return await self._sleep_screen_unlocked(_from_schedule=_from_schedule)

    async def _retry_configured_brightness_unlocked(self, now: float) -> None:
        cfg = config_store.config.screen
        if cfg.auto_brightness:
            self._pending_brightness = None
            return
        target = self._pending_brightness
        if (target is None or not self._screen_on or target != max(1, cfg.brightness)
                or now < self._next_brightness_attempt or self._brightness_attempts >= self.BRIGHTNESS_MAX_ATTEMPTS):
            return
        self._brightness_attempts += 1
        self._next_brightness_attempt = now + self.BRIGHTNESS_RETRY_INTERVAL_SEC
        last_activity = self._last_activity
        result = self._apply_brightness(target, True)
        self._last_activity = last_activity
        if not result["error"]:
            self._configured_brightness = target
            self._pending_brightness = None
        await self._broadcast_screen(result)

    async def _retry_configured_brightness(self, now: float) -> None:
        async with self._brightness_lock:
            await self._retry_configured_brightness_unlocked(now)

    async def on_config_updated(self, prev, saved) -> None:
        auto_changed = prev.screen.auto_brightness != saved.screen.auto_brightness
        if prev.screen.brightness != saved.screen.brightness or auto_changed:
            async with self._brightness_lock:
                current = config_store.config.screen
                if (current.brightness, current.auto_brightness) == (saved.screen.brightness, saved.screen.auto_brightness):
                    target = max(1, current.brightness)
                    if current.auto_brightness:
                        self._pending_brightness = None
                    elif (
                        target != self._configured_brightness
                        or target != self._brightness
                        or auto_changed
                        or self._pending_brightness is not None
                    ):
                        self._pending_brightness = target
                        self._brightness_attempts = 0
                        self._next_brightness_attempt = 0.0
                        await self._retry_configured_brightness_unlocked(time.monotonic())
                    else:
                        self._pending_brightness = None
        if prev.screen.auto_sleep_seconds != saved.screen.auto_sleep_seconds:
            self.note_activity()
        schedule_changed = (
            prev.screen.schedule_enabled != saved.screen.schedule_enabled
            or prev.screen.schedule_on_time != saved.screen.schedule_on_time
            or prev.screen.schedule_off_time != saved.screen.schedule_off_time
        )
        if schedule_changed:
            # Re-baseline schedule window cleanly without abruptly blanking the screen mid-edit.
            self._last_schedule_in_on_window = None
            self._clear_pending_schedule_action()
            if prev.screen.schedule_enabled and not saved.screen.schedule_enabled:
                self.note_activity()

    # --- Delegated Volume, Wi-Fi, Bluetooth & Audio Routing ---

    async def set_volume_async(self, percent: int) -> dict[str, Any]:
        return await self.audio.set_volume_async(percent)

    async def step_volume_async(self, delta: int = 0, toggle_mute: bool = False) -> dict[str, Any]:
        return await self.audio.step_volume_async(delta=delta, toggle_mute=toggle_mute)

    async def adjust_volume_async(self, delta: int) -> dict[str, Any]:
        return await self.audio.step_volume_async(delta=delta)

    async def set_mute_async(self, muted: bool) -> dict[str, Any]:
        return await self.audio.set_mute_async(muted)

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
        return _default_local_ip()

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

    async def _request_power_action(self, action: str) -> dict[str, Any]:
        if not IS_LINUX:
            return {"ok": False, "action": action, "error": "当前平台不支持设备电源控制"}
        try:
            result = await asyncio.to_thread(
                subprocess.run, ["sudo", "-n", "systemctl", action],
                capture_output=True, text=True, timeout=6.0, check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "action": action, "error": "电源请求超时，请确认设备状态"}
        except OSError as exc:
            return {"ok": False, "action": action, "error": str(exc)}
        if result.returncode != 0:
            return {"ok": False, "action": action, "error": result.stderr.strip() or f"systemctl exited with {result.returncode}"}
        return {"ok": True, "action": action}

    async def safe_halt(self) -> dict[str, Any]:
        """ThinkSmart View has no power button: use `systemctl halt` instead of `poweroff`."""
        result = await self._request_power_action("halt")
        if result["ok"]:
            result["note"] = "关机请求已受理，屏幕完全黑屏后请等待 10 秒再拔除电源。"
        return result

    async def reboot(self) -> dict[str, Any]:
        return await self._request_power_action("reboot")

    # --- Background Watchers ---

    async def start_proximity_watcher(self) -> None:
        target = max(1, config_store.config.screen.brightness)
        backlight = self._find_backlight_path()
        try:
            if backlight:
                level = int((backlight / "brightness").read_text())
                maximum = int((backlight / "max_brightness").read_text())
                self._screen_on = level != BLANK_BRIGHTNESS
                if self._screen_on and maximum > 0:
                    self._brightness = max(1, min(100, round(100 * level / maximum)))
        except (OSError, ValueError):
            self._screen_on = True
        if self._screen_on and not self._apply_brightness(target, True)["error"]:
            self._configured_brightness = target
        else:
            self._pending_brightness = target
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

    async def _evaluate_screen_schedule(
        self,
        now_dt: datetime | None = None,
        mono_now: float | None = None,
    ) -> None:
        """Pure edge-triggered scheduled screen on/off with bounded retry on backlight failure.

        Cold-boot / mid-window semantics: starting or reconfiguring inside an OFF window
        baselines cleanly without forcing an immediate blank-out; transitions fire only
        when crossing the configured on/off boundaries.
        """
        cfg = config_store.config.screen
        if not has_effective_screen_schedule(cfg):
            self._last_schedule_in_on_window = None
            self._clear_pending_schedule_action()
            return
        on_min = parse_hhmm_minutes(cfg.schedule_on_time)
        off_min = parse_hhmm_minutes(cfg.schedule_off_time)
        if on_min is None or off_min is None:
            self._last_schedule_in_on_window = None
            self._clear_pending_schedule_action()
            return
        dt = now_dt or datetime.now()
        now_mono = time.monotonic() if mono_now is None else mono_now
        now_min = dt.hour * 60 + dt.minute
        in_on = is_in_schedule_on_window(now_min, on_min, off_min)
        if in_on is None:
            self._last_schedule_in_on_window = None
            self._clear_pending_schedule_action()
            return

        prev_in_on = self._last_schedule_in_on_window
        self._last_schedule_in_on_window = in_on
        if prev_in_on is not None and prev_in_on != in_on:
            self._pending_schedule_action = "wake" if in_on else "sleep"
            self._pending_schedule_retries = 0
            self._pending_schedule_next_retry_at = 0.0

        if self._pending_schedule_action is None or now_mono < self._pending_schedule_next_retry_at:
            return

        action = self._pending_schedule_action
        if (action == "wake" and self._screen_on) or (action == "sleep" and not self._screen_on):
            self._clear_pending_schedule_action()
            return

        logger.info("Scheduled screen %s triggered at %02d:%02d", action, dt.hour, dt.minute)
        res = (
            await self.wake_screen(_from_schedule=True)
            if action == "wake"
            else await self.sleep_screen(_from_schedule=True)
        )
        if not res.get("error"):
            self._clear_pending_schedule_action()
            return

        self._pending_schedule_retries += 1
        if self._pending_schedule_retries >= self.SCHEDULE_MAX_RETRIES:
            logger.warning(
                "Scheduled screen %s gave up after %d failed attempts: %s",
                action,
                self._pending_schedule_retries,
                res.get("error"),
            )
            self._clear_pending_schedule_action()
        else:
            self._pending_schedule_next_retry_at = now_mono + self.SCHEDULE_RETRY_INTERVAL_SEC

    async def _proximity_loop(self) -> None:
        """The backend owns screen idleness and schedule; only the sleeping panel enables IR."""
        next_sensor_poll = 0.0
        sensor_powered_off = False
        while True:
            cfg = config_store.config.screen
            now = time.monotonic()
            await self._evaluate_screen_schedule(mono_now=now)
            if (
                self._screen_on
                and not has_effective_screen_schedule(cfg)
                and cfg.auto_sleep_seconds
                and now - self._last_activity >= cfg.auto_sleep_seconds
            ):
                await self.sleep_screen()
            await self._retry_configured_brightness(now)

            want_prox = bool(cfg.proximity_wake and not self._screen_on)
            want_als = bool(cfg.auto_brightness and self._screen_on)
            if IS_LINUX and now >= next_sensor_poll:
                if not want_prox and not want_als and sensor_powered_off:
                    next_sensor_poll = now + 2.0
                else:
                    next_sensor_poll = now + (0.5 if want_prox else 2.0)
                    try:
                        prox, lux = await asyncio.to_thread(self._sensor.read, want_prox, want_als)
                        sensor_powered_off = not want_prox and not want_als
                        self._last_proximity, self._last_illuminance = prox, lux
                        self._sensor_error = ""
                        if not self._screen_on and prox is not None and prox > cfg.proximity_threshold:
                            await self.wake_screen()
                        elif self._screen_on and lux is not None:
                            target = compute_auto_brightness(lux)
                            if abs(target - self._brightness) >= 8 and now - self._last_auto_brightness_ts >= 5.0:
                                self._last_auto_brightness_ts = now
                                async with self._brightness_lock:
                                    last_activity = self._last_activity
                                    res = self._apply_brightness(target, True)
                                    self._last_activity = last_activity
                                    await self._broadcast_screen(res)
                    except (OSError, ImportError, ValueError) as exc:
                        sensor_powered_off = False
                        if self._sensor_error != str(exc):
                            logger.warning("VCNL4200 read failed: %s", exc)
                        self._sensor_error = str(exc)
                        self._last_proximity = self._last_illuminance = None
                        next_sensor_poll = now + 5.0
            # Fast 0.5s tick only while sleeping with proximity wake or pending retry; 2s otherwise.
            sleep_sec = 0.5 if (want_prox or self._pending_brightness is not None or self._pending_schedule_action is not None) else 2.0
            await asyncio.sleep(sleep_sec)

    async def _refresh_audio_state(self, *, check_dmic: bool = True) -> None:
        if shutil.which("wpctl"):
            before = (self.audio.volume, self.audio.muted)
            volume, muted = await self.audio.read_wpctl_volume()
            if before != (volume, muted):
                await ws_hub.broadcast("volume", {"volume": volume, "muted": muted})
        await self.reconcile_audio_output()
        if check_dmic:
            await self.ensure_builtin_microphone()

    async def _watch_audio_events(self, stdout: asyncio.StreamReader) -> None:
        """Reconcile every event burst, retaining source/card changes within the burst."""
        await self._refresh_audio_state(check_dmic=True)
        refresh_at: float | None = None
        check_dmic = False
        while True:
            now = time.monotonic()
            if refresh_at is not None and now >= refresh_at:
                await self._refresh_audio_state(check_dmic=check_dmic)
                refresh_at, check_dmic = None, False
                continue
            timeout = 60.0 if refresh_at is None else refresh_at - now
            try:
                raw = await asyncio.wait_for(stdout.readline(), timeout)
            except TimeoutError:
                if refresh_at is None:
                    await self._refresh_audio_state(check_dmic=False)
                continue
            if not raw:
                return
            line = raw.decode("utf-8", errors="ignore").lower()
            if any(part in line for part in (" on sink ", " on source ", " on card ", " on server ")):
                if refresh_at is None:
                    refresh_at = time.monotonic() + 0.35
                check_dmic |= " on source " in line or " on card " in line

    async def _audio_loop(self) -> None:
        """Supervise the PipeWire subscription, including clean EOF while the server is down."""
        if not shutil.which("pactl"):
            while True:
                try:
                    await self._refresh_audio_state(check_dmic=False)
                except Exception as exc:
                    logger.warning("Audio status refresh failed: %s", exc)
                await asyncio.sleep(30.0)

        delay = 1.0
        while True:
            started = time.monotonic()
            proc: asyncio.subprocess.Process | None = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    "pactl", "subscribe",
                    env={**os.environ, "LC_ALL": "C"},
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                assert proc.stdout is not None
                await self._watch_audio_events(proc.stdout)
            except Exception as exc:
                logger.warning("PipeWire subscribe loop interrupted: %s", exc)
            finally:
                if proc is not None and proc.returncode is None:
                    try:
                        proc.terminate()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=1.5)
                    except (asyncio.TimeoutError, ProcessLookupError):
                        try:
                            proc.kill()
                            await proc.wait()
                        except ProcessLookupError:
                            pass
            if time.monotonic() - started >= 30.0:
                delay = 1.0
            await asyncio.sleep(delay)
            delay = min(15.0, delay * 2)


__all__ = [
    "DMIC_GAIN",
    "HardwareService",
    "compute_auto_brightness",
    "hardware_service",
    "has_effective_screen_schedule",
    "is_in_schedule_on_window",
    "parse_hhmm_minutes",
]

hardware_service = HardwareService()
config_store.subscribe(hardware_service.on_config_updated)
