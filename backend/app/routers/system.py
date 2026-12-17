from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.config import AppConfig, config_store
from app.services.hardware import hardware_service
from app.services.mpv_player import mpv_player
from app.services.voice_listener import voice_listener
from app.ws_hub import ws_hub

router = APIRouter()


def verify_lan_pin(request: Request) -> None:
    """Optional PIN protection for mutating requests coming from non-loopback LAN clients."""
    pin = config_store.config.server.lan_pin.strip()
    if not pin:
        return
    client_host = request.client.host if request.client else ""
    if client_host in ("127.0.0.1", "::1", "localhost"):
        return
    provided = request.headers.get("X-ThinkSmart-Pin", "")
    if provided != pin:
        raise HTTPException(status_code=403, detail="Invalid or missing X-ThinkSmart-Pin")


class PercentPayload(BaseModel):
    percent: int


class WifiConnectPayload(BaseModel):
    ssid: str
    password: str


class BluetoothMacPayload(BaseModel):
    mac: str


class AudioOutputPayload(BaseModel):
    sink_id: str
    sink_name: str = ""
    mpv_device: str = ""


@router.get("/config")
async def get_config():
    return config_store.config.model_dump()


@router.put("/config", dependencies=[Depends(verify_lan_pin)])
async def update_config(updated: AppConfig):
    saved = config_store.save(updated)
    data = saved.model_dump()
    await ws_hub.broadcast("config", data)
    await voice_listener.restart_kws_daemon()
    return data


@router.get("/info")
async def system_info():
    return hardware_service.get_system_info()


@router.post("/brightness")
async def set_brightness(body: PercentPayload):
    res = hardware_service.set_brightness(body.percent)
    await ws_hub.broadcast("screen", {"screen_on": res["screen_on"], "brightness": res["brightness"]})
    return res


@router.post("/volume")
async def set_volume(body: PercentPayload):
    return hardware_service.set_volume(body.percent)


@router.post("/screen/sleep")
async def sleep_screen():
    return await hardware_service.sleep_screen()


@router.post("/screen/wake")
async def wake_screen():
    return await hardware_service.wake_screen()


@router.get("/wifi")
async def list_wifi():
    return {"networks": hardware_service.list_wifi()}


@router.post("/wifi/connect", dependencies=[Depends(verify_lan_pin)])
async def connect_wifi(body: WifiConnectPayload):
    return hardware_service.connect_wifi(body.ssid, body.password)


@router.get("/bluetooth/devices")
async def list_bluetooth_devices():
    return {"devices": hardware_service.list_bluetooth_devices()}


@router.post("/bluetooth/scan")
async def scan_bluetooth():
    devices = await hardware_service.scan_bluetooth(duration=5)
    return {"devices": devices}


@router.post("/bluetooth/connect")
async def connect_bluetooth(body: BluetoothMacPayload):
    res = await hardware_service.connect_bluetooth(body.mac)
    if res.get("ok") and res.get("mpv_device"):
        await mpv_player.set_audio_device(str(res["mpv_device"]))
    return res


@router.post("/bluetooth/disconnect")
async def disconnect_bluetooth(body: BluetoothMacPayload):
    res = await hardware_service.disconnect_bluetooth(body.mac)
    if res.get("ok"):
        await mpv_player.set_audio_device("pipewire/thinksmart_aec_sink")
    return res


@router.get("/audio/sinks")
async def list_audio_sinks():
    return {"sinks": hardware_service.list_audio_sinks()}


@router.post("/audio/output")
async def set_audio_output(body: AudioOutputPayload):
    res = hardware_service.set_default_sink(body.sink_id, body.sink_name)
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
