import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.http_client import close_http_client
from app.routers import ha, music, photos, system, voice, weather
from app.services.asr_client import asr_client
from app.services.hardware import hardware_service
from app.services.mpv_player import mpv_player
from app.services.netease import netease_service
from app.services.tts_service import tts_service
from app.services.voice_agent import voice_agent
from app.services.voice_listener import voice_listener
from app.ws_hub import ws_hub

FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await hardware_service.start_proximity_watcher()
    await voice_listener.start_kws_daemon()
    profile_task = asyncio.create_task(netease_service.refresh_restored_profile())
    try:
        yield
    finally:
        profile_task.cancel()
        await asyncio.gather(profile_task, return_exceptions=True)
        await voice_listener.stop_kws_daemon()
        await hardware_service.stop_proximity_watcher()
        await mpv_player.shutdown()
        await voice_agent.shutdown()
        await asr_client.shutdown()
        await tts_service.shutdown()
        await close_http_client()


app = FastAPI(title="ThinkSmart HomeView Backend", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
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
    except WebSocketDisconnect:
        pass
    finally:
        await ws_hub.disconnect(ws)


# Serve built Vue 3 SPA from frontend/dist when present (same-origin for WebKitGTK kiosk & LAN phone access).
if (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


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
