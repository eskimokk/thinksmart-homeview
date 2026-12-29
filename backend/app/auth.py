from fastapi import HTTPException, Request

from app.config import config_store


def is_loopback_host(host: str | None) -> bool:
    return (host or "") in ("127.0.0.1", "::1", "localhost")


def is_loopback_request(request: Request) -> bool:
    return is_loopback_host(request.client.host if request.client else "")


def verify_lan_pin(request: Request) -> None:
    """Optional PIN protection for mutating requests coming from non-loopback LAN clients."""
    pin = config_store.config.server.lan_pin.strip()
    if not pin or is_loopback_request(request):
        return
    if request.headers.get("X-ThinkSmart-Pin", "") != pin:
        raise HTTPException(status_code=403, detail="Invalid or missing X-ThinkSmart-Pin")
