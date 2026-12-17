from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
import yaml
from pydantic import BaseModel, Field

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


class WeatherConfig(BaseModel):
    city: str = "Shanghai"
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
    audio_device: str = "pipewire/thinksmart_aec_sink"


class VoiceConfig(BaseModel):
    enabled: bool = True
    kws_enabled: bool = True
    wake_word: str = "你好小刘"
    wake_word_pinyin: str = "n ǐ h ǎo x iǎo l iú"
    kws_threshold: float = 0.25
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
        llm_host.endswith("maas.aliyuncs.com") or llm_host.endswith("dashscope.aliyuncs.com") or llm_host.endswith("dashscope-intl.aliyuncs.com")
    ):
        return llm_host
    return DEFAULT_DASHSCOPE_HOST


class ConfigStore:
    def __init__(self) -> None:
        self.config = self.load()

    def load(self) -> AppConfig:
        src = CONFIG_PATH if CONFIG_PATH.exists() else EXAMPLE_CONFIG_PATH
        if src.exists():
            raw: dict[str, Any] = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
            return AppConfig.model_validate(raw)
        return AppConfig()

    def save(self, updated: AppConfig) -> AppConfig:
        self.config = updated
        CONFIG_PATH.write_text(
            yaml.safe_dump(updated.model_dump(), allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return self.config


config_store = ConfigStore()
