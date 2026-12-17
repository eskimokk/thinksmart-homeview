import re
from pathlib import Path
from typing import Any
import yaml

CAPABILITIES_PATH = Path(__file__).resolve().parent.parent.parent / "voice_capabilities.yaml"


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
        cleaned = re.sub(r"[，。！？、,.!? ]+", "", text.strip())
        for cap_id, pattern, args, enabled_when in self._compiled_fast_paths:
            if not self._is_enabled(enabled_when, ha_configured):
                continue
            if pattern.search(cleaned):
                return cap_id, dict(args)
        return None


capability_registry = CapabilityRegistry()
