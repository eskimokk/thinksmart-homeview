import re
from typing import Any
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError

from app.config import AppConfig, config_store, mask_config_secrets
from app.services.hardware import hardware_service
from app.ws_hub import is_loopback_host

router = APIRouter()
_BT_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")


def _validate_bt_mac(mac: str) -> str:
    cleaned = mac.strip()
    if not _BT_MAC_RE.match(cleaned):
        raise HTTPException(status_code=422, detail="无效的蓝牙 MAC 地址格式")
    return cleaned


def _is_loopback(request: Request) -> bool:
    return is_loopback_host(request.client.host if request.client else "")


def verify_lan_pin(request: Request) -> None:
    """Optional PIN protection for mutating requests coming from non-loopback LAN clients."""
    pin = config_store.config.server.lan_pin.strip()
    if not pin or _is_loopback(request):
        return
    if request.headers.get("X-ThinkSmart-Pin", "") != pin:
        raise HTTPException(status_code=403, detail="Invalid or missing X-ThinkSmart-Pin")


class WifiConnectPayload(BaseModel):
    ssid: str
    password: str = ""
    hidden: bool = False


class AudioOutputPayload(BaseModel):
    sink_id: str
    sink_name: str = ""
    mpv_device: str = ""


@router.get("/config")
async def get_config(request: Request):
    data = config_store.config.model_dump()
    pin = config_store.config.server.lan_pin.strip()
    if pin and not _is_loopback(request) and request.headers.get("X-ThinkSmart-Pin", "") != pin:
        return mask_config_secrets(data)
    return data


@router.put("/config", dependencies=[Depends(verify_lan_pin)])
async def update_config(updated: AppConfig):
    saved = await config_store.update(updated)
    return saved.model_dump()


@router.patch("/config", dependencies=[Depends(verify_lan_pin)])
async def patch_config(partial: dict[str, Any] = Body(...)):
    try:
        saved = await config_store.patch(partial)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=exc.errors(include_context=False, include_input=False),
        ) from exc
    return saved.model_dump()


@router.get("/info")
async def system_info():
    return hardware_service.get_system_info()


@router.post("/brightness", dependencies=[Depends(verify_lan_pin)])
async def set_brightness(percent: int = Body(..., embed=True), preview: bool = Body(default=False)):
    return await hardware_service.set_brightness_async(percent, preview=preview)


class VolumeStepPayload(BaseModel):
    delta: int = 0
    toggle_mute: bool = False


@router.post("/volume", dependencies=[Depends(verify_lan_pin)])
async def set_volume(percent: int = Body(..., embed=True)):
    return await hardware_service.set_volume_async(percent)


@router.post("/volume/step", dependencies=[Depends(verify_lan_pin)])
async def step_volume(
    delta: int | None = None,
    toggle_mute: bool | None = None,
    body: VolumeStepPayload | None = Body(default=None),
):
    final_delta = delta if delta is not None else (body.delta if body else 0)
    final_toggle = toggle_mute if toggle_mute is not None else (body.toggle_mute if body else False)
    return await hardware_service.step_volume_async(delta=final_delta, toggle_mute=final_toggle)


@router.post("/screen/sleep", dependencies=[Depends(verify_lan_pin)])
async def sleep_screen():
    return await hardware_service.sleep_screen()


@router.post("/screen/wake", dependencies=[Depends(verify_lan_pin)])
async def wake_screen():
    return await hardware_service.wake_screen()


@router.post("/screen/activity", dependencies=[Depends(verify_lan_pin)])
async def screen_activity(request: Request):
    if _is_loopback(request):
        hardware_service.note_activity()
    return {"ok": True}


@router.get("/wifi")
async def list_wifi(rescan: bool = False):
    try:
        return {"networks": await hardware_service.list_wifi_async(rescan=rescan)}
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/wifi/connect", dependencies=[Depends(verify_lan_pin)])
async def connect_wifi(body: WifiConnectPayload):
    return await hardware_service.connect_wifi_async(body.ssid, body.password, hidden=body.hidden)


@router.get("/bluetooth/devices")
async def list_bluetooth_devices():
    return {"devices": await hardware_service.list_bluetooth_devices_async()}


@router.post("/bluetooth/scan", dependencies=[Depends(verify_lan_pin)])
async def scan_bluetooth():
    return {"devices": await hardware_service.scan_bluetooth(duration=5)}


@router.post("/bluetooth/connect", dependencies=[Depends(verify_lan_pin)])
async def connect_bluetooth(mac: str = Body(..., embed=True)):
    return await hardware_service.connect_bluetooth(_validate_bt_mac(mac))


@router.post("/bluetooth/disconnect", dependencies=[Depends(verify_lan_pin)])
async def disconnect_bluetooth(mac: str = Body(..., embed=True)):
    return await hardware_service.disconnect_bluetooth(_validate_bt_mac(mac))


@router.get("/audio/sinks")
async def list_audio_sinks():
    return {"sinks": await hardware_service.list_audio_sinks_async()}


@router.post("/audio/output", dependencies=[Depends(verify_lan_pin)])
async def set_audio_output(body: AudioOutputPayload):
    return await hardware_service.set_default_sink_async(body.sink_id, body.sink_name, body.mpv_device)


@router.post("/halt", dependencies=[Depends(verify_lan_pin)])
async def safe_halt():
    return await hardware_service.safe_halt()


@router.post("/reboot", dependencies=[Depends(verify_lan_pin)])
async def reboot():
    return await hardware_service.reboot()
