import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.routers.system import verify_lan_pin
from app.services.photo_service import photo_service
from app.ws_hub import ws_hub

router = APIRouter()


class PhotoControlPayload(BaseModel):
    action: Literal["next", "prev", "select"]
    photo_id: str = ""


@router.get("")
async def list_photos():
    return await asyncio.to_thread(photo_service.list_photos)


@router.post("/upload", dependencies=[Depends(verify_lan_pin)])
async def upload_photos(files: list[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="请至少选择一张图片")

    uploaded = []
    errors = []
    for upload in files:
        raw = await upload.read()
        try:
            item = await asyncio.to_thread(photo_service.save_uploaded_photo, raw, upload.filename or "")
            uploaded.append(item)
        except ValueError as exc:
            errors.append(f"{upload.filename or '图片'}: {exc}")

    gallery = await asyncio.to_thread(photo_service.list_photos)
    if uploaded:
        await ws_hub.broadcast("photos", gallery)
    if not uploaded and errors:
        raise HTTPException(status_code=400, detail="；".join(errors))
    return {"ok": True, "uploaded": uploaded, "errors": errors, **gallery}


@router.delete("/{photo_id}", dependencies=[Depends(verify_lan_pin)])
async def delete_photo(photo_id: str):
    deleted = await asyncio.to_thread(photo_service.delete_photo, photo_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="照片不存在")
    gallery = await asyncio.to_thread(photo_service.list_photos)
    await ws_hub.broadcast("photos", gallery)
    return {"ok": True, **gallery}


@router.delete("", dependencies=[Depends(verify_lan_pin)])
async def clear_photos():
    removed = await asyncio.to_thread(photo_service.clear_all)
    gallery = await asyncio.to_thread(photo_service.list_photos)
    await ws_hub.broadcast("photos", gallery)
    return {"ok": True, "removed": removed, **gallery}


@router.post("/control", dependencies=[Depends(verify_lan_pin)])
async def control_photo_frame(body: PhotoControlPayload):
    payload = {"action": body.action, "photo_id": body.photo_id}
    await ws_hub.broadcast("photo_control", payload)
    return {"ok": True, **payload}


@router.get("/file/{filename}")
async def get_photo_file(filename: str):
    path = photo_service.resolve_photo_path(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="照片不存在")
    return FileResponse(
        path,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
