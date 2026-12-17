from typing import Any
import httpx

from app.config import config_store


class HomeAssistantClient:
    """Optional Home Assistant REST bridge. Inactive when disabled or unconfigured."""

    def is_configured(self) -> bool:
        ha = config_store.config.home_assistant
        return bool(ha.enabled and ha.url and ha.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {config_store.config.home_assistant.token}",
            "Content-Type": "application/json",
        }

    async def get_entities(self) -> list[dict[str, Any]]:
        if not self.is_configured():
            return []
        ha = config_store.config.home_assistant
        base = ha.url.rstrip("/")
        results: list[dict[str, Any]] = []
        async with httpx.AsyncClient(timeout=5.0) as client:
            for entity_id in ha.entities:
                try:
                    resp = await client.get(f"{base}/api/states/{entity_id}", headers=self._headers())
                    if resp.status_code == 200:
                        data = resp.json()
                        results.append(
                            {
                                "entity_id": data["entity_id"],
                                "state": data["state"],
                                "name": data.get("attributes", {}).get("friendly_name", entity_id),
                            }
                        )
                except httpx.HTTPError:
                    continue
        return results

    async def call_service(self, domain: str, service: str, entity_id: str) -> dict[str, Any]:
        if not self.is_configured():
            return {"ok": False, "error": "Home Assistant not configured"}
        base = config_store.config.home_assistant.url.rstrip("/")
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                f"{base}/api/services/{domain}/{service}",
                headers=self._headers(),
                json={"entity_id": entity_id},
            )
            return {"ok": resp.status_code < 300, "status": resp.status_code}


ha_client = HomeAssistantClient()
