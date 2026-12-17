from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel

from app.config import AppConfig, config_store
from app.services.hardware import hardware_service
from app.services.mpv_player import mpv_player
from app.services.voice_listener import voice_listener
from app.ws_hub import ws_hub

router = APIRouter()


def _is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost")


def verify_lan_pin(request: Request) -> None:
    """Optional PIN protection for mutating requests coming from non-loopback LAN clients."""
    pin = config_store.config.server.lan_pin.strip()
    if not pin or _is_loopback(request):
        return
    if request.headers.get("X-ThinkSmart-Pin", "") != pin:
        raise HTTPException(status_code=403, detail="Invalid or missing X-ThinkSmart-Pin")


def _mask_secrets(data: dict) -> dict:
    masked = {**data}
    masked["server"] = {**data["server"], "lan_pin": ""}
    masked["home_assistant"] = {**data["home_assistant"], "token": ""}
    masked["voice"] = {**data["voice"], "dashscope_api_key": "", "llm_api_key": ""}
    return masked


def _kws_signature(cfg: AppConfig) -> tuple:
    vc = cfg.voice
    return (vc.enabled, vc.kws_enabled, vc.wake_word, vc.wake_word_pinyin, vc.kws_threshold, vc.kws_model_dir)


class WifiConnectPayload(BaseModel):
    ssid: str
    password: str


class AudioOutputPayload(BaseModel):
    sink_id: str
    sink_name: str = ""
    mpv_device: str = ""


@router.get("/config")
async def get_config(request: Request):
    data = config_store.config.model_dump()
    pin = config_store.config.server.lan_pin.strip()
    if pin and not _is_loopback(request) and request.headers.get("X-ThinkSmart-Pin", "") != pin:
        return _mask_secrets(data)
    return data


@router.put("/config", dependencies=[Depends(verify_lan_pin)])
async def update_config(updated: AppConfig):
    prev_kws = _kws_signature(config_store.config)
    saved = config_store.save(updated)
    data = saved.model_dump()
    await ws_hub.broadcast("config", data)
    if _kws_signature(saved) != prev_kws:
        await voice_listener.restart_kws_daemon()
    return data


@router.get("/info")
async def system_info():
    return hardware_service.get_system_info()


@router.post("/brightness", dependencies=[Depends(verify_lan_pin)])
async def set_brightness(percent: int = Body(..., embed=True)):
    res = hardware_service.set_brightness(percent)
    await ws_hub.broadcast("screen", {"screen_on": res["screen_on"], "brightness": res["brightness"]})
    return res


@router.post("/volume", dependencies=[Depends(verify_lan_pin)])
async def set_volume(percent: int = Body(..., embed=True)):
    return await hardware_service.set_volume_async(percent)


@router.post("/screen/sleep", dependencies=[Depends(verify_lan_pin)])
async def sleep_screen():
    return await hardware_service.sleep_screen()


@router.post("/screen/wake", dependencies=[Depends(verify_lan_pin)])
async def wake_screen():
    return await hardware_service.wake_screen()


@router.get("/wifi")
async def list_wifi():
    return {"networks": await hardware_service.list_wifi_async()}


@router.post("/wifi/connect", dependencies=[Depends(verify_lan_pin)])
async def connect_wifi(body: WifiConnectPayload):
    return await hardware_service.connect_wifi_async(body.ssid, body.password)


@router.get("/bluetooth/devices")
async def list_bluetooth_devices():
    return {"devices": await hardware_service.list_bluetooth_devices_async()}


@router.post("/bluetooth/scan", dependencies=[Depends(verify_lan_pin)])
async def scan_bluetooth():
    return {"devices": await hardware_service.scan_bluetooth(duration=5)}


@router.post("/bluetooth/connect", dependencies=[Depends(verify_lan_pin)])
async def connect_bluetooth(mac: str = Body(..., embed=True)):
    res = await hardware_service.connect_bluetooth(mac)
    if res.get("ok") and res.get("mpv_device"):
        await mpv_player.set_audio_device(str(res["mpv_device"]))
    return res


@router.post("/bluetooth/disconnect", dependencies=[Depends(verify_lan_pin)])
async def disconnect_bluetooth(mac: str = Body(..., embed=True)):
    res = await hardware_service.disconnect_bluetooth(mac)
    if res.get("ok"):
        await mpv_player.set_audio_device("pipewire/thinksmart_aec_sink")
    return res


@router.get("/audio/sinks")
async def list_audio_sinks():
    return {"sinks": await hardware_service.list_audio_sinks_async()}


@router.post("/audio/output", dependencies=[Depends(verify_lan_pin)])
async def set_audio_output(body: AudioOutputPayload):
    res = await hardware_service.set_default_sink_async(body.sink_id, body.sink_name)
    device = body.mpv_device or res.get("mpv_device")
    if device:
        await mpv_player.set_audio_device(str(device))
    return res


@router.post("/halt", dependencies=[Depends(verify_lan_pin)])
async def safe_halt():
    return hardware_service.safe_halt()


@router.post("/reboot", dependencies=[Depends(verify_lan_pin)])
async def reboot():
    return hardware_service.reboot()
