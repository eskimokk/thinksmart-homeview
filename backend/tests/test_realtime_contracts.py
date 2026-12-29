import asyncio
import base64
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

from app.config import ConfigStore, config_store
from app.services.asr_client import pcm16_to_wav
from app.services.echo_cancellation import SpeakerEchoCancellation
from app.services.hardware import HardwareService
from app.services.mpv_player import MpvPlayer
from app.services.tts_service import ASR_ACK_WAV, WAKE_ACK_WAV, TtsService
from app.services.voice_agent import voice_agent
from app.services.voice_capture import CapturedAudio, play_capture_prompt
from app.services.voice_listener import VoiceListener


class RealtimeContracts(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_boundary_keeps_first_command_block_and_trims_before_vad(self):
        for echo_enabled in (False, True):
            with self.subTest(echo_enabled=echo_enabled):
                queue = asyncio.Queue()
                old = CapturedAudio(np.full(1600, -1), 20.05, 19.95)
                crossing = CapturedAudio(np.arange(1600), 20.1, 20.05)
                after = CapturedAudio(np.ones(1600), 20.25, 20.15)

                async def play():
                    # Both the read and playback become ready in the same loop
                    # iteration. Callback arrival does not tell us when PCM began.
                    queue.put_nowait(old)
                    queue.put_nowait(crossing)
                    queue.put_nowait(after)

                echo = AsyncMock() if echo_enabled else None
                with patch("app.services.voice_capture.time", SimpleNamespace(monotonic=lambda: 20.0)):
                    window = await play_capture_prompt(queue, play, echo, asyncio.Event())
                self.assertIsNotNone(window)
                self.assertIs(await asyncio.wait_for(window.get(), 0.5), crossing)
                # Keep exactly 50 ms from the block, after full-block AEC.
                self.assertEqual(len(window.command_samples(crossing, crossing.samples, 16000)), 800)
                self.assertIs(await asyncio.wait_for(window.get(), 0.5), after)

    async def test_stop_during_prompt_releases_playback_and_capture_reader(self):
        queue = asyncio.Queue()
        stop = asyncio.Event()
        started = asyncio.Event()
        closed = asyncio.Event()

        async def play():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        task = asyncio.create_task(play_capture_prompt(queue, play, AsyncMock(), stop))
        await started.wait()
        stop.set()
        self.assertIsNone(await asyncio.wait_for(task, 0.5))
        self.assertTrue(closed.is_set())
        queue.put_nowait("next owner")
        self.assertEqual(await queue.get(), "next owner")

    async def test_idle_reference_stays_attached_but_raw_frames_never_arm_barge_in(self):
        listener = VoiceListener()
        frame = CapturedAudio(np.zeros((1600, 2), np.float32), 10.0)
        clock = SimpleNamespace(monotonic=lambda: 10.0)
        with (
            patch("app.services.echo_cancellation.SpeexEchoCanceller", Mock()),
            patch("app.services.echo_cancellation.time", clock),
            patch("app.services.voice_listener._native_aec_output", return_value=True),
            patch("app.services.voice_listener.tts_service.echo_guard_active", return_value=True),
            patch.object(config_store.config.voice, "aec_enabled", True),
            patch.object(config_store.config.voice, "barge_in_enabled", True),
            patch.object(config_store.config.music, "audio_device", "pipewire"),
        ):
            echo = SpeakerEchoCancellation("test-speaker", 2)
            echo.task = asyncio.create_task(asyncio.sleep(60))
            listener._echo = echo
            listener._using_aec_mic = echo.active = True
            echo.last_reference_at = 8.0
            try:
                # Health expires even before the next capture callback.
                self.assertTrue(listener._kws_blocked())
                self.assertIs(await echo.clean(frame), frame.samples)
                self.assertFalse(echo.active)
                self.assertFalse(echo.task.done())
                self.assertFalse(echo.reference_stalled(rendering=False))
                self.assertFalse(echo.reference_stalled(rendering=True))
                clock.monotonic = lambda: 12.1
                self.assertTrue(echo.reference_stalled(rendering=True))
                echo.last_reference_at = 12.1
                self.assertFalse(echo.reference_stalled(rendering=True))
            finally:
                echo.task.cancel()
                await asyncio.gather(echo.task, return_exceptions=True)

    async def test_status_never_waits_for_dsp_worker(self):
        listener = VoiceListener()
        held = threading.Event()
        release = threading.Event()

        def hold_dsp():
            with listener._frontend._lock:
                held.set()
                release.wait(2)

        worker = asyncio.create_task(asyncio.to_thread(hold_dsp))
        try:
            self.assertTrue(await asyncio.to_thread(held.wait, 1))
            status = await asyncio.wait_for(asyncio.to_thread(listener.get_status), 0.5)
            self.assertIn("enc_model_loaded", status["audio_frontend"])
            self.assertFalse(release.is_set())
        finally:
            release.set()
            await worker

    async def test_aec_status_distinguishes_idle_monitor_from_missing_reference(self):
        listener = VoiceListener()
        clock = SimpleNamespace(monotonic=lambda: 10.0)
        with (
            patch("app.services.echo_cancellation.SpeexEchoCanceller", Mock()),
            patch("app.services.echo_cancellation.time", clock),
            patch("app.services.voice_listener.tts_service.is_speaking", return_value=False),
            patch("app.services.voice_listener.mpv_player.is_playing", False),
            patch.object(config_store.config.voice, "aec_enabled", True),
            patch.object(config_store.config.music, "audio_device", "pipewire"),
        ):
            echo = SpeakerEchoCancellation("test-speaker", 2)
            echo.task = asyncio.create_task(asyncio.sleep(60))
            echo.process = SimpleNamespace(returncode=None)
            listener._echo = echo
            listener._kws_running = True
            try:
                status = listener.get_status()["audio_frontend"]
                self.assertFalse(status["aec_active"])
                self.assertTrue(status["aec_standby"])
                with patch("app.services.voice_listener.mpv_player.is_playing", True):
                    status = listener.get_status()["audio_frontend"]
                    self.assertFalse(status["aec_active"])
                    self.assertFalse(status["aec_standby"])
                    echo.last_reference_at = 10.0
                    listener._using_aec_mic = True
                    status = listener.get_status()["audio_frontend"]
                    self.assertTrue(status["aec_active"])
                    self.assertFalse(status["aec_standby"])
                echo.process.returncode = 1
                echo.last_reference_at = 8.0
                self.assertFalse(listener.get_status()["audio_frontend"]["aec_standby"])
            finally:
                echo.task.cancel()
                await asyncio.gather(echo.task, return_exceptions=True)

    async def test_audio_event_burst_retains_source_change_and_eof_backs_off(self):
        hw = HardwareService()
        stream = asyncio.StreamReader()
        stream.feed_data(b"Event 'change' on source #1\nEvent 'change' on sink #2\n")
        async def close_after_reconcile(*, check_dmic):
            if refresh.await_count == 2:
                stream.feed_eof()

        with patch.object(hw, "_refresh_audio_state", AsyncMock(side_effect=close_after_reconcile)) as refresh:
            await asyncio.wait_for(hw._watch_audio_events(stream), 1)
            self.assertEqual([c.kwargs["check_dmic"] for c in refresh.await_args_list], [True, True])

        closed = asyncio.StreamReader()
        closed.feed_eof()
        sleeps = []

        async def sleep(delay):
            sleeps.append(delay)
            if len(sleeps) == 3:
                raise asyncio.CancelledError

        with (
            patch("app.services.hardware.shutil.which", return_value="/usr/bin/pactl"),
            patch("app.services.hardware.asyncio.create_subprocess_exec", AsyncMock(
                return_value=SimpleNamespace(stdout=closed, returncode=0),
            )),
            patch("app.services.hardware.asyncio.sleep", side_effect=sleep),
            patch.object(hw, "_refresh_audio_state", AsyncMock()) as refresh,
        ):
            with self.assertRaises(asyncio.CancelledError):
                await hw._audio_loop()
        self.assertEqual(sleeps, [1.0, 2.0, 4.0])
        self.assertEqual(refresh.await_count, 3)
        self.assertTrue(all(call.kwargs["check_dmic"] for call in refresh.await_args_list))

    async def test_tts_reuses_one_stream_when_player_start_fails(self):
        pcm = b"\x01\x02" * 300
        wav = pcm16_to_wav(pcm, sample_rate=24000, channels=1)
        parts = (wav[:2], wav[2:13], wav[13:47], wav[47:])

        class Response:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                pass

            async def aiter_lines(self):
                for part in parts:
                    chunk = {"output": {"audio": {"data": base64.b64encode(part).decode()}}}
                    yield "data: " + json.dumps(chunk)
                yield "data: [DONE]"

        http = Mock()
        http.stream.return_value = Response()
        tts = TtsService()
        gen = tts.begin_playback()
        wait_prompt = AsyncMock()

        async def play_file(path, expected_gen):
            self.assertEqual(path.read_bytes(), wav)
            self.assertEqual(expected_gen, gen)
            return True

        with (
            patch.object(config_store.config.voice, "tts_enabled", True),
            patch.object(config_store.config.voice, "dashscope_api_key", "test"),
            patch("app.services.tts_service.get_http_client", return_value=http),
            patch("app.services.tts_service._resolve_raw_stream_player_cmd", return_value=["pw-cat"]),
            patch("app.services.tts_service.asyncio.create_subprocess_exec", side_effect=OSError("unavailable")),
            patch.object(tts, "play_wav_file", side_effect=play_file) as fallback,
        ):
            self.assertTrue(await tts.speak_text("回复", expected_gen=gen, before_play=wait_prompt))
        http.stream.assert_called_once()
        wait_prompt.assert_awaited_once()
        fallback.assert_awaited_once()
        self.assertFalse(tts.is_speaking())
        self.assertIn("first_pcm_ms", tts.last_speech_timing)

    async def test_tts_stalled_pipe_is_reaped_without_replaying(self):
        tts = TtsService()

        async def pcm(_text):
            yield b"\x01\x02" * 300

        async def stall():
            await asyncio.Event().wait()

        stdin = Mock(drain=AsyncMock(side_effect=stall))
        proc = Mock(stdin=stdin, returncode=None, wait=AsyncMock(return_value=-15))
        proc.terminate = Mock(side_effect=lambda: setattr(proc, "returncode", -15))
        with (
            patch.object(config_store.config.voice, "tts_enabled", True),
            patch.object(config_store.config.voice, "dashscope_api_key", "test"),
            patch.object(tts, "_pcm_chunks", pcm),
            patch("app.services.tts_service.PLAYER_IO_TIMEOUT", 0.01),
            patch("app.services.tts_service._resolve_raw_stream_player_cmd", return_value=["pw-cat"]),
            patch("app.services.tts_service.asyncio.create_subprocess_exec", return_value=proc),
            patch.object(tts, "play_wav_file", AsyncMock()) as fallback,
        ):
            self.assertFalse(await asyncio.wait_for(tts.speak_text("回复"), 0.5))
        stdin.write.assert_called_once()
        proc.terminate.assert_called_once()
        fallback.assert_not_awaited()
        self.assertFalse(tts.is_speaking())
        self.assertFalse(tts._active_procs)

    async def test_tts_fetches_pcm_during_prompt_but_waits_to_play(self):
        tts = TtsService()
        prompt = asyncio.Event()
        received = asyncio.Event()

        async def pcm(_text):
            received.set()
            yield b"\x01\x02" * 300

        stdin = Mock(drain=AsyncMock())

        async def wait():
            proc.returncode = 0
            return 0

        proc = Mock(stdin=stdin, returncode=None, wait=AsyncMock(side_effect=wait))
        with (
            patch.object(config_store.config.voice, "tts_enabled", True),
            patch.object(config_store.config.voice, "dashscope_api_key", "test"),
            patch.object(tts, "_pcm_chunks", pcm),
            patch("app.services.tts_service._resolve_raw_stream_player_cmd", return_value=["pw-cat"]),
            patch("app.services.tts_service.asyncio.create_subprocess_exec", return_value=proc) as spawn,
        ):
            playback = asyncio.create_task(tts.speak_text("回复", before_play=prompt.wait))
            try:
                await asyncio.wait_for(received.wait(), 0.5)
                spawn.assert_not_called()
            finally:
                prompt.set()
            self.assertTrue(await asyncio.wait_for(playback, 0.5))
        self.assertEqual([len(call.args[0]) for call in stdin.write.call_args_list], [600, 12000])
        self.assertIn("player_submit_ms", tts.last_speech_timing)

    async def test_voice_ack_change_keeps_confirmation_in_current_playback_generation(self):
        tts = TtsService()
        listener = VoiceListener()
        phrase = "在呢"
        reply = "已把唤醒应答词更新为在呢。"
        played = []
        synthesized = []

        async def play_file(path, expected_gen=None):
            # Match play_wav_file's generation change for standalone previews.
            if expected_gen is None:
                expected_gen = tts.begin_playback()
            played.append((path, expected_gen))
            return True

        async def pcm(text, voice=None):
            synthesized.append(text)
            yield b"\x01\x02" * 300

        async def handle_text(_text):
            args = {"kind": "wake", "text": phrase}
            result = await voice_agent.execute_tool("voice_set_ack_phrase", args)
            return {"reply": result["spoken"], "actions": [{"result": result}]}

        with (
            patch("app.services.voice_listener.tts_service", tts),
            patch("app.services.voice_agent.tts_service", tts),
            patch("app.services.voice_listener.capability_registry.match_fast_path", return_value=None),
            patch.object(config_store.config.voice, "tts_enabled", True),
            patch.object(config_store.config.voice, "dashscope_api_key", "test"),
            patch.object(config_store, "patch", AsyncMock()) as save_config,
            patch("app.services.tts_service.atomic_write_bytes") as save_audio,
            patch("app.services.tts_service._resolve_raw_stream_player_cmd", return_value=None),
            patch.object(voice_agent, "handle_text_command", side_effect=handle_text),
            patch.object(tts, "play_wav_file", side_effect=play_file),
            patch.object(tts, "_pcm_chunks", pcm),
        ):
            result = await listener._run_transcript_pipeline("把唤醒应答词改成在呢")

        self.assertTrue(result["ok"])
        self.assertEqual(result["reply"], reply)
        save_config.assert_awaited_once_with({"voice": {"wake_ack_text": phrase}})
        self.assertEqual(save_audio.call_args.args[0], WAKE_ACK_WAV)
        self.assertEqual(synthesized, [phrase, reply])
        self.assertEqual(len(played), 2)
        self.assertEqual(played[0][0], ASR_ACK_WAV)
        self.assertNotEqual(played[1][0], WAKE_ACK_WAV)
        self.assertEqual(played[0][1], played[1][1])

    async def test_mpv_stop_preempts_lookup_and_prevents_late_playback(self):
        player = MpvPlayer()
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def lookup(track_id):
            calls.append(track_id)
            entered.set()
            release.wait(2)
            return "http://example.invalid/audio"

        with (
            patch("app.services.mpv_player.netease_service.get_track_url", side_effect=lookup),
            patch.object(player, "_load_track", AsyncMock()) as load,
            patch.object(player, "_schedule_persist"),
        ):
            queue = [{"id": i, "name": str(i)} for i in range(1, 13)]
            play = asyncio.create_task(player.play_from_queue(queue[0], queue, skip_unavailable=True))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                stopped = await asyncio.wait_for(player.stop(), 0.5)
                self.assertFalse(stopped["is_playing"])
                self.assertTrue((await asyncio.wait_for(play, 0.5))["superseded"])
            finally:
                release.set()
            self.assertEqual(calls, [1])
            load.assert_not_awaited()

    async def test_mpv_stop_interrupts_native_load_before_playback_is_committed(self):
        for stop_during in ("load", "unpause"):
            with self.subTest(stop_during=stop_during):
                player = MpvPlayer()
                pending = asyncio.Event()

                async def send(cmd):
                    if cmd[0] == "loadfile":
                        if stop_during == "load":
                            pending.set()
                        else:
                            player._file_loaded.set()
                    elif cmd[:2] == ["set_property", "pause"]:
                        pending.set()
                        await asyncio.Event().wait()
                    return {"error": "success"}

                original = player.current_track
                with (
                    patch("app.services.mpv_player.HAS_MPV", True),
                    patch.object(player, "_send_cmd", side_effect=send) as command,
                    patch.object(player, "_schedule_persist"),
                ):
                    play = asyncio.create_task(player.play_url("http://example.invalid/audio", {"id": 2}))
                    await asyncio.wait_for(pending.wait(), 0.5)
                    result = await asyncio.wait_for(player.stop(), 0.5)
                    self.assertFalse(result["is_playing"])
                    self.assertTrue((await play)["superseded"])
                self.assertEqual(command.call_args.args[0], ["stop"])
                self.assertEqual(player.current_track, original)
                self.assertFalse(player._loading)

    async def test_mpv_cancelled_track_load_broadcasts_stopped_state(self):
        for interrupt in ("pause", "output"):
            with self.subTest(interrupt=interrupt):
                player = MpvPlayer()
                player.current_track = {"id": 1}
                player._loaded = player.is_playing = True
                load_sent = asyncio.Event()

                async def send(cmd):
                    if cmd[0] == "loadfile":
                        load_sent.set()
                    return {"error": "success"}

                with (
                    patch("app.services.mpv_player.HAS_MPV", True),
                    patch.object(player, "_send_cmd", side_effect=send),
                    patch("app.services.mpv_player.ws_hub.broadcast", AsyncMock()) as broadcast,
                    patch.object(config_store, "patch", AsyncMock()) as save_route,
                ):
                    loading = asyncio.create_task(player.play_url("http://example.invalid/audio", {"id": 2}))
                    await asyncio.wait_for(load_sent.wait(), 0.5)
                    if interrupt == "pause":
                        paused = await player.toggle_pause(playing=False)
                        self.assertTrue(paused["playback_changed"])
                    else:
                        device = "pipewire/bluez_output.test"
                        route = await player.set_audio_device(device)
                        self.assertTrue(route["ok"])
                        save_route.assert_awaited_once_with(
                            {"music": {"audio_device": device}}, wait_for_notifications=False,
                        )
                    self.assertTrue((await loading)["superseded"])

                broadcast.assert_awaited_once()
                topic, snapshot = broadcast.await_args.args
                self.assertEqual(topic, "music")
                self.assertFalse(snapshot["is_playing"])
                self.assertEqual(snapshot["track"]["id"], 1)

    async def test_config_http_and_notification_share_revision_and_yaml_stays_unversioned(self):
        with tempfile.TemporaryDirectory() as directory, patch("app.config.CONFIG_PATH", Path(directory) / "config.yaml"):
            path = Path(directory) / "config.yaml"
            store = ConfigStore()
            with patch("app.config.ws_hub.broadcast", AsyncMock()) as broadcast:
                first = await store.patch({"screen": {"brightness": 30}})
                second = await store.patch({"screen": {"brightness": 60}})
            self.assertEqual(first.to_wire()["_config_epoch"], second.to_wire()["_config_epoch"])
            self.assertEqual([first.to_wire()["_config_revision"], second.to_wire()["_config_revision"]], [1, 2])
            self.assertEqual([c.args[1] for c in broadcast.await_args_list], [first.to_wire(), second.to_wire()])
            self.assertEqual(store.config.to_wire(), second.to_wire())
            self.assertNotIn("_config_revision", path.read_text())
            self.assertNotEqual(ConfigStore().config.to_wire()["_config_epoch"], second.to_wire()["_config_epoch"])
