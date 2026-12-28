import re
import unicodedata
from pathlib import Path
from typing import Any
import yaml

CAPABILITIES_PATH = Path(__file__).resolve().parent.parent.parent / "voice_capabilities.yaml"


def _parse_percent(value: str) -> int | None:
    if value.isdecimal():
        percent = int(value)
    else:
        digits = "零一二三四五六七八九"
        value = value.replace("〇", "零").replace("两", "二")
        if value == "一百":
            percent = 100
        elif re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", value):
            tens, units = value.split("十")
            percent = (digits.index(tens) if tens else 1) * 10 + (digits.index(units) if units else 0)
        elif all(digit in digits for digit in value) and value:
            percent = int("".join(str(digits.index(digit)) for digit in value))
        else:
            return None
    return percent if 0 <= percent <= 100 else None


class CapabilityRegistry:
    """Loads backend/voice_capabilities.yaml (SSOT) with automatic hot-reload on file change."""

    def __init__(self) -> None:
        self._mtime: float = 0.0
        self._doc: dict[str, Any] = {}
        self._compiled_fast_paths: list[tuple[str, re.Pattern[str], dict[str, Any], str]] = []
        self.reload(force=True)

    def reload(self, force: bool = False) -> None:
        if not CAPABILITIES_PATH.exists():
            return
        mtime = CAPABILITIES_PATH.stat().st_mtime
        if not force and mtime == self._mtime:
            return
        self._doc = yaml.safe_load(CAPABILITIES_PATH.read_text(encoding="utf-8")) or {}
        self._mtime = mtime
        self._compile_fast_paths()

    def _compile_fast_paths(self) -> None:
        compiled: list[tuple[str, re.Pattern[str], dict[str, Any], str]] = []
        for cap in self._doc.get("capabilities") or []:
            cap_id = str(cap.get("id", ""))
            enabled_when = str(cap.get("enabled_when", "always"))
            fp = cap.get("fast_path")
            if isinstance(fp, dict):
                args = dict(fp.get("args") or {})
                for pat in fp.get("patterns") or []:
                    compiled.append((cap_id, re.compile(str(pat)), args, enabled_when))
            for rule in cap.get("fast_path_rules") or []:
                pat = rule.get("pattern")
                if pat:
                    compiled.append((cap_id, re.compile(str(pat)), dict(rule.get("args") or {}), enabled_when))
        self._compiled_fast_paths = compiled

    def _is_enabled(self, enabled_when: str, ha_configured: bool) -> bool:
        if enabled_when == "ha_configured":
            return ha_configured
        return True

    def get_meta(self) -> dict[str, Any]:
        self.reload()
        return {
            "version": self._doc.get("version", "1.0"),
            "assistant_name": self._doc.get("assistant_name", "小刘"),
            "reply_style": self._doc.get("reply_style", ""),
        }

    def list_capabilities(self, ha_configured: bool = False) -> list[dict[str, Any]]:
        self.reload()
        result: list[dict[str, Any]] = []
        for cap in self._doc.get("capabilities") or []:
            enabled_when = str(cap.get("enabled_when", "always"))
            result.append(
                {
                    "id": cap["id"],
                    "module": cap.get("module", "general"),
                    "title": cap.get("title", cap["id"]),
                    "ui_sync": cap.get("ui_sync", ""),
                    "description": cap.get("description", ""),
                    "examples": cap.get("examples") or [],
                    "enabled": self._is_enabled(enabled_when, ha_configured),
                }
            )
        return result

    def build_tool_schemas(self, ha_configured: bool = False) -> list[dict[str, Any]]:
        self.reload()
        tools: list[dict[str, Any]] = []
        for cap in self._doc.get("capabilities") or []:
            if not self._is_enabled(str(cap.get("enabled_when", "always")), ha_configured):
                continue
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": str(cap["id"]),
                        "description": str(cap.get("description", "")),
                        "parameters": cap.get("parameters") or {"type": "object", "properties": {}},
                    },
                }
            )
        return tools

    def build_capability_summary(self, ha_configured: bool = False) -> str:
        self.reload()
        lines: list[str] = []
        for cap in self._doc.get("capabilities") or []:
            if not self._is_enabled(str(cap.get("enabled_when", "always")), ha_configured):
                continue
            examples = " / ".join(cap.get("examples") or [])
            lines.append(f"- {cap['id']}（{cap.get('title', '')}）：示例 {examples}")
        return "\n".join(lines)

    def match_fast_path(self, text: str, ha_configured: bool = False) -> tuple[str, dict[str, Any]] | None:
        self.reload()
        cleaned = unicodedata.normalize("NFKC", text.strip())
        cleaned = re.sub(r"[\s，。！？、,!?]+|(?<!\d)\.|\.(?!\d)", "", cleaned)
        cleaned = re.sub(r"^(?:请问|请你|请|麻烦你|麻烦|帮我|给我|能不能|可以)+", "", cleaned)
        cleaned = re.sub(r"(?:一下|吧|啊|呀|哦|呢|呗)+$", "", cleaned)
        for cap_id, pattern, args, enabled_when in self._compiled_fast_paths:
            if not self._is_enabled(enabled_when, ha_configured):
                continue
            match = pattern.fullmatch(cleaned)
            if match is None:
                continue
            resolved = dict(args)
            if (value := match.groupdict().get("percent")) is not None:
                percent = _parse_percent(value)
                if percent is None:
                    continue
                resolved["percent"] = percent
            return cap_id, resolved
        return None


capability_registry = CapabilityRegistry()
