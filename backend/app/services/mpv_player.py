import asyncio
from copy import deepcopy
import json
import logging
import os
import platform
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal

from app.config import config_store
from app.services.netease import netease_service
from app.utils.fs import atomic_write_text
from app.ws_hub import ws_hub

logger = logging.getLogger("thinksmart.mpv")
IS_LINUX = platform.system() == "Linux"
HAS_MPV = shutil.which("mpv") is not None

PlayMode = Literal["list", "single", "shuffle"]
PLAY_MODES: tuple[PlayMode, ...] = ("list", "single", "shuffle")
STATE_PATH = Path(__file__).resolve().parent.parent.parent / ".music_state.json"
MAX_QUEUE_TRACKS = 500
MAX_LIKED_TRACKS = 500
MAX_AUTO_SKIP = 12
PERSIST_DEBOUNCE_SEC = 10.0


class MpvPlayer:
    """Lightweight mpv audio player controlled via persistent JSON Unix socket IPC."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._listener_task: asyncio.Task[None] | None = None
        self._auto_advance_task: asyncio.Task[Any] | None = None
        self._play_generation = 0
        self._stopping = False
        self._shutting_down = False
        self._persist_task: asyncio.Task[None] | None = None
        self._persist_debounce_task: asyncio.Task[None] | None = None
        self._persist_lock = threading.Lock()
        self._persist_revision = 0
        self._written_revision = 0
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
        self._shuffle_bag: list[int] = []
        self._shuffle_history: list[int] = []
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

    def _state_snapshot(self) -> tuple[int, dict[str, Any]]:
        self._persist_revision += 1
        state = self.status()
        keys = ("queue", "queue_index", "track", "position", "duration", "play_mode", "recent_tracks", "liked_tracks")
        return self._persist_revision, deepcopy({key: state[key] for key in keys})

    def _write_state_file(self, snapshot: tuple[int, dict[str, Any]]) -> None:
        revision, data = snapshot
        with self._persist_lock:
            if revision <= self._written_revision:
                return
            try:
                atomic_write_text(STATE_PATH, json.dumps(data, ensure_ascii=False))
                self._written_revision = revision
            except OSError as exc:
                logger.warning("Unable to persist music state: %s", exc)

    def _persist_state(self) -> None:
        self._write_state_file(self._state_snapshot())

    async def _persist_state_async(self) -> None:
        data = self._state_snapshot()
        await asyncio.to_thread(self._write_state_file, data)

    def _schedule_persist(self, delay: float = PERSIST_DEBOUNCE_SEC) -> None:
        """Coalesce frequent play/pause/seek state updates to minimize eMMC wear."""
        if self._shutting_down:
            return
        if self._persist_debounce_task is not None and not self._persist_debounce_task.done():
            self._persist_debounce_task.cancel()

        async def _delayed() -> None:
            try:
                await asyncio.sleep(delay)
                await self._persist_state_async()
            except asyncio.CancelledError:
                pass

        try:
            self._persist_debounce_task = asyncio.create_task(_delayed())
        except RuntimeError:
            pass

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

    def _ensure_mpv(self, *, reap_stale: bool = True) -> bool:
        if not HAS_MPV:
            return False
        if self._proc and self._proc.poll() is None:
            return True
        if reap_stale:
            self._reap_stale_socket_mpv()
        Path(self.socket_path).unlink(missing_ok=True)
        cmd = [
            "mpv",
            "--no-video",
            "--idle=yes",
            "--really-quiet",
            "--demuxer-max-bytes=16MiB",
            "--demuxer-max-back-bytes=4MiB",
            f"--input-ipc-server={self.socket_path}",
        ]
        audio_dev = config_store.config.music.audio_device
        if IS_LINUX and audio_dev:
            cmd.append(f"--audio-device={audio_dev}")
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True

    async def _reap_proc(self, proc: subprocess.Popen[bytes] | None) -> None:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                await asyncio.to_thread(proc.wait, 2.0)

    async def _write_cmd_unlocked(self, command: list[Any]) -> tuple[int, asyncio.Future[dict[str, Any]]]:
        assert self._writer is not None
        self._req_id += 1
        req_id = self._req_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        payload = json.dumps({"command": command, "request_id": req_id}) + "\n"
        try:
            self._writer.write(payload.encode("utf-8"))
            await self._writer.drain()
        except OSError as exc:
            self._pending.pop(req_id, None)
            if not fut.done():
                fut.set_result({"error": f"mpv ipc write failed: {exc}"})
            await self._reset_ipc_unlocked(self._writer)
        return req_id, fut

    async def _ensure_ipc_unlocked(self) -> bool:
        """Must be called while holding self._ipc_lock; never re-acquires the lock."""
        if not HAS_MPV:
            return False
        proc_alive = bool(self._proc and self._proc.poll() is None)
        if not proc_alive:
            # Drop any stale writer from a dead mpv process before respawning.
            await self._reset_ipc_unlocked()
            await asyncio.to_thread(self._reap_stale_socket_mpv)
        if not self._ensure_mpv(reap_stale=False):
            return False
        if self._writer and not self._writer.is_closing():
            return True

        for _ in range(15):
            if Path(self.socket_path).exists():
                break
            await asyncio.sleep(0.1)
        if not Path(self.socket_path).exists():
            proc = self._proc
            self._proc = None
            await self._reap_proc(proc)
            return False

        try:
            reader, writer = await asyncio.open_unix_connection(self.socket_path)
        except OSError as exc:
            logger.warning("Unable to connect to mpv: %s", exc)
            return False
        self._reader, self._writer = reader, writer
        self._listener_task = asyncio.create_task(self._ipc_read_loop(reader, writer))
        for prop_id, prop_name in ((1, "time-pos"), (2, "duration"), (3, "pause")):
            await self._write_cmd_unlocked(["observe_property", prop_id, prop_name])
        return True

    async def _ipc_read_loop(
        self,
        reader: asyncio.StreamReader | None = None,
        writer: asyncio.StreamWriter | None = None,
    ) -> None:
        active_reader = reader or self._reader
        active_writer = writer or self._writer
        assert active_reader is not None
        last_pos_broadcast = 0.0
        try:
            while True:
                raw = await active_reader.readline()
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
                    was_loaded = self._loaded
                    self.is_playing = False
                    self._loaded = False
                    if self._loading:
                        if self._load_started:
                            self._file_load_error = "音源在播放前已经结束"
                            self._file_loaded.set()
                        continue
                    generation = self._play_generation
                    if was_loaded and not self._stopping and not self._shutting_down:
                        await ws_hub.broadcast("music", self.status())
                        if generation == self._play_generation:
                            self._auto_advance_task = asyncio.create_task(
                                self.next_track(auto_advance=True, generation=generation)
                            )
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
            await self._reset_ipc(active_writer)
            if self._writer is None:
                self._loaded = False
                self.is_playing = False
                if self._loading:
                    self._file_load_error = "mpv 连接已断开"
                    self._file_loaded.set()

    async def _reset_ipc_unlocked(self, expected_writer: asyncio.StreamWriter | None = None) -> None:
        if expected_writer is not None and self._writer is not expected_writer:
            return
        writer = self._writer
        self._reader = None
        self._writer = None
        if writer:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
        for fut in self._pending.values():
            if not fut.done():
                fut.set_result({"error": "ipc closed"})
        self._pending.clear()

    async def _reset_ipc(self, expected_writer: asyncio.StreamWriter | None = None) -> None:
        async with self._ipc_lock:
            await self._reset_ipc_unlocked(expected_writer)

    def _invalidate_auto_advance(self) -> asyncio.Task[Any] | None:
        self._play_generation += 1
        task = self._auto_advance_task
        if task is not None and task is not asyncio.current_task():
            self._auto_advance_task = None
            if not task.done():
                task.cancel()
            return task
        return None

    async def shutdown(self) -> None:
        self._shutting_down = True
        task = self._invalidate_auto_advance()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        if self._persist_debounce_task:
            self._persist_debounce_task.cancel()
            await asyncio.gather(self._persist_debounce_task, return_exceptions=True)
            self._persist_debounce_task = None
        if self._persist_task:
            await asyncio.gather(self._persist_task, return_exceptions=True)
            self._persist_task = None
        await self._persist_state_async()
        if self._listener_task:
            self._listener_task.cancel()
            await asyncio.gather(self._listener_task, return_exceptions=True)
            self._listener_task = None
        await self._reset_ipc()
        proc = self._proc
        self._proc = None
        await self._reap_proc(proc)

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

    @staticmethod
    def _normalize_queue(queue: list[dict[str, Any]], active_track: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
        """Deduplicate a playlist queue while preserving order and locating active_track."""
        deduped: list[dict[str, Any]] = []
        seen: set[Any] = set()
        active_id = active_track.get("id")
        for item in queue[:500]:
            tid = item.get("id")
            if tid is None or tid in seen:
                continue
            seen.add(tid)
            deduped.append(item)
        if active_id is not None and active_id not in seen:
            deduped.insert(0, active_track)
        idx = next((i for i, t in enumerate(deduped) if t.get("id") == active_id), 0)
        return deduped, idx

    async def play_url(
        self,
        url: str,
        track_meta: dict[str, Any],
        add_to_queue: bool = True,
        queue: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        async with self._play_lock:
            return await self._play_url(url, track_meta, add_to_queue=add_to_queue, queue=queue)

    async def _play_url(
        self,
        url: str,
        track_meta: dict[str, Any],
        add_to_queue: bool = True,
        queue: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self._invalidate_auto_advance()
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
        if queue:
            self.queue, self.queue_index = self._normalize_queue(queue, track_meta)
            self._shuffle_bag.clear()
            self._shuffle_history.clear()
        elif add_to_queue:
            existing_idx = next((i for i, t in enumerate(self.queue) if t.get("id") == track_meta.get("id")), None)
            if existing_idx is None:
                if 0 <= self.queue_index < len(self.queue):
                    insert_at = self.queue_index + 1
                    self.queue.insert(insert_at, track_meta)
                    self.queue_index = insert_at
                else:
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
                await self._persist_state_async()
                result = {**self.status(), "ok": False, "error": "音频播放启动失败"}
                await ws_hub.broadcast("music", result)
                return result
        else:
            # Allow browser <audio> playback on dev machines without mpv installed
            self.is_playing = True
        await self._persist_state_async()
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def add_to_queue(self, track_meta: dict[str, Any]) -> dict[str, Any]:
        async with self._play_lock:
            if not any(t.get("id") == track_meta.get("id") for t in self.queue):
                self.queue.append(track_meta)
                if len(self.queue) > MAX_QUEUE_TRACKS:
                    self.queue = self.queue[-MAX_QUEUE_TRACKS:]
                self._schedule_persist()
            status = self.status()
        await ws_hub.broadcast("music", status)
        return status

    async def set_favorite(self, track: dict[str, Any], liked: bool) -> dict[str, Any]:
        async with self._play_lock:
            self.liked_tracks = [t for t in self.liked_tracks if t.get("id") != track.get("id")]
            if liked:
                self.liked_tracks.insert(0, track)
                if len(self.liked_tracks) > MAX_LIKED_TRACKS:
                    self.liked_tracks = self.liked_tracks[:MAX_LIKED_TRACKS]
            await self._persist_state_async()
            status = self.status()
        await ws_hub.broadcast("music", status)
        return status

    async def import_favorites(self, tracks: list[dict[str, Any]]) -> dict[str, Any]:
        async with self._play_lock:
            existing = {track.get("id") for track in self.liked_tracks}
            for track in tracks:
                if len(self.liked_tracks) >= MAX_LIKED_TRACKS:
                    break
                if track.get("id") not in existing:
                    self.liked_tracks.append(track)
                    existing.add(track.get("id"))
            await self._persist_state_async()
            status = self.status()
        await ws_hub.broadcast("music", status)
        return status

    async def set_play_mode(self, mode: str) -> dict[str, Any]:
        async with self._play_lock:
            changed = mode in PLAY_MODES
            if changed:
                self.play_mode = mode  # type: ignore[assignment]
                self._schedule_persist()
            status = self.status()
        if changed:
            await ws_hub.broadcast("music", status)
        return status

    async def cycle_play_mode(self) -> dict[str, Any]:
        async with self._play_lock:
            idx = PLAY_MODES.index(self.play_mode)
            self.play_mode = PLAY_MODES[(idx + 1) % len(PLAY_MODES)]
            self._schedule_persist()
            status = self.status()
        await ws_hub.broadcast("music", status)
        return status

    async def play_from_queue(
        self,
        song: dict[str, Any],
        queue: list[dict[str, Any]] | None = None,
        skip_unavailable: bool = False,
    ) -> dict[str, Any]:
        """Play a requested track, optionally replacing the active queue (and skipping unavailable songs for Play All)."""
        async with self._play_lock:
            if queue:
                norm_queue, start_idx = self._normalize_queue(queue, song)
                candidates = (
                    [(start_idx + offset) % len(norm_queue) for offset in range(min(len(norm_queue), MAX_AUTO_SKIP))]
                    if skip_unavailable
                    else [start_idx]
                )
                last_error = "无法获取该歌曲音源（可能需要登录 VIP 或存在版权限制）"
                for idx in candidates:
                    track = norm_queue[idx]
                    url = await asyncio.to_thread(netease_service.get_track_url, int(track["id"]))
                    if not url:
                        continue
                    result = await self._play_url(url, track, add_to_queue=True, queue=norm_queue)
                    if result.get("ok") is not False:
                        return result
                    last_error = str(result.get("error") or last_error)
                return {**self.status(), "ok": False, "error": last_error}

            url = await asyncio.to_thread(netease_service.get_track_url, int(song["id"]))
            if not url:
                return {**self.status(), "ok": False, "error": "无法获取该歌曲音源（可能需要登录 VIP 或存在版权限制）"}
            return await self._play_url(url, song, add_to_queue=True)

    def _next_shuffle_order(self) -> list[int]:
        """Build a non-repeating shuffle candidate order across the current queue."""
        n = len(self.queue)
        if n == 0:
            return []
        cur_id = self.queue[self.queue_index].get("id") if 0 <= self.queue_index < n else None
        id_to_idx = {t.get("id"): i for i, t in enumerate(self.queue)}
        # Keep only valid IDs still in queue and not currently playing.
        self._shuffle_bag = [tid for tid in self._shuffle_bag if tid in id_to_idx and tid != cur_id]
        if not self._shuffle_bag:
            bag = [t.get("id") for t in self.queue if t.get("id") != cur_id]
            random.shuffle(bag)
            self._shuffle_bag = bag
        ordered = [id_to_idx[tid] for tid in self._shuffle_bag]
        # Append any remaining tracks (including current as last resort if n==1) so auto-skip covers full queue.
        seen = set(ordered)
        for i in range(n):
            if i not in seen and i != self.queue_index:
                ordered.append(i)
        if 0 <= self.queue_index < n and self.queue_index not in seen:
            ordered.append(self.queue_index)
        return ordered

    async def next_track(self, auto_advance: bool = False, *, generation: int | None = None) -> dict[str, Any]:
        async with self._play_lock:
            if generation is not None and generation != self._play_generation:
                return self.status()
            n = len(self.queue)
            if n == 0:
                return {**self.status(), "ok": False, "error": "播放队列为空"}
            cur = self.queue_index if 0 <= self.queue_index < n else -1
            if auto_advance and self.play_mode == "single" and cur >= 0:
                candidates = [cur]
            elif self.play_mode == "shuffle" and n > 1:
                candidates = self._next_shuffle_order()
            else:
                start = (cur + 1) % n if cur >= 0 else 0
                candidates = [(start + offset) % n for offset in range(n)]
            return await self._play_first_available_unlocked(candidates, record_shuffle_history=True)

    async def prev_track(self) -> dict[str, Any]:
        async with self._play_lock:
            n = len(self.queue)
            if n == 0:
                return {**self.status(), "ok": False, "error": "播放队列为空"}
            cur = self.queue_index if 0 <= self.queue_index < n else 0
            candidates: list[int] = []
            if self.play_mode == "shuffle" and self._shuffle_history:
                id_to_idx = {t.get("id"): i for i, t in enumerate(self.queue)}
                for prev_id in reversed(self._shuffle_history):
                    idx = id_to_idx.get(prev_id)
                    if idx is not None and idx != cur and idx not in candidates:
                        candidates.append(idx)
            seen = set(candidates)
            for offset in range(1, n + 1):
                idx = (cur - offset) % n
                if idx not in seen:
                    candidates.append(idx)
                    seen.add(idx)
            result = await self._play_first_available_unlocked(candidates, record_shuffle_history=False)
            if result.get("ok") is not False and self.play_mode == "shuffle" and self._shuffle_history:
                played_id = self.current_track.get("id") if self.current_track else None
                for i in range(len(self._shuffle_history) - 1, -1, -1):
                    if self._shuffle_history[i] == played_id:
                        self._shuffle_history = self._shuffle_history[:i]
                        break
            return result

    async def _play_first_available_unlocked(
        self,
        candidates: list[int],
        *,
        record_shuffle_history: bool,
    ) -> dict[str, Any]:
        prev_id = self.current_track.get("id") if self.current_track else None
        last_error = "队列中没有可播放的歌曲"
        for idx in candidates[:MAX_AUTO_SKIP]:
            track = self.queue[idx]
            tid = track.get("id")
            if tid in self._shuffle_bag:
                self._shuffle_bag = [x for x in self._shuffle_bag if x != tid]
            url = await asyncio.to_thread(netease_service.get_track_url, int(tid))
            if not url:
                logger.info("Skipping unavailable track %s (%s)", tid, track.get("name", ""))
                last_error = "队列中部分歌曲暂无可用音源"
                continue
            result = await self._play_url(url, track, add_to_queue=True)
            if result.get("ok") is not False:
                if record_shuffle_history and self.play_mode == "shuffle" and prev_id is not None and prev_id != tid:
                    self._shuffle_history.append(prev_id)
                    if len(self._shuffle_history) > 100:
                        self._shuffle_history = self._shuffle_history[-100:]
                return result
            last_error = str(result.get("error") or last_error)
        result = {"ok": False, "error": last_error, **self.status()}
        await ws_hub.broadcast("music", result)
        return result

    async def toggle_pause(self, *, playing: bool | None = None) -> dict[str, Any]:
        async with self._play_lock:
            target = not self.is_playing if playing is None else playing
            if playing is not None and self.is_playing == target:
                if not target:
                    self._invalidate_auto_advance()
                return {**self.status(), "playback_changed": False}
            if not self._loaded:
                if not self.current_track:
                    return {**self.status(), "ok": False, "error": "当前没有可播放的歌曲"}
                position = self.position
                url = await asyncio.to_thread(netease_service.get_track_url, int(self.current_track["id"]))
                if not url:
                    return {**self.status(), "ok": False, "error": "无法重新获取音源"}
                result = await self._play_url(url, self.current_track)
                if result.get("ok") is not False and position > 0:
                    return await self._seek_unlocked(position)
                return self.status() if result.get("ok") is not False else result
            self._invalidate_auto_advance()
            if target and HAS_MPV and self._duck_depth:
                async with self._duck_lock:
                    if self._duck_depth and self._saved_volume is None:
                        await self._lower_volume()
            result = await self._send_cmd(["set_property", "pause", not target])
            if HAS_MPV and result.get("error") != "success":
                return {**self.status(), "ok": False, "error": result.get("error")}
            self.is_playing = target
            await self._persist_state_async()
            await ws_hub.broadcast("music", self.status())
            return self.status()

    async def stop(self) -> dict[str, Any]:
        self._invalidate_auto_advance()
        async with self._play_lock:
            self._invalidate_auto_advance()
            # Never spawn a fresh mpv process solely to send `stop` when already idle.
            mpv_running = bool(self._proc and self._proc.poll() is None) or bool(self._writer and not self._writer.is_closing())
            if HAS_MPV and mpv_running:
                self._stopping = True
                try:
                    result = await self._send_cmd(["stop"])
                finally:
                    self._stopping = False
                if result.get("error") != "success":
                    return {**self.status(), "ok": False, "error": result.get("error")}
            self._loaded = False
            self.is_playing = False
            self.position = 0.0
            self._schedule_persist()
            await ws_hub.broadcast("music", self.status())
            return self.status()

    async def _seek_unlocked(self, seconds: float) -> dict[str, Any]:
        target = max(0.0, min(self.duration or float(seconds), float(seconds)))
        if self._loaded:
            result = await self._send_cmd(["seek", target, "absolute"])
            if HAS_MPV and result.get("error") != "success":
                return {**self.status(), "ok": False, "error": result.get("error")}
        self.position = target
        self._schedule_persist()
        await ws_hub.broadcast("music", self.status())
        return self.status()

    async def seek(self, seconds: float) -> dict[str, Any]:
        async with self._play_lock:
            return await self._seek_unlocked(seconds)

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
                if not HAS_MPV:
                    self._saved_volume = None
                    return
                res = await self._send_cmd(["set_property", "volume", self._saved_volume])
                if res.get("error") == "success":
                    self._saved_volume = None
                else:
                    logger.warning("Unable to restore mpv volume after unduck: %s", res.get("error"))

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
                    # Voice config subscribers may cancel and wait for this route operation.
                    await config_store.patch({"music": {"audio_device": device}}, wait_for_notifications=False)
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
