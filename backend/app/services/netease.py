import asyncio
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

from app.utils.fs import atomic_write_text

logger = logging.getLogger("thinksmart.netease")
SESSION_FILE = Path(__file__).resolve().parent.parent.parent / ".netease_session"
T = TypeVar("T")
SESSION_LOCK = threading.RLock()

try:
    import pyncm  # type: ignore
    from pyncm import apis  # type: ignore
    from pyncm.apis import WeapiCryptoRequest  # type: ignore

    HAS_PYNCM = True
except ImportError:
    HAS_PYNCM = False

try:
    import segno  # type: ignore

    HAS_SEGNO = True
except ImportError:
    HAS_SEGNO = False


if HAS_PYNCM:

    @WeapiCryptoRequest
    def _qr_unikey():
        return "/weapi/login/qrcode/unikey", {"type": 1}

    @WeapiCryptoRequest
    def _qr_check(key: str):
        return "/weapi/login/qrcode/client/login", {"type": 1, "key": key}

    @WeapiCryptoRequest
    def _account_status():
        return "/weapi/w/nuser/account/get", {}

    @WeapiCryptoRequest
    def _daily_recommend_songs():
        return "/weapi/v3/discovery/recommend/songs", {}

    @WeapiCryptoRequest
    def _personal_fm():
        return "/weapi/v1/radio/get", {}

    @WeapiCryptoRequest
    def _similar_songs(song_id: int):
        return "/weapi/v1/discovery/simiSong", {"songid": str(song_id)}

    @WeapiCryptoRequest
    def _top_playlists(limit: int = 10):
        return "/weapi/playlist/list", {"cat": "全部", "order": "hot", "limit": limit, "offset": 0, "total": True}

    @WeapiCryptoRequest
    def _search_legacy(query: str, limit: int = 15):
        return "/weapi/search/get", {"s": query, "type": "1", "limit": str(limit), "offset": "0"}


def _configure_session() -> None:
    """Set standard client cookies & UA so NetEase endpoints don't reject anonymous/unlogged sessions (-110)."""
    if not HAS_PYNCM:
        return
    sess = pyncm.GetCurrentSession()
    if not getattr(sess, "_thinksmart_timeout", False):
        request = sess.request

        def bounded_request(method, url, *args, **kwargs):
            kwargs.setdefault("timeout", (4, 8))
            return request(method, url, *args, **kwargs)

        sess.request = bounded_request
        sess._thinksmart_timeout = True
    sess.cookies.set("os", "pc", domain=".music.163.com")
    sess.cookies.set("appver", "8.10.90", domain=".music.163.com")
    sess.headers["User-Agent"] = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )


def _format_song(s: dict[str, Any]) -> dict[str, Any]:
    artists = s.get("ar") or s.get("artists") or []
    album = s.get("al") or s.get("album") or {}
    duration_ms = s.get("dt") or s.get("duration") or 0
    return {
        "id": int(s["id"]),
        "name": str(s.get("name", "")),
        "artists": ", ".join(str(a.get("name", "")) for a in artists if a.get("name")),
        "album": str(album.get("name", "")),
        "cover": str(album.get("picUrl", "")),
        "duration": round(float(duration_ms) / 1000.0, 1),
    }


def _safe_call(label: str, default: T, fn: Callable[[], T]) -> T:
    if not HAS_PYNCM:
        return default
    try:
        with SESSION_LOCK:
            return fn()
    except Exception as exc:
        logger.warning("NetEase %s failed: %s", label, exc)
        return default


class NetEaseService:
    """Wrapper over pyncm with persistent QR login, daily songs, user playlists, search, lyrics, similar tracks, and URLs."""

    def __init__(self) -> None:
        self._user: dict[str, Any] | None = None
        self._qr_session: tuple[str, Any] | None = None
        self._restored = False
        self._last_profile_retry_ts = 0.0
        if HAS_PYNCM:
            _configure_session()
            self._restore_session()

    def is_available(self) -> bool:
        return HAS_PYNCM

    def _restore_session(self) -> None:
        if not SESSION_FILE.exists():
            return
        try:
            raw = SESSION_FILE.read_text(encoding="utf-8").strip()
            if not raw:
                return
            pyncm.LoadSessionFromString(raw)
            _configure_session()
            self._restored = True
        except Exception as exc:
            logger.warning("Failed to restore NetEase session: %s", exc)
            pyncm.SetCurrentSession(pyncm.Session())
            _configure_session()

    async def refresh_restored_profile(self) -> None:
        if not self._restored:
            return
        from app.ws_hub import ws_hub

        for delay in (0, 5, 15, 30, 60):
            if delay:
                await asyncio.sleep(delay)
            await asyncio.to_thread(self._refresh_user_profile)
            await ws_hub.broadcast("music", self.get_account_state())
            if self._user is not None:
                return

    def ensure_profile_restored(self) -> None:
        """Lazily retry profile hydration after late post-outage router recovery."""
        if not self._restored or self._user is not None:
            return
        now = time.monotonic()
        if now - self._last_profile_retry_ts < 15.0:
            return
        self._last_profile_retry_ts = now
        self._refresh_user_profile()

    def _save_session(self) -> bool:
        if not HAS_PYNCM:
            return False
        try:
            with SESSION_LOCK:
                atomic_write_text(SESSION_FILE, pyncm.DumpCurrentSessionAsString())
            return True
        except Exception as exc:
            logger.warning("Failed to persist NetEase session: %s", exc)
            return False

    def _refresh_user_profile(self) -> dict[str, Any] | None:
        def _query() -> dict[str, Any] | None:
            res = _account_status()
            profile = res.get("profile") or (res.get("data") or {}).get("profile")
            if profile and profile.get("userId"):
                self._user = {
                    "user_id": int(profile["userId"]),
                    "nickname": str(profile.get("nickname", "")),
                    "avatar_url": str(profile.get("avatarUrl", "")),
                    "vip_type": int(profile.get("vipType", 0)),
                }
            else:
                self._user = None
            return self._user

        return _safe_call("account_status", self._user, _query)

    def get_account_state(self) -> dict[str, Any]:
        return {"available": HAS_PYNCM, "logged_in": self._user is not None, "user": self._user}

    def logout(self) -> dict[str, Any]:
        with SESSION_LOCK:
            try:
                SESSION_FILE.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Unable to remove NetEase session: %s", exc)
                return {"ok": False, "error": "无法删除已保存的登录状态，请重试"}
            self._user = None
            self._qr_session = None
            if HAS_PYNCM:
                pyncm.SetCurrentSession(pyncm.Session())
                _configure_session()
        return {"ok": True, "logged_in": False}

    def create_qr_login(self) -> dict[str, Any]:
        if not HAS_PYNCM:
            return {"available": False, "error": "Install optional dependency: pip install -e '.[music]'"}
        with SESSION_LOCK:
            previous = pyncm.GetCurrentSession()
            qr_session = pyncm.Session()
            try:
                pyncm.SetCurrentSession(qr_session)
                _configure_session()
                res = _qr_unikey()
            except Exception as exc:
                logger.warning("NetEase create_qr_login failed: %s", exc)
                return {"available": True, "error": f"获取登录二维码失败：{exc}"}
            finally:
                pyncm.SetCurrentSession(previous)
            self._qr_session = (str(res.get("unikey", "")), qr_session)
        key = str(res.get("unikey", ""))
        if not key:
            return {"available": True, "error": f"获取二维码 key 失败: {res}"}
        url = f"https://music.163.com/login?codekey={key}"
        qr_image = segno.make(url).svg_data_uri(scale=6, border=2, dark="#111827", light="#ffffff") if HAS_SEGNO else ""
        return {"available": True, "unikey": key, "qr_url": url, "qr_image": qr_image}

    def check_qr_login(self, unikey: str) -> dict[str, Any]:
        if not HAS_PYNCM:
            return {"available": False}
        with SESSION_LOCK:
            if not self._qr_session or self._qr_session[0] != unikey:
                return {"code": 800, "message": "二维码已过期，请重新获取", "logged_in": False}
            previous = pyncm.GetCurrentSession()
            previous_user = self._user
            _, qr_session = self._qr_session
            accepted = False
            try:
                pyncm.SetCurrentSession(qr_session)
                res = _qr_check(unikey)
                if int(res.get("code", 0)) == 803:
                    self._user = None
                    if self._refresh_user_profile() is None:
                        self._user = previous_user
                        self._qr_session = None
                        return {"code": 800, "message": "账号同步失败，请重新扫码", "logged_in": False}
                    self._qr_session = None
                    if not self._save_session():
                        self._user = previous_user
                        return {"code": 800, "message": "登录状态保存失败，请检查存储空间后重新扫码", "logged_in": False}
                    accepted = True
            except Exception as exc:
                logger.warning("NetEase check_qr_login failed: %s", exc)
                return {"code": 801, "message": f"网络异常，请稍后重试：{exc}", "logged_in": False}
            finally:
                if not accepted:
                    pyncm.SetCurrentSession(previous)
        code = int(res.get("code", 0))
        labels = {
            800: "二维码已过期，请重新获取",
            801: "请使用手机网易云音乐 App 扫码",
            802: "已扫码，请在手机上点击确认登录",
            803: "登录成功！正在同步账号与歌单",
        }
        if code == 803:
            return {"code": code, "message": labels[803], "logged_in": self._user is not None, "user": self._user}
        return {"code": code, "message": labels.get(code, res.get("message") or f"状态码 {code}"), "logged_in": False}

    def search(self, query: str, limit: int = 15) -> list[dict[str, Any]]:
        def _do_search() -> list[dict[str, Any]]:
            songs = apis.cloudsearch.GetSearchResult(query, type=1, limit=limit).get("result", {}).get("songs") or []
            if songs:
                return [_format_song(s) for s in songs]
            # Fallback to /weapi/search/get when anonymous cloudsearch returns 50000005, then enrich album covers.
            legacy = (_search_legacy(query, limit=limit).get("result") or {}).get("songs") or []
            if not legacy:
                return []
            ids = [int(s["id"]) for s in legacy if s.get("id")]
            details = apis.track.GetTrackDetail(ids).get("songs") or []
            return [_format_song(s) for s in (details or legacy)]

        return _safe_call("search", [], _do_search)

    def get_track_url(self, song_id: int) -> str | None:
        if not HAS_PYNCM:
            return None
        for quality in ("lossless", "higher", "standard"):
            try:
                with SESSION_LOCK:
                    data = apis.track.GetTrackAudio([song_id], quality=quality).get("data", [])
                if data and data[0].get("url"):
                    return str(data[0]["url"])
            except Exception as exc:
                logger.warning("NetEase get_track_url(%s, %s) failed: %s", song_id, quality, exc)
                # Abort immediately on network/timeout errors instead of tripling the stall across 3 qualities.
                if isinstance(exc, OSError) or "timed out" in str(exc).lower() or "connection" in str(exc).lower():
                    return None
        return None

    def get_lyric(self, song_id: int) -> str:
        return _safe_call("get_lyric", "", lambda: str(apis.track.GetTrackLyrics(song_id).get("lrc", {}).get("lyric", "")))

    def get_similar_songs(self, song_id: int, limit: int = 10) -> list[dict[str, Any]]:
        return _safe_call(
            f"get_similar_songs({song_id})",
            [],
            lambda: [_format_song(s) for s in (_similar_songs(song_id).get("songs") or [])[:limit]],
        )

    def get_daily_songs(self) -> list[dict[str, Any]]:
        self.ensure_profile_restored()
        if not self._user:
            return []

        def _fetch() -> list[dict[str, Any]]:
            res = _daily_recommend_songs()
            songs = (res.get("data") or {}).get("dailySongs") or res.get("recommend") or []
            return [_format_song(s) for s in songs[:30]]

        return _safe_call("get_daily_songs", [], _fetch)

    def get_personal_fm(self) -> list[dict[str, Any]]:
        if not self._user:
            return []
        return _safe_call("personal_fm", [], lambda: [_format_song(s) for s in _personal_fm().get("data", [])])

    def get_radar_songs(self) -> list[dict[str, Any]]:
        if not self._user:
            return []
        # NetEase resolves the shared radar playlist against the logged-in session.
        return self.get_playlist_tracks(3136952023).get("songs", [])

    def get_user_playlists(self, limit: int = 12) -> list[dict[str, Any]]:
        self.ensure_profile_restored()
        if not self._user:
            return []
        uid = self._user["user_id"]
        return _safe_call(
            "get_user_playlists",
            [],
            lambda: [
                {
                    "id": int(p["id"]),
                    "name": str(p.get("name", "")),
                    "cover": str(p.get("coverImgUrl", "")),
                    "track_count": int(p.get("trackCount", 0)),
                    "play_count": int(p.get("playCount", 0)),
                }
                for p in apis.user.GetUserPlaylists(uid, limit=limit).get("playlist", [])
            ],
        )

    def get_playlist_tracks(self, playlist_id: int, limit: int = 40) -> dict[str, Any]:
        def _fetch() -> dict[str, Any]:
            pl = apis.playlist.GetPlaylistInfo(playlist_id).get("playlist") or {}
            return {
                "playlist": {
                    "id": int(pl.get("id", playlist_id)),
                    "name": str(pl.get("name", "")),
                    "cover": str(pl.get("coverImgUrl", "")),
                    "description": str(pl.get("description") or ""),
                },
                "songs": [_format_song(t) for t in (pl.get("tracks") or [])[:limit]],
            }

        return _safe_call(f"get_playlist_tracks({playlist_id})", {"playlist": None, "songs": []}, _fetch)

    def get_recommend_playlists(self, limit: int = 10) -> list[dict[str, Any]]:
        return _safe_call(
            "get_recommend_playlists",
            [],
            lambda: [
                {
                    "id": int(p["id"]),
                    "name": str(p.get("name", "")),
                    "cover": str(p.get("coverImgUrl", "")),
                    "play_count": int(p.get("playCount", 0)),
                }
                for p in (_top_playlists(limit=limit).get("playlists") or [])[:limit]
            ],
        )


netease_service = NetEaseService()
