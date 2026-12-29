#!/usr/bin/env python3
"""Minimal Wayland fullscreen kiosk launcher for ThinkSmart View (GTK 4 + WebKitGTK 6.0).

Features tailored for 2 GB RAM / 1280x800 touch kiosk on Ubuntu 24.04 ARM64:
  - Zero browser chrome, borderless fullscreen under Sway
  - Instant dark (#111113) background & boot splash (no blinding white flash while FastAPI starts)
  - Non-blocking background health probe + automatic retry on load failure or WebProcess crash
  - Persistent NetworkSession so localStorage (liked songs, LAN PIN) survives reboots
  - Touch hardening (disables long-press context menu; auto-grants localhost mic permission)
"""

from __future__ import annotations

from pathlib import Path
import json
import os
import sys
import threading
import urllib.request
from urllib.parse import urlparse

import gi

# Direct invocation is the recovery path. The supervised launcher sets the
# selected GPU environment before importing GTK/WebKit.
if "THINKSMART_KIOSK_RENDERER" not in os.environ:
    os.environ.setdefault("GSK_RENDERER", "cairo")
    os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
    os.environ.setdefault("WEBKIT_DISABLE_COMPOSITING_MODE", "1")

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, GLib, Gtk, WebKit  # noqa: E402

DEFAULT_URL = "http://127.0.0.1:8765"

BOOT_SPLASH_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <style>
    html, body {
      margin: 0; height: 100%; background: #111113; color: #e5e5ea;
      font-family: -apple-system, "Noto Sans CJK SC", sans-serif;
      display: flex; align-items: center; justify-content: center;
      user-select: none; overflow: hidden;
    }
    .box { text-align: center; opacity: 0.78; }
    .dot {
      width: 10px; height: 10px; margin: 0 auto 14px; border-radius: 50%;
      background: #fa2d48; box-shadow: 0 0 18px rgba(250, 45, 72, 0.7);
    }
    .title { font-size: 16px; font-weight: 500; letter-spacing: 0.04em; }
  </style>
</head>
<body>
  <div class="box">
    <div class="dot"></div>
    <div class="title">ThinkSmart 正在启动…</div>
  </div>
</body>
</html>
"""


class KioskApp(Gtk.Application):
    def __init__(self, url: str) -> None:
        super().__init__(application_id="local.thinksmart.kiosk")
        self.url = url.rstrip("/")
        self.health_url = f"{self.url}/api/health"
        self.webview: WebKit.WebView | None = None
        self._probing = False
        self._retry_source_id: int | None = None
        self._loaded_main_app = False
        heartbeat = os.environ.get("THINKSMART_KIOSK_HEARTBEAT")
        self._heartbeat_file = Path(heartbeat) if heartbeat else None

    def do_activate(self) -> None:
        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            # On the 8" 1280x800 (~189 PPI) ft5x06 touchscreen (fuzz=0), GTK4's
            # default 8px (~1mm) drag threshold turns casual fingertip taps into
            # cancelled drags in WebKitGTK. Raise it to ~3mm touch slop.
            gtk_settings.set_property("gtk-dnd-drag-threshold", 24)
            gtk_settings.set_property("gtk-double-click-distance", 16)

        win = Gtk.ApplicationWindow(application=self)
        win.set_title("ThinkSmart HomeView")
        win.set_decorated(False)
        win.set_default_size(1280, 800)
        win.fullscreen()

        data_dir = Path.home() / ".local" / "share" / "thinksmart-kiosk" / "data"
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
        # Always keep WebKit HTTP/media caches on RAM-backed tmpfs (never eMMC).
        cache_dir = (
            Path(runtime_dir) / "thinksmart-kiosk-cache"
            if runtime_dir and Path(runtime_dir).is_dir()
            else Path("/tmp") / "thinksmart-kiosk-cache"
        )
        data_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Bound tmpfs cache size on startup so long-running sessions never crowd XDG_RUNTIME_DIR.
        try:
            cache_bytes = sum(p.stat().st_size for p in cache_dir.rglob("*") if p.is_file())
            if cache_bytes > 48 * 1024 * 1024:
                import shutil
                shutil.rmtree(cache_dir, ignore_errors=True)
                cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        session = WebKit.NetworkSession(data_directory=str(data_dir), cache_directory=str(cache_dir))
        cookie_mgr = session.get_cookie_manager()
        cookie_mgr.set_persistent_storage(
            str(data_dir / "cookies.sqlite"),
            WebKit.CookiePersistentStorage.SQLITE,
        )

        webview = WebKit.WebView(network_session=session)
        # Reuse a moderate number of artwork/thumbnail/static resources.
        # The SPA HTML and API data bypass HTTP caching; Vite assets and photo
        # URLs are versioned so an update cannot reuse an outdated resource.
        webview.get_context().set_cache_model(WebKit.CacheModel.DOCUMENT_BROWSER)
        bg = Gdk.RGBA()
        bg.parse("#111113")
        webview.set_background_color(bg)

        settings = webview.get_settings()
        gpu = os.environ.get("THINKSMART_KIOSK_RENDERER") == "gpu"
        settings.set_hardware_acceleration_policy(
            WebKit.HardwareAccelerationPolicy.ALWAYS if gpu else WebKit.HardwareAccelerationPolicy.NEVER
        )
        settings.set_enable_developer_extras(False)
        settings.set_enable_smooth_scrolling(True)
        settings.set_enable_webaudio(True)
        settings.set_enable_mediasource(True)
        settings.set_media_playback_requires_user_gesture(False)
        settings.set_enable_back_forward_navigation_gestures(False)

        webview.set_has_tooltip(False)
        webview.connect("context-menu", lambda *_args: True)
        webview.connect("permission-request", self._on_permission_request)
        webview.connect("load-failed", self._on_load_failed)
        webview.connect("web-process-terminated", self._on_web_process_terminated)

        self.webview = webview
        if self._heartbeat_file is not None:
            manager = webview.get_user_content_manager()
            manager.register_script_message_handler("kioskHeartbeat", None)
            manager.connect("script-message-received::kioskHeartbeat", self._on_heartbeat)
            webview.connect("load-changed", self._on_load_changed)
            GLib.timeout_add_seconds(5, self._request_heartbeat)
        win.set_child(webview)
        win.connect("destroy", lambda *_args: webview.try_close())
        win.present()
        renderer = win.get_renderer()
        print(
            f"ThinkSmart kiosk: GTK={renderer.__gtype__.name if renderer else 'unknown'} "
            f"WebKit={settings.get_hardware_acceleration_policy().value_nick}",
            flush=True,
        )

        webview.load_html(BOOT_SPLASH_HTML, self.url)
        self._schedule_probe(100)

    def _on_heartbeat(self, *_args) -> None:
        if self._heartbeat_file is not None:
            self._heartbeat_file.touch()

    def _request_heartbeat(self) -> bool:
        if self.webview is not None:
            # A successful load alone cannot detect the FD506 blank-viewport
            # stall. Wait for two real frame callbacks when the view is visible.
            self.webview.evaluate_javascript(
                """(() => {
                    const ack = () => window.webkit.messageHandlers.kioskHeartbeat.postMessage(1);
                    if (document.visibilityState === 'hidden') {
                        ack();
                    } else {
                        requestAnimationFrame(() => requestAnimationFrame(ack));
                    }
                })()""",
                -1, None, None, None, None, None,
            )
        return True

    def _on_load_changed(self, _webview: WebKit.WebView, event: WebKit.LoadEvent) -> None:
        if event == WebKit.LoadEvent.FINISHED:
            self._request_heartbeat()

    def _on_permission_request(self, _webview: WebKit.WebView, request: WebKit.PermissionRequest) -> bool:
        host = urlparse(self.url).hostname or ""
        if host in ("127.0.0.1", "::1", "localhost") and isinstance(request, WebKit.UserMediaPermissionRequest):
            request.allow()
            return True
        return False

    def _schedule_probe(self, delay_ms: int = 1000) -> None:
        if self._retry_source_id is not None:
            return
        self._retry_source_id = GLib.timeout_add(delay_ms, self._start_background_probe)

    def _start_background_probe(self) -> bool:
        self._retry_source_id = None
        if self._probing or self.webview is None:
            return False
        self._probing = True

        def _worker() -> None:
            ready = False
            try:
                with urllib.request.urlopen(self.health_url, timeout=1.2) as resp:
                    ready = resp.status == 200 and bool(json.load(resp).get("spa_ready"))
            except Exception:
                ready = False
            GLib.idle_add(self._on_probe_result, ready)

        threading.Thread(target=_worker, daemon=True).start()
        return False

    def _on_probe_result(self, ready: bool) -> bool:
        self._probing = False
        if self.webview is None:
            return False
        if ready:
            self._loaded_main_app = True
            self.webview.load_uri(f"{self.url}/")
        else:
            self._schedule_probe(900)
        return False

    def _on_load_failed(self, _webview: WebKit.WebView, _event: WebKit.LoadEvent, failing_uri: str, _error: GLib.Error) -> bool:
        if failing_uri.startswith(self.url):
            self._loaded_main_app = False
            self._schedule_probe(1200)
            return True
        return False

    def _on_web_process_terminated(self, _webview: WebKit.WebView, _reason: WebKit.WebProcessTerminationReason) -> None:
        # Auto-recover if WebKit renderer crashes under memory pressure on 2 GB RAM
        self._loaded_main_app = False
        self._schedule_probe(1000)


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    app = KioskApp(url)
    return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
