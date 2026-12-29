import logging
import re
import unicodedata
from pathlib import Path
from typing import Any
import yaml

CAPABILITIES_PATH = Path(__file__).resolve().parent.parent.parent / "voice_capabilities.yaml"
logger = logging.getLogger(__name__)
_PARAMETER_TYPES = {"string": str, "integer": int, "boolean": bool}
FastPath = tuple[str, re.Pattern[str], dict[str, Any], str]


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
        self._seen_version: tuple[int, int] | None = None
        self._doc: dict[str, Any] = {}
        self._capabilities: dict[str, dict[str, Any]] = {}
        self._compiled_fast_paths: list[FastPath] = []
        self.reload(force=True)

    def reload(self, force: bool = False) -> None:
        try:
            stat = CAPABILITIES_PATH.stat()
        except FileNotFoundError:
            return
        version = (stat.st_mtime_ns, stat.st_ino)
        if not force and version == self._seen_version:
            return
        self._seen_version = version
        try:
            doc = yaml.safe_load(CAPABILITIES_PATH.read_text(encoding="utf-8"))
            if not isinstance(doc, dict) or not isinstance(doc.get("capabilities"), list):
                raise ValueError("expected a capabilities list")
            capabilities, compiled = self._compile(doc["capabilities"])
        except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError, re.error) as exc:
            logger.warning("Ignoring invalid voice capabilities update: %s", exc)
            return
        self._doc, self._capabilities, self._compiled_fast_paths = doc, capabilities, compiled

    @staticmethod
    def _compile(entries: list[Any]) -> tuple[dict[str, dict[str, Any]], list[FastPath]]:
        capabilities: dict[str, dict[str, Any]] = {}
        compiled: list[FastPath] = []
        for cap in entries:
            if not isinstance(cap, dict):
                raise ValueError("expected a capability object")
            cap_id = cap["id"]
            if not isinstance(cap_id, str) or not cap_id or cap_id in capabilities:
                raise ValueError(f"invalid or duplicate capability: {cap_id}")
            schema = cap.get("parameters", {"type": "object"})
            CapabilityRegistry._check_schema(cap_id, schema)
            capabilities[cap_id] = cap
            enabled_when = cap.get("enabled_when", "always")
            if enabled_when not in ("always", "ha_configured"):
                raise ValueError(f"invalid availability condition for {cap_id}")
            fp = cap.get("fast_path", {})
            rules = cap.get("fast_path_rules", [])
            if not isinstance(fp, dict) or not isinstance(rules, list) or not isinstance(fp.get("patterns", []), list):
                raise ValueError(f"invalid fast-path rules for {cap_id}")
            patterns = [(pattern, fp.get("args", {})) for pattern in fp.get("patterns", [])]
            for rule in rules:
                if not isinstance(rule, dict):
                    raise ValueError(f"invalid fast-path rule for {cap_id}")
                patterns.append((rule["pattern"], rule.get("args", {})))
            for pattern, args in patterns:
                if not isinstance(pattern, str) or not pattern or not isinstance(args, dict):
                    raise ValueError(f"invalid fast-path pattern for {cap_id}")
                compiled.append((cap_id, re.compile(pattern), args, enabled_when))
        return capabilities, compiled

    @staticmethod
    def _check_schema(cap_id: str, schema: Any) -> None:
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError(f"invalid parameter object for {cap_id}")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list) or not set(required) <= properties.keys():
            raise ValueError(f"invalid parameters for {cap_id}")
        lower, upper = schema.get("minProperties", 0), schema.get("maxProperties", len(properties))
        if type(lower) is not int or type(upper) is not int or not 0 <= lower <= upper <= len(properties):
            raise ValueError(f"invalid parameter count for {cap_id}")
        for name, prop in properties.items():
            if not isinstance(name, str) or not isinstance(prop, dict) or prop.get("type") not in _PARAMETER_TYPES:
                raise ValueError(f"invalid parameter {name} for {cap_id}")
            value_type = _PARAMETER_TYPES[prop["type"]]
            enum = prop.get("enum", [])
            if not isinstance(enum, list) or any(type(value) is not value_type for value in enum):
                raise ValueError(f"invalid enum for {cap_id}.{name}")
            for bound in ("minimum", "maximum"):
                if bound in prop and (value_type is not int or type(prop[bound]) is not int):
                    raise ValueError(f"invalid {bound} for {cap_id}.{name}")
            if "minimum" in prop and "maximum" in prop and prop["minimum"] > prop["maximum"]:
                raise ValueError(f"invalid bounds for {cap_id}.{name}")

    def validate_arguments(self, name: str, args: dict[str, Any], *, ha_configured: bool) -> str | None:
        self.reload()
        cap = self._capabilities.get(name)
        if cap is None or not self._is_enabled(cap.get("enabled_when", "always"), ha_configured):
            return "该语音能力当前不可用"
        schema = cap.get("parameters") or {}
        properties = schema.get("properties", {})
        if not schema.get("minProperties", 0) <= len(args) <= schema.get("maxProperties", len(properties)):
            return "请提供本次操作需要的参数"
        if missing := set(schema.get("required", ())) - args.keys():
            return f"缺少参数：{', '.join(sorted(missing))}"
        for key, value in args.items():
            prop = properties.get(key)
            if prop is None or type(value) is not _PARAMETER_TYPES[prop["type"]]:
                return f"参数 {key} 类型不正确"
            if "enum" in prop and value not in prop["enum"]:
                return f"参数 {key} 的值不受支持"
            if isinstance(value, int) and not prop.get("minimum", value) <= value <= prop.get("maximum", value):
                return f"参数 {key} 超出范围"
        return None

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
