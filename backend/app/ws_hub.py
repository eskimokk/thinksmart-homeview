import asyncio
from typing import Any
from fastapi import WebSocket


def is_loopback_host(host: str | None) -> bool:
    return (host or "") in ("127.0.0.1", "::1", "localhost")


class WebSocketHub:
    """Broadcasts real-time state updates (voice overlay, music, screen, config) to connected Vue UIs."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    @staticmethod
    def _is_authorized(ws: WebSocket, required_pin: str) -> bool:
        if not required_pin:
            return True
        client_host = ws.client.host if ws.client else ""
        if is_loopback_host(client_host):
            return True
        supplied = ws.query_params.get("pin", "") or ws.headers.get("X-ThinkSmart-Pin", "")
        return supplied == required_pin

    async def broadcast(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        unauthed_payload: dict[str, Any] | None = None,
        required_pin: str = "",
    ) -> None:
        authed_msg = {"type": event_type, "payload": payload}
        masked_msg = (
            {"type": event_type, "payload": unauthed_payload}
            if (required_pin and unauthed_payload is not None)
            else authed_msg
        )

        async with self._lock:
            clients = list(self._clients)
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                msg = authed_msg if (masked_msg is authed_msg or self._is_authorized(ws, required_pin)) else masked_msg
                await ws.send_json(msg)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)


ws_hub = WebSocketHub()
