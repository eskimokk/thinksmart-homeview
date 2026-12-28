from __future__ import annotations

import asyncio
from collections import OrderedDict
import hashlib
import io
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.config import config_store
from app.services.hardware import hardware_service
from app.ws_hub import ws_hub

try:
    from PIL import Image, ImageOps

    HAS_PIL = True
except Exception:
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    HAS_PIL = False

logger = logging.getLogger("thinksmart.photos")

PHOTO_DIR = Path(__file__).resolve().parent.parent.parent / "photos"
ALLOWED_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
MAX_PHOTOS = 200
MAX_UPLOAD_BATCH = 40
MAX_TOTAL_BYTES = 150 * 1024 * 1024  # 150 MB cap to protect 8 GB eMMC
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB per raw photo
MAX_DIMENSION = 1600  # Crisp on 1280x800 while keeping ~150-250 KB/photo
MAX_DECODE_PIXELS = 40_000_000
MAX_THUMB_CACHE_ENTRIES = 128


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".photo-", delete=False) as f:
            tmp = Path(f.name)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _process_image_bytes(raw: bytes) -> tuple[bytes, str]:
    """EXIF-transpose and resize uploaded image to protect eMMC space and 2 GB RAM."""
    if not raw:
        raise ValueError("图片文件为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("单张图片不能超过 20 MB")

    if not HAS_PIL or Image is None or ImageOps is None:
        raise ValueError("图片处理组件 Pillow 未安装")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in ("JPEG", "PNG", "WEBP"):
                raise ValueError("仅支持 JPG / PNG / WebP 图片格式")
            if img.format == "JPEG":
                img.draft("RGB", (MAX_DIMENSION, MAX_DIMENSION))
            if img.width * img.height > MAX_DECODE_PIXELS:
                raise ValueError("图片像素过大，请先缩小图片")
            img = ImageOps.exif_transpose(img)
            if img.mode == "P":
                img = img.convert("RGBA" if "transparency" in img.info else "RGB")
            img.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)
            if img.mode in ("RGBA", "LA") or "transparency" in img.info:
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (17, 17, 19))
                bg.paste(rgba, mask=rgba.getchannel("A"))
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")

            out = io.BytesIO()
            img.save(out, format="JPEG", quality=85, optimize=True, progressive=True)
            return out.getvalue(), ".jpg"
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"无法解析图片文件：{exc}") from exc


class PhotoService:
    """Manages local standby photo frame gallery on disk (backend/photos/)."""

    def __init__(self, photo_dir: Path | None = None) -> None:
        self._photo_dir = photo_dir
        self._lock = threading.RLock()
        self._thumb_cache: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()

    @property
    def photo_dir(self) -> Path:
        return self._photo_dir or PHOTO_DIR

    def _iter_photo_files(self) -> list[Path]:
        root = self.photo_dir
        if not root.exists():
            return []
        files: list[Path] = []
        for entry in root.iterdir():
            if entry.is_file() and not entry.is_symlink() and not entry.name.startswith(".") and entry.suffix.lower() in ALLOWED_EXTS:
                files.append(entry)
        return files

    def list_photos(self) -> dict[str, Any]:
        with self._lock:
            return self._list_photos()

    @staticmethod
    def _photo_metadata(path: Path, st: os.stat_result) -> dict[str, Any]:
        return {
            "id": path.name,
            "filename": path.name,
            "url": f"/api/photos/file/{quote(path.name)}?v={st.st_mtime_ns}",
            "size_bytes": st.st_size,
            "mtime": int(st.st_mtime),
        }

    def _list_photos(self) -> dict[str, Any]:
        files = self._iter_photo_files()
        items: list[dict[str, Any]] = []
        total_bytes = 0
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            total_bytes += st.st_size
            items.append(self._photo_metadata(p, st))
        items.sort(key=lambda item: (item["mtime"], item["filename"]), reverse=True)
        return {
            "photos": items,
            "count": len(items),
            "total_bytes": total_bytes,
            "max_photos": MAX_PHOTOS,
            "max_total_bytes": MAX_TOTAL_BYTES,
        }

    def save_uploaded_photo(self, raw: bytes, original_name: str = "") -> dict[str, Any]:
        with self._lock:
            return self._save_uploaded_photo(raw, original_name)

    def _save_uploaded_photo(self, raw: bytes, original_name: str) -> dict[str, Any]:
        current = self._list_photos()
        processed, ext = _process_image_bytes(raw)
        digest = hashlib.sha256(processed).hexdigest()[:12]
        # Avoid storing exact duplicates
        for existing in current["photos"]:
            if existing["filename"].endswith(f"_{digest}{ext}"):
                return existing

        if current["count"] >= MAX_PHOTOS:
            raise ValueError(f"相册数量已达上限（{MAX_PHOTOS} 张），请先删除部分旧照片")
        if current["total_bytes"] + len(processed) > MAX_TOTAL_BYTES:
            raise ValueError("相册总空间已达 150 MB 上限，请先清理部分照片")

        ts_ms = int(time.time() * 1000)
        filename = f"photo_{ts_ms}_{digest}{ext}"
        target = self.photo_dir / filename
        _atomic_write_bytes(target, processed)
        logger.info("Saved standby photo %s (%d bytes, src=%s)", filename, len(processed), original_name or "upload")
        return self._photo_metadata(target, target.stat())

    def resolve_photo_path(self, filename: str) -> Path | None:
        if not SAFE_FILENAME_RE.match(filename):
            return None
        root = self.photo_dir.resolve()
        candidate = (root / filename).resolve()
        if root not in candidate.parents or not candidate.is_file():
            return None
        if candidate.suffix.lower() not in ALLOWED_EXTS:
            return None
        return candidate

    def get_thumbnail_bytes(self, path: Path, width: int) -> bytes | None:
        """Render and cache a lightweight JPEG thumbnail in RAM for settings grid cards."""
        if not HAS_PIL or Image is None:
            return None
        try:
            st = path.stat()
        except OSError:
            return None
        key = (path.name, st.st_mtime_ns, width)
        with self._lock:
            cached = self._thumb_cache.get(key)
            if cached is not None:
                self._thumb_cache.move_to_end(key)
                return cached
        try:
            with Image.open(path) as img:
                img.thumbnail((width, width), Image.Resampling.LANCZOS)
                if img.mode != "RGB":
                    img = img.convert("RGB")
                out = io.BytesIO()
                img.save(out, format="JPEG", quality=78, optimize=True)
                payload = out.getvalue()
        except Exception as exc:
            logger.warning("Failed to build thumbnail for %s: %s", path.name, exc)
            return None
        with self._lock:
            self._thumb_cache[key] = payload
            self._thumb_cache.move_to_end(key)
            while len(self._thumb_cache) > MAX_THUMB_CACHE_ENTRIES:
                self._thumb_cache.popitem(last=False)
        return payload

    def delete_photo(self, photo_id: str) -> bool:
        with self._lock:
            target = self.resolve_photo_path(photo_id)
            if target is None:
                return False
            target.unlink(missing_ok=True)
            for k in [k for k in self._thumb_cache if k[0] == photo_id]:
                self._thumb_cache.pop(k, None)
            return True

    def clear_all(self) -> int:
        with self._lock:
            removed = 0
            for p in self._iter_photo_files():
                try:
                    p.unlink()
                    removed += 1
                except OSError:
                    continue
            self._thumb_cache.clear()
            return removed

    async def control(self, action: str, photo_id: str = "") -> dict[str, Any]:
        gallery = await asyncio.to_thread(self.list_photos)
        if action == "select":
            if not any(photo["id"] == photo_id for photo in gallery["photos"]):
                return {"ok": False, "error": "照片不存在"}
        elif action in ("next", "prev"):
            if gallery["count"] < 2:
                return {"ok": False, "error": "相册中需要至少两张照片才能切换"}
        else:
            return {"ok": False, "error": "不支持的相框操作"}
        if config_store.config.ui.standby_mode != "photo_frame":
            await config_store.patch({"ui": {"standby_mode": "photo_frame"}})
        screen = await hardware_service.wake_screen()
        payload = {"action": action, "photo_id": photo_id}
        await ws_hub.broadcast("photo_control", payload)
        if screen.get("error"):
            return {"ok": False, "error": "照片已切换，但屏幕亮屏失败"}
        return {"ok": True, **payload}


photo_service = PhotoService()
