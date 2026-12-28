import asyncio
import os
import tempfile
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal
from urllib.parse import urlparse
import yaml
from pydantic import BaseModel, Field, field_validator

from app.ws_hub import ws_hub

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"
EXAMPLE_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.example.yaml"
DEFAULT_DASHSCOPE_HOST = "dashscope.aliyuncs.com"


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8765
    lan_pin: str = ""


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


class ScreenConfig(BaseModel):
    brightness: int = Field(default=70, ge=0, le=100)
    auto_sleep_seconds: int = Field(default=300, ge=0, le=86400)
    proximity_wake: bool = True
    proximity_threshold: int = Field(default=35, ge=1, le=65535)
    auto_brightness: bool = False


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
    server: ServerConfig = Field(default_factory=ServerConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    weather: WeatherConfig = Field(default_factory=WeatherConfig)
    screen: ScreenConfig = Field(default_factory=ScreenConfig)
    home_assistant: HomeAssistantConfig = Field(default_factory=HomeAssistantConfig)
    music: MusicConfig = Field(default_factory=MusicConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)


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


class ConfigStore:
    def __init__(self) -> None:
        self._listeners: list[ConfigListener] = []
        self._write_lock = asyncio.Lock()
        self.config = self.load()

    def subscribe(self, listener: ConfigListener) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def load(self) -> AppConfig:
        src = CONFIG_PATH if CONFIG_PATH.exists() else EXAMPLE_CONFIG_PATH
        if src.exists():
            raw: dict[str, Any] = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
            return AppConfig.model_validate(raw)
        return AppConfig()

    def save(self, updated: AppConfig) -> AppConfig:
        # A sudden power cut must leave either the old or the new complete YAML.
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=CONFIG_PATH.parent, delete=False) as f:
                temp_path = Path(f.name)
                yaml.safe_dump(updated.model_dump(), f, allow_unicode=True, sort_keys=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, CONFIG_PATH)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        self.config = updated
        return self.config

    async def _update_unlocked(self, updated: AppConfig) -> AppConfig:
        prev = self.config.model_copy(deep=True)
        saved = await asyncio.to_thread(self.save, updated)
        full_dump = saved.model_dump()
        pin = saved.server.lan_pin.strip()
        await ws_hub.broadcast(
            "config",
            full_dump,
            unauthed_payload=mask_config_secrets(full_dump) if pin else None,
            required_pin=pin,
        )
        for listener in self._listeners:
            await listener(prev, saved)
        return saved

    async def update(self, updated: AppConfig) -> AppConfig:
        """Persist full config, broadcast to WebSocket clients (masking secrets for unauthed LAN peers), and notify subscribers."""
        async with self._write_lock:
            return await self._update_unlocked(updated)

    async def patch(self, partial: dict[str, Any]) -> AppConfig:
        """Atomically merge and validate a partial config dictionary, persist, and broadcast."""
        async with self._write_lock:
            merged = _deep_merge(self.config.model_dump(), partial)
            validated = AppConfig.model_validate(merged)
            return await self._update_unlocked(validated)


config_store = ConfigStore()
