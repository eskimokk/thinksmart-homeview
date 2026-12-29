import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import config_store
from app.http_client import close_http_client
from app.routers import ha, music, photos, system, voice, weather
from app.services.asr_client import asr_client
from app.services.hardware import hardware_service
from app.services.mpv_player import mpv_player
from app.services.netease import netease_service
from app.services.tts_service import tts_service
from app.services.voice_agent import voice_agent
from app.services.voice_listener import voice_listener
from app.utils.debug_log import apply_debug_log_setting
from app.ws_hub import ws_hub

FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
logger = logging.getLogger("thinksmart.main")


async def _on_debug_log_config(prev, saved) -> None:
    if prev.server.debug_log_to_disk != saved.server.debug_log_to_disk:
        apply_debug_log_setting(saved.server.debug_log_to_disk)


config_store.subscribe(_on_debug_log_config)


class ImmutableStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code == 200:
            resp.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        return resp


@asynccontextmanager
async def lifespan(_app: FastAPI):
    apply_debug_log_setting(config_store.config.server.debug_log_to_disk)
    profile_task: asyncio.Task | None = None
    try:
        await hardware_service.start_proximity_watcher()
        await voice_listener.start_kws_daemon()
        profile_task = asyncio.create_task(netease_service.refresh_restored_profile())
        yield
    finally:
        if profile_task is not None:
            profile_task.cancel()
            await asyncio.gather(profile_task, return_exceptions=True)
        for name, coro in (
            ("voice_listener", voice_listener.stop_kws_daemon()),
            ("hardware_service", hardware_service.stop_proximity_watcher()),
            ("mpv_player", mpv_player.shutdown()),
            ("voice_agent", voice_agent.shutdown()),
            ("asr_client", asr_client.shutdown()),
            ("tts_service", tts_service.shutdown()),
            ("config_store", config_store.shutdown()),
            ("ws_hub", ws_hub.shutdown()),
            ("http_client", close_http_client()),
        ):
            try:
                await coro
            except Exception:
                logger.exception("Error during %s shutdown", name)


app = FastAPI(title="ThinkSmart HomeView Backend", version="0.2.0", lifespan=lifespan)

# Production serves the Vue SPA same-origin from FastAPI; only enable cross-origin
# CORS when explicitly developing against a separate Vite dev server.
if os.environ.get("THINKSMART_DEV_CORS", "").strip().lower() in ("1", "true", "yes"):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(system.router, prefix="/api/system", tags=["system"])
app.include_router(weather.router, prefix="/api/weather", tags=["weather"])
app.include_router(photos.router, prefix="/api/photos", tags=["photos"])
app.include_router(ha.router, prefix="/api/ha", tags=["home_assistant"])
app.include_router(music.router, prefix="/api/music", tags=["music"])
app.include_router(voice.router, prefix="/api/voice", tags=["voice"])


@app.get("/api/health")
async def health():
    return {"status": "ok", "spa_ready": (FRONTEND_DIST / "index.html").exists()}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    if not await ws_hub.connect(ws, voice_epoch=voice_listener.turn_epoch):
        return
    try:
        while True:
            await ws.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await ws_hub.disconnect(ws)


# Serve built Vue 3 SPA from frontend/dist when present (same-origin for WebKitGTK kiosk & LAN phone access).
if (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", ImmutableStaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    if full_path.startswith("api/") or full_path == "ws":
        raise HTTPException(status_code=404, detail="Not found")
    index_file = FRONTEND_DIST / "index.html"
    if not index_file.exists():
        return {
            "service": "ThinkSmart HomeView Backend",
            "hint": "Frontend not built yet. Run `cd frontend && npm install && npm run build`, or use `npm run dev` on port 5173.",
        }
    candidate = (FRONTEND_DIST / full_path).resolve()
    if full_path and candidate.is_file() and FRONTEND_DIST.resolve() in candidate.parents:
        return FileResponse(candidate, headers={"Cache-Control": "no-cache"})
    return FileResponse(
        index_file,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )
