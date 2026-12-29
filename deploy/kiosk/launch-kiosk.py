#!/usr/bin/env python3
"""Start the hardware-accelerated kiosk and recover from a stalled renderer."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

HEARTBEAT_TIMEOUT = 35
MAX_KIOSK_LOG_BYTES = 2 * 1024 * 1024
KIOSK = Path(__file__).with_name("thinksmart-kiosk.py")
KIOSK_LOG = Path(os.environ.get("THINKSMART_KIOSK_LOG", "/tmp/kiosk.log"))
_stop_requested = False


def renderer_environment(mode: str, heartbeat: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["THINKSMART_KIOSK_RENDERER"] = mode
    if mode == "gpu":
        # FD506's Mesa 25.2.8 GMEM depth/stencil MSAA sizing can enter an
        # unbounded loop, and WebKit's SkiaGPUWorker Ganesh path triggers
        # a5xx_irq ring-2 GPU faults that knock Sway into GL_CONTEXT_LOST.
        # Keeping GTK4 NGL + WebKit ALWAYS/DMA-BUF on the GPU while painting
        # 2D Skia tiles across 4 A53 CPU threads preserves GPU compositing
        # with zero SkiaGPUWorker GPU faults and ~150+ MB lower Shmem usage.
        env["THINKSMART_KIOSK_HEARTBEAT"] = str(heartbeat)
        env["FD_MESA_DEBUG"] = "sysmem,noubwc"
        env["GSK_RENDERER"] = "ngl"
        env["GDK_DISABLE"] = "vulkan"
        env["WEBKIT_SKIA_ENABLE_CPU_RENDERING"] = "1"
        env["WEBKIT_SKIA_CPU_PAINTING_THREADS"] = "4"
        env.pop("WEBKIT_DISABLE_DMABUF_RENDERER", None)
        env.pop("WEBKIT_DISABLE_COMPOSITING_MODE", None)
    else:
        env.pop("THINKSMART_KIOSK_HEARTBEAT", None)
        env["GSK_RENDERER"] = "cairo"
        env["WEBKIT_DISABLE_DMABUF_RENDERER"] = "1"
        env["WEBKIT_DISABLE_COMPOSITING_MODE"] = "1"
    return env


def stop_process_group(process: subprocess.Popen) -> None:
    """Reap the kiosk and its WebKit subprocesses before starting a fallback."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def _kiosk_log_size(log_path: Path = KIOSK_LOG) -> int:
    try:
        return log_path.stat().st_size
    except OSError:
        return 0


def _compositor_context_lost(since_offset: int, log_path: Path = KIOSK_LOG) -> tuple[bool, int]:
    """Detect wlroots GL_CONTEXT_LOST after a GPU reset so Sway can cleanly respawn."""
    try:
        size = log_path.stat().st_size
        if size < since_offset:
            since_offset = 0
        if size == since_offset:
            return False, since_offset
        with log_path.open("rb") as f:
            f.seek(max(since_offset, size - 65536))
            chunk = f.read()
        return b"GL_CONTEXT_LOST" in chunk, size
    except OSError:
        return False, since_offset


def _trim_kiosk_log_if_needed(log_path: Path = KIOSK_LOG) -> None:
    """Keep /tmp/kiosk.log bounded on 192 MiB tmpfs across weeks of 24/7 uptime."""
    try:
        if log_path.stat().st_size > MAX_KIOSK_LOG_BYTES:
            with log_path.open("r+b") as f:
                f.truncate(0)
    except OSError:
        pass


def _request_sway_restart() -> None:
    try:
        subprocess.run(["swaymsg", "exit"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_kiosk(mode: str, heartbeat: Path, args: list[str]) -> int:
    heartbeat.unlink(missing_ok=True)
    log_offset = _kiosk_log_size()
    print(f"ThinkSmart kiosk: starting {mode} renderer", flush=True)
    process = subprocess.Popen(
        [sys.executable, str(KIOSK), *args],
        env=renderer_environment(mode, heartbeat),
        start_new_session=True,
    )
    last_response = time.monotonic()
    last_stamp = None
    try:
        while process.poll() is None:
            if _stop_requested:
                return 0
            try:
                stamp = heartbeat.stat().st_mtime_ns
            except FileNotFoundError:
                stamp = None
            if stamp != last_stamp and stamp is not None:
                last_stamp = stamp
                last_response = time.monotonic()
            if mode == "gpu":
                lost, log_offset = _compositor_context_lost(log_offset)
                if lost:
                    print("ThinkSmart kiosk: Sway GL_CONTEXT_LOST detected; exiting Sway for clean GPU restart", flush=True)
                    _request_sway_restart()
                    return 0
            _trim_kiosk_log_if_needed()
            if mode == "gpu" and time.monotonic() - last_response > HEARTBEAT_TIMEOUT:
                print(f"ThinkSmart kiosk: {mode} renderer stopped responding", flush=True)
                return 1
            time.sleep(1)
        return process.returncode
    finally:
        stop_process_group(process)


def main() -> int:
    global _stop_requested
    _stop_requested = False
    mode = os.environ.get("THINKSMART_KIOSK_RENDERER", "gpu")
    if mode not in ("gpu", "software"):
        print(f"Invalid kiosk renderer: {mode}", file=sys.stderr)
        return 2

    def _handle_stop(*_args) -> None:
        global _stop_requested
        _stop_requested = True

    # A normal window close ends the launcher; a crash or rendering stall
    # in GPU mode automatically starts the known-good software renderer.
    signal.signal(signal.SIGTERM, _handle_stop)
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    with tempfile.TemporaryDirectory(prefix="thinksmart-kiosk-", dir=runtime) as directory:
        heartbeat = Path(directory) / "frame"
        if mode == "gpu":
            for attempt in range(2):
                result = run_kiosk("gpu", heartbeat, sys.argv[1:])
                if result == 0 or _stop_requested:
                    return 0
                if attempt == 0:
                    print(
                        f"ThinkSmart kiosk: gpu renderer exited ({result}), retrying gpu once in 2s",
                        flush=True,
                    )
                    time.sleep(2)
        while not _stop_requested:
            result = run_kiosk("software", heartbeat, sys.argv[1:])
            if result == 0 or _stop_requested:
                return 0
            print(f"ThinkSmart kiosk: software renderer exited ({result}), restarting in 2s", flush=True)
            time.sleep(2)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
