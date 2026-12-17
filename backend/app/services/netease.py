import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("thinksmart.netease")

SESSION_FILE = Path(__file__).resolve().parent.parent.parent / ".netease_session"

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


class NetEaseService:
    """Wrapper over pyncm with persistent QR login, daily songs, user playlists, search, lyrics, and stream URLs."""

    def __init__(self) -> None:
        self._user: dict[str, Any] | None = None
        if HAS_PYNCM:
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
            pyncm.SetCurrentSession(pyncm.LoadSessionFromString(raw))
            self._refresh_user_profile()
            if self._user:
                logger.info("Restored NetEase session for user: %s", self._user.get("nickname"))
        except Exception as exc:
            logger.warning("Failed to restore NetEase session: %s", exc)

    def _save_session(self) -> None:
        if not HAS_PYNCM:
            return
        try:
            dumped = pyncm.DumpCurrentSessionAsString()
            SESSION_FILE.write_text(dumped, encoding="utf-8")
            SESSION_FILE.chmod(0o600)
        except Exception as exc:
            logger.warning("Failed to persist NetEase session: %s", exc)

    def _refresh_user_profile(self) -> dict[str, Any] | None:
        if not HAS_PYNCM:
            return None
        try:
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
        except Exception as exc:
            logger.warning("Failed to query NetEase login status: %s", exc)
        return self._user

    def get_account_state(self) -> dict[str, Any]:
        return {
            "available": HAS_PYNCM,
            "logged_in": self._user is not None,
            "user": self._user,
        }

    def logout(self) -> dict[str, Any]:
        self._user = None
        if SESSION_FILE.exists():
            SESSION_FILE.unlink(missing_ok=True)
        if HAS_PYNCM:
            pyncm.SetCurrentSession(pyncm.Session())
        return {"ok": True, "logged_in": False}

    def create_qr_login(self) -> dict[str, Any]:
        if not HAS_PYNCM:
            return {"available": False, "error": "Install optional dependency: pip install -e '.[music]'"}
        pyncm.SetCurrentSession(pyncm.Session())
        res = _qr_unikey()
        key = str(res.get("unikey", ""))
        if not key:
            return {"available": True, "error": f"获取二维码 key 失败: {res}"}
        url = f"https://music.163.com/login?codekey={key}"
        qr_image = ""
        if HAS_SEGNO:
            qr = segno.make(url)
            qr_image = qr.svg_data_uri(scale=6, border=2, dark="#111827", light="#ffffff")
        return {
            "available": True,
            "unikey": key,
            "qr_url": url,
            "qr_image": qr_image,
        }

    def check_qr_login(self, unikey: str) -> dict[str, Any]:
        if not HAS_PYNCM:
            return {"available": False}
        res = _qr_check(unikey)
        code = int(res.get("code", 0))
        labels = {
            800: "二维码已过期，请重新获取",
            801: "请使用手机网易云音乐 App 扫码",
            802: "已扫码，请在手机上点击确认登录",
            803: "登录成功！正在同步账号与歌单",
        }
        if code == 803:
            self._save_session()
            self._refresh_user_profile()
            return {
                "code": code,
                "message": labels[803],
                "logged_in": self._user is not None,
                "user": self._user,
            }
        return {
            "code": code,
            "message": labels.get(code, res.get("message") or f"状态码 {code}"),
            "logged_in": False,
        }

    def search(self, query: str, limit: int = 15) -> list[dict[str, Any]]:
        if not HAS_PYNCM:
            return []
        try:
            raw = apis.cloudsearch.GetSearchResult(query, type=1, limit=limit)
            songs = raw.get("result", {}).get("songs", [])
            return [_format_song(s) for s in songs]
        except Exception as exc:
            logger.warning("NetEase search failed: %s", exc)
            return []

    def get_track_url(self, song_id: int) -> str | None:
        if not HAS_PYNCM:
            return None
        for quality in ("exhigh", "higher", "standard"):
            try:
                res = apis.track.GetTrackAudio([song_id], quality=quality)
                data = res.get("data", [])
                if data and data[0].get("url"):
                    return str(data[0]["url"])
            except Exception as exc:
                logger.warning("NetEase get_track_url(%s, %s) failed: %s", song_id, quality, exc)
        return None

    def get_lyric(self, song_id: int) -> str:
        if not HAS_PYNCM:
            return ""
        try:
            res = apis.track.GetTrackLyrics(song_id)
            return str(res.get("lrc", {}).get("lyric", ""))
        except Exception as exc:
            logger.warning("NetEase get_lyric(%s) failed: %s", song_id, exc)
            return ""

    def get_daily_songs(self) -> list[dict[str, Any]]:
        if not HAS_PYNCM or not self._user:
            return []
        try:
            res = _daily_recommend_songs()
            songs = (res.get("data") or {}).get("dailySongs") or res.get("recommend") or []
            return [_format_song(s) for s in songs[:30]]
        except Exception as exc:
            logger.warning("NetEase get_daily_songs failed: %s", exc)
            return []

    def get_user_playlists(self, limit: int = 12) -> list[dict[str, Any]]:
        if not HAS_PYNCM or not self._user:
            return []
        try:
            res = apis.user.GetUserPlaylists(self._user["user_id"], limit=limit)
            playlists = res.get("playlist", [])
            return [
                {
                    "id": int(p["id"]),
                    "name": str(p.get("name", "")),
                    "cover": str(p.get("coverImgUrl", "")),
                    "track_count": int(p.get("trackCount", 0)),
                    "play_count": int(p.get("playCount", 0)),
                }
                for p in playlists
            ]
        except Exception as exc:
            logger.warning("NetEase get_user_playlists failed: %s", exc)
            return []

    def get_playlist_tracks(self, playlist_id: int, limit: int = 40) -> dict[str, Any]:
        if not HAS_PYNCM:
            return {"playlist": None, "songs": []}
        try:
            res = apis.playlist.GetPlaylistInfo(playlist_id)
            pl = res.get("playlist") or {}
            tracks = pl.get("tracks") or []
            return {
                "playlist": {
                    "id": int(pl.get("id", playlist_id)),
                    "name": str(pl.get("name", "")),
                    "cover": str(pl.get("coverImgUrl", "")),
                    "description": str(pl.get("description") or ""),
                },
                "songs": [_format_song(t) for t in tracks[:limit]],
            }
        except Exception as exc:
            logger.warning("NetEase get_playlist_tracks(%s) failed: %s", playlist_id, exc)
            return {"playlist": None, "songs": []}

    def get_recommend_playlists(self, limit: int = 10) -> list[dict[str, Any]]:
        if not HAS_PYNCM:
            return []
        try:
            res = apis.playlist.GetTopPlaylists()
            playlists = (res.get("playlists") or [])[:limit]
            return [
                {
                    "id": int(p["id"]),
                    "name": str(p.get("name", "")),
                    "cover": str(p.get("coverImgUrl", "")),
                    "play_count": int(p.get("playCount", 0)),
                }
                for p in playlists
            ]
        except Exception as exc:
            logger.warning("NetEase get_recommend_playlists failed: %s", exc)
            return []


netease_service = NetEaseService()
