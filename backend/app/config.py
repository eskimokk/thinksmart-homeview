import asyncio
import logging
import re
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal
from urllib.parse import urlparse
import yaml
from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

from app.utils.fs import atomic_write_text
from app.ws_hub import ws_hub

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"
EXAMPLE_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.example.yaml"
DEFAULT_DASHSCOPE_HOST = "dashscope.aliyuncs.com"


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8765
    lan_pin: str = ""
    debug_log_to_disk: bool = False


class UiConfig(BaseModel):
    orientation: Literal["landscape", "portrait"] = "landscape"
    theme_mode: Literal["ambient", "auto_day_night"] = "ambient"
    day_start_hour: int = Field(default=7, ge=0, le=23)
    night_start_hour: int = Field(default=19, ge=0, le=23)
    standby_mode: Literal["clock", "photo_frame"] = "clock"
    photo_interval_seconds: int = Field(default=30, ge=0, le=3600)
    photo_order: Literal["shuffle", "sequential"] = "shuffle"
    photo_fit: Literal["cover", "contain"] = "cover"
    photo_show_clock: bool = True
    photo_show_weather: bool = True


class WeatherConfig(BaseModel):
    city: str = "上海"
    latitude: float = 31.2304
    longitude: float = 121.4737


_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def normalize_hhmm(value: str) -> str:
    text = str(value).strip()
    m = _HHMM_RE.match(text)
    if not m:
        raise ValueError(f"时间格式必须为 HH:MM（如 07:30），当前值: {value!r}")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"时间超出范围（00:00-23:59），当前值: {value!r}")
    return f"{hour:02d}:{minute:02d}"


def is_valid_screen_schedule(enabled: bool, on_time: str, off_time: str) -> bool:
    """Return True only when schedule is enabled with two distinct valid HH:MM boundaries."""
    if not enabled:
        return False
    try:
        return normalize_hhmm(on_time) != normalize_hhmm(off_time)
    except ValueError:
        return False


class ScreenConfig(BaseModel):
    brightness: int = Field(default=70, ge=0, le=100)
    auto_sleep_seconds: int = Field(default=300, ge=0, le=86400)
    proximity_wake: bool = True
    proximity_threshold: int = Field(default=35, ge=1, le=65535)
    auto_brightness: bool = False
    schedule_enabled: bool = False
    schedule_on_time: str = "07:30"
    schedule_off_time: str = "23:00"

    @field_validator("schedule_on_time", "schedule_off_time")
    @classmethod
    def validate_schedule_time(cls, value: str) -> str:
        return normalize_hhmm(value)

    @model_validator(mode="after")
    def validate_schedule_bounds(self) -> "ScreenConfig":
        if self.schedule_enabled and self.schedule_on_time == self.schedule_off_time:
            raise ValueError("开启定时开关屏时，亮屏时间与息屏时间不能相同")
        return self


class HomeAssistantConfig(BaseModel):
    enabled: bool = False
    url: str = ""
    token: str = ""
    entities: list[str] = Field(default_factory=list)


class MusicConfig(BaseModel):
    mpv_socket: str = "/tmp/thinksmart-mpv.sock"
    duck_volume: int = Field(default=20, ge=0, le=100)
    audio_device: str = "pipewire"

    @field_validator("audio_device")
    @classmethod
    def migrate_aec_sink(cls, value: str) -> str:
        # The device's Qualcomm audio driver cannot run the legacy AEC module.
        return "pipewire" if value == "pipewire/thinksmart_aec_sink" else value


class VoiceConfig(BaseModel):
    enabled: bool = True
    kws_enabled: bool = True
    wake_word: str = "你好小刘"
    wake_word_pinyin: str = "n ǐ h ǎo x iǎo l iú"
    kws_threshold: float = 0.25
    kws_input_mode: Literal["dual_channel", "mono", "broadside"] = "mono"
    aec_enabled: bool = True
    beamforming_enabled: bool = True
    mic_distance_m: float = Field(default=0.07, ge=0.02, le=0.50)
    enc_enabled: bool = True
    barge_in_enabled: bool = True
    vad_threshold: float = Field(default=0.45, ge=0.1, le=0.95)
    dashscope_host: str = ""
    dashscope_api_key: str = ""
    dashscope_model: str = "fun-asr-realtime"
    llm_base_url: str = "https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    llm_api_key: str = ""
    llm_model: str = "qwen3.8-flash"
    tts_enabled: bool = True
    tts_model: str = "qwen3-tts-flash"
    tts_voice: str = "Cherry"
    wake_ack_text: str = "我在哦"
    asr_ack_text: str = "我看看！"
    kws_model_dir: str = ""


class AppConfig(BaseModel):
    _epoch: str = PrivateAttr(default="")
    _revision: int = PrivateAttr(default=0)
    server: ServerConfig = Field(default_factory=ServerConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    weather: WeatherConfig = Field(default_factory=WeatherConfig)
    screen: ScreenConfig = Field(default_factory=ScreenConfig)
    home_assistant: HomeAssistantConfig = Field(default_factory=HomeAssistantConfig)
    music: MusicConfig = Field(default_factory=MusicConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)

    def to_wire(self) -> dict[str, Any]:
        return {
            **self.model_dump(),
            "_config_epoch": self._epoch,
            "_config_revision": self._revision,
        }


def _extract_host(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if "://" in text:
        return (urlparse(text).hostname or "").strip()
    return text.split("/", 1)[0].strip()


def resolve_dashscope_host(vc: VoiceConfig | None = None) -> str:
    """Resolve Aliyun Bailian per-workspace host (*.maas.aliyuncs.com) or legacy dashscope host."""
    cfg = vc or config_store.config.voice
    explicit = _extract_host(cfg.dashscope_host)
    if explicit and "{" not in explicit:
        return explicit
    llm_host = _extract_host(cfg.llm_base_url)
    if llm_host and "{" not in llm_host and (
        llm_host.endswith("maas.aliyuncs.com")
        or llm_host.endswith("dashscope.aliyuncs.com")
        or llm_host.endswith("dashscope-intl.aliyuncs.com")
    ):
        return llm_host
    return DEFAULT_DASHSCOPE_HOST


def mask_config_secrets(data: dict[str, Any]) -> dict[str, Any]:
    return {
        **data,
        "server": {**data["server"], "lan_pin": ""},
        "home_assistant": {**data["home_assistant"], "token": ""},
        "voice": {**data["voice"], "dashscope_api_key": "", "llm_api_key": ""},
    }


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in patch.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


ConfigListener = Callable[[AppConfig, AppConfig], Awaitable[None]]
logger = logging.getLogger("thinksmart.config")


class ConfigStore:
    def __init__(self) -> None:
        self._listeners: list[ConfigListener] = []
        self._write_lock = asyncio.Lock()
        self._notifications: asyncio.Task[None] | None = None
        self._epoch = uuid.uuid4().hex
        self.config = self.load()
        self.config._epoch = self._epoch

    def subscribe(self, listener: ConfigListener) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def load(self) -> AppConfig:
        src = CONFIG_PATH if CONFIG_PATH.exists() else EXAMPLE_CONFIG_PATH
        if src.exists():
            raw: dict[str, Any] = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
            screen_raw = raw.get("screen")
            if isinstance(screen_raw, dict) and screen_raw.get("schedule_enabled"):
                on_raw = str(screen_raw.get("schedule_on_time", "07:30"))
                off_raw = str(screen_raw.get("schedule_off_time", "23:00"))
                if not is_valid_screen_schedule(True, on_raw, off_raw):
                    logger.warning(
                        "Ignoring invalid legacy screen schedule (%s -> %s); keeping idle auto-sleep",
                        on_raw,
                        off_raw,
                    )
                    raw = {**raw, "screen": {**screen_raw, "schedule_enabled": False}}
            return AppConfig.model_validate(raw)
        return AppConfig()

    def save(self, updated: AppConfig) -> AppConfig:
        updated = updated.model_copy(deep=True)
        dumped = yaml.safe_dump(updated.model_dump(), allow_unicode=True, sort_keys=False)
        atomic_write_text(CONFIG_PATH, dumped)
        updated._epoch = self._epoch
        updated._revision = self.config._revision + 1
        self.config = updated
        return self.config

    async def _notify(
        self, pending: asyncio.Task[None] | None, prev: AppConfig, saved: AppConfig,
    ) -> None:
        if pending is not None:
            await pending
        full_dump = saved.to_wire()
        pin = saved.server.lan_pin.strip()
        try:
            await ws_hub.broadcast(
                "config", full_dump,
                unauthed_payload=mask_config_secrets(full_dump) if pin else None,
                required_pin=pin,
            )
        except Exception:
            logger.exception("Failed to broadcast saved configuration")
        for listener in self._listeners:
            try:
                await asyncio.wait_for(listener(prev, saved), timeout=15.0)
            except asyncio.TimeoutError:
                logger.warning("Timed out applying saved configuration in listener %s", listener)
            except Exception:
                logger.exception("Failed to apply saved configuration")

    async def shutdown(self) -> None:
        pending = self._notifications
        if pending is not None and not pending.done():
            try:
                await asyncio.wait_for(asyncio.shield(pending), timeout=3.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        self._notifications = None

    async def _commit(
        self, build: Callable[[AppConfig], AppConfig],
    ) -> tuple[AppConfig, asyncio.Task[None]]:
        # The task owns the write lock through the eMMC write, even if its caller is cancelled.
        async with self._write_lock:
            prev = self.config.model_copy(deep=True)
            saved = await asyncio.to_thread(self.save, build(self.config))
            self._notifications = asyncio.create_task(self._notify(self._notifications, prev, saved))
            return saved, self._notifications

    async def _apply(
        self, build: Callable[[AppConfig], AppConfig], wait_for_notifications: bool = True,
    ) -> AppConfig:
        commit = asyncio.create_task(self._commit(build))
        try:
            saved, notifications = await asyncio.shield(commit)
        except asyncio.CancelledError:
            # The committed configuration still needs to be published.
            commit.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
            raise
        if wait_for_notifications:
            await asyncio.shield(notifications)
        return saved

    async def update(self, updated: AppConfig) -> AppConfig:
        """Persist full config, broadcast to WebSocket clients (masking secrets for unauthed LAN peers), and notify subscribers."""
        return await self._apply(lambda _current: updated)

    async def patch(self, partial: dict[str, Any], *, wait_for_notifications: bool = True) -> AppConfig:
        """Atomically merge and validate a partial config dictionary, persist, and broadcast."""
        return await self._apply(
            lambda current: AppConfig.model_validate(_deep_merge(current.model_dump(), partial)),
            wait_for_notifications,
        )


config_store = ConfigStore()
