from fastapi import APIRouter, Body, Depends, File, UploadFile
from pydantic import BaseModel

from app.routers.system import verify_lan_pin
from app.services.tts_service import tts_service
from app.services.voice_agent import voice_agent
from app.services.voice_listener import voice_listener

router = APIRouter()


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
    """Test or trigger voice intent execution directly via text (same path as ASR output)."""
    res = await voice_agent.handle_text_command(text)
    await tts_service.speak_text(str(res.get("reply", "")))
    return res


@router.post("/wake-ack/regenerate", dependencies=[Depends(verify_lan_pin)])
async def regenerate_wake_ack(body: WakeAckPayload):
    """Regenerates fixed backend/assets/wake_ack.wav using Aliyun Bailian qwen3-tts-flash and plays preview."""
    try:
        return await tts_service.regenerate_ack("wake", text=body.text, voice=body.voice)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.post("/asr-ack/regenerate", dependencies=[Depends(verify_lan_pin)])
async def regenerate_asr_ack(body: WakeAckPayload):
    """Regenerates fixed backend/assets/asr_ack.wav using Aliyun Bailian qwen3-tts-flash and plays preview."""
    try:
        return await tts_service.regenerate_ack("asr", text=body.text, voice=body.voice)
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
    return await voice_listener.handle_uploaded_wav(await file.read())
