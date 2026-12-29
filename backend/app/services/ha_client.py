import asyncio
import re
import time
from typing import Any
import httpx

from app.config import config_store
from app.http_client import get_http_client

_HA_IDENT_RE = re.compile(r"^[a-z0-9_]+$")


class HomeAssistantClient:
    """Optional Home Assistant REST bridge with concurrent entity fetch and short TTL cache."""

    CACHE_TTL_SEC = 15.0

    def __init__(self) -> None:
        self._cached_entities: list[dict[str, Any]] = []
        self._cache_ts: float = 0.0
        self._cache_sig: tuple[str, tuple[str, ...]] = ("", ())
        self._refresh_task: asyncio.Task[Any] | None = None

    def has_cached_entities(self) -> bool:
        if not self.is_configured():
            return False
        ha = config_store.config.home_assistant
        sig = (ha.url.rstrip("/"), tuple(ha.entities))
        return sig == self._cache_sig and self._cache_ts > 0.0

    def get_cached_entities_nonblocking(self) -> list[dict[str, Any]]:
        """Non-blocking snapshot for latency-sensitive voice prompts; triggers background refresh if stale."""
        if not self.is_configured():
            self._cached_entities = []
            return []
        ha = config_store.config.home_assistant
        sig = (ha.url.rstrip("/"), tuple(ha.entities))
        now = time.monotonic()
        if sig != self._cache_sig or (now - self._cache_ts) >= self.CACHE_TTL_SEC:
            if self._refresh_task is None or self._refresh_task.done():
                try:
                    self._refresh_task = asyncio.create_task(self.get_entities(use_cache=False, timeout=2.5))
                except RuntimeError:
                    pass
        return list(self._cached_entities) if sig == self._cache_sig else []

    def is_configured(self) -> bool:
        ha = config_store.config.home_assistant
        return bool(ha.enabled and ha.url and ha.token)

    def invalidate_cache(self) -> None:
        self._cache_ts = 0.0

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {config_store.config.home_assistant.token}",
            "Content-Type": "application/json",
        }

    async def get_entities(self, use_cache: bool = False, timeout: float = 3.5) -> list[dict[str, Any]]:
        if not self.is_configured():
            self._cached_entities = []
            return []

        ha = config_store.config.home_assistant
        sig = (ha.url.rstrip("/"), tuple(ha.entities))
        now = time.monotonic()
        if use_cache and sig == self._cache_sig and (now - self._cache_ts) < self.CACHE_TTL_SEC:
            return list(self._cached_entities)

        base = sig[0]
        client = get_http_client()
        headers = self._headers()

        async def _fetch_one(entity_id: str) -> dict[str, Any] | None:
            try:
                resp = await client.get(f"{base}/api/states/{entity_id}", headers=headers, timeout=timeout)
                if resp.status_code == 200:
                    data = resp.json()
                    return {
                        "entity_id": data["entity_id"],
                        "state": data["state"],
                        "name": data.get("attributes", {}).get("friendly_name", entity_id),
                    }
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                pass
            return None

        fetched = await asyncio.gather(*(_fetch_one(eid) for eid in ha.entities))
        results = [item for item in fetched if item is not None]
        if results or not ha.entities:
            self._cached_entities = results
            self._cache_sig = sig
            self._cache_ts = time.monotonic()
            return results
        # Preserve previous known entities on transient outage instead of caching [].
        if sig == self._cache_sig and self._cached_entities:
            return list(self._cached_entities)
        return []

    async def call_service(self, domain: str, service: str, entity_id: str) -> dict[str, Any]:
        if not self.is_configured():
            return {"ok": False, "error": "Home Assistant not configured"}
        d, s = domain.strip().lower(), service.strip().lower()
        if not _HA_IDENT_RE.match(d) or not _HA_IDENT_RE.match(s):
            return {"ok": False, "error": "Invalid Home Assistant domain or service"}
        base = config_store.config.home_assistant.url.rstrip("/")
        try:
            resp = await get_http_client().post(
                f"{base}/api/services/{d}/{s}",
                headers=self._headers(),
                json={"entity_id": entity_id},
                timeout=5.0,
            )
        except httpx.HTTPError as exc:
            return {"ok": False, "error": f"Home Assistant request failed: {exc}"}
        self.invalidate_cache()
        return {"ok": resp.status_code < 300, "status": resp.status_code}


ha_client = HomeAssistantClient()
