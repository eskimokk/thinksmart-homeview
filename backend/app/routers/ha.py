from fastapi import APIRouter
from pydantic import BaseModel

from app.services.ha_client import ha_client

router = APIRouter()


class ServiceCallPayload(BaseModel):
    domain: str
    service: str
    entity_id: str


@router.get("/status")
async def ha_status():
    return {
        "enabled": ha_client.is_configured(),
        "entities": await ha_client.get_entities(),
    }


@router.post("/call")
async def ha_call(body: ServiceCallPayload):
    return await ha_client.call_service(body.domain, body.service, body.entity_id)
