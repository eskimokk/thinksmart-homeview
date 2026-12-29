import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
from typing import Any

DEBUG_LOG_DIR = Path(__file__).resolve().parent.parent.parent / "logs"
DEBUG_LOG_PATH = DEBUG_LOG_DIR / "debug.log"
MAX_DEBUG_LOG_BYTES = 2 * 1024 * 1024  # 2 MiB per file, max 2 files = 4 MiB ceiling on eMMC
DEBUG_LOG_BACKUP_COUNT = 1

_lock = threading.Lock()
_handler: RotatingFileHandler | None = None
_enabled = False
_TARGET_LOGGERS = ("thinksmart", "uvicorn.error")


def apply_debug_log_setting(enabled: bool) -> dict[str, Any]:
    """Attach or detach the bounded eMMC rotating file logger. Default is False (RAM/tmpfs only)."""
    global _handler, _enabled
    want = bool(enabled)
    with _lock:
        if want == _enabled and (not want or _handler is not None):
            return _status_unlocked()
        if want:
            DEBUG_LOG_DIR.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                DEBUG_LOG_PATH,
                maxBytes=MAX_DEBUG_LOG_BYTES,
                backupCount=DEBUG_LOG_BACKUP_COUNT,
                encoding="utf-8",
            )
            handler.setLevel(logging.DEBUG)
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
            )
            for name in _TARGET_LOGGERS:
                lg = logging.getLogger(name)
                if lg.level == logging.NOTSET or lg.level > logging.INFO:
                    lg.setLevel(logging.INFO)
                lg.addHandler(handler)
            _handler = handler
            _enabled = True
            logging.getLogger("thinksmart.debug_log").info(
                "eMMC debug file logging enabled -> %s (max %d MiB)",
                DEBUG_LOG_PATH,
                (MAX_DEBUG_LOG_BYTES * (DEBUG_LOG_BACKUP_COUNT + 1)) // (1024 * 1024),
            )
        else:
            if _handler is not None:
                for name in _TARGET_LOGGERS:
                    logging.getLogger(name).removeHandler(_handler)
                try:
                    _handler.flush()
                    _handler.close()
                except Exception:
                    pass
                _handler = None
            _enabled = False
        return _status_unlocked()


def _status_unlocked() -> dict[str, Any]:
    total_size = 0
    exists = False
    for path in (DEBUG_LOG_PATH, Path(f"{DEBUG_LOG_PATH}.1")):
        if path.exists():
            exists = True
            try:
                total_size += path.stat().st_size
            except OSError:
                pass
    return {
        "enabled": _enabled,
        "path": str(DEBUG_LOG_PATH),
        "exists": exists,
        "size_bytes": total_size,
        "max_bytes": MAX_DEBUG_LOG_BYTES * (DEBUG_LOG_BACKUP_COUNT + 1),
    }


def get_debug_log_status() -> dict[str, Any]:
    with _lock:
        return _status_unlocked()


def clear_debug_log() -> dict[str, Any]:
    with _lock:
        was_enabled = _enabled
        if _handler is not None:
            for name in _TARGET_LOGGERS:
                logging.getLogger(name).removeHandler(_handler)
            try:
                _handler.flush()
                _handler.close()
            except Exception:
                pass
            globals()["_handler"] = None
            globals()["_enabled"] = False
        for path in (DEBUG_LOG_PATH, Path(f"{DEBUG_LOG_PATH}.1")):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    if was_enabled:
        return apply_debug_log_setting(True)
    return get_debug_log_status()
