import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.auth import verify_lan_pin
from app.services.photo_service import (
    MAX_UPLOAD_BATCH,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_REQUEST_BYTES,
    photo_service,
)
from app.ws_hub import ws_hub

router = APIRouter()


def _check_upload_content_length(request: Request) -> None:
    raw_len = request.headers.get("content-length")
    if raw_len and raw_len.isdigit() and int(raw_len) > MAX_UPLOAD_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail="单次上传请求体积不能超过 32 MB，请分批上传")


class PhotoControlPayload(BaseModel):
    action: Literal["next", "prev", "select"]
    photo_id: str = ""


@router.get("")
async def list_photos():
    return await asyncio.to_thread(photo_service.list_photos)


@router.post("/upload", dependencies=[Depends(verify_lan_pin), Depends(_check_upload_content_length)])
async def upload_photos(files: list[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="请至少选择一张图片")
    if len(files) > MAX_UPLOAD_BATCH:
        for upload in files:
            await upload.close()
        raise HTTPException(status_code=400, detail=f"单次最多上传 {MAX_UPLOAD_BATCH} 张图片")

    uploaded = []
    errors = []
    for upload in files:
        try:
            raw = await upload.read(MAX_UPLOAD_BYTES + 1)
            item = await asyncio.to_thread(photo_service.save_uploaded_photo, raw, upload.filename or "")
            uploaded.append(item)
        except (ValueError, OSError) as exc:
            errors.append(f"{upload.filename or '图片'}: {exc}")
        finally:
            await upload.close()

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
    return {"ok": gallery["count"] == 0, "removed": removed, **gallery}


@router.post("/control", dependencies=[Depends(verify_lan_pin)])
async def control_photo_frame(body: PhotoControlPayload):
    result = await photo_service.control(body.action, body.photo_id)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@router.get("/file/{filename}")
async def get_photo_file(filename: str, w: int | None = Query(default=None, ge=64, le=800)):
    path = photo_service.resolve_photo_path(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="照片不存在")
    if w is not None:
        thumb = await asyncio.to_thread(photo_service.get_thumbnail_bytes, path, w)
        if thumb is not None:
            return Response(
                content=thumb,
                media_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=31536000, immutable"},
            )
    return FileResponse(
        path,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
