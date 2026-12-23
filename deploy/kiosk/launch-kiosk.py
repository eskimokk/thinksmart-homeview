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
KIOSK = Path(__file__).with_name("thinksmart-kiosk.py")


def renderer_environment(mode: str, heartbeat: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["THINKSMART_KIOSK_RENDERER"] = mode
    if mode == "gpu":
        # FD506's Mesa 25.2.8 GMEM depth/stencil MSAA sizing can enter an
        # unbounded loop. Sysmem keeps Freedreno GLES and DMA-BUF working
        # without using that allocator. Scope this to the kiosk only.
        env["THINKSMART_KIOSK_HEARTBEAT"] = str(heartbeat)
        env["FD_MESA_DEBUG"] = "sysmem"
        env["GSK_RENDERER"] = "ngl"
        env["GDK_DISABLE"] = "vulkan"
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


def run_kiosk(mode: str, heartbeat: Path, args: list[str]) -> int:
    heartbeat.unlink(missing_ok=True)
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
            try:
                stamp = heartbeat.stat().st_mtime_ns
            except FileNotFoundError:
                stamp = None
            if stamp != last_stamp and stamp is not None:
                last_stamp = stamp
                last_response = time.monotonic()
            if mode == "gpu" and time.monotonic() - last_response > HEARTBEAT_TIMEOUT:
                print(f"ThinkSmart kiosk: {mode} renderer stopped responding", flush=True)
                return 1
            time.sleep(1)
        return process.returncode
    finally:
        stop_process_group(process)


def main() -> int:
    mode = os.environ.get("THINKSMART_KIOSK_RENDERER", "gpu")
    if mode not in ("gpu", "software"):
        print(f"Invalid kiosk renderer: {mode}", file=sys.stderr)
        return 2
    # A normal window close ends the launcher; a crash or rendering stall
    # in GPU mode automatically starts the known-good software renderer.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    with tempfile.TemporaryDirectory(prefix="thinksmart-kiosk-", dir=runtime) as directory:
        heartbeat = Path(directory) / "frame"
        result = run_kiosk(mode, heartbeat, sys.argv[1:])
        if mode == "gpu" and result != 0:
            while True:
                result = run_kiosk("software", heartbeat, sys.argv[1:])
                if result == 0:
                    return 0
                print(f"ThinkSmart kiosk: software renderer exited ({result}), restarting in 2s", flush=True)
                time.sleep(2)
        return result


if __name__ == "__main__":
    raise SystemExit(main())
