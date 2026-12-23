import asyncio
import json
import logging
import os
import platform
import random
import re
import shutil
import subprocess
import tempfile
import time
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
STATE_PATH = Path(__file__).resolve().parent.parent.parent / ".music_state.json"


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
        self._duck_lock = asyncio.Lock()
        self._play_lock = asyncio.Lock()

        self._saved_volume: float | None = None
        self._duck_depth: int = 0
        self.play_mode: PlayMode = "list"
        self.current_track: dict[str, Any] | None = None
        self.current_url: str = ""
        self.queue: list[dict[str, Any]] = []
        self.recent_tracks: list[dict[str, Any]] = []
        self.liked_tracks: list[dict[str, Any]] = []
        self.queue_index: int = -1
        self.is_playing: bool = False
        self.position: float = 0.0
        self.duration: float = 0.0
        self._loaded = False
        self._loading = False
        self._load_started = False
        self._file_load_error: str | None = None
        self._file_loaded = asyncio.Event()
        self._last_checkpoint = time.monotonic()
        self._restore_state()

    def _restore_state(self) -> None:
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            self.queue = list(data.get("queue", []))
            self.recent_tracks = list(data.get("recent_tracks", []))
            self.liked_tracks = list(data.get("liked_tracks", []))
            self.queue_index = int(data.get("queue_index", -1))
            self.current_track = data.get("track")
            self.position = max(0.0, float(data.get("position", 0)))
            self.duration = max(0.0, float(data.get("duration", 0)))
            if data.get("play_mode") in PLAY_MODES:
                self.play_mode = data["play_mode"]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            logger.warning("Unable to restore music state: %s", exc)

    def _persist_state(self) -> None:
        state = self.status()
        data = {k: state[k] for k in ("queue", "queue_index", "track", "position", "duration", "play_mode", "recent_tracks", "liked_tracks")}
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE_PATH.parent, delete=False) as f:
                tmp = Path(f.name)
                json.dump(data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, STATE_PATH)
        except OSError as exc:
            logger.warning("Unable to persist music state: %s", exc)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)

    @property
    def socket_path(self) -> str:
        return config_store.config.music.mpv_socket

    def _reap_stale_socket_mpv(self) -> None:
        """Terminate any orphan mpv still bound to this exact IPC socket before spawning a fresh one."""
        if not IS_LINUX or not self.socket_path:
            return
        pattern = rf"^([^ ]*/)?mpv([[:space:]].*)?[[:space:]]--input-ipc-server={re.escape(self.socket_path)}([[:space:]]|$)"
        try:
            subprocess.run(
                ["pkill", "-f", "--", pattern],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _ensure_mpv(self) -> bool:
        if not HAS_MPV:
            return False
        if self._proc and self._proc.poll() is None:
            return True
        self._reap_stale_socket_mpv()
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
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()
                self._proc = None
            return False

        try:
            self._reader, self._writer = await asyncio.open_unix_connection(self.socket_path)
        except OSError as exc:
            logger.warning("Unable to connect to mpv: %s", exc)
            return False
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
                    if self._loading:
                        continue
                    name, data = msg.get("name"), msg.get("data")
                    if name == "time-pos" and isinstance(data, (int, float)):
                        self.position = float(data)
                        if time.monotonic() - self._last_checkpoint >= 60:
                            self._last_checkpoint = time.monotonic()
                            self._persist_state()
                        if abs(self.position - last_pos_broadcast) >= 1.0:
                            last_pos_broadcast = self.position
                            await ws_hub.broadcast("music", {"position": round(self.position, 1)})
                    elif name == "duration" and isinstance(data, (int, float)):
                        self.duration = float(data)
                        await ws_hub.broadcast("music", self.status())
                    elif name == "pause" and isinstance(data, bool):
                        self.is_playing = self._loaded and not data
                        await ws_hub.broadcast("music", self.status())
                elif event == "start-file" and self._loading:
                    self._load_started = True
                elif event == "file-loaded" and self._loading and self._load_started:
                    self._file_loaded.set()
                elif event == "end-file" and msg.get("reason") == "eof":
                    self.is_playing = False
                    self._loaded = False
                    if self._loading:
                        if self._load_started:
                            self._file_load_error = "音源在播放前已经结束"
                            self._file_loaded.set()
                        continue
                    await ws_hub.broadcast("music", self.status())
                    asyncio.create_task(self.next_track(auto_advance=True))
                elif event == "end-file" and msg.get("reason") == "error":
                    self._loaded = False
                    self.is_playing = False
                    if self._loading:
                        if self._load_started:
                            self._file_load_error = "音频播放失败"
                            self._file_loaded.set()
                        continue
                    await ws_hub.broadcast("music", {**self.status(), "error": "音频播放失败"})
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("mpv IPC read loop ended: %s", exc)
        finally:
            await self._reset_ipc()
            self._loaded = False
            self.is_playing = False
            if self._loading:
                self._file_load_error = "mpv 连接已断开"
                self._file_loaded.set()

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
        self._persist_state()
        if self._listener_task:
            self._listener_task.cancel()
            await asyncio.gather(self._listener_task, return_exceptions=True)
            self._listener_task = None
        await self._reset_ipc()
        proc = self._proc
        self._proc = None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                await asyncio.to_thread(proc.wait, 2.0)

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
        except asyncio.CancelledError:
            self._pending.pop(req_id, None)
            raise

    async def play_url(self, url: str, track_meta: dict[str, Any], add_to_queue: bool = True) -> dict[str, Any]:
        async with self._play_lock:
            return await self._play_url(url, track_meta, add_to_queue)

    async def _play_url(self, url: str, track_meta: dict[str, Any], add_to_queue: bool = True) -> dict[str, Any]:
        self._file_loaded.clear()
        self._file_load_error = None
        self._load_started = False
        if HAS_MPV:
            if self._duck_depth:
                async with self._duck_lock:
                    if self._duck_depth and self._saved_volume is None:
                        await self._lower_volume()
            self._loading = True
            try:
                res = await self._send_cmd(["loadfile", url, "replace"])
                if res.get("error") != "success":
                    return {**self.status(), "ok": False, "error": res.get("error", "mpv load failed")}
                self._loaded = False
                self.is_playing = False
                try:
                    await asyncio.wait_for(self._file_loaded.wait(), timeout=12.0)
                except asyncio.TimeoutError:
                    self._file_load_error = "音源加载超时"
                    await self._send_cmd(["stop"])
                if self._file_load_error:
                    await ws_hub.broadcast("music", {**self.status(), "error": self._file_load_error})
                    return {**self.status(), "ok": False, "error": self._file_load_error}
            except asyncio.CancelledError:
                await self._send_cmd(["stop"])
                self._loaded = self.is_playing = False
                raise
            finally:
                self._loading = False
        if add_to_queue:
            existing_idx = next((i for i, t in enumerate(self.queue) if t.get("id") == track_meta.get("id")), None)
            if existing_idx is None:
                self.queue.append(track_meta)
                self.queue_index = len(self.queue) - 1
            else:
                self.queue_index = existing_idx

        self.current_track = track_meta
        self.recent_tracks = [track_meta, *(t for t in self.recent_tracks if t.get("id") != track_meta.get("id"))][:100]
        self.current_url = url
        self.position = 0.0
        self.duration = float(track_meta.get("duration") or 0.0)
        self._loaded = True
        if HAS_MPV:
            if self._duck_depth:
                async with self._duck_lock:
                    if self._duck_depth and self._saved_volume is None:
                        await self._lower_volume()
            pause_result = await self._send_cmd(["set_property", "pause", False])
            self.is_playing = self._loaded and pause_result.get("error") == "success"
            if not self.is_playing:
                self._persist_state()
                result = {**self.status(), "ok": False, "error": "音频播放启动失败"}
                await ws_hub.broadcast("music", result)
                return result
        else:
            # Allow browser <audio> playback on dev machines without mpv installed
            self.is_playing = True
        self._persist_state()
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def add_to_queue(self, track_meta: dict[str, Any]) -> dict[str, Any]:
        if not any(t.get("id") == track_meta.get("id") for t in self.queue):
            self.queue.append(track_meta)
            self._persist_state()
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def set_favorite(self, track: dict[str, Any], liked: bool) -> dict[str, Any]:
        self.liked_tracks = [t for t in self.liked_tracks if t.get("id") != track.get("id")]
        if liked:
            self.liked_tracks.insert(0, track)
        self._persist_state()
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def import_favorites(self, tracks: list[dict[str, Any]]) -> dict[str, Any]:
        existing = {track.get("id") for track in self.liked_tracks}
        for track in tracks:
            if track.get("id") not in existing:
                self.liked_tracks.append(track)
                existing.add(track.get("id"))
        self._persist_state()
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def set_play_mode(self, mode: str) -> dict[str, Any]:
        if mode in PLAY_MODES:
            self.play_mode = mode  # type: ignore[assignment]
            self._persist_state()
            await ws_hub.broadcast("music", self.status())
        return self.status()

    async def cycle_play_mode(self) -> dict[str, Any]:
        idx = PLAY_MODES.index(self.play_mode)
        self.play_mode = PLAY_MODES[(idx + 1) % len(PLAY_MODES)]
        self._persist_state()
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def next_track(self, auto_advance: bool = False) -> dict[str, Any]:
        if not self.queue:
            return {**self.status(), "ok": False, "error": "播放队列为空"}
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
            return {**self.status(), "ok": False, "error": "播放队列为空"}
        prev_idx = (self.queue_index - 1) % len(self.queue)
        return await self._play_queue_index(prev_idx)

    async def _play_queue_index(self, idx: int) -> dict[str, Any]:
        async with self._play_lock:
            track = self.queue[idx]
            url = await asyncio.to_thread(netease_service.get_track_url, int(track["id"]))
            if not url:
                return {"ok": False, "error": "Unable to retrieve audio URL", **self.status()}
            result = await self._play_url(url, track)
            if result.get("ok") is False:
                await ws_hub.broadcast("music", result)
            return result

    async def toggle_pause(self) -> dict[str, Any]:
        async with self._play_lock:
            if not self._loaded:
                if not self.current_track:
                    return {**self.status(), "ok": False, "error": "当前没有可播放的歌曲"}
                position = self.position
                url = await asyncio.to_thread(netease_service.get_track_url, int(self.current_track["id"]))
                if not url:
                    return {**self.status(), "ok": False, "error": "无法重新获取音源"}
                result = await self._play_url(url, self.current_track)
                if result.get("ok") is not False and position > 0:
                    return await self.seek(position)
                return self.status() if result.get("ok") is not False else result
            target = not self.is_playing
            result = await self._send_cmd(["set_property", "pause", not target])
            if HAS_MPV and result.get("error") != "success":
                return {**self.status(), "ok": False, "error": result.get("error")}
            self.is_playing = target
            self._persist_state()
            await ws_hub.broadcast("music", self.status())
            return self.status()

    async def stop(self) -> dict[str, Any]:
        async with self._play_lock:
            result = await self._send_cmd(["stop"])
            if HAS_MPV and result.get("error") != "success":
                return {**self.status(), "ok": False, "error": result.get("error")}
            self._loaded = False
            self.is_playing = False
            self.position = 0.0
            self._persist_state()
            await ws_hub.broadcast("music", self.status())
            return self.status()

    async def seek(self, seconds: float) -> dict[str, Any]:
        target = max(0.0, min(self.duration or float(seconds), float(seconds)))
        if self._loaded:
            result = await self._send_cmd(["seek", target, "absolute"])
            if HAS_MPV and result.get("error") != "success":
                return {**self.status(), "ok": False, "error": result.get("error")}
        self.position = target
        self._persist_state()
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def duck(self) -> None:
        """Ref-counted ducking so nested voice calls never overwrite _saved_volume."""
        async with self._duck_lock:
            self._duck_depth += 1
            if self._duck_depth == 1 and self.is_playing and HAS_MPV:
                try:
                    await self._lower_volume()
                except BaseException:
                    self._duck_depth -= 1
                    previous_volume = self._saved_volume
                    self._saved_volume = None
                    if previous_volume is not None:
                        try:
                            await self._send_cmd(["set_property", "volume", previous_volume])
                        except Exception as exc:
                            logger.warning("Unable to restore volume after interrupted duck: %s", exc)
                    raise

    async def _lower_volume(self) -> None:
        cur = await self._send_cmd(["get_property", "volume"])
        self._saved_volume = float(cur["data"]) if isinstance(cur.get("data"), (int, float)) else 100.0
        target = min(self._saved_volume, float(config_store.config.music.duck_volume))
        await self._send_cmd(["set_property", "volume", target])

    async def unduck(self) -> None:
        """Restore exact previous mpv volume only when the outermost voice scope completes."""
        async with self._duck_lock:
            if self._duck_depth > 0:
                self._duck_depth -= 1
            if self._duck_depth == 0 and self._saved_volume is not None:
                await self._send_cmd(["set_property", "volume", self._saved_volume])
                self._saved_volume = None

    async def set_audio_device(self, device: str) -> dict[str, Any]:
        """Switch output and only persist a successful route."""
        async with self._play_lock:
            previous = config_store.config.music.audio_device
            live = bool(self._proc and self._proc.poll() is None)
            if live:
                available = await self._send_cmd(["get_property", "audio-device-list"])
                devices = available.get("data")
                if isinstance(devices, list) and not any(d.get("name") == device for d in devices):
                    return {"ok": False, "error": "mpv 未检测到目标音频设备", "audio_device": previous}
                result = await self._send_cmd(["set_property", "audio-device", device])
                if result.get("error") != "success":
                    return {"ok": False, "error": result.get("error"), "audio_device": previous}
            if previous != device:
                try:
                    await config_store.patch({"music": {"audio_device": device}})
                except Exception as exc:
                    if config_store.config.music.audio_device != device:
                        if live:
                            await self._send_cmd(["set_property", "audio-device", previous])
                        return {"ok": False, "error": str(exc), "audio_device": previous}
                    logger.warning("Audio route saved, but config notification failed: %s", exc)
            return {"ok": True, "audio_device": device}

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
            "recent_tracks": self.recent_tracks,
            "liked_tracks": self.liked_tracks,
        }


mpv_player = MpvPlayer()
