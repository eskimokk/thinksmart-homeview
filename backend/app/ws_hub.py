import asyncio
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
import time
from typing import Any

from fastapi import WebSocket


def is_loopback_host(host: str | None) -> bool:
    return (host or "") in ("127.0.0.1", "::1", "localhost")


def _coalesce_key(message: dict[str, Any]) -> tuple | None:
    event, payload = message["type"], message["payload"]
    if event == "music" and payload.keys() == {"position"}:
        return ("position",)
    if event == "voice_status":
        return ("voice_status",)
    if event == "voice" and payload.get("state") in ("listening", "thinking"):
        return ("voice", payload.get("turn_epoch"), payload.get("turn_id"), payload["state"])
    return None


@dataclass
class _Peer:
    pending: deque[dict[str, Any]] = field(default_factory=deque)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    writer: asyncio.Task[None] | None = None
    closing: bool = False


class WebSocketHub:
    """One bounded writer per client. Publishing never waits for network I/O."""

    MAX_CLIENTS = 32
    MAX_PENDING = 32
    SEND_TIMEOUT = 0.5
    VOICE_RESULT_TTL = 7.0
    _VOICE_PHASE = {"listening": 1, "thinking": 2, "done": 3, "idle": 4}

    def __init__(self) -> None:
        self._peers: dict[WebSocket, _Peer] = {}
        self._accepting = 0
        self._voice: dict[str, Any] = {"state": "idle"}
        self._voice_at = 0.0

    async def connect(self, ws: WebSocket, *, voice_epoch: str | None = None) -> bool:
        if len(self._peers) + self._accepting >= self.MAX_CLIENTS:
            await ws.close(code=1013)
            return False
        self._accepting += 1
        try:
            await ws.accept()
        finally:
            self._accepting -= 1
        peer = _Peer()
        self._peers[ws] = peer
        snapshot = self.voice_snapshot()
        if voice_epoch is not None:
            snapshot.setdefault("turn_epoch", voice_epoch)
        self._enqueue(peer, {"type": "voice_sync", "payload": snapshot})
        peer.writer = asyncio.create_task(self._write(ws, peer))
        return True

    async def disconnect(self, ws: WebSocket) -> None:
        peer = self._peers.pop(ws, None)
        if peer and peer.writer:
            peer.writer.cancel()
            await asyncio.gather(peer.writer, return_exceptions=True)

    async def shutdown(self) -> None:
        peers = list(self._peers.items())
        self._peers.clear()
        tasks: list[asyncio.Task[None]] = []
        for ws, peer in peers:
            peer.closing = True
            peer.ready.set()
            if peer.writer:
                peer.writer.cancel()
                tasks.append(peer.writer)
            try:
                await asyncio.wait_for(ws.close(code=1001), 0.2)
            except Exception:
                pass
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _write(self, ws: WebSocket, peer: _Peer) -> None:
        try:
            while not peer.closing:
                if not peer.pending:
                    peer.ready.clear()
                    await peer.ready.wait()
                    continue
                await asyncio.wait_for(ws.send_json(peer.pending.popleft()), self.SEND_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if self._peers.get(ws) is peer:
                self._peers.pop(ws)
                try:
                    await asyncio.wait_for(ws.close(code=1013), 0.1)
                except Exception:
                    pass

    def _enqueue(self, peer: _Peer, message: dict[str, Any]) -> None:
        if peer.closing:
            return
        key = _coalesce_key(message)
        if key is not None:
            for index in range(len(peer.pending) - 1, -1, -1):
                queued = peer.pending[index]
                if _coalesce_key(queued) == key:
                    del peer.pending[index]
                    break
                if queued["type"] == message["type"] and _coalesce_key(queued) is None:
                    break
        if len(peer.pending) >= self.MAX_PENDING:
            replaceable = next((i for i, queued in enumerate(peer.pending) if _coalesce_key(queued)), None)
            if replaceable is not None:
                del peer.pending[replaceable]
            elif key is not None:
                return
            else:
                # A client that cannot keep up with terminal/control events must resync.
                peer.closing = True
                peer.ready.set()
                return
        peer.pending.append(message)
        peer.ready.set()

    def _remember_voice(self, payload: dict[str, Any]) -> None:
        state = payload.get("state")
        if state not in self._VOICE_PHASE:
            return
        previous = self._voice
        if "turn_id" in previous and "turn_id" not in payload:
            return
        if payload.get("turn_epoch") == previous.get("turn_epoch"):
            turn, old_turn = payload.get("turn_id"), previous.get("turn_id")
            if isinstance(turn, int) and isinstance(old_turn, int):
                if turn < old_turn or (
                    turn == old_turn and self._VOICE_PHASE[state] < self._VOICE_PHASE[previous["state"]]
                ):
                    return
        self._voice = payload
        self._voice_at = time.monotonic()

    def voice_snapshot(self) -> dict[str, Any]:
        if self._voice["state"] == "done" and time.monotonic() - self._voice_at >= self.VOICE_RESULT_TTL:
            return {
                **{key: self._voice[key] for key in ("turn_id", "turn_epoch", "client_turn_id") if key in self._voice},
                "state": "idle",
                "result_expired": True,
            }
        return dict(self._voice)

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
        if not self._peers and event_type != "voice":
            return
        payload = deepcopy(payload)
        if event_type == "voice":
            self._remember_voice(payload)
        authorized = {"type": event_type, "payload": payload}
        masked = {"type": event_type, "payload": deepcopy(unauthed_payload)} if required_pin and unauthed_payload is not None else None
        for ws, peer in self._peers.items():
            self._enqueue(peer, masked if masked is not None and not self._is_authorized(ws, required_pin) else authorized)


ws_hub = WebSocketHub()
