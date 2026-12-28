import asyncio
import importlib.util
import json
import tempfile
import threading
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import numpy as np

from app.config import AppConfig, ConfigStore, MusicConfig, config_store
from app.services.asr_client import _run_stream
from app.services.hardware import DMIC_GAIN, HardwareService
from app.services.mpv_player import MpvPlayer
from app.services.netease import NetEaseService
from app.services.tts_service import TtsService, WAKE_ACK_WAV
from app.services.vcnl4200 import Vcnl4200
from app.services.voice_listener import VoiceListener, _open_input_stream


class DeviceReliabilityTests(unittest.TestCase):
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
        reference = rng.integers(-10000, 10000, size=(1600 * 100, 2), dtype=np.int16)
        echo = np.zeros(reference.shape, dtype=np.float32)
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
                patch.object(launcher, "run_kiosk", side_effect=[1, 0]) as run,
            ):
                self.assertEqual(launcher.main(), 0)
            self.assertEqual([call.args[0] for call in run.call_args_list], ["gpu", "software"])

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
        with patch.object(hw, "_find_backlight_path", return_value=None), patch("app.services.hardware.IS_LINUX", False):
            asyncio.run(hw.on_config_updated(previous, updated))
        self.assertEqual(hw._brightness, 70)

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
                with patch("app.config.os.replace", side_effect=OSError("simulated disk failure")):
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
        from app.services.tts_service import _runtime_temp_dir

        with tempfile.TemporaryDirectory() as runtime_dir:
            with (
                patch("app.services.tts_service.platform.system", return_value="Linux"),
                patch.dict("os.environ", {"XDG_RUNTIME_DIR": runtime_dir}, clear=False),
            ):
                self.assertEqual(_runtime_temp_dir(), runtime_dir)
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
