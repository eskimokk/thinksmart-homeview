from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.services.mpv_player import mpv_player
from app.services.netease import netease_service

router = APIRouter()


class TrackPayload(BaseModel):
    id: int
    name: str
    artists: str = ""
    album: str = ""
    cover: str = ""
    duration: float = 0.0


class SeekPayload(BaseModel):
    seconds: float


@router.get("/status")
async def music_status():
    return {
        "netease_available": netease_service.is_available(),
        **netease_service.get_account_state(),
        **mpv_player.status(),
    }


@router.get("/qr/new")
async def qr_new():
    return netease_service.create_qr_login()


@router.get("/qr/check")
async def qr_check(unikey: str = Query(...)):
    return netease_service.check_qr_login(unikey)


@router.post("/logout")
async def music_logout():
    return netease_service.logout()


@router.get("/search")
async def music_search(q: str = Query(..., min_length=1)):
    return {"songs": netease_service.search(q)}


@router.get("/lyric")
async def music_lyric(id: int = Query(...)):
    return {"id": id, "lyric": netease_service.get_lyric(id)}


@router.get("/daily")
async def music_daily():
    return {"songs": netease_service.get_daily_songs()}


@router.get("/playlists")
async def music_user_playlists():
    return {"playlists": netease_service.get_user_playlists()}


@router.get("/playlist/{playlist_id}")
async def music_playlist_tracks(playlist_id: int):
    return netease_service.get_playlist_tracks(playlist_id)


@router.get("/recommend")
async def music_recommend():
    return {"playlists": netease_service.get_recommend_playlists()}


@router.post("/play")
async def music_play(song: TrackPayload):
    url = netease_service.get_track_url(song.id)
    if not url:
        return {"ok": False, "error": "无法获取该歌曲音源（可能需要登录 VIP 或存在版权限制）"}
    return await mpv_player.play_url(url, song.model_dump())


@router.post("/queue/add")
async def music_queue_add(song: TrackPayload):
    return await mpv_player.add_to_queue(song.model_dump())


@router.post("/seek")
async def music_seek(body: SeekPayload):
    return await mpv_player.seek(body.seconds)


@router.post("/next")
async def music_next():
    return await mpv_player.next_track()


@router.post("/prev")
async def music_prev():
    return await mpv_player.prev_track()


@router.post("/toggle")
async def music_toggle():
    return await mpv_player.toggle_pause()


@router.post("/stop")
async def music_stop():
    return await mpv_player.stop()
