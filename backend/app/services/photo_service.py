from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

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
MAX_TOTAL_BYTES = 150 * 1024 * 1024  # 150 MB cap to protect 8 GB eMMC
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB per raw photo
MAX_DIMENSION = 1600  # Crisp on 1280x800 while keeping ~150-250 KB/photo


def _detect_raw_ext(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _process_image_bytes(raw: bytes) -> tuple[bytes, str]:
    """EXIF-transpose and resize uploaded image to protect eMMC space and 2 GB RAM."""
    if not raw:
        raise ValueError("图片文件为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("单张图片不能超过 20 MB")

    if HAS_PIL and Image is not None and ImageOps is not None:
        try:
            with Image.open(io.BytesIO(raw)) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode not in ("RGB", "L"):
                    if img.mode in ("RGBA", "LA") or "transparency" in img.info:
                        rgba = img.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (17, 17, 19))
                        bg.paste(rgba, mask=rgba.split()[-1])
                        img = bg
                    else:
                        img = img.convert("RGB")
                elif img.mode == "L":
                    img = img.convert("RGB")

                w, h = img.size
                if max(w, h) > MAX_DIMENSION:
                    img.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)

                out = io.BytesIO()
                img.save(out, format="JPEG", quality=85, optimize=True, progressive=True)
                return out.getvalue(), ".jpg"
        except Exception as exc:
            raise ValueError(f"无法解析图片文件：{exc}") from exc

    ext = _detect_raw_ext(raw)
    if not ext:
        raise ValueError("仅支持 JPG / PNG / WebP 图片格式")
    return raw, ext


class PhotoService:
    """Manages local standby photo frame gallery on disk (backend/photos/)."""

    def __init__(self, photo_dir: Path | None = None) -> None:
        self._photo_dir = photo_dir

    @property
    def photo_dir(self) -> Path:
        return self._photo_dir or PHOTO_DIR

    def _iter_photo_files(self) -> list[Path]:
        root = self.photo_dir
        if not root.exists():
            return []
        files: list[Path] = []
        for entry in root.iterdir():
            if entry.is_file() and not entry.name.startswith(".") and entry.suffix.lower() in ALLOWED_EXTS:
                files.append(entry)
        files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
        return files

    def list_photos(self) -> dict[str, Any]:
        files = self._iter_photo_files()
        items: list[dict[str, Any]] = []
        total_bytes = 0
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            total_bytes += st.st_size
            items.append(
                {
                    "id": p.name,
                    "filename": p.name,
                    "url": f"/api/photos/file/{p.name}",
                    "size_bytes": st.st_size,
                    "mtime": int(st.st_mtime),
                }
            )
        return {
            "photos": items,
            "count": len(items),
            "total_bytes": total_bytes,
            "max_photos": MAX_PHOTOS,
            "max_total_bytes": MAX_TOTAL_BYTES,
        }

    def save_uploaded_photo(self, raw: bytes, original_name: str = "") -> dict[str, Any]:
        current = self.list_photos()
        if current["count"] >= MAX_PHOTOS:
            raise ValueError(f"相册数量已达上限（{MAX_PHOTOS} 张），请先删除部分旧照片")

        processed, ext = _process_image_bytes(raw)
        if current["total_bytes"] + len(processed) > MAX_TOTAL_BYTES:
            raise ValueError("相册总空间已达 150 MB 上限，请先清理部分照片")

        digest = hashlib.sha256(processed).hexdigest()[:12]
        # Avoid storing exact duplicates
        for existing in current["photos"]:
            if digest in existing["filename"]:
                return existing

        ts_ms = int(time.time() * 1000)
        filename = f"photo_{ts_ms}_{digest}{ext}"
        target = self.photo_dir / filename
        _atomic_write_bytes(target, processed)
        logger.info("Saved standby photo %s (%d bytes, src=%s)", filename, len(processed), original_name or "upload")
        st = target.stat()
        return {
            "id": filename,
            "filename": filename,
            "url": f"/api/photos/file/{filename}",
            "size_bytes": st.st_size,
            "mtime": int(st.st_mtime),
        }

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

    def delete_photo(self, photo_id: str) -> bool:
        target = self.resolve_photo_path(photo_id)
        if target is None:
            return False
        target.unlink(missing_ok=True)
        return True

    def clear_all(self) -> int:
        removed = 0
        for p in self._iter_photo_files():
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
        return removed


photo_service = PhotoService()
