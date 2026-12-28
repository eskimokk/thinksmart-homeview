import asyncio
from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel

from app.routers.system import verify_lan_pin
from app.services.mpv_player import mpv_player
from app.services.netease import netease_service
from app.ws_hub import ws_hub

router = APIRouter()


class TrackPayload(BaseModel):
    id: int
    name: str
    artists: str = ""
    album: str = ""
    cover: str = ""
    duration: float = 0.0


class PlayTrackPayload(TrackPayload):
    queue: list[TrackPayload] | None = None
    skip_unavailable: bool = False


class FavoritePayload(BaseModel):
    track: TrackPayload
    liked: bool


@router.get("/status")
async def music_status():
    return {
        "netease_available": netease_service.is_available(),
        **netease_service.get_account_state(),
        **mpv_player.status(),
    }


@router.get("/qr/new", dependencies=[Depends(verify_lan_pin)])
async def qr_new():
    return await asyncio.to_thread(netease_service.create_qr_login)


@router.get("/qr/check", dependencies=[Depends(verify_lan_pin)])
async def qr_check(unikey: str = Query(...)):
    result = await asyncio.to_thread(netease_service.check_qr_login, unikey)
    if result.get("logged_in"):
        await ws_hub.broadcast("music", netease_service.get_account_state())
    return result


@router.post("/logout", dependencies=[Depends(verify_lan_pin)])
async def music_logout():
    result = await asyncio.to_thread(netease_service.logout)
    if result.get("ok"):
        await ws_hub.broadcast("music", netease_service.get_account_state())
    return result


@router.get("/search")
async def music_search(q: str = Query(..., min_length=1)):
    return {"songs": await asyncio.to_thread(netease_service.search, q)}


@router.get("/lyric")
async def music_lyric(id: int = Query(...)):
    return {"id": id, "lyric": await asyncio.to_thread(netease_service.get_lyric, id)}


@router.get("/similar")
async def music_similar(id: int = Query(...)):
    return {"id": id, "songs": await asyncio.to_thread(netease_service.get_similar_songs, id)}


@router.get("/daily")
async def music_daily():
    return {"songs": await asyncio.to_thread(netease_service.get_daily_songs)}


@router.get("/personal-fm")
async def personal_fm():
    return {"songs": await asyncio.to_thread(netease_service.get_personal_fm)}


@router.get("/radar")
async def radar():
    return {"songs": await asyncio.to_thread(netease_service.get_radar_songs)}


@router.get("/playlists")
async def music_user_playlists():
    return {"playlists": await asyncio.to_thread(netease_service.get_user_playlists)}


@router.get("/playlist/{playlist_id}")
async def music_playlist_tracks(playlist_id: int):
    return await asyncio.to_thread(netease_service.get_playlist_tracks, playlist_id)


@router.get("/recommend")
async def music_recommend():
    return {"playlists": await asyncio.to_thread(netease_service.get_recommend_playlists)}


@router.post("/play", dependencies=[Depends(verify_lan_pin)])
async def music_play(song: PlayTrackPayload):
    track_meta = song.model_dump(exclude={"queue", "skip_unavailable"})
    queue_meta = [item.model_dump() for item in song.queue] if song.queue else None
    return await mpv_player.play_from_queue(
        track_meta,
        queue=queue_meta,
        skip_unavailable=song.skip_unavailable,
    )


@router.post("/queue/add", dependencies=[Depends(verify_lan_pin)])
async def music_queue_add(song: TrackPayload):
    return await mpv_player.add_to_queue(song.model_dump())


@router.post("/favorite", dependencies=[Depends(verify_lan_pin)])
async def music_favorite(body: FavoritePayload):
    return await mpv_player.set_favorite(body.track.model_dump(), body.liked)


@router.post("/favorites/import", dependencies=[Depends(verify_lan_pin)])
async def import_favorites(songs: list[TrackPayload]):
    return await mpv_player.import_favorites([song.model_dump() for song in songs])


@router.post("/seek", dependencies=[Depends(verify_lan_pin)])
async def music_seek(seconds: float = Body(..., embed=True)):
    return await mpv_player.seek(seconds)


@router.post("/mode", dependencies=[Depends(verify_lan_pin)])
async def music_mode(mode: str | None = Body(default=None, embed=True)):
    if mode:
        return await mpv_player.set_play_mode(mode)
    return await mpv_player.cycle_play_mode()


@router.post("/next", dependencies=[Depends(verify_lan_pin)])
async def music_next():
    return await mpv_player.next_track()


@router.post("/prev", dependencies=[Depends(verify_lan_pin)])
async def music_prev():
    return await mpv_player.prev_track()


@router.post("/toggle", dependencies=[Depends(verify_lan_pin)])
async def music_toggle():
    return await mpv_player.toggle_pause()


@router.post("/stop", dependencies=[Depends(verify_lan_pin)])
async def music_stop():
    return await mpv_player.stop()
