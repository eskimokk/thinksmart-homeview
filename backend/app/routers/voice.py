from fastapi import APIRouter, Body, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.routers.system import verify_lan_pin
from app.services.voice_agent import voice_agent
from app.services.voice_listener import voice_listener

router = APIRouter()
MAX_VOICE_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB cap to protect 2 GB RAM


class WakeAckPayload(BaseModel):
    text: str | None = None
    voice: str | None = None


@router.get("/status")
async def voice_status():
    return voice_listener.get_status()


@router.get("/tools")
async def list_voice_tools():
    return {"tools": voice_agent.get_tool_schemas()}


@router.get("/capabilities")
async def list_voice_capabilities():
    """Returns the live voice interaction metadata loaded from backend/voice_capabilities.yaml."""
    return voice_agent.list_capabilities()


@router.post("/command", dependencies=[Depends(verify_lan_pin)])
async def run_text_command(text: str = Body(..., embed=True)):
    """Test or trigger voice intent execution directly via text (unified duck + barge-in lifecycle)."""
    return await voice_listener.handle_text_command(text)


@router.post("/wake-ack/regenerate", dependencies=[Depends(verify_lan_pin)])
async def regenerate_wake_ack(body: WakeAckPayload):
    """Regenerates fixed backend/assets/wake_ack.wav using Aliyun Bailian qwen3-tts-flash and plays preview."""
    try:
        return await voice_listener.regenerate_ack("wake", body.text, body.voice)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.post("/asr-ack/regenerate", dependencies=[Depends(verify_lan_pin)])
async def regenerate_asr_ack(body: WakeAckPayload):
    """Regenerates fixed backend/assets/asr_ack.wav using Aliyun Bailian qwen3-tts-flash and plays preview."""
    try:
        return await voice_listener.regenerate_ack("asr", body.text, body.voice)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.post("/listen/start", dependencies=[Depends(verify_lan_pin)])
async def start_local_listen():
    """Capture audio directly from the host microphone with VAD auto-stop, transcribe, and execute."""
    return await voice_listener.start_local_listen()


@router.post("/listen/stop", dependencies=[Depends(verify_lan_pin)])
async def stop_local_listen():
    return await voice_listener.stop_listening()


@router.post("/audio", dependencies=[Depends(verify_lan_pin)])
async def upload_voice_audio(file: UploadFile = File(...)):
    """Accept 16kHz WAV audio recorded by the browser/phone microphone, transcribe, and execute."""
    try:
        raw = await file.read(MAX_VOICE_UPLOAD_BYTES + 1)
    finally:
        await file.close()
    if len(raw) > MAX_VOICE_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="音频文件过大（最大 10 MB）")
    return await voice_listener.handle_uploaded_wav(raw)
