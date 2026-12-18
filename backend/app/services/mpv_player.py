import asyncio
import json
import logging
import platform
import random
import shutil
import subprocess
from pathlib import Path
from typing import Any, Literal

from app.config import config_store
from app.services.netease import netease_service
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.mpv")
IS_LINUX = platform.system() == "Linux"
HAS_MPV = shutil.which("mpv") is not None

PlayMode = Literal["list", "single", "shuffle"]
PLAY_MODES: tuple[PlayMode, ...] = ("list", "single", "shuffle")


class MpvPlayer:
    """Lightweight mpv audio player controlled via persistent JSON Unix socket IPC."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._listener_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._req_id: int = 0
        self._ipc_lock = asyncio.Lock()

        self._saved_volume: float | None = None
        self._duck_depth: int = 0
        self.play_mode: PlayMode = "list"
        self.current_track: dict[str, Any] | None = None
        self.current_url: str = ""
        self.queue: list[dict[str, Any]] = []
        self.queue_index: int = -1
        self.is_playing: bool = False
        self.position: float = 0.0
        self.duration: float = 0.0

    @property
    def socket_path(self) -> str:
        return config_store.config.music.mpv_socket

    def _ensure_mpv(self) -> bool:
        if not HAS_MPV:
            return False
        if self._proc and self._proc.poll() is None and Path(self.socket_path).exists():
            return True
        Path(self.socket_path).unlink(missing_ok=True)
        cmd = ["mpv", "--no-video", "--idle=yes", "--really-quiet", f"--input-ipc-server={self.socket_path}"]
        audio_dev = config_store.config.music.audio_device
        if IS_LINUX and audio_dev:
            cmd.append(f"--audio-device={audio_dev}")
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True

    async def _write_cmd_unlocked(self, command: list[Any]) -> tuple[int, asyncio.Future[dict[str, Any]]]:
        assert self._writer is not None
        self._req_id += 1
        req_id = self._req_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        payload = json.dumps({"command": command, "request_id": req_id}) + "\n"
        self._writer.write(payload.encode("utf-8"))
        await self._writer.drain()
        return req_id, fut

    async def _ensure_ipc_unlocked(self) -> bool:
        """Must be called while holding self._ipc_lock; never re-acquires the lock."""
        if not self._ensure_mpv():
            return False
        if self._writer and not self._writer.is_closing():
            return True

        for _ in range(15):
            if Path(self.socket_path).exists():
                break
            await asyncio.sleep(0.1)
        if not Path(self.socket_path).exists():
            return False

        self._reader, self._writer = await asyncio.open_unix_connection(self.socket_path)
        self._listener_task = asyncio.create_task(self._ipc_read_loop())
        for prop_id, prop_name in ((1, "time-pos"), (2, "duration"), (3, "pause")):
            await self._write_cmd_unlocked(["observe_property", prop_id, prop_name])
        return True

    async def _ipc_read_loop(self) -> None:
        assert self._reader is not None
        last_pos_broadcast = 0.0
        try:
            while True:
                raw = await self._reader.readline()
                if not raw:
                    break
                try:
                    msg = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    continue

                if "request_id" in msg:
                    fut = self._pending.pop(msg["request_id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                    continue

                event = msg.get("event")
                if event == "property-change":
                    name, data = msg.get("name"), msg.get("data")
                    if name == "time-pos" and isinstance(data, (int, float)):
                        self.position = float(data)
                        if abs(self.position - last_pos_broadcast) >= 1.0:
                            last_pos_broadcast = self.position
                            await ws_hub.broadcast("music", self.status())
                    elif name == "duration" and isinstance(data, (int, float)):
                        self.duration = float(data)
                        await ws_hub.broadcast("music", self.status())
                    elif name == "pause" and isinstance(data, bool):
                        self.is_playing = not data
                        await ws_hub.broadcast("music", self.status())
                elif event == "end-file" and msg.get("reason") == "eof":
                    asyncio.create_task(self.next_track(auto_advance=True))
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("mpv IPC read loop ended: %s", exc)
        finally:
            await self._reset_ipc()

    async def _reset_ipc(self) -> None:
        if self._writer:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass
        self._reader = None
        self._writer = None
        for fut in self._pending.values():
            if not fut.done():
                fut.set_result({"error": "ipc closed"})
        self._pending.clear()

    async def shutdown(self) -> None:
        if self._listener_task:
            self._listener_task.cancel()
        await self._reset_ipc()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    async def _send_cmd(self, command: list[Any]) -> dict[str, Any]:
        async with self._ipc_lock:
            if not await self._ensure_ipc_unlocked():
                return {"error": "mpv not installed"}
            req_id, fut = await self._write_cmd_unlocked(command)
        try:
            return await asyncio.wait_for(fut, timeout=2.5)
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            return {"error": "mpv timeout"}

    async def play_url(self, url: str, track_meta: dict[str, Any], add_to_queue: bool = True) -> dict[str, Any]:
        if add_to_queue:
            existing_idx = next((i for i, t in enumerate(self.queue) if t.get("id") == track_meta.get("id")), None)
            if existing_idx is None:
                self.queue.append(track_meta)
                self.queue_index = len(self.queue) - 1
            else:
                self.queue_index = existing_idx

        self.current_track = track_meta
        self.current_url = url
        self.position = 0.0
        self.duration = float(track_meta.get("duration") or 0.0)
        res = await self._send_cmd(["loadfile", url, "replace"])
        if HAS_MPV:
            await self._send_cmd(["set_property", "pause", False])
            self.is_playing = "error" not in res or res.get("error") == "success"
        else:
            # Allow browser <audio> playback on dev machines without mpv installed
            self.is_playing = True
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def add_to_queue(self, track_meta: dict[str, Any]) -> dict[str, Any]:
        if not any(t.get("id") == track_meta.get("id") for t in self.queue):
            self.queue.append(track_meta)
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def set_play_mode(self, mode: str) -> dict[str, Any]:
        if mode in PLAY_MODES:
            self.play_mode = mode  # type: ignore[assignment]
            await ws_hub.broadcast("music", self.status())
        return self.status()

    async def cycle_play_mode(self) -> dict[str, Any]:
        idx = PLAY_MODES.index(self.play_mode)
        self.play_mode = PLAY_MODES[(idx + 1) % len(PLAY_MODES)]
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def next_track(self, auto_advance: bool = False) -> dict[str, Any]:
        if not self.queue:
            return self.status()
        if auto_advance and self.play_mode == "single" and 0 <= self.queue_index < len(self.queue):
            next_idx = self.queue_index
        elif self.play_mode == "shuffle" and len(self.queue) > 1:
            choices = [i for i in range(len(self.queue)) if i != self.queue_index]
            next_idx = random.choice(choices)
        else:
            next_idx = (self.queue_index + 1) % len(self.queue)
        return await self._play_queue_index(next_idx)

    async def prev_track(self) -> dict[str, Any]:
        if not self.queue:
            return self.status()
        prev_idx = (self.queue_index - 1) % len(self.queue)
        return await self._play_queue_index(prev_idx)

    async def _play_queue_index(self, idx: int) -> dict[str, Any]:
        track = self.queue[idx]
        url = await asyncio.to_thread(netease_service.get_track_url, int(track["id"]))
        if not url:
            return {"ok": False, "error": "Unable to retrieve audio URL", **self.status()}
        self.queue_index = idx
        return await self.play_url(url, track, add_to_queue=False)

    async def toggle_pause(self) -> dict[str, Any]:
        await self._send_cmd(["cycle", "pause"])
        self.is_playing = not self.is_playing
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def stop(self) -> dict[str, Any]:
        await self._send_cmd(["stop"])
        self.is_playing = False
        self.position = 0.0
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def seek(self, seconds: float) -> dict[str, Any]:
        target = max(0.0, float(seconds))
        await self._send_cmd(["seek", target, "absolute"])
        self.position = target
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def duck(self) -> None:
        """Ref-counted ducking so nested voice calls never overwrite _saved_volume."""
        self._duck_depth += 1
        if self._duck_depth > 1 or not self.is_playing:
            return
        cur = await self._send_cmd(["get_property", "volume"])
        self._saved_volume = float(cur["data"]) if isinstance(cur.get("data"), (int, float)) else 100.0
        target = min(self._saved_volume, float(config_store.config.music.duck_volume))
        await self._send_cmd(["set_property", "volume", target])

    async def unduck(self) -> None:
        """Restore exact previous mpv volume only when the outermost voice scope completes."""
        if self._duck_depth > 0:
            self._duck_depth -= 1
        if self._duck_depth == 0 and self._saved_volume is not None:
            await self._send_cmd(["set_property", "volume", self._saved_volume])
            self._saved_volume = None

    async def set_audio_device(self, device: str) -> dict[str, Any]:
        """Dynamically switch mpv output between built-in AEC sink and Bluetooth A2DP sink, syncing config & WS."""
        if config_store.config.music.audio_device != device:
            await config_store.patch({"music": {"audio_device": device}})
        if self._writer and not self._writer.is_closing():
            await self._send_cmd(["set_property", "audio-device", device])
        return {"audio_device": device}

    def status(self) -> dict[str, Any]:
        return {
            "mpv_available": HAS_MPV,
            "is_playing": self.is_playing,
            "play_mode": self.play_mode,
            "track": self.current_track,
            "stream_url": self.current_url if not HAS_MPV else "",
            "position": round(self.position, 1),
            "duration": round(self.duration, 1),
            "queue": self.queue,
            "queue_index": self.queue_index,
        }


mpv_player = MpvPlayer()
