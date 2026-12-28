import asyncio
from typing import Any
from fastapi import WebSocket


def is_loopback_host(host: str | None) -> bool:
    return (host or "") in ("127.0.0.1", "::1", "localhost")


class WebSocketHub:
    """Broadcasts real-time state updates (voice overlay, music, screen, config) to connected Vue UIs."""

    MAX_CLIENTS = 32

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._send_locks: dict[WebSocket, asyncio.Lock] = {}
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> bool:
        async with self._lock:
            if len(self._clients) >= self.MAX_CLIENTS:
                await ws.close(code=1013)
                return False
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)
            self._send_locks[ws] = asyncio.Lock()
        return True

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)
            self._send_locks.pop(ws, None)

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
        async def send(ws: WebSocket) -> None:
            lock = self._send_locks.get(ws)
            if lock is None:
                return
            try:
                msg = authed_msg if (masked_msg is authed_msg or self._is_authorized(ws, required_pin)) else masked_msg
                async with asyncio.timeout(2.0):
                    async with lock:
                        async with asyncio.timeout(0.5):
                            await ws.send_json(msg)
            except Exception:
                await self.disconnect(ws)
                try:
                    await asyncio.wait_for(ws.close(), timeout=0.1)
                except Exception:
                    pass

        await asyncio.gather(*(send(ws) for ws in clients))


ws_hub = WebSocketHub()
