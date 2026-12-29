import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import os
import subprocess
import tempfile
import threading
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import numpy as np

from app.config import AppConfig, ConfigStore, MusicConfig, config_store
from app.services.asr_client import _run_stream, asr_client
from app.services.hardware import DMIC_GAIN, HardwareService
from app.services.mpv_player import MpvPlayer
from app.services.netease import NetEaseService
from app.services.tts_service import TtsService, WAKE_ACK_WAV
from app.services.vcnl4200 import Vcnl4200
from app.services.voice_listener import VoiceListener, _open_input_stream
from app.ws_hub import WebSocketHub, ws_hub


class DeviceReliabilityTests(unittest.TestCase):
    def test_cancelled_config_save_does_not_overwrite_newer_patch(self):
        async def scenario(store):
            entered, unblock = threading.Event(), threading.Event()
            original_save = store.save

            def save(config):
                if config.voice.wake_word != "新唤醒词":
                    entered.set()
                    if not unblock.wait(2):
                        raise TimeoutError("test write was not released")
                return original_save(config)

            with patch.object(store, "save", save):
                first = asyncio.create_task(store.patch({"screen": {"brightness": 31}}))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                    first.cancel()
                    await asyncio.gather(first, return_exceptions=True)
                    second = asyncio.create_task(store.patch({"voice": {"wake_word": "新唤醒词"}}))
                    await asyncio.sleep(0)
                    self.assertFalse(second.done())
                finally:
                    unblock.set()
                saved = await asyncio.wait_for(second, 2)
                self.assertEqual(saved.screen.brightness, 31)
                self.assertEqual(store.load().voice.wake_word, "新唤醒词")

        with tempfile.TemporaryDirectory() as root, patch("app.config.CONFIG_PATH", Path(root) / "config.yaml"):
            asyncio.run(scenario(ConfigStore()))

    def test_audio_route_can_persist_while_config_subscribers_wait(self):
        async def scenario(store):
            player = MpvPlayer()
            subscriber_entered, finish_route = asyncio.Event(), asyncio.Event()

            async def subscriber(prev, saved):
                if prev.voice.kws_enabled != saved.voice.kws_enabled:
                    subscriber_entered.set()
                    await finish_route.wait()

            store.subscribe(subscriber)
            with patch("app.services.mpv_player.config_store", store):
                patch_voice = asyncio.create_task(store.patch({"voice": {"kws_enabled": not store.config.voice.kws_enabled}}))
                try:
                    await asyncio.wait_for(subscriber_entered.wait(), 1)
                    result = await asyncio.wait_for(player.set_audio_device("pipewire/test"), 2)
                    self.assertTrue(result["ok"])
                finally:
                    finish_route.set()
                await patch_voice
                await store._notifications
                self.assertEqual(store.load().music.audio_device, "pipewire/test")

        with tempfile.TemporaryDirectory() as root, patch("app.config.CONFIG_PATH", Path(root) / "config.yaml"):
            asyncio.run(scenario(ConfigStore()))

    def test_partial_asr_is_never_returned_as_an_executable_transcript(self):
        class Socket:
            def __init__(self, events):
                self.events = events

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                pass

            async def send(self, _data):
                pass

            async def recv(self):
                return json.dumps({"header": {"event": "task-started"}})

            async def __aiter__(self):
                for event in self.events:
                    yield json.dumps(event)

        async def scenario():
            for fn, partial, final, finish in (
                (
                    asr_client._stream_fun_asr,
                    {"header": {"event": "result-generated"}, "payload": {"output": {"sentence": {"text": "关闭屏幕", "sentence_end": False}}}},
                    {"header": {"event": "result-generated"}, "payload": {"output": {"sentence": {"text": "关闭屏幕后打开", "sentence_end": True}}}},
                    {"header": {"event": "task-finished"}},
                ),
                (
                    asr_client._stream_qwen_realtime,
                    {"type": "conversation.item.input_audio_transcription.text", "text": "关闭屏幕"},
                    {"type": "conversation.item.input_audio_transcription.completed", "transcript": "关闭屏幕后打开"},
                    {"type": "session.finished"},
                ),
            ):
                for events in ([partial], [partial, finish]):
                    with patch("websockets.connect", return_value=Socket(events)):
                        with self.assertRaises(RuntimeError):
                            await fn("test.invalid", "test-key", "test-model", asyncio.Queue(), None)
                queue = asyncio.Queue()
                queue.put_nowait(None)
                with patch("websockets.connect", return_value=Socket([partial, final, finish])):
                    self.assertEqual(await fn("test.invalid", "test-key", "test-model", queue, None), "关闭屏幕后打开")

        asyncio.run(scenario())

    def test_stop_invalidates_eof_auto_advance_waiting_on_broadcast(self):
        async def scenario():
            player = MpvPlayer()
            player._reader = asyncio.StreamReader()
            player._loaded = player.is_playing = True
            eof_entered, unblock = asyncio.Event(), asyncio.Event()

            async def broadcast(*_args):
                if asyncio.current_task() is listener_task:
                    eof_entered.set()
                    await unblock.wait()

            with (
                patch.object(ws_hub, "broadcast", broadcast),
                patch.object(player, "_send_cmd", AsyncMock(return_value={"error": "success"})),
                patch.object(player, "_persist_state_async", AsyncMock()),
                patch.object(player, "next_track", AsyncMock()) as next_track,
            ):
                listener_task = asyncio.create_task(player._ipc_read_loop())
                player._reader.feed_data(b'{"event":"end-file","reason":"eof"}\n')
                try:
                    await asyncio.wait_for(eof_entered.wait(), 1)
                    self.assertFalse((await player.stop())["is_playing"])
                finally:
                    unblock.set()
                    player._reader.feed_eof()
                    await listener_task
                next_track.assert_not_called()

        asyncio.run(scenario())

    def test_websocket_accepts_only_available_slots(self):
        async def scenario():
            hub = WebSocketHub()
            unblock = asyncio.Event()
            class Peer:
                def __init__(self):
                    self.accept = AsyncMock(side_effect=unblock.wait)
                    self.close = AsyncMock()
                    self.send_json = AsyncMock()

            hub.MAX_CLIENTS = 2
            peers = [Peer() for _ in range(3)]
            tasks = [asyncio.create_task(hub.connect(peer)) for peer in peers]
            await asyncio.sleep(0)
            unblock.set()
            self.assertEqual(await asyncio.gather(*tasks), [True, True, False])
            await asyncio.gather(*(hub.disconnect(peer) for peer in peers))

        asyncio.run(scenario())

    def test_slow_websocket_does_not_delay_voice_and_reconnect_gets_snapshot(self):
        async def scenario():
            hub = WebSocketHub()
            hub.SEND_TIMEOUT = 0.1
            slow_started, slow_closed = asyncio.Event(), asyncio.Event()
            quick_messages = asyncio.Queue()

            async def blocked_send(_message):
                slow_started.set()
                await asyncio.Event().wait()

            async def close_slow(**_kwargs):
                slow_closed.set()

            class Peer:
                accept = AsyncMock()
                close = AsyncMock()
                async def send_json(self, message):
                    quick_messages.put_nowait(message)

            slow, fast = Peer(), Peer()
            slow.send_json = blocked_send
            slow.close = close_slow
            await hub.connect(slow)
            await hub.connect(fast, voice_epoch="current")
            await asyncio.wait_for(slow_started.wait(), 1)
            identity = {"turn_epoch": "current", "turn_id": 12}
            for i in range(40):
                await hub.broadcast("voice", {"state": "listening", "text": str(i), **identity})
            await hub.broadcast("voice", {"state": "done", "reply": "完成", **identity})
            await hub.broadcast("voice", {"state": "thinking", "turn_epoch": "current", "turn_id": 11})

            async def read():
                return await asyncio.wait_for(quick_messages.get(), 1)

            self.assertEqual(await read(), {"type": "voice_sync", "payload": {"state": "idle", "turn_epoch": "current"}})
            self.assertEqual((await read())["payload"]["text"], "39")
            self.assertEqual((await read())["payload"]["reply"], "完成")
            await read()
            await asyncio.wait_for(slow_closed.wait(), 1)
            await hub.disconnect(fast)
            await hub.connect(fast)
            self.assertEqual((await read())["payload"], {"state": "done", "reply": "完成", **identity})
            hub.VOICE_RESULT_TTL = 0
            self.assertEqual(hub.voice_snapshot(), {"state": "idle", "result_expired": True, **identity})
            await hub.disconnect(fast)

        asyncio.run(scenario())

    def test_mpv_new_snapshot_survives_late_older_checkpoint(self):
        with tempfile.TemporaryDirectory() as root, patch("app.services.mpv_player.STATE_PATH", Path(root) / "state.json"):
            player = MpvPlayer()
            player.position = 20
            player.queue = [{"id": 1}]
            old = player._state_snapshot()
            player.queue[0]["id"] = 2
            player.position = 50
            self.assertEqual(old[1]["queue"], [{"id": 1}])
            player._persist_state()
            player._write_state_file(old)
            restored = MpvPlayer()
            self.assertEqual(restored.queue, [{"id": 2}])
            self.assertEqual(restored.position, 50)

    def test_wifi_watchdog_never_disconnects_new_connection(self):
        watchdog = Path(__file__).resolve().parents[2] / "deploy/scripts/wifi-watchdog.sh"
        with tempfile.TemporaryDirectory() as root:
            tools = Path(root)
            scripts = {
                "ping": "touch probed\nexit 1",
                "arping": "exit 1",
                "sleep": "exit 0",
                "ip": 'case "$*" in *"route show"*) echo "default via 192.0.2.1";; esac',
                "nmcli": '''
case "$*" in
  *"dev status"*) [ ! -f down ] && echo "wlan0:connected" || echo "wlan0:disconnected" ;;
  *"show --active"*)
    if [ ! -f down ]; then
      [ -f probed ] && [ "$TEST_SWITCH" = yes ] && echo "new:wlan0" || echo "old:wlan0"
    fi ;;
  "con down uuid old") echo "$*" >> calls; touch down ;;
  *) echo "$*" >> calls ;;
esac''',
            }
            for name, contents in scripts.items():
                script = tools / name
                script.write_text("#!/bin/bash\n" + contents + "\n")
                script.chmod(0o755)
            for switch in ("yes", "no"):
                subprocess.run(
                    ["bash", str(watchdog)], cwd=root, check=True, capture_output=True, timeout=5,
                    env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "TEST_SWITCH": switch},
                )
                (tools / "probed").unlink()
                if switch == "yes":
                    self.assertFalse((tools / "calls").exists())
            self.assertEqual((tools / "calls").read_text().splitlines(), [
                "con down uuid old", "--wait 20 con up uuid old ifname wlan0",
            ])

    def test_failed_config_brightness_keeps_actual_value_and_retries(self):
        async def scenario():
            previous = AppConfig()
            updated = previous.model_copy(deep=True)
            updated.screen.brightness = 48
            hw = HardwareService()
            hw._brightness = 70
            with tempfile.TemporaryDirectory() as root, patch.object(config_store, "config", updated):
                path = Path(root)
                (path / "brightness").mkdir()
                (path / "max_brightness").write_text("1000")
                with patch.object(hw, "_find_backlight_path", return_value=path):
                    await hw.on_config_updated(previous, updated)
                    self.assertEqual(hw._brightness, 70)
                    self.assertEqual(hw._pending_brightness, 48)
                    (path / "brightness").rmdir()
                    await hw._retry_configured_brightness(hw._next_brightness_attempt)
                    self.assertEqual((path / "brightness").read_text(), "480")
                    self.assertEqual(hw._brightness, 48)
                    self.assertIsNone(hw._pending_brightness)

        asyncio.run(scenario())

    def test_local_listen_reuses_kws_during_cold_device_selection(self):
        async def scenario():
            listener = VoiceListener()
            selecting, release = threading.Event(), threading.Event()
            opened = []

            def select():
                selecting.set()
                if not release.wait(2):
                    raise TimeoutError("test input selection never released")
                return None, 2, False

            @asynccontextmanager
            async def open_stream(**kwargs):
                opened.append(kwargs)
                yield

            async def handle(*_args, result_future=None, turn_id=None, **_kwargs):
                result_future.set_result({"ok": True, "turn_id": turn_id})

            with (
                patch.object(listener, "_build_spotter", return_value=MagicMock()),
                patch.object(listener, "_handle_utterance_in_stream", side_effect=handle),
                patch("app.services.voice_listener._select_input_device_and_channels", side_effect=select),
                patch("app.services.voice_listener._open_input_stream", side_effect=open_stream),
                patch("app.services.voice_listener.hardware_service.ensure_builtin_microphone", new=AsyncMock()),
            ):
                listener._kws_task = asyncio.create_task(listener._kws_loop())
                try:
                    self.assertTrue(await asyncio.to_thread(selecting.wait, 1))
                    manual = asyncio.create_task(listener.start_local_listen())
                    await asyncio.sleep(0)
                    self.assertTrue(listener._manual_trigger_event.is_set())
                    self.assertEqual(opened, [])
                    release.set()
                    self.assertTrue((await asyncio.wait_for(manual, 1))["ok"])
                    self.assertEqual(len(opened), 1)
                finally:
                    release.set()
                    listener._kws_task.cancel()
                    await asyncio.gather(listener._kws_task, return_exceptions=True)

        asyncio.run(scenario())

    def test_local_listen_reserves_one_shot_before_native_input_is_released(self):
        async def scenario():
            listener = VoiceListener()
            turn_before = listener._last_started_turn_id
            with (
                patch("app.services.voice_listener.mpv_player.duck", new=AsyncMock()) as duck,
                patch("app.services.voice_listener._open_input_stream") as open_stream,
                patch("app.services.voice_listener.asr_client.discard_prewarm", new=AsyncMock()),
                patch.object(listener, "interrupt_active_response", new=AsyncMock()),
            ):
                async with listener._input_lock:
                    first = asyncio.create_task(listener.start_local_listen(client_turn_id="first"))
                    await asyncio.sleep(0)
                    self.assertTrue(listener._listening)
                    self.assertIsNone(listener._active_capture_turn_id)
                    old_stop = await listener.stop_listening(target_turn_id=1, target_client_turn_id="old")
                    self.assertTrue(old_stop["superseded"])
                    self.assertFalse(listener._stop_event.is_set())
                    second = await asyncio.wait_for(listener.start_local_listen(client_turn_id="second"), 1)
                    self.assertEqual(second["error"], "已经在聆听中")
                    self.assertEqual(listener._last_started_turn_id, turn_before)
                    stop = asyncio.create_task(listener.stop_listening(target_client_turn_id="first"))
                    await listener._stop_event.wait()
                    self.assertFalse(stop.done())
                first_result = await asyncio.wait_for(first, 1)
                stop_result = await asyncio.wait_for(stop, 1)
                self.assertTrue(first_result["interrupted"])
                self.assertTrue(stop_result["released"])
                self.assertFalse(stop_result.get("superseded", False))
                self.assertEqual(listener._last_started_turn_id, turn_before)
                duck.assert_not_awaited()
                open_stream.assert_not_called()
                self.assertFalse(listener._input_lock.locked())

        asyncio.run(scenario())

    def test_auto_brightness_clears_failed_manual_brightness(self):
        async def scenario():
            previous = AppConfig()
            previous.screen.brightness = 80
            previous.screen.auto_brightness = False
            automatic = previous.model_copy(deep=True)
            automatic.screen.auto_brightness = True
            hw = HardwareService()
            hw._brightness = 25
            hw._pending_brightness = 80
            with patch.object(config_store, "config", automatic), patch.object(hw, "_apply_brightness") as apply:
                await hw.on_config_updated(previous, automatic)
                self.assertIsNone(hw._pending_brightness)
                # State may have been saved before its notification is processed.
                hw._pending_brightness = 80
                await hw._retry_configured_brightness(float("inf"))
                self.assertIsNone(hw._pending_brightness)
                apply.assert_not_called()
                self.assertEqual(hw._brightness, 25)

        asyncio.run(scenario())

    def test_aec_uses_only_native_speaker_monitor(self):
        from app.services.voice_listener import _aec_reference_sink

        sink = "alsa_output.platform-c051000.sound-card.HiFi__Speaker__sink"
        with (
            patch("app.services.voice_listener.platform.system", return_value="Linux"),
            patch.object(config_store.config.music, "audio_device", "pipewire"),
            patch.object(config_store.config.voice, "aec_enabled", True),
        ):
            for default, expected in ((sink, sink), ("bluez_output.test", None)):
                with patch("app.services.voice_listener.subprocess.run", return_value=SimpleNamespace(stdout=default)):
                    self.assertEqual(_aec_reference_sink(), expected)

    def test_speex_preserves_stereo_and_removes_delayed_render(self):
        from app.services.echo_cancellation import CapturedAudio, SpeexEchoCanceller, SpeakerEchoCancellation, RATE
        try:
            canceller = SpeexEchoCanceller(2)
        except OSError:
            self.skipTest("libspeexdsp unavailable")
        rng = np.random.default_rng(44)
        reference = rng.integers(-10000, 10000, size=(1600 * 100, 1), dtype=np.int16)
        echo = np.zeros((len(reference), 2), dtype=np.float32)
        echo[480:] = reference[:-480].astype(np.float32) / 32768 * [0.08, 0.12]
        near_end = rng.normal(0, 0.02, echo.shape).astype(np.float32)
        near_end[:80000] = 0
        mixed = echo + near_end
        clean = np.concatenate([canceller.process(mixed[i:i+1600], reference[i:i+1600]) for i in range(0, len(echo), 1600)])
        self.assertEqual(clean.shape, echo.shape)
        self.assertTrue(np.all(np.mean(clean[48000:80000]**2, axis=0) < np.mean(echo[48000:80000]**2, axis=0) * 0.25))
        gain = np.sum(clean[96000:] * near_end[96000:], axis=0) / np.sum(near_end[96000:]**2, axis=0)
        self.assertTrue(np.all(gain > .85))

        session = SpeakerEchoCancellation("native-speaker", 2)
        session.reference[:] = reference[:len(session.reference)]
        session.written = len(session.reference)
        anchor = RATE * 3
        lag = 1600
        mic = session.reference[anchor - RATE * 2 - lag:anchor - lag].mean(axis=1) / 32768
        session.calibration_frames.extend(mic[i:i+1600].astype(np.float32) for i in range(0, len(mic), 1600))
        measured, confidence = session._measure_echo_lag(anchor)
        self.assertEqual(measured, lag)
        self.assertGreater(confidence, .9)

        async def realign():
            import time
            session.task = asyncio.create_task(asyncio.sleep(30))
            try:
                now = time.monotonic()
                session.written = anchor + 1280
                session.last_reference_at = now
                session.last_capture_at = now - .1
                session.cursor = anchor - 1600
                session.previous_lag = lag
                session.calibration_frames.pop()
                stereo = np.repeat(mic[-1600:, None], 2, axis=1).astype(np.float32)
                cleaned = await session.clean(CapturedAudio(stereo, now))
                self.assertEqual(cleaned.shape, stereo.shape)
                self.assertEqual(session.cursor, anchor + 640 - lag)
                self.assertEqual(session.alignment_resets, 1)
                self.assertTrue(session.active)
            finally:
                await session.close()

        asyncio.run(realign())

    def test_kiosk_gpu_environment_and_software_fallback(self):
        kiosk_path = Path(__file__).resolve().parents[2] / "deploy" / "kiosk" / "launch-kiosk.py"
        spec = importlib.util.spec_from_file_location("kiosk_launcher", kiosk_path)
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ",
            {
                "XDG_RUNTIME_DIR": directory,
                "GSK_RENDERER": "cairo",
                "WEBKIT_DISABLE_DMABUF_RENDERER": "1",
                "WEBKIT_DISABLE_COMPOSITING_MODE": "1",
                "THINKSMART_KIOSK_RENDERER": "gpu",
            },
        ):
            heartbeat = Path(directory) / "frame"
            gpu = launcher.renderer_environment("gpu", heartbeat)
            self.assertEqual(gpu["GSK_RENDERER"], "ngl")
            self.assertEqual(gpu["FD_MESA_DEBUG"], "sysmem,noubwc")
            self.assertEqual(gpu["GDK_DISABLE"], "vulkan")
            self.assertEqual(gpu["WEBKIT_SKIA_ENABLE_CPU_RENDERING"], "1")
            self.assertEqual(gpu["WEBKIT_SKIA_CPU_PAINTING_THREADS"], "4")
            self.assertEqual(gpu["THINKSMART_KIOSK_HEARTBEAT"], str(heartbeat))
            self.assertNotIn("WEBKIT_DISABLE_DMABUF_RENDERER", gpu)
            self.assertNotIn("WEBKIT_DISABLE_COMPOSITING_MODE", gpu)
            log_file = Path(directory) / "kiosk.log"
            log_file.write_text("startup ok\n", encoding="utf-8")
            lost, off = launcher._compositor_context_lost(0, log_file)
            self.assertFalse(lost)
            with log_file.open("a", encoding="utf-8") as f:
                f.write("[ERROR] [wlr] [GLES2] GL_CONTEXT_LOST in context lost\n")
            lost, _ = launcher._compositor_context_lost(off, log_file)
            self.assertTrue(lost)
            software = launcher.renderer_environment("software", heartbeat)
            self.assertEqual(software["GSK_RENDERER"], "cairo")
            self.assertEqual(software["WEBKIT_DISABLE_DMABUF_RENDERER"], "1")
            self.assertEqual(software["WEBKIT_DISABLE_COMPOSITING_MODE"], "1")
            self.assertNotIn("THINKSMART_KIOSK_HEARTBEAT", software)
            with (
                patch.object(launcher.signal, "signal"),
                patch.object(launcher.time, "sleep"),
                patch.object(launcher, "run_kiosk", side_effect=[1, 0]) as run_transient,
            ):
                self.assertEqual(launcher.main(), 0)
            self.assertEqual([call.args[0] for call in run_transient.call_args_list], ["gpu", "gpu"])
            with (
                patch.object(launcher.signal, "signal"),
                patch.object(launcher.time, "sleep"),
                patch.object(launcher, "run_kiosk", side_effect=[1, 1, 0]) as run,
            ):
                self.assertEqual(launcher.main(), 0)
            self.assertEqual([call.args[0] for call in run.call_args_list], ["gpu", "gpu", "software"])

    def test_dmic_gain_restores_only_channel_with_incorrect_gain(self):
        async def scenario():
            hw = HardwareService()
            async def run(*args, **kwargs):
                if args[:4] == ("amixer", "-c", "cd18781y", "cget"):
                    value = 84 if args[4] == "name=TX1 Digital Volume" else DMIC_GAIN
                    return 0, f"  : values={value}\n  | dBscale-min=-84.00dB", ""
                return 0, "", ""

            with (
                patch("app.services.hardware.shutil.which", return_value="/usr/bin/amixer"),
                patch("app.services.hardware._run_cmd", side_effect=run) as command,
            ):
                await hw._ensure_dmic_gain()
            writes = [call.args for call in command.await_args_list if "cset" in call.args]
            self.assertEqual(writes, [("amixer", "-c", "cd18781y", "cset", "name=TX1 Digital Volume", str(DMIC_GAIN))])

        asyncio.run(scenario())

    def test_wake_ack_does_not_delay_command_capture_for_echo_guard(self):
        async def scenario():
            listener = VoiceListener()
            listener._using_aec_mic = False
            frames = asyncio.Queue()
            with (
                patch("app.services.voice_listener.tts_service.wait_for_echo_tail", new_callable=AsyncMock) as wait_tail,
                patch("app.services.voice_listener.tts_service.play_wake_ack", new_callable=AsyncMock),
                patch("app.services.voice_listener.mpv_player.duck", new_callable=AsyncMock),
                patch("app.services.voice_listener.hardware_service.wake_screen", new_callable=AsyncMock) as wake_screen,
                patch.object(listener, "_capture_utterance", AsyncMock(return_value=(False, None))) as capture,
                patch.object(listener, "_complete_response_task", AsyncMock(return_value={"ok": True})),
            ):
                await listener._handle_utterance_in_stream(frames, [object()], MagicMock(), wake_label="你好小刘")
                await listener._response_task
                wait_tail.assert_awaited_once()
                capture.assert_awaited_once()
                wake_screen.assert_awaited_once()

        asyncio.run(scenario())

    def test_netease_session_save_preserves_existing_file_on_failure(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "session"
            path.write_text("previous", encoding="utf-8")
            with (
                patch("app.services.netease.SESSION_FILE", path),
                patch("app.services.netease.HAS_PYNCM", True),
                patch("app.services.netease.pyncm") as pyncm,
                patch("app.services.netease._configure_session"),
            ):
                pyncm.DumpCurrentSessionAsString.return_value = "updated"
                service = NetEaseService()
                with patch("app.services.netease.os.replace", side_effect=OSError("disk full")):
                    self.assertFalse(service._save_session())
                self.assertEqual(path.read_text(), "previous")
                self.assertEqual(list(Path(root).iterdir()), [path])
                self.assertTrue(service._save_session())
                self.assertEqual(path.read_text(), "updated")
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_audio_route_rolls_back_pipewire_on_player_failure(self):
        async def scenario():
            hw = HardwareService()
            builtin = {"id": "1", "name": "builtin", "is_default": True, "is_bluetooth": False, "mpv_device": "pipewire"}
            bluetooth = {"id": "2", "name": "bluez_output.test", "is_default": False, "is_bluetooth": True, "mpv_device": "pipewire/bluez_output.test"}
            with (
                patch("app.services.hardware.IS_LINUX", True),
                patch.object(hw.audio, "list_audio_sinks_async", AsyncMock(return_value=[builtin, bluetooth])),
                patch("app.services.hardware._run_cmd", AsyncMock(return_value=(0, "", ""))) as command,
                patch("app.services.hardware.mpv_player.set_audio_device", AsyncMock(return_value={"ok": False, "error": "failed"})),
            ):
                result = await hw.set_default_sink_async("2", bluetooth["name"], bluetooth["mpv_device"])
            self.assertFalse(result["ok"])
            self.assertEqual([call.args for call in command.await_args_list], [
                ("pactl", "set-default-sink", bluetooth["name"]),
                ("pactl", "set-default-sink", builtin["name"]),
            ])

        asyncio.run(scenario())

    def test_mpv_rejects_file_load_error_before_changing_track(self):
        async def scenario():
            player = MpvPlayer()
            original = player.current_track

            async def send(_command):
                player._file_load_error = "audio unavailable"
                player._file_loaded.set()
                return {"error": "success"}

            with (
                patch("app.services.mpv_player.HAS_MPV", True),
                patch.object(player, "_send_cmd", side_effect=send),
            ):
                result = await player.play_url("https://example.invalid/audio", {"id": 2, "name": "new"})
            self.assertFalse(result["ok"])
            self.assertFalse(player.is_playing)
            self.assertEqual(player.current_track, original)

        asyncio.run(scenario())

    def test_canceled_duck_releases_reference_and_restores_volume(self):
        async def scenario():
            player = MpvPlayer()
            player.is_playing = True

            async def lower():
                player._saved_volume = 73.0
                raise asyncio.CancelledError

            with (
                patch("app.services.mpv_player.HAS_MPV", True),
                patch.object(player, "_lower_volume", side_effect=lower),
                patch.object(player, "_send_cmd", AsyncMock(return_value={"error": "success"})) as send,
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await player.duck()
                send.assert_awaited_once_with(["set_property", "volume", 73.0])
            self.assertEqual(player._duck_depth, 0)
            self.assertIsNone(player._saved_volume)

        asyncio.run(scenario())

    def test_keyword_interrupt_without_aec_only_during_silent_processing(self):
        async def scenario():
            listener = VoiceListener()
            listener._using_aec_mic = False
            listener._response_task = asyncio.create_task(asyncio.sleep(30))
            try:
                with patch.object(config_store.config.voice, "barge_in_enabled", True), patch(
                    "app.services.voice_listener.tts_service.echo_guard_active", return_value=False
                ):
                    self.assertFalse(listener._kws_blocked())
                with patch("app.services.voice_listener.tts_service.echo_guard_active", return_value=True):
                    self.assertTrue(listener._kws_blocked())
            finally:
                listener._response_task.cancel()
                await asyncio.gather(listener._response_task, return_exceptions=True)

        asyncio.run(scenario())

    def test_tts_player_exit_error_is_not_success(self):
        async def scenario():
            service = TtsService()
            proc = MagicMock()
            proc.wait = AsyncMock(return_value=1)
            proc.returncode = 1
            with (
                patch("app.services.tts_service._resolve_audio_player_cmd", return_value=["pw-play", str(WAKE_ACK_WAV)]),
                patch("app.services.tts_service.asyncio.create_subprocess_exec", AsyncMock(return_value=proc)),
            ):
                self.assertFalse(await service.play_wav_file(WAKE_ACK_WAV))
            self.assertTrue(service.echo_guard_active())

        asyncio.run(scenario())

    def test_vcnl4200_identity_and_independent_sensor_power(self):
        bus = MagicMock()
        bus.__enter__.return_value = bus
        bus.read_word_data.side_effect = lambda address, register: {
            0x0E: 0x1058, 0x08: 135, 0x09: 1000,
        }[register]
        with tempfile.TemporaryDirectory() as root, patch("smbus2.SMBus", return_value=bus) as smbus:
            sensor = Vcnl4200(Path(root))
            self.assertEqual(sensor.read(False, True), (None, 24))
            smbus.assert_called_with(0)
            bus.write_word_data.assert_any_call(0x51, 0x03, 0x00CB)
            bus.write_word_data.assert_any_call(0x51, 0x00, 0x0100)
            self.assertEqual(sensor.read(True, False), (None, None))
            bus.write_word_data.assert_any_call(0x51, 0x04, 0x0700)
            bus.write_word_data.assert_any_call(0x51, 0x03, 0x00CA)
            self.assertEqual(sensor.read(True, False), (135, None))
            sensor.shutdown()
            bus.write_word_data.assert_any_call(0x51, 0x03, 0x00CB)
            self.assertEqual(sensor.backend, "smbus2:i2c-0")

    def test_brightness_sleep_restores_user_setting(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            (path / "max_brightness").write_text("4095")
            (path / "brightness").write_text("2000")
            hw = HardwareService()
            original = config_store.config.screen.brightness
            with patch.object(hw, "_find_backlight_path", return_value=path):
                hw._apply_brightness(42, True)
                hw._apply_brightness(0, False)
                self.assertEqual((path / "brightness").read_text(), "10")
                asyncio.run(hw.wake_screen())
                self.assertEqual(int((path / "brightness").read_text()), int(4095 * 0.42))
                self.assertEqual(config_store.config.screen.brightness, original)

    def test_disabling_auto_brightness_restores_manual_brightness(self):
        hw = HardwareService()
        previous = AppConfig()
        previous.screen.auto_brightness = True
        previous.screen.brightness = 70
        updated = previous.model_copy(deep=True)
        updated.screen.auto_brightness = False
        hw._brightness = 38
        with patch.object(hw, "_find_backlight_path", return_value=None), patch("app.services.hardware.IS_LINUX", False), patch.object(config_store, "config", updated):
            asyncio.run(hw.on_config_updated(previous, updated))
        self.assertEqual(hw._brightness, 70)

    def test_brightness_previews_skip_disk_and_commit_latest_value(self):
        async def scenario(store):
            with patch("app.services.hardware.config_store", store), patch("app.services.hardware.IS_LINUX", False):
                hw = HardwareService()
                store.subscribe(hw.on_config_updated)
                for percent in (20, 30, 40):
                    result = await hw.set_brightness_async(percent, preview=True)
                    self.assertEqual(result["brightness"], percent)
                self.assertFalse(path.exists())
                result = await hw.set_brightness_async(40)
                self.assertEqual(result["brightness"], 40)
                self.assertEqual(store.load().screen.brightness, 40)
                await store._notifications

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.yaml"
            with patch("app.config.CONFIG_PATH", path):
                asyncio.run(scenario(ConfigStore()))

    def test_power_request_reports_systemctl_failure(self):
        async def scenario():
            hw = HardwareService()
            with (
                patch("app.services.hardware.IS_LINUX", True),
                patch("app.services.hardware.subprocess.run", return_value=SimpleNamespace(returncode=1, stderr="access denied")),
            ):
                self.assertEqual(await hw.safe_halt(), {"ok": False, "action": "halt", "error": "access denied"})
                self.assertEqual(await hw.reboot(), {"ok": False, "action": "reboot", "error": "access denied"})

        asyncio.run(scenario())

    def test_legacy_aec_route_migrates_and_failed_config_save_is_atomic(self):
        self.assertEqual(MusicConfig(audio_device="pipewire/thinksmart_aec_sink").audio_device, "pipewire")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.yaml"
            with patch("app.config.CONFIG_PATH", path):
                store = ConfigStore()
                old = AppConfig()
                store.save(old)
                before = path.read_text()
                changed = old.model_copy(deep=True)
                changed.screen.brightness = 20
                with patch("app.utils.fs.os.replace", side_effect=OSError("simulated disk failure")):
                    with self.assertRaises(OSError):
                        store.save(changed)
                self.assertEqual(path.read_text(), before)
                self.assertEqual(store.config.screen.brightness, old.screen.brightness)

    def test_asr_timeout_cancels_receiver(self):
        async def scenario():
            stopped = asyncio.Event()

            async def receive():
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()

            with patch("app.services.asr_client.FINAL_RESULT_TIMEOUT", 0.02):
                with self.assertRaises(TimeoutError):
                    await _run_stream(asyncio.sleep(0), receive())
            self.assertTrue(stopped.is_set())

        asyncio.run(scenario())

    def test_native_audio_open_does_not_block_asyncio(self):
        started = threading.Event()
        release = threading.Event()
        stream = MagicMock()

        def open_native(**_kwargs):
            started.set()
            release.wait(1)
            return stream

        async def scenario():
            async def capture():
                async with _open_input_stream():
                    pass
            with patch("app.services.voice_listener.sd.InputStream", side_effect=open_native):
                task = asyncio.create_task(capture())
                try:
                    await asyncio.wait_for(asyncio.to_thread(started.wait), timeout=0.5)
                    self.assertFalse(task.done())
                finally:
                    release.set()
                await asyncio.wait_for(task, timeout=0.5)
                stream.__exit__.assert_called_once()

        asyncio.run(scenario())

    def test_native_audio_cancel_waits_for_late_open_and_close(self):
        started, release = threading.Event(), threading.Event()
        stream = MagicMock()

        def open_native(**_kwargs):
            started.set()
            if not release.wait(2):
                raise TimeoutError("test native open never released")
            return stream

        async def scenario():
            async def capture():
                async with _open_input_stream():
                    self.fail("cancelled native capture must not yield the device")

            with patch("app.services.voice_listener.sd.InputStream", side_effect=open_native):
                task = asyncio.create_task(capture())
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 1))
                    task.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(task.done())
                    task.cancel()
                finally:
                    release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 1)
                stream.__exit__.assert_called_once()

        asyncio.run(scenario())

    def test_stop_during_speech_does_not_return_a_transcription_task(self):
        async def scenario():
            listener = VoiceListener()
            frames = asyncio.Queue()
            frame = np.ones(1600, dtype=np.float32)
            frames.put_nowait(frame)
            frames.put_nowait(frame)
            count = 0

            def process(*_args):
                nonlocal count
                count += 1
                if count == 2:
                    listener._stop_event.set()
                return frame, True

            async def transcribe(*_args, **_kwargs):
                await asyncio.Event().wait()

            with (
                patch.object(listener._frontend, "process_asr_frame", side_effect=process),
                patch("app.services.voice_listener.asr_client.stream_pcm_dashscope", side_effect=transcribe),
            ):
                started, task = await listener._capture_utterance(frames, AsyncMock())
            self.assertFalse(started)
            self.assertIsNone(task)

        asyncio.run(scenario())

    def test_mpv_pause_event_race_and_persisted_state(self):
        async def scenario(path):
            with (
                patch("app.services.mpv_player.STATE_PATH", path),
                patch("app.services.mpv_player.HAS_MPV", True),
            ):
                player = MpvPlayer()
                player._loaded = player.is_playing = True
                player.current_track = {"id": 12, "name": "test"}
                player.queue = [player.current_track]
                player.queue_index = 0
                player.position = 22

                async def send(command):
                    player.is_playing = not command[-1]  # IPC property event arrives first
                    return {"error": "success"}

                with patch.object(player, "_send_cmd", side_effect=send):
                    await player.toggle_pause()
                self.assertFalse(player.is_playing)
                restored = MpvPlayer()
                self.assertFalse(restored.is_playing)
                self.assertEqual(restored.position, 22)
                self.assertEqual(restored.current_track["id"], 12)

        with tempfile.TemporaryDirectory() as root:
            asyncio.run(scenario(Path(root) / "music.json"))

    def test_tts_runtime_temp_dir_prefers_xdg_runtime_tmpfs_on_linux(self):
        from app.services.tts_service import _resolve_raw_stream_player_cmd, _runtime_temp_dir

        with tempfile.TemporaryDirectory() as runtime_dir:
            with (
                patch("app.services.tts_service.platform.system", return_value="Linux"),
                patch.dict("os.environ", {"XDG_RUNTIME_DIR": runtime_dir}, clear=False),
            ):
                self.assertEqual(_runtime_temp_dir(), runtime_dir)
                with patch("app.services.tts_service.shutil.which", side_effect=lambda b: "/usr/bin/pw-cat" if b == "pw-cat" else None):
                    cmd = _resolve_raw_stream_player_cmd()
                    self.assertEqual(cmd, ["pw-cat", "-p", "--rate=24000", "--channels=1", "--format=s16", "-"])
                    self.assertNotIn("--raw", cmd)
                with patch("app.services.tts_service.shutil.which", side_effect=lambda b: "/usr/bin/paplay" if b == "paplay" else None):
                    self.assertEqual(
                        _resolve_raw_stream_player_cmd(),
                        ["paplay", "--raw", "--rate=24000", "--channels=1", "--format=s16le"],
                    )
            with patch("app.services.tts_service.platform.system", return_value="Darwin"):
                self.assertIsNone(_runtime_temp_dir())

    def test_mpv_persist_state_fsyncs_before_atomic_replace(self):
        with tempfile.TemporaryDirectory() as root:
            state_path = Path(root) / "music_state.json"
            with (
                patch("app.services.mpv_player.STATE_PATH", state_path),
                patch("app.services.mpv_player.os.fsync") as mock_fsync,
            ):
                player = MpvPlayer()
                player._persist_state()
                mock_fsync.assert_called_once()
            self.assertTrue(state_path.exists())

    def test_deploy_wireplumber_priority_and_system_guards(self):
        repo_root = Path(__file__).resolve().parent.parent.parent
        wp_dir = repo_root / "deploy" / "wireplumber"
        self.assertFalse((wp_dir / "99-thinksmart-s16.lua").exists())
        for name in ("55-thinksmart-s16.lua", "55-thinksmart-bluetooth.lua"):
            rule = wp_dir / name
            self.assertTrue(rule.exists(), f"Missing {rule}")
            self.assertLess(int(name.split("-", 1)[0]), 90)
        self.assertTrue((repo_root / "deploy" / "systemd" / "99-no-coredump.conf").exists())
        tmp_mount = (repo_root / "deploy" / "systemd" / "tmp.mount").read_text(encoding="utf-8")
        self.assertNotIn("swap.target", tmp_mount)
        self.assertTrue((repo_root / "deploy" / "modprobe" / "99-thinksmart-regdom.conf").exists())
        self.assertTrue((repo_root / "deploy" / "ssh" / "99-thinksmart-ipqos.conf").exists())
        preinit = (repo_root / "deploy" / "systemd" / "tas5782m-preinit.service").read_text(encoding="utf-8")
        self.assertIn("/dev/zero", preinit)
        self.assertNotIn("Front_Left.wav", preinit)
        apply_script = (repo_root / "deploy" / "scripts" / "apply-device-config.sh").read_text(encoding="utf-8")
        self.assertIn("fc-list :lang=zh", apply_script)
        self.assertIn("tas5782m-preinit.service", apply_script)
        self.assertIn("45-thinksmart-networkmanager.rules", apply_script)
        self.assertIn("Asia/Shanghai", apply_script)
        self.assertIn("thinksmart-wifi-watchdog.timer", apply_script)
        self.assertIn("screen-wake", apply_script)
        self.assertTrue((repo_root / "deploy" / "scripts" / "wifi-watchdog.sh").exists())
        watchdog_sh = (repo_root / "deploy" / "scripts" / "wifi-watchdog.sh").read_text(encoding="utf-8")
        self.assertIn("REACHABLE", watchdog_sh)
        self.assertTrue((repo_root / "deploy" / "systemd" / "thinksmart-wifi-watchdog.timer").exists())
        self.assertTrue((repo_root / "deploy" / "systemd" / "99-thinksmart-timesync.conf").exists())
        kiosk_py = (repo_root / "deploy" / "kiosk" / "thinksmart-kiosk.py").read_text(encoding="utf-8")
        self.assertIn("DOCUMENT_BROWSER", kiosk_py)
        main_py = (repo_root / "backend" / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("no-store", main_py)
        polkit_rule = (repo_root / "deploy" / "polkit" / "45-thinksmart-networkmanager.rules").read_text(encoding="utf-8")
        self.assertIn("org.freedesktop.NetworkManager.wifi.scan", polkit_rule)
        self.assertIn("org.freedesktop.NetworkManager.settings.modify.system", polkit_rule)
        self.assertIn('subject.isInGroup("netdev")', polkit_rule)
        purge_script = (repo_root / "deploy" / "scripts" / "purge-kde-safe.sh").read_text(encoding="utf-8")
        self.assertIn("display-manager.service", purge_script)
        self.assertIn("psk-flags", purge_script)

    def test_wifi_scan_unescapes_colons_and_connect_supports_open_and_secured(self):
        from app.services.hardware import HardwareService

        raw_scan = "\n".join(
            [
                "*:My\\:Home:88:WPA2:5200 MHz",
                " :My\\:Home:60:WPA2:2437 MHz",
                " :Cafe-Open:72:--:2412 MHz",
                " :Office-5G:91:WPA2 WPA3:5745 MHz",
            ]
        )
        calls: list[tuple[str, ...]] = []
        profiles = {"uuid-stale-9": "Office-5G"}
        active = None

        async def fake_run_cmd(*args, **kwargs):
            nonlocal active
            calls.append(args)
            if "list" in args:
                return (0, raw_scan, "")
            if "con" in args and "show" in args and "--active" in args:
                return (0, f"{active}:wlan0\n" if active else "", "")
            if "UUID,TYPE,DEVICE" in args:
                return (0, "\n".join(f"{key}:802-11-wireless:{'wlan0' if key == active else '--'}" for key in profiles), "")
            if "802-11-wireless.ssid" in args:
                return (0, f"{profiles[args[-1]]}\n", "")
            if "connection.uuid" in args:
                return (0, f"{active}\n", "")
            if "show" in args and "802-11-wireless-security.psk-flags" in args:
                return (0, "0 (none)\n", "")
            if "wifi" in args and "connect" in args:
                ssid = args[args.index("connect") + 1]
                active = "uuid-new-" + ssid
                profiles[active] = ssid
            if args[:4] == ("nmcli", "con", "delete", "uuid"):
                del profiles[args[-1]]
            return (0, "Device 'wlan0' successfully activated.", "")

        hw = HardwareService()
        with (
            patch("app.services.hardware.IS_LINUX", True),
            patch("app.services.hardware._run_cmd", side_effect=fake_run_cmd),
        ):
            nets = asyncio.run(hw.list_wifi_async(rescan=True))
            self.assertEqual([n["ssid"] for n in nets], ["My:Home", "Office-5G", "Cafe-Open"])
            self.assertEqual(nets[0]["band"], "5 GHz")
            self.assertTrue(nets[2]["open"])
            self.assertFalse(nets[1]["open"])

            # Open network must NOT pass `password ""`
            calls.clear()
            res_open = asyncio.run(hw.connect_wifi_async("Cafe-Open", ""))
            self.assertTrue(res_open["ok"])
            connect_calls = [c for c in calls if "connect" in c]
            self.assertIn("Cafe-Open", connect_calls[0])
            self.assertNotIn("password", connect_calls[0])

            # Secured network removes stale inactive profile and enforces system-wide psk-flags=0
            calls.clear()
            res_sec = asyncio.run(hw.connect_wifi_async("Office-5G", "Secret#123"))
            self.assertTrue(res_sec["ok"])
            self.assertIsNone(res_sec["warning"])
            delete_idx = next(i for i, c in enumerate(calls) if c[:4] == ("nmcli", "con", "delete", "uuid"))
            persist_idx = next(i for i, c in enumerate(calls) if "802-11-wireless-security.psk-flags" in c)
            self.assertGreater(delete_idx, persist_idx)

    def test_wifi_failed_password_change_preserves_active_profile(self):
        async def scenario():
            hw = HardwareService()
            calls = []

            async def command(*args, **kwargs):
                calls.append(args)
                if "up" in args and "id" in args:
                    return (4, "", "wrong password")
                return (0, "", "")

            with (
                patch("app.services.hardware.IS_LINUX", True),
                patch.object(hw.wifi, "_saved_wifi_profiles", AsyncMock(return_value=[("Home", "old-uuid", True)])),
                patch.object(hw.wifi, "_active_wifi_uuid", AsyncMock(side_effect=["old-uuid", None])),
                patch("app.services.hardware._run_cmd", side_effect=command),
            ):
                result = await hw.connect_wifi_async("Home", "bad-password")
            self.assertFalse(result["ok"])
            self.assertEqual(result["stderr"], "wrong password")
            self.assertTrue(any(c[:5] == ("nmcli", "con", "clone", "uuid", "old-uuid") for c in calls))
            self.assertFalse(any(c[:4] in (("nmcli", "con", "mod", "uuid"), ("nmcli", "con", "delete", "uuid")) for c in calls))
            self.assertTrue(any("up" in c and "old-uuid" in c for c in calls))

        asyncio.run(scenario())

    def test_wifi_persistence_failure_keeps_original_profiles(self):
        async def scenario():
            hw = HardwareService()
            previous = [("Home", "old-uuid", False)]
            connected = previous + [("Home", "new-uuid", True)]
            async def run(*args, **kwargs):
                if "connection.uuid" in args:
                    return (0, "new-uuid\n", "")
                return (0, "", "")

            with (
                patch("app.services.hardware.IS_LINUX", True),
                patch.object(hw.wifi, "_saved_wifi_profiles", AsyncMock(side_effect=[previous, connected])),
                patch.object(hw.wifi, "_active_wifi_uuid", AsyncMock(side_effect=[None, "new-uuid"])),
                patch.object(hw.wifi, "_persist_wifi_profile", AsyncMock(return_value="save failed")),
                patch("app.services.hardware._run_cmd", side_effect=run) as command,
            ):
                result = await hw.connect_wifi_async("Home", "password")
            self.assertTrue(result["ok"])
            self.assertEqual(result["warning"], "save failed")
            self.assertFalse(any("delete" in call.args for call in command.await_args_list))

        asyncio.run(scenario())

    def test_builtin_sink_uses_generic_pipewire_mpv_device(self):
        from app.services.hardware import HardwareService

        pactl_json = json.dumps(
            [
                {
                    "index": 47,
                    "name": "alsa_output.platform-c051000.sound-card.HiFi__hw_cd18781y_0__sink",
                    "description": "CD-18781Y Built-in Speaker",
                },
                {
                    "index": 62,
                    "name": "bluez_output.AA_BB_CC_11_22_33.a2dp-sink",
                    "description": "Marshall Stanmore III",
                },
            ]
        )

        async def fake_run_cmd(*args, **kwargs):
            if "get-default-sink" in args:
                return (0, "alsa_output.platform-c051000.sound-card.HiFi__hw_cd18781y_0__sink\n", "")
            return (0, pactl_json, "")

        hw = HardwareService()
        with (
            patch("app.services.hardware.IS_LINUX", True),
            patch("app.services.hardware.shutil.which", return_value="/usr/bin/pactl"),
            patch("app.services.hardware._run_cmd", side_effect=fake_run_cmd),
        ):
            sinks = asyncio.run(hw.list_audio_sinks_async())

        self.assertEqual(len(sinks), 2)
        self.assertEqual(sinks[0]["mpv_device"], "pipewire")
        self.assertFalse(sinks[0]["is_bluetooth"])
        self.assertEqual(sinks[1]["mpv_device"], "pipewire/bluez_output.AA_BB_CC_11_22_33.a2dp-sink")
        self.assertTrue(sinks[1]["is_bluetooth"])

    def test_weather_preserves_chinese_city_names_for_ui_and_tts(self):
        from app.services.weather_service import geocode_city, normalize_zh_city_name

        self.assertEqual(normalize_zh_city_name("Shenzhen"), "深圳")
        self.assertEqual(normalize_zh_city_name("Shanghai"), "上海")
        self.assertEqual(normalize_zh_city_name("深圳"), "深圳")

        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "results": [{"name": "Shenzhen", "latitude": 22.5431, "longitude": 114.0579}]
        }
        mock_client = MagicMock()
        mock_client.get = AsyncMock(return_value=mock_resp)

        with patch("app.services.weather_service.get_http_client", return_value=mock_client):
            geo = asyncio.run(geocode_city("深圳"))
            self.assertIsNotNone(geo)
            self.assertEqual(geo[0], "深圳")

    def test_photo_service_upload_dedup_path_guard_and_voice_capability(self):
        import os
        from app.services.photo_service import PhotoService
        from app.services.capability_registry import capability_registry

        # 1x1 valid PNG bytes
        tiny_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        with tempfile.TemporaryDirectory() as root:
            svc = PhotoService(Path(root))
            first = svc.save_uploaded_photo(tiny_png, "family.png")
            dup = svc.save_uploaded_photo(tiny_png, "family_copy.png")
            self.assertEqual(first["id"], dup["id"])
            self.assertEqual(first["url"], dup["url"])
            self.assertEqual(svc.list_photos()["count"], 1)
            path = svc.resolve_photo_path(first["id"])
            self.assertIsNotNone(path)
            st = path.stat()
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
            updated = svc.list_photos()["photos"][0]
            self.assertEqual(updated["id"], first["id"])
            self.assertNotEqual(updated["url"], first["url"])
            self.assertIsNone(svc.resolve_photo_path("../secret.yaml"))
            self.assertTrue(svc.delete_photo(first["id"]))
            self.assertEqual(svc.list_photos()["count"], 0)

        # Verify SSOT voice fast-path for photo frame
        hit_open = capability_registry.match_fast_path("打开电子相框")
        self.assertIsNotNone(hit_open)
        self.assertEqual(hit_open[0], "ui_set_standby_mode")
        self.assertEqual(hit_open[1]["mode"], "photo_frame")
        hit_next = capability_registry.match_fast_path("下一张照片")
        self.assertIsNotNone(hit_next)
        self.assertEqual(hit_next[0], "photo_frame_control")
        self.assertEqual(hit_next[1]["action"], "next")

    def test_photo_uploads_enforce_gallery_limit_concurrently(self):
        import io
        from concurrent.futures import ThreadPoolExecutor
        from PIL import Image
        from app.services.photo_service import PhotoService

        def png(color):
            output = io.BytesIO()
            Image.new("RGB", (16, 16), color).save(output, format="PNG")
            return output.getvalue()

        images = [png("red"), png("blue")]
        with tempfile.TemporaryDirectory() as root, patch("app.services.photo_service.MAX_PHOTOS", 1):
            svc = PhotoService(Path(root))
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(svc.save_uploaded_photo, data) for data in images]
                results = []
                for index, future in enumerate(futures):
                    try:
                        results.append((index, future.result()))
                    except ValueError:
                        pass
            self.assertEqual(len(results), 1)
            self.assertEqual(svc.list_photos()["count"], 1)
            index, first = results[0]
            self.assertEqual(svc.save_uploaded_photo(images[index])["id"], first["id"])

    def test_photo_control_validates_selection_and_wakes_display(self):
        from app.services.photo_service import PhotoService

        async def scenario():
            with tempfile.TemporaryDirectory() as root:
                svc = PhotoService(Path(root))
                gallery = {"photos": [{"id": "photo.jpg"}], "count": 1}
                with (
                    patch.object(svc, "list_photos", return_value=gallery),
                    patch.object(config_store, "config", AppConfig()),
                    patch.object(config_store, "patch", AsyncMock()) as patch_config,
                    patch("app.services.photo_service.hardware_service.wake_screen", AsyncMock(return_value={"screen_on": True, "error": None})) as wake,
                    patch("app.services.photo_service.ws_hub.broadcast", AsyncMock()) as broadcast,
                ):
                    self.assertFalse((await svc.control("select", "missing.jpg"))["ok"])
                    self.assertFalse((await svc.control("next"))["ok"])
                    wake.assert_not_awaited()
                    broadcast.assert_not_awaited()
                    self.assertTrue((await svc.control("select", "photo.jpg"))["ok"])
                    patch_config.assert_awaited_once_with({"ui": {"standby_mode": "photo_frame"}})
                    wake.assert_awaited_once()
                    broadcast.assert_awaited_once_with("photo_control", {"action": "select", "photo_id": "photo.jpg"})

        asyncio.run(scenario())

    def test_canceled_hardware_command_reaps_subprocess(self):
        from app.services.wifi_service import default_run_cmd

        async def scenario():
            proc = MagicMock()
            proc.returncode = None
            started = asyncio.Event()

            async def communicate():
                started.set()
                await asyncio.Event().wait()

            proc.communicate = AsyncMock(side_effect=communicate)
            proc.wait = AsyncMock(return_value=-9)
            with patch("app.services.wifi_service.asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
                task = asyncio.create_task(default_run_cmd("nmcli"))
                await started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            proc.kill.assert_called_once()
            proc.wait.assert_awaited_once()

        asyncio.run(scenario())

    def test_orphan_mpv_reaper_uses_exact_socket_pattern(self):
        import subprocess

        player = MpvPlayer()
        with (
            patch("app.services.mpv_player.IS_LINUX", True),
            patch.object(config_store.config.music, "mpv_socket", "/tmp/thinksmart-mpv.sock"),
            patch("app.services.mpv_player.subprocess.run") as run,
        ):
            player._reap_stale_socket_mpv()
            args = run.call_args.args[0]
            self.assertEqual(args[:3], ["pkill", "-f", "--"])
            pattern = args[3]
            self.assertTrue(pattern.startswith("^"))
            self.assertIn(r"thinksmart\-mpv\.sock", pattern)
            run.side_effect = subprocess.TimeoutExpired("pkill", 2)
            player._reap_stale_socket_mpv()

    def test_playlist_queue_replacement_next_autoskip_and_shuffle_history(self):
        async def scenario():
            player = MpvPlayer()
            tracks = [
                {"id": 101, "name": "Song A"},
                {"id": 102, "name": "Song B (VIP)"},
                {"id": 103, "name": "Song C"},
                {"id": 104, "name": "Song D"},
            ]
            urls = {101: "http://a", 102: None, 103: "http://c", 104: "http://d", 200: "http://inserted"}
            with (
                patch("app.services.mpv_player.HAS_MPV", False),
                patch("app.services.mpv_player.ws_hub.broadcast", AsyncMock()),
                patch.object(player, "_write_state_file"),
                patch("app.services.mpv_player.netease_service.get_track_url", side_effect=lambda tid: urls.get(tid)),
            ):
                # Play from a list replaces stale history queue and positions queue_index at track 0.
                player.queue = [{"id": 999, "name": "Old Song"}]
                player.queue_index = 0
                res = await player.play_from_queue(tracks[0], queue=tracks)
                self.assertEqual([t["id"] for t in player.queue], [101, 102, 103, 104])
                self.assertEqual(player.queue_index, 0)
                self.assertEqual(res["track"]["id"], 101)

                # Next in list mode skips unavailable Song B (102) and advances directly to Song C (103).
                res = await player.next_track()
                self.assertEqual(res["track"]["id"], 103)
                self.assertEqual(player.queue_index, 2)

                # Single-song insert goes right after current track (index 3) so Next continues playlist.
                await player.play_from_queue({"id": 200, "name": "Inserted"}, queue=None)
                self.assertEqual([t["id"] for t in player.queue], [101, 102, 103, 200, 104])
                self.assertEqual(player.queue_index, 3)

                # Play All with skip_unavailable skips unavailable first track (102).
                res = await player.play_from_queue(tracks[1], queue=tracks[1:], skip_unavailable=True)
                self.assertEqual(res["track"]["id"], 103)
                self.assertEqual([t["id"] for t in player.queue], [102, 103, 104])

                # Shuffle next records history so prev_track returns to the exact previous track.
                player.play_mode = "shuffle"
                res = await player.next_track()
                self.assertEqual(res["track"]["id"], 104)
                res = await player.prev_track()
                self.assertEqual(res["track"]["id"], 103)

        asyncio.run(scenario())

    def test_mpv_unduck_preserves_saved_volume_on_error_and_resume_stays_ducked(self):
        async def scenario():
            player = MpvPlayer()
            player._loaded = True
            player.is_playing = False
            player._duck_depth = 1
            player._saved_volume = None

            commands = []

            async def fake_send(cmd):
                commands.append(cmd)
                if cmd == ["get_property", "volume"]:
                    return {"error": "success", "data": 82.0}
                return {"error": "success"}

            with (
                patch("app.services.mpv_player.HAS_MPV", True),
                patch("app.services.mpv_player.ws_hub.broadcast", AsyncMock()),
                patch.object(player, "_write_state_file"),
                patch.object(player, "_send_cmd", side_effect=fake_send),
            ):
                # Resuming while ducked must lower volume before unpausing.
                await player.toggle_pause()
                self.assertEqual(player._saved_volume, 82.0)
                self.assertTrue(any(c[:2] == ["set_property", "volume"] and c[2] <= 20.0 for c in commands))

            # If unduck IPC command fails, _saved_volume must NOT be discarded.
            with (
                patch("app.services.mpv_player.HAS_MPV", True),
                patch.object(player, "_send_cmd", AsyncMock(return_value={"error": "mpv timeout"})),
            ):
                await player.unduck()
                self.assertEqual(player._saved_volume, 82.0)

        asyncio.run(scenario())

    def test_system_router_validation_photo_thumbnails_and_deploy_guards(self):
        import io
        from fastapi.testclient import TestClient
        from PIL import Image
        from app.main import app
        from app.services.photo_service import PhotoService

        client = TestClient(app)
        # Invalid PATCH config returns 422 instead of 500
        resp = client.patch("/api/system/config", json={"screen": {"brightness": 999}})
        self.assertEqual(resp.status_code, 422)

        # Invalid Bluetooth MAC returns 422
        resp = client.post("/api/system/bluetooth/connect", json={"mac": "not-a-mac"})
        self.assertEqual(resp.status_code, 422)

        # PhotoService generates resized JPEG thumbnails for settings grid
        buf = io.BytesIO()
        Image.new("RGB", (800, 600), "navy").save(buf, format="PNG")
        with tempfile.TemporaryDirectory() as root:
            svc = PhotoService(Path(root))
            saved = svc.save_uploaded_photo(buf.getvalue(), "big.png")
            path = svc.resolve_photo_path(saved["id"])
            self.assertIsNotNone(path)
            thumb_bytes = svc.get_thumbnail_bytes(path, 320)
            self.assertIsNotNone(thumb_bytes)
            with Image.open(io.BytesIO(thumb_bytes)) as thumb:
                self.assertLessEqual(max(thumb.size), 320)

        # Deploy guards: activate-kiosk disables system screen-wake.service & backend has StartLimitIntervalSec=0
        repo_root = Path(__file__).resolve().parent.parent.parent
        activate_sh = (repo_root / "deploy" / "scripts" / "activate-kiosk.sh").read_text(encoding="utf-8")
        self.assertIn("system_legacy=", activate_sh)
        self.assertIn("screen-wake", activate_sh)
        backend_unit = (repo_root / "deploy" / "systemd" / "thinksmart-backend.service").read_text(encoding="utf-8")
        self.assertIn("StartLimitIntervalSec=0", backend_unit)

    def test_scheduled_screen_on_off_and_idle_sleep_suppression(self):
        from datetime import datetime
        from fastapi.testclient import TestClient
        from pydantic import ValidationError
        from app.config import ScreenConfig
        from app.main import app
        from app.services.hardware import is_in_schedule_on_window
        from app.services.voice_agent import voice_agent

        # 1. Config validation normalizes single-digit hour, rejects invalid HH:MM & equal on/off when enabled
        cfg = ScreenConfig(schedule_enabled=True, schedule_on_time="7:30", schedule_off_time="23:05")
        self.assertEqual(cfg.schedule_on_time, "07:30")
        self.assertEqual(cfg.schedule_off_time, "23:05")
        with self.assertRaises(ValidationError):
            ScreenConfig(schedule_on_time="25:00")
        with self.assertRaises(ValidationError):
            ScreenConfig(schedule_off_time="not-a-time")
        with self.assertRaises(ValidationError):
            ScreenConfig(schedule_enabled=True, schedule_on_time="08:00", schedule_off_time="08:00")

        # API PATCH rejects both equal on/off and invalid HH:MM with clean JSON 422 (no ValueError ctx/input)
        client = TestClient(app)
        for bad_screen in (
            {"schedule_enabled": True, "schedule_on_time": "09:00", "schedule_off_time": "09:00"},
            {"schedule_enabled": True, "schedule_on_time": "25:00", "schedule_off_time": "23:00"},
        ):
            resp = client.patch("/api/system/config", json={"screen": bad_screen})
            self.assertEqual(resp.status_code, 422)
            detail = resp.json()["detail"]
            self.assertIsInstance(detail, list)
            self.assertNotIn("ctx", detail[0])
            self.assertNotIn("input", detail[0])

        # Legacy invalid config on disk degrades schedule_enabled=False instead of blocking idle sleep
        with tempfile.TemporaryDirectory() as legacy_root:
            legacy_path = Path(legacy_root) / "config.yaml"
            legacy_path.write_text(
                "screen:\n  auto_sleep_seconds: 120\n  schedule_enabled: true\n  schedule_on_time: '08:00'\n  schedule_off_time: '08:00'\n",
                encoding="utf-8",
            )
            with patch("app.config.CONFIG_PATH", legacy_path):
                legacy_store = ConfigStore()
                self.assertFalse(legacy_store.config.screen.schedule_enabled)
                self.assertEqual(legacy_store.config.screen.auto_sleep_seconds, 120)

        # 2. Overnight window helper (e.g. ON 22:00, OFF 06:00)
        self.assertTrue(is_in_schedule_on_window(23 * 60, 22 * 60, 6 * 60))
        self.assertTrue(is_in_schedule_on_window(5 * 60 + 59, 22 * 60, 6 * 60))
        self.assertFalse(is_in_schedule_on_window(6 * 60, 22 * 60, 6 * 60))
        self.assertFalse(is_in_schedule_on_window(12 * 60, 22 * 60, 6 * 60))
        self.assertIsNone(is_in_schedule_on_window(12 * 60, 8 * 60, 8 * 60))

        async def scenario(store):
            hw = HardwareService()
            hw._screen_on = True
            fail_next_sleep = [True]

            async def mock_sleep(*, _from_schedule=False):
                if not _from_schedule:
                    hw._clear_pending_schedule_action()
                if fail_next_sleep[0]:
                    fail_next_sleep[0] = False
                    return {"screen_on": True, "brightness": 70, "error": "Backlight write busy"}
                hw._screen_on = False
                return {"screen_on": False, "brightness": 0, "error": None}

            async def mock_wake(*, _from_schedule=False):
                if not _from_schedule:
                    hw._clear_pending_schedule_action()
                hw._screen_on = True
                return {"screen_on": True, "brightness": 70, "error": None}

            hw.sleep_screen = AsyncMock(side_effect=mock_sleep)
            hw.wake_screen = AsyncMock(side_effect=mock_wake)

            with patch("app.services.hardware.config_store", store), patch("app.services.voice_agent.config_store", store):
                await store.patch({
                    "screen": {
                        "auto_sleep_seconds": 10,
                        "schedule_enabled": True,
                        "schedule_on_time": "07:30",
                        "schedule_off_time": "23:00",
                    }
                })

                # Cold start inside OFF window (02:00): pure edge semantics keeps screen ON until next edge
                await hw._evaluate_screen_schedule(datetime(2026, 12, 28, 2, 0), mono_now=10.0)
                hw.sleep_screen.assert_not_called()
                self.assertTrue(hw._screen_on)

                # Re-baseline inside ON window (22:59): does not trigger immediately
                hw._last_schedule_in_on_window = None
                await hw._evaluate_screen_schedule(datetime(2026, 12, 28, 22, 59), mono_now=100.0)
                hw.sleep_screen.assert_not_called()

                # Crossing OFF boundary (23:00): first backlight write fails -> pending retry scheduled
                await hw._evaluate_screen_schedule(datetime(2026, 12, 28, 23, 0), mono_now=101.0)
                self.assertEqual(hw.sleep_screen.await_count, 1)
                self.assertTrue(hw._screen_on)
                self.assertEqual(hw._pending_schedule_action, "sleep")

                # Before retry interval (103.0 < 106.0): does not spam
                await hw._evaluate_screen_schedule(datetime(2026, 12, 28, 23, 0), mono_now=103.0)
                self.assertEqual(hw.sleep_screen.await_count, 1)

                # After retry interval (106.5 >= 106.0): retries and succeeds
                await hw._evaluate_screen_schedule(datetime(2026, 12, 28, 23, 0), mono_now=106.5)
                self.assertEqual(hw.sleep_screen.await_count, 2)
                self.assertFalse(hw._screen_on)
                self.assertIsNone(hw._pending_schedule_action)

                # Manual wake during OFF window (23:15): schedule must NOT fight user
                await hw.wake_screen()
                await hw._evaluate_screen_schedule(datetime(2026, 12, 28, 23, 15), mono_now=200.0)
                self.assertEqual(hw.sleep_screen.await_count, 2)

                # Crossing ON boundary (07:30) while sleeping: wakes once
                hw._screen_on = False
                await hw._evaluate_screen_schedule(datetime(2026, 12, 29, 7, 30), mono_now=300.0)
                self.assertEqual(hw.wake_screen.await_count, 2)
                self.assertTrue(hw._screen_on)

                # Idle auto-sleep is suppressed while effective schedule is enabled
                hw._last_activity = 0.0
                with patch("app.services.hardware.IS_LINUX", False), patch("app.services.hardware.asyncio.sleep", side_effect=asyncio.CancelledError):
                    with self.assertRaises(asyncio.CancelledError):
                        await hw._proximity_loop()
                self.assertEqual(hw.sleep_screen.await_count, 2)

                # Disabling schedule resets last_activity so screen doesn't immediately sleep
                prev = store.config.model_copy(deep=True)
                saved = await store.patch({"screen": {"schedule_enabled": False}})
                await hw.on_config_updated(prev, saved)
                self.assertGreater(hw._last_activity, 0.0)
                self.assertIsNone(hw._last_schedule_in_on_window)

                # Voice tool rejects equal on/off times explicitly
                bad_res = await voice_agent.execute_tool(
                    "display_set_schedule",
                    {"enabled": True, "on_time": "08:00", "off_time": "8:00"},
                )
                self.assertFalse(bad_res["ok"])
                self.assertIn("不能相同", bad_res["spoken"])

                # Voice tool updates valid schedule config cleanly
                res = await voice_agent.execute_tool(
                    "display_set_schedule",
                    {"enabled": True, "on_time": "8:00", "off_time": "22:30"},
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["schedule_enabled"])
                self.assertEqual(res["schedule_on_time"], "08:00")
                self.assertEqual(res["schedule_off_time"], "22:30")

        with tempfile.TemporaryDirectory() as root, patch("app.config.CONFIG_PATH", Path(root) / "config.yaml"):
            asyncio.run(scenario(ConfigStore()))

    def test_debug_log_default_off_toggle_and_clear_api(self):
        import logging
        from app.utils import debug_log

        self.assertFalse(AppConfig().server.debug_log_to_disk)
        with tempfile.TemporaryDirectory() as root:
            log_dir = Path(root) / "logs"
            log_file = log_dir / "debug.log"
            with (
                patch.object(debug_log, "DEBUG_LOG_DIR", log_dir),
                patch.object(debug_log, "DEBUG_LOG_PATH", log_file),
            ):
                try:
                    debug_log.apply_debug_log_setting(False)
                    self.assertFalse(debug_log.get_debug_log_status()["enabled"])
                    self.assertFalse(log_file.exists())

                    debug_log.apply_debug_log_setting(True)
                    self.assertTrue(debug_log.get_debug_log_status()["enabled"])
                    logging.getLogger("thinksmart.test_debug_log").warning("probe-emmc-debug-line")
                    self.assertTrue(log_file.exists())
                    self.assertIn("probe-emmc-debug-line", log_file.read_text(encoding="utf-8"))
                    status = debug_log.get_debug_log_status()
                    self.assertTrue(status["exists"])
                    self.assertGreater(status["size_bytes"], 0)

                    debug_log.apply_debug_log_setting(False)
                    self.assertFalse(debug_log.get_debug_log_status()["enabled"])
                    cleared = debug_log.clear_debug_log()
                    self.assertFalse(cleared["exists"])
                    self.assertEqual(cleared["size_bytes"], 0)
                finally:
                    debug_log.apply_debug_log_setting(False)

    def test_voice_mute_and_debug_log_capabilities_and_fast_paths(self):
        from app.services.capability_registry import capability_registry
        from app.services.voice_agent import voice_agent

        async def scenario(store: ConfigStore):
            self.assertEqual(capability_registry.match_fast_path("静音"), ("audio_set_volume", {"mute": True}))
            self.assertEqual(capability_registry.match_fast_path("取消静音"), ("audio_set_volume", {"mute": False}))
            self.assertEqual(capability_registry.match_fast_path("切换到时钟。"), ("ui_set_standby_mode", {"mode": "clock"}))
            self.assertEqual(capability_registry.match_fast_path("切到时钟"), ("ui_set_standby_mode", {"mode": "clock"}))
            self.assertEqual(capability_registry.match_fast_path("打开时钟"), ("ui_set_standby_mode", {"mode": "clock"}))
            self.assertEqual(capability_registry.match_fast_path("切换到相框。"), ("ui_set_standby_mode", {"mode": "photo_frame"}))
            self.assertEqual(
                capability_registry.match_fast_path("开启调试日志"),
                ("system_set_debug_log", {"enabled": True}),
            )
            self.assertEqual(
                capability_registry.match_fast_path("关闭调试日志"),
                ("system_set_debug_log", {"enabled": False}),
            )

            with (
                patch("app.services.voice_agent.config_store", store),
                patch("app.services.voice_agent.hardware_service.set_mute_async", new=AsyncMock(return_value={"volume": 40, "muted": True})) as set_mute,
            ):
                res = await voice_agent.execute_tool("audio_set_volume", {"mute": True})
                self.assertEqual(res["spoken"], "已静音。")
                set_mute.assert_awaited_once_with(True)

                res_on = await voice_agent.execute_tool("system_set_debug_log", {"enabled": True})
                self.assertTrue(res_on["ok"])
                self.assertTrue(store.config.server.debug_log_to_disk)

                res_off = await voice_agent.execute_tool("system_set_debug_log", {"enabled": False})
                self.assertTrue(res_off["ok"])
                self.assertFalse(store.config.server.debug_log_to_disk)

        with tempfile.TemporaryDirectory() as root, patch("app.config.CONFIG_PATH", Path(root) / "config.yaml"):
            asyncio.run(scenario(ConfigStore()))

    def test_voice_music_play_rejects_mismatched_artist_and_unrelated_medley(self):
        from app.services.voice_agent import voice_agent

        async def scenario():
            # 1) Counterfeit & cover results for Jay Chou's 双截棍 must NOT play Jinhua Jue
            jay_results = [
                {"id": 1, "name": "双截棍", "artists": "Jinhua Jue"},
                {"id": 2, "name": "双截棍 (Live)", "artists": "华晨宇"},
                {"id": 3, "name": "该怎么停在你心中", "artists": "周杰伦."},
                {"id": 4, "name": "双截棍 (DJ伴奏版)", "artists": "DJ天强"},
            ]
            with (
                patch("app.services.voice_agent.netease_service.search", return_value=jay_results),
                patch("app.services.voice_agent.mpv_player.play_from_queue", new=AsyncMock()) as play_mock,
            ):
                for args in (
                    {"artist": "周杰伦", "title": "双截棍"},
                    {"query": "周杰伦的双截棍"},
                    {"query": "周杰伦 双截棍"},
                ):
                    res = await voice_agent.execute_tool("music_play", args)
                    self.assertFalse(res["ok"])
                    self.assertIn("没有找到", res["spoken"])
                play_mock.assert_not_awaited()

            # 2) Unrelated medley (古巨基 - 情歌王) for 任贤齐的大海 must NOT play
            ren_results = [{"id": 10, "name": "情歌王", "artists": "古巨基"}]
            with (
                patch("app.services.voice_agent.netease_service.search", return_value=ren_results),
                patch("app.services.voice_agent.mpv_player.play_from_queue", new=AsyncMock()) as play_mock,
            ):
                res = await voice_agent.execute_tool("music_play", {"artist": "任贤齐", "title": "大海"})
                self.assertFalse(res["ok"])
                self.assertIn("任贤齐", res["spoken"])
                self.assertIn("大海", res["spoken"])
                play_mock.assert_not_awaited()

            # 3) Exact studio original beats Live/DJ covers, and titles with "的" still match
            valid_results = [
                {"id": 20, "name": "大海 (DJ版)", "artists": "张雨生"},
                {"id": 21, "name": "大海 (Live)", "artists": "张雨生"},
                {"id": 22, "name": "大海", "artists": "张雨生"},
            ]
            with (
                patch("app.services.voice_agent.netease_service.search", return_value=valid_results),
                patch("app.services.voice_agent.mpv_player.play_from_queue", new=AsyncMock(return_value={"ok": True})) as play_mock,
            ):
                res = await voice_agent.execute_tool("music_play", {"artist": "张雨生", "title": "大海"})
                self.assertTrue(res["ok"])
                self.assertEqual(play_mock.await_args.args[0]["id"], 22)

            de_title_results = [{"id": 30, "name": "隐形的翅膀", "artists": "张韶涵"}]
            with (
                patch("app.services.voice_agent.netease_service.search", return_value=de_title_results),
                patch("app.services.voice_agent.mpv_player.play_from_queue", new=AsyncMock(return_value={"ok": True})) as play_mock,
            ):
                res = await voice_agent.execute_tool("music_play", {"query": "隐形的翅膀"})
                self.assertTrue(res["ok"])
                self.assertEqual(play_mock.await_args.args[0]["id"], 30)

        asyncio.run(scenario())

    def test_weather_fresh_cache_mpv_idle_stop_and_photo_upload_size_guard(self):
        from fastapi import HTTPException
        from types import SimpleNamespace
        from app.routers.photos import _check_upload_content_length
        from app.services import weather_service

        # 1. Photo upload rejects Content-Length > 32 MiB before buffering into /tmp tmpfs
        ok_req = SimpleNamespace(headers={"content-length": str(1024 * 1024)})
        _check_upload_content_length(ok_req)
        huge_req = SimpleNamespace(headers={"content-length": str(40 * 1024 * 1024)})
        with self.assertRaises(HTTPException) as ctx:
            _check_upload_content_length(huge_req)
        self.assertEqual(ctx.exception.status_code, 413)

        # 2. Idle MpvPlayer.stop() never spawns mpv subprocess
        async def mpv_scenario(state_path: Path):
            with (
                patch("app.services.mpv_player.STATE_PATH", state_path),
                patch("app.services.mpv_player.HAS_MPV", True),
            ):
                player = MpvPlayer()
                with (
                    patch.object(player, "_send_cmd", new=AsyncMock()) as send_cmd,
                    patch("app.services.mpv_player.ws_hub.broadcast", new=AsyncMock()),
                ):
                    await player.stop()
                    send_cmd.assert_not_awaited()

        with tempfile.TemporaryDirectory() as root:
            asyncio.run(mpv_scenario(Path(root) / "music.json"))

        # 3. weather_service serves fresh cache within TTL without re-hitting upstream
        async def weather_scenario():
            fetch_calls = 0
            weather_service._weather_cache.clear()
            weather_service._geocode_cache.clear()

            class _Resp:
                status_code = 200

                def raise_for_status(self):
                    pass

                def json(self):
                    return {
                        "current": {"temperature_2m": 22.0, "relative_humidity_2m": 50, "apparent_temperature": 22.0, "weather_code": 0, "wind_speed_10m": 5.0},
                        "daily": {"temperature_2m_max": [25.0, 26.0], "temperature_2m_min": [16.0, 17.0], "weather_code": [0, 1], "precipitation_probability_max": [0, 10]},
                    }

            class _Client:
                async def get(self, *_a, **_kw):
                    nonlocal fetch_calls
                    fetch_calls += 1
                    return _Resp()

            with patch("app.services.weather_service.get_http_client", return_value=_Client()):
                first = await weather_service.fetch_weather()
                second = await weather_service.fetch_weather()
                self.assertEqual(fetch_calls, 1)
                self.assertEqual(first["temp"], 22.0)
                self.assertEqual(second["temp"], 22.0)
            weather_service._weather_cache.clear()

        asyncio.run(weather_scenario())
