"""Comprehensive unit & end-to-end tests for the ThinkSmart View far-field dual-mic voice pipeline.

Covers every link in DESIGN.md §3.4:
  1. 2ch 1.0s RingBuffer wrap-around integrity
  2. GCC-PHAT fractional TDOA & DOA angle estimation across angles (+35°, 0°, -45°) under noise
  3. Wake-Word DOA Lock + Dual-Mic Delay-and-Sum + Coherence Post-Filter SNR gain
  4. Far-field soft-limiting AGC (5m faint whisper lift + close-talk anti-clipping)
  5. Real sherpa-onnx GTCRN streaming ENC denoising & flush (low-freq hum + broadband noise suppression)
  6. Real sherpa-onnx Silero VAD on 5m-attenuated real speech (wake_ack.wav) vs HVAC hum noise
  7. KWS vs ASR split pipeline modes (dual_channel / mono / broadside + Wake-Word DOA Lock)
  8. Full-duplex Keyword Barge-in state machine (cancels active TTS & LLM task, keeps mpv duck smooth, runs Turn 2)
  9. FastAPI /api/voice/status telemetry & config hot-sync
"""

from __future__ import annotations

import asyncio
import math
import unittest
import wave
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import numpy as np
from fastapi.testclient import TestClient

from app.config import VoiceConfig, config_store
from app.main import app
from app.services.audio_frontend import (
    DEFAULT_GTCRN_MODEL,
    DEFAULT_SILERO_VAD_MODEL,
    SAMPLE_RATE,
    SPEED_OF_SOUND,
    AudioFrontend,
    DualMicBeamformer,
    FarFieldVAD,
    RingBuffer2Ch,
    SoftFarFieldAGC,
    StreamingGTCRNDenoiser,
)
from app.services.mpv_player import mpv_player
from app.services.tts_service import WAKE_ACK_WAV, tts_service
from app.services.voice_listener import VoiceListener


def _fractional_delay(sig: np.ndarray, delay_samples: float) -> np.ndarray:
    """Apply an exact fractional sample delay using linear interpolation (positive = delayed)."""
    n = len(sig)
    idx = np.arange(n, dtype=np.float32) - delay_samples
    return np.interp(idx, np.arange(n, dtype=np.float32), sig, left=0.0, right=0.0).astype(np.float32)


def _synth_speech_like_signal(n_samples: int, seed: int = 42) -> np.ndarray:
    """Synthesize a speech-band (300-3400 Hz) formant-modulated signal for repeatable acoustic DSP tests."""
    rng = np.random.default_rng(seed)
    t = np.arange(n_samples, dtype=np.float32) / SAMPLE_RATE
    # Sum of speech harmonics + band-limited noise envelope (mimics voiced + unvoiced speech)
    sig = (
        0.45 * np.sin(2 * np.pi * 420.0 * t)
        + 0.35 * np.sin(2 * np.pi * 980.0 * t + 0.4)
        + 0.25 * np.sin(2 * np.pi * 1850.0 * t + 1.1)
        + 0.15 * np.sin(2 * np.pi * 2700.0 * t + 2.0)
    )
    # Add broadband speech-band texture so GCC-PHAT has rich phase across 250-4200 Hz
    raw = rng.standard_normal(n_samples).astype(np.float32)
    spec = np.fft.rfft(raw)
    freqs = np.fft.rfftfreq(n_samples, d=1.0 / SAMPLE_RATE)
    spec[(freqs < 300.0) | (freqs > 3400.0)] = 0.0
    textured = np.fft.irfft(spec, n=n_samples).astype(np.float32)
    textured /= float(np.std(textured)) + 1e-8
    env = (0.5 + 0.5 * np.sin(2 * np.pi * 3.5 * t)).astype(np.float32)
    out = (0.4 * sig + 0.6 * textured) * env
    return (out / (float(np.max(np.abs(out))) + 1e-8) * 0.25).astype(np.float32)


def _load_wav_16k(path: Path) -> np.ndarray:
    """Load a mono WAV (e.g. 24kHz wake_ack.wav) and linearly resample to 16kHz float32."""
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if sr == SAMPLE_RATE:
        return pcm
    out_len = int(round(len(pcm) * SAMPLE_RATE / sr))
    return np.interp(np.linspace(0, len(pcm) - 1, out_len), np.arange(len(pcm)), pcm).astype(np.float32)


class FarFieldVoicePipelineTests(unittest.TestCase):
    def test_01_ring_buffer_2ch_wraparound(self) -> None:
        rb = RingBuffer2Ch(capacity_samples=1000)
        for i in range(15):  # push 1500 samples -> wraps around capacity 1000
            chunk = np.column_stack(
                (
                    np.arange(i * 100, (i + 1) * 100, dtype=np.float32),
                    np.arange(i * 100, (i + 1) * 100, dtype=np.float32) * 2.0,
                )
            )
            rb.push(chunk)
        snap = rb.snapshot()
        self.assertEqual(snap.shape, (1000, 2))
        np.testing.assert_allclose(snap[:, 0], np.arange(500, 1500, dtype=np.float32))
        np.testing.assert_allclose(snap[:, 1], np.arange(500, 1500, dtype=np.float32) * 2.0)

    def test_02_gcc_phat_doa_estimation_accuracy(self) -> None:
        bf = DualMicBeamformer(sample_rate=SAMPLE_RATE, mic_distance_m=0.07)
        speech = _synth_speech_like_signal(SAMPLE_RATE, seed=7)  # 1.0s wake-word snapshot
        rng = np.random.default_rng(123)

        for target_deg in (35.0, 0.0, -45.0):
            true_delay = (0.07 * math.sin(math.radians(target_deg)) / SPEED_OF_SOUND) * SAMPLE_RATE
            # Simulate 6 dB SNR uncorrelated noise on each mic
            noise_scale = float(np.std(speech)) * 0.5
            ch0 = speech + rng.normal(0.0, noise_scale, size=speech.shape).astype(np.float32)
            ch1 = _fractional_delay(speech, true_delay) + rng.normal(0.0, noise_scale, size=speech.shape).astype(np.float32)
            stereo = np.column_stack((ch0, ch1))

            est_delay, conf = bf.estimate_tdoa_gcc_phat(stereo)
            self.assertGreater(conf, 3.0, f"Low GCC-PHAT confidence at {target_deg}°: {conf}")
            self.assertAlmostEqual(
                est_delay,
                true_delay,
                delta=0.35,
                msg=f"TDOA mismatch at {target_deg}°: est={est_delay:.2f}, true={true_delay:.2f}",
            )

    def test_03_wake_word_doa_lock_and_beamformer_snr_gain(self) -> None:
        bf = DualMicBeamformer(sample_rate=SAMPLE_RATE, mic_distance_m=0.07)
        rng = np.random.default_rng(99)
        target_deg = 30.0
        true_delay = (0.07 * math.sin(math.radians(target_deg)) / SPEED_OF_SOUND) * SAMPLE_RATE

        # 1) Wake-word snapshot locks speaker DOA
        wake_sig = _synth_speech_like_signal(SAMPLE_RATE, seed=11)
        wake_stereo = np.column_stack(
            (
                wake_sig + rng.normal(0, 0.015, wake_sig.shape).astype(np.float32),
                _fractional_delay(wake_sig, true_delay) + rng.normal(0, 0.015, wake_sig.shape).astype(np.float32),
            )
        )
        doa = bf.lock_doa(wake_stereo)
        self.assertAlmostEqual(doa["doa_deg"], target_deg, delta=4.0)

        # 2) Utterance: 0.5s speech + 0.5s pure uncorrelated room noise (measure speech-to-noise ratio before & after)
        speech_seg = _synth_speech_like_signal(SAMPLE_RATE // 2, seed=22) * 0.4
        silence_seg = np.zeros(SAMPLE_RATE // 2, dtype=np.float32)
        clean_full = np.concatenate((speech_seg, silence_seg))
        n0 = rng.normal(0.0, 0.025, clean_full.shape).astype(np.float32)
        n1 = rng.normal(0.0, 0.025, clean_full.shape).astype(np.float32)
        stereo_utt = np.column_stack((clean_full + n0, _fractional_delay(clean_full, true_delay) + n1))

        outs: list[np.ndarray] = []
        for i in range(0, len(clean_full), 1600):
            outs.append(bf.process_chunk(stereo_utt[i : i + 1600], enable_tracking=True))
        enhanced = np.concatenate(outs)
        self.assertFalse(np.isnan(enhanced).any())

        # Compare SNR (speech half vs noise-only half) between raw mic0 and beamformed output
        mid = len(enhanced) // 2
        raw_snr_db = 10.0 * math.log10(
            (float(np.mean(stereo_utt[:mid, 0] ** 2)) + 1e-12) / (float(np.mean(stereo_utt[mid:, 0] ** 2)) + 1e-12)
        )
        bf_snr_db = 10.0 * math.log10(
            (float(np.mean(enhanced[:mid] ** 2)) + 1e-12) / (float(np.mean(enhanced[mid:] ** 2)) + 1e-12)
        )
        self.assertGreater(
            bf_snr_db - raw_snr_db,
            3.5,
            f"Expected >= +3.5 dB SNR gain from dual-mic array+coherence, got raw={raw_snr_db:.2f} dB, bf={bf_snr_db:.2f} dB",
        )

    def test_04_farfield_agc_lifts_5m_whisper_and_limits_close_talk(self) -> None:
        agc = SoftFarFieldAGC(target_rms=0.08, max_gain=8.0, noise_floor=0.0008)
        # 5m faint speech (RMS ~0.004, well below old fixed 0.015 threshold)
        whisper = _synth_speech_like_signal(1600, seed=5)
        whisper = whisper / (float(np.sqrt(np.mean(whisper**2))) + 1e-8) * 0.004
        out = whisper
        for _ in range(15):  # 1.5s warm-up
            out = agc.process(whisper)
        lifted_rms = float(np.sqrt(np.mean(out**2)))
        self.assertGreater(lifted_rms, 0.02, f"5m whisper should be lifted cleanly, got RMS={lifted_rms:.4f}")

        # Close-talk loud burst (peak 1.6) must be soft-limited without exceeding 0.98
        loud = _synth_speech_like_signal(1600, seed=6) * 6.5
        limited = agc.process(loud)
        self.assertLessEqual(float(np.max(np.abs(limited))), 0.98)

    def test_05_gtcrn_real_streaming_enc_denoising(self) -> None:
        if not DEFAULT_GTCRN_MODEL.exists():
            self.skipTest("gtcrn_simple.onnx not downloaded")
        enc = StreamingGTCRNDenoiser(DEFAULT_GTCRN_MODEL)
        self.assertTrue(enc.ready)
        enc.reset()

        # Pure 120 Hz HVAC hum + broadband room noise (the exact noise dual-mic array cannot block)
        rng = np.random.default_rng(77)
        t = np.arange(SAMPLE_RATE, dtype=np.float32) / SAMPLE_RATE
        hvac_noise = (0.04 * np.sin(2 * np.pi * 120.0 * t) + rng.normal(0.0, 0.025, t.shape)).astype(np.float32)

        chunks = [enc.process(hvac_noise[i : i + 1600]) for i in range(0, len(hvac_noise), 1600)]
        chunks.append(enc.flush())
        cleaned = np.concatenate([c for c in chunks if c.size > 0])
        self.assertGreater(cleaned.size, SAMPLE_RATE - 1000)

        # Measure steady-state noise energy reduction on the second half
        in_pow = float(np.mean(hvac_noise[SAMPLE_RATE // 2 :] ** 2))
        out_pow = float(np.mean(cleaned[len(cleaned) // 2 :] ** 2)) + 1e-12
        suppression_db = 10.0 * math.log10(in_pow / out_pow)
        self.assertGreater(suppression_db, 6.0, f"GTCRN expected >= 6 dB HVAC/noise suppression, got {suppression_db:.2f} dB")

    def test_06_silero_vad_real_5m_speech_vs_hvac_noise(self) -> None:
        if not DEFAULT_SILERO_VAD_MODEL.exists():
            self.skipTest("silero_vad.onnx not downloaded")
        if not WAKE_ACK_WAV.exists():
            self.skipTest("wake_ack.wav not present")

        frontend = AudioFrontend(mic_distance_m=0.07, vad_threshold=0.40)
        self.assertEqual(frontend.vad.backend_name, "silero_vad")

        # 1) HVAC low-freq hum + white noise -> Silero VAD MUST NOT trigger
        rng = np.random.default_rng(55)
        t = np.arange(SAMPLE_RATE, dtype=np.float32) / SAMPLE_RATE
        hum = (0.03 * np.sin(2 * np.pi * 100.0 * t) + rng.normal(0.0, 0.008, t.shape)).astype(np.float32)
        hum_2ch = np.column_stack((hum, hum))
        frontend.start_asr_session(beamforming_enabled=True)
        noise_hits = 0
        for i in range(0, len(hum), 1600):
            _, sp = frontend.process_asr_frame(hum_2ch[i : i + 1600], beamforming_enabled=True, enc_enabled=True)
            if sp:
                noise_hits += 1
        self.assertEqual(noise_hits, 0, f"Silero VAD falsely triggered {noise_hits} times on HVAC noise")

        # 2) Real human speech (wake_ack.wav) attenuated to 5-meter weak RMS (~0.006) -> MUST trigger!
        real_speech = _load_wav_16k(WAKE_ACK_WAV)
        real_speech = real_speech / (float(np.sqrt(np.mean(real_speech**2))) + 1e-8) * 0.006
        padded = np.concatenate((np.zeros(3200, dtype=np.float32), real_speech, np.zeros(3200, dtype=np.float32)))
        speech_2ch = np.column_stack((padded, _fractional_delay(padded, 1.8)))
        frontend.ring_buffer.push(speech_2ch[:SAMPLE_RATE])
        frontend.start_asr_session(beamforming_enabled=True)

        speech_hits = 0
        for i in range(0, len(padded), 1600):
            _, sp = frontend.process_asr_frame(speech_2ch[i : i + 1600], beamforming_enabled=True, enc_enabled=True)
            if sp:
                speech_hits += 1
        self.assertGreater(speech_hits, 0, "Silero VAD failed to detect 5m-attenuated real speech through AudioFrontend!")

        # A very quiet command may begin immediately after the wake acknowledgement.
        immediate = _load_wav_16k(WAKE_ACK_WAV)
        immediate = immediate / (float(np.sqrt(np.mean(immediate**2))) + 1e-8) * 0.001
        immediate = np.concatenate((immediate, np.zeros(SAMPLE_RATE, dtype=np.float32)))
        frontend.start_asr_session(beamforming_enabled=True, lock_from_wake=False)
        weak_hits = 0
        for i in range(0, len(immediate), 1600):
            chunk = immediate[i : i + 1600]
            _, detected = frontend.process_asr_frame(np.column_stack((chunk, chunk)))
            weak_hits += int(detected)
        self.assertGreater(weak_hits, 0, "Quiet speech at the start of capture was missed")

    def test_07_kws_vs_asr_split_modes(self) -> None:
        fe = AudioFrontend(mic_distance_m=0.07, vad_threshold=0.45)
        frame = np.column_stack((np.ones(1600, dtype=np.float32) * 0.01, np.ones(1600, dtype=np.float32) * 0.02))
        self.assertEqual(VoiceConfig().kws_input_mode, "mono")
        self.assertEqual(len(fe.prepare_kws_streams(frame, mode="dual_channel")), 2)
        self.assertEqual(len(fe.prepare_kws_streams(frame, mode="mono")), 1)
        self.assertEqual(len(fe.prepare_kws_streams(frame, mode="broadside")), 1)
        self.assertEqual(fe.input_channels, 2)
        # Selecting the left mic for KWS must still preserve the right
        # channel in the wake pre-roll for post-wake DOA estimation.
        fe.reset_kws_context()
        frame[:, 0] = -0.01
        left = fe.prepare_kws_streams(frame, mode="mono")
        self.assertTrue(np.all(left[0] < 0))
        np.testing.assert_array_equal(fe.ring_buffer.snapshot(), frame)

    def test_08_full_duplex_barge_in_cancels_turn1_and_keeps_duck_smooth(self) -> None:
        async def _scenario() -> None:
            listener = VoiceListener()
            mpv_player.is_playing = True
            mpv_player._duck_depth = 0
            mpv_player._saved_volume = None

            turn1_cancelled = asyncio.Event()
            turn2_pcm_bytes = bytearray()

            async def _fake_turn1_response() -> dict[str, Any]:
                await mpv_player.duck()
                try:
                    # Simulate Turn 1 speaking TTS for 5 seconds
                    await asyncio.sleep(5.0)
                    return {"ok": True, "reply": "turn1"}
                except asyncio.CancelledError:
                    turn1_cancelled.set()
                    raise
                finally:
                    await mpv_player.unduck()

            class _DummySpotter:
                def reset_stream(self, _s: Any) -> None:
                    pass

            # Launch Turn 1 active response (simulating TTS currently speaking)
            listener._response_task = asyncio.create_task(_fake_turn1_response())
            await asyncio.sleep(0.05)
            self.assertEqual(mpv_player._duck_depth, 1)

            # Seed ring buffer with wake word, plus a dummy "echo" frame in audio_q that MUST be drained after wake_ack
            speech = _load_wav_16k(WAKE_ACK_WAV) if WAKE_ACK_WAV.exists() else _synth_speech_like_signal(SAMPLE_RATE)
            speech = speech / (float(np.sqrt(np.mean(speech**2))) + 1e-8) * 0.02
            listener._frontend.prepare_kws_streams(np.column_stack((speech[:SAMPLE_RATE], speech[:SAMPLE_RATE])))

            audio_q: asyncio.Queue[Any] = asyncio.Queue()
            audio_q.put_nowait(np.ones((1600, 2), dtype=np.float32) * 0.5)  # echo during wake_ack -> should be drained

            async def _feed_turn2_after_wake_ack() -> None:
                await asyncio.sleep(0.03)  # user starts speaking right after "我在哦" finishes
                for i in range(6):
                    seg = speech[i * 1600 : (i + 1) * 1600]
                    if len(seg) < 1600:
                        seg = np.pad(seg, (0, 1600 - len(seg)))
                    audio_q.put_nowait(np.column_stack((seg, seg)))
                for _ in range(11):
                    audio_q.put_nowait(np.zeros((1600, 2), dtype=np.float32))

            feeder_task: asyncio.Task[None] | None = None

            async def _fake_wake_ack() -> None:
                nonlocal feeder_task
                feeder_task = asyncio.create_task(_feed_turn2_after_wake_ack())

            async def _fake_asr(pcm_q: asyncio.Queue[bytes | None], on_partial: Any = None) -> str:
                while (chunk := await pcm_q.get()) is not None:
                    turn2_pcm_bytes.extend(chunk)
                return "暂停"

            async def _fake_handle(text: str) -> dict[str, Any]:
                return {"reply": "已切换播放状态。", "actions": [{"tool": "music_toggle_pause"}], "fast_path": True}

            stop_calls = 0
            orig_stop = tts_service.stop_playback

            def _spy_stop() -> bool:
                nonlocal stop_calls
                stop_calls += 1
                return orig_stop()

            with (
                patch.object(tts_service, "stop_playback", side_effect=_spy_stop),
                patch.object(tts_service, "play_wake_ack", side_effect=_fake_wake_ack),
                patch.object(tts_service, "play_asr_ack", new=AsyncMock()),
                patch.object(tts_service, "speak_text", new=AsyncMock()),
                patch("app.services.voice_listener.asr_client.stream_pcm_dashscope", side_effect=_fake_asr),
                patch("app.services.voice_listener.voice_agent.handle_text_command", side_effect=_fake_handle),
            ):
                result_fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
                await listener._handle_utterance_in_stream(
                    audio_q=audio_q,
                    kws_streams=[object(), object()],
                    spotter=_DummySpotter(),
                    wake_label="你好小刘",
                    result_future=result_fut,
                )
                if feeder_task:
                    await feeder_task
                # Turn 1 must already have been cancelled by barge-in!
                self.assertTrue(turn1_cancelled.is_set(), "Turn 1 task was NOT cancelled on barge-in")
                self.assertGreaterEqual(stop_calls, 1, "tts_service.stop_playback() was NOT called on barge-in")
                self.assertGreaterEqual(listener._barge_in_count, 1)

                turn2_res = await asyncio.wait_for(result_fut, timeout=5.0)
                self.assertTrue(turn2_res["ok"], f"Turn 2 failed: {turn2_res}")
                self.assertEqual(turn2_res["text"], "暂停")
                self.assertGreater(len(turn2_pcm_bytes), 3200, "Turn 2 ASR should have received processed PCM16 stream")

                if listener._response_task:
                    await listener._response_task
                self.assertEqual(mpv_player._duck_depth, 0, "mpv duck depth leaked after barge-in!")
                mpv_player.is_playing = False

        asyncio.run(_scenario())

    def test_09_fastapi_voice_status_telemetry(self) -> None:
        client = TestClient(app)
        st = client.get("/api/voice/status").json()
        self.assertIn("audio_frontend", st)
        af = st["audio_frontend"]
        self.assertIn("input_channels", af)
        self.assertIn("vad_backend", af)
        self.assertIn("barge_in_active", af)
        self.assertEqual(af["kws_input_mode"], config_store.config.voice.kws_input_mode)
        if DEFAULT_GTCRN_MODEL.exists():
            self.assertTrue(af["enc_model_ready"])
        if DEFAULT_SILERO_VAD_MODEL.exists():
            self.assertEqual(af["vad_backend"], "silero_vad")

    def test_10_tts_spawn_race_and_timeout_cleanup(self) -> None:
        async def _scenario() -> None:
            class _FakeProc:
                def __init__(self, hang: bool = False) -> None:
                    self.returncode: int | None = None
                    self.terminated = False
                    self.killed = False
                    self._hang = hang

                def terminate(self) -> None:
                    self.terminated = True
                    self.returncode = -15

                def kill(self) -> None:
                    self.killed = True
                    self.returncode = -9

                async def wait(self) -> int:
                    if self._hang and self.returncode is None:
                        await asyncio.sleep(30.0)
                    return self.returncode or 0

            # 1) Spawn-window race: stop_playback() fires WHILE create_subprocess_exec is awaiting
            raced_proc = _FakeProc()

            async def _spawn_with_mid_barge_in(*_args: Any, **_kwargs: Any) -> _FakeProc:
                tts_service.stop_playback()  # bumps _playback_gen before proc is returned!
                return raced_proc

            with (
                patch("app.services.tts_service.asyncio.create_subprocess_exec", side_effect=_spawn_with_mid_barge_in),
                patch("app.services.tts_service.shutil.which", return_value="/usr/bin/pw-play"),
            ):
                ok = await tts_service.play_wav_file(WAKE_ACK_WAV, expected_gen=tts_service._playback_gen)
                self.assertFalse(ok, "Playback should abort when stop_playback() fired during spawn")
                self.assertTrue(raced_proc.terminated, "Spawned process must be terminated on race")
                self.assertEqual(len(tts_service._active_procs), 0)

            # 2) Timeout cleanup: hanging player process MUST be terminated, not leaked
            hung_proc = _FakeProc(hang=True)

            async def _fake_wait_for(coro: Any, timeout: float) -> Any:
                if timeout >= 15.0:
                    coro.close()
                    raise asyncio.TimeoutError()
                return await coro

            with (
                patch("app.services.tts_service.asyncio.create_subprocess_exec", new=AsyncMock(return_value=hung_proc)),
                patch("app.services.tts_service.shutil.which", return_value="/usr/bin/pw-play"),
                patch("app.services.tts_service.asyncio.wait_for", side_effect=_fake_wait_for),
            ):
                ok = await tts_service.play_wav_file(WAKE_ACK_WAV)
                self.assertFalse(ok)
                self.assertTrue(hung_proc.terminated, "Timed-out playback process must be terminated")
                self.assertEqual(len(tts_service._active_procs), 0)

        asyncio.run(_scenario())

    def test_11_manual_trigger_future_safety_and_stop_resolution(self) -> None:
        async def _scenario() -> None:
            listener = VoiceListener()
            listener._kws_running = True
            dummy_task = asyncio.create_task(asyncio.sleep(10.0))
            listener._kws_task = dummy_task
            try:
                req1 = asyncio.create_task(listener.start_local_listen())
                await asyncio.sleep(0.02)
                # Second concurrent click during 0.25s window MUST NOT overwrite req1's future
                req2 = await listener.start_local_listen()
                self.assertFalse(req2["ok"])
                self.assertIn("聆听中", req2["error"])

                # Stopping KWS daemon MUST resolve req1 cleanly instead of hanging forever
                await listener.stop_kws_daemon()
                res1 = await asyncio.wait_for(req1, timeout=2.0)
                self.assertFalse(res1["ok"])
            finally:
                if not dummy_task.done():
                    dummy_task.cancel()

        asyncio.run(_scenario())

    def test_12_audio_frontend_thread_safe_hot_configure(self) -> None:
        import concurrent.futures

        fe = AudioFrontend(mic_distance_m=0.07, vad_threshold=0.45)
        frame = np.column_stack((_synth_speech_like_signal(1600), _synth_speech_like_signal(1600)))
        errors: list[Exception] = []

        def _worker_process() -> None:
            try:
                for _ in range(30):
                    fe.process_asr_frame(frame, beamforming_enabled=True, enc_enabled=True)
            except Exception as exc:
                errors.append(exc)

        def _worker_reconfig() -> None:
            try:
                for i in range(6):
                    fe.configure(mic_distance_m=0.06 + (i % 3) * 0.01, vad_threshold=0.40 + (i % 2) * 0.10)
            except Exception as exc:
                errors.append(exc)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker_process)
            f2 = pool.submit(_worker_reconfig)
            f1.result()
            f2.result()
        self.assertEqual(errors, [], f"Concurrent configure/process raised: {errors}")

    def test_13_manual_click_skips_noise_doa_lock_and_aec_guards_barge_in(self) -> None:
        from app.config import config_store

        fe = AudioFrontend(mic_distance_m=0.07, vad_threshold=0.45)
        # Fill ring buffer with directional +40° noise
        noise = _synth_speech_like_signal(SAMPLE_RATE, seed=31)
        delay = (0.07 * math.sin(math.radians(40.0)) / SPEED_OF_SOUND) * SAMPLE_RATE
        fe.prepare_kws_streams(np.column_stack((noise, _fractional_delay(noise, delay))))

        # Manual trigger (lock_from_wake=False) MUST reset to broadside 0° instead of locking onto noise!
        doa_manual = fe.start_asr_session(beamforming_enabled=True, lock_from_wake=False)
        self.assertEqual(doa_manual["doa_deg"], 0.0)
        self.assertEqual(doa_manual["delay_samples"], 0.0)

        # Wake-word trigger (lock_from_wake=True) locks accurately onto +40°
        doa_wake = fe.start_asr_session(beamforming_enabled=True, lock_from_wake=True)
        self.assertAlmostEqual(doa_wake["doa_deg"], 40.0, delta=4.0)

        # AEC-guarded barge-in check
        listener = VoiceListener()
        orig_dev = config_store.config.music.audio_device
        orig_barge = config_store.config.voice.barge_in_enabled
        orig_aec = config_store.config.voice.aec_enabled
        try:
            config_store.config.voice.barge_in_enabled = True
            config_store.config.voice.aec_enabled = True
            listener._using_aec_mic = False
            active, reason = listener._barge_in_state()
            self.assertFalse(active)
            self.assertTrue(bool(reason))

            listener._using_aec_mic = True
            config_store.config.music.audio_device = "pipewire/bluez_output.AA_BB.a2dp-sink"
            active, reason = listener._barge_in_state()
            self.assertFalse(active)
            self.assertIn("蓝牙", reason)

            config_store.config.music.audio_device = "pipewire/alsa_output.platform-c051000.sound-card.HiFi__Speaker__sink"
            active, reason = listener._barge_in_state()
            self.assertTrue(active)
            self.assertEqual(reason, "")
            config_store.config.voice.aec_enabled = False
            self.assertFalse(listener._barge_in_state()[0])
        finally:
            config_store.config.music.audio_device = orig_dev
            config_store.config.voice.barge_in_enabled = orig_barge
            config_store.config.voice.aec_enabled = orig_aec

    def test_14_voice_audio_options_capability_and_fast_path(self) -> None:
        from app.services.capability_registry import capability_registry

        caps = capability_registry.list_capabilities()
        self.assertEqual(len(caps), 24)
        self.assertEqual(capability_registry.match_fast_path("开启背景降噪"), ("voice_set_audio_options", {"enc_enabled": True}))
        self.assertEqual(capability_registry.match_fast_path("关闭语音打断"), ("voice_set_audio_options", {"barge_in_enabled": False}))
        self.assertEqual(capability_registry.match_fast_path("切换到左麦唤醒"), ("voice_set_audio_options", {"kws_input_mode": "mono"}))
        self.assertEqual(capability_registry.match_fast_path("开启双麦唤醒"), ("voice_set_audio_options", {"kws_input_mode": "dual_channel"}))
        self.assertEqual(capability_registry.match_fast_path("开启回声消除"), ("voice_set_audio_options", {"aec_enabled": True}))

    def test_common_local_commands_match_complete_transcripts(self) -> None:
        from app.services.capability_registry import capability_registry

        cases = {
            "降低音量": ("audio_set_volume", {"delta": -15}),
            "请帮我把声音调低一点吧。": ("audio_set_volume", {"delta": -15}),
            "调高音量": ("audio_set_volume", {"delta": 15}),
            "音量调到４０％": ("audio_set_volume", {"percent": 40}),
            "降低音量到百分之三十五": ("audio_set_volume", {"percent": 35}),
            "亮度调到六十": ("display_set_brightness", {"percent": 60}),
            "把屏幕调暗一点": ("display_set_brightness", {"delta": -20}),
            "现在几点了": ("system_get_time", {}),
            "停止播放": ("music_stop", {}),
            "打开屏幕": ("display_wake", {}),
            "打开音乐界面": ("ui_navigate", {"tab": "music"}),
            "收藏这首歌": ("music_set_favorite", {"liked": True}),
            "取消收藏这首歌": ("music_set_favorite", {"liked": False}),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(capability_registry.match_fast_path(text), expected)

        for text in (
            "不要降低音量",
            "为什么不能降低音量",
            "降低音量然后告诉我天气",
            "音量调到101",
            "音量调到4.5",
            "连上Marshall音箱",
        ):
            with self.subTest(text=text):
                self.assertIsNone(capability_registry.match_fast_path(text))

    def test_post_asr_ack_is_skipped_only_for_local_fast_path(self) -> None:
        from app.services.hardware import hardware_service
        from app.services.voice_agent import voice_agent

        async def scenario():
            listener = VoiceListener()
            adjust = AsyncMock(return_value={"volume": 30, "error": None})
            ack = AsyncMock()
            speak = AsyncMock(return_value=True)
            with (
                patch.object(hardware_service, "adjust_volume_async", adjust),
                patch.object(tts_service, "play_asr_ack", ack),
                patch.object(tts_service, "speak_text", speak),
            ):
                result = await listener._run_transcript_pipeline("降低音量")
                self.assertTrue(result["ok"])
                self.assertTrue(result["fast_path"])
                adjust.assert_awaited_once_with(-15)
                ack.assert_not_called()
                speak.assert_awaited_once_with("音量已调至 30%。")

                fallback_reply = {"reply": "这是一个解释。", "actions": []}
                with patch.object(voice_agent, "handle_text_command", AsyncMock(return_value=fallback_reply)):
                    result = await listener._run_transcript_pipeline("解释一下声音的原理")
                self.assertTrue(result["ok"])
                ack.assert_awaited_once()

        asyncio.run(scenario())

    def test_15_preroll_lazy_asr_skips_cloud_on_silence_and_preserves_onset(self) -> None:
        async def _scenario() -> None:
            listener = VoiceListener()

            # 1) Silent false wake-word -> MUST NOT open Bailian ASR WebSocket at all
            silent_q: asyncio.Queue[Any] = asyncio.Queue()
            for _ in range(51):  # reaches START_TIMEOUT_BLOCKS (50) with pure silence
                silent_q.put_nowait(np.zeros((1600, 1), dtype=np.float32))

            asr_mock = AsyncMock(return_value="")
            with patch("app.services.voice_listener.asr_client.stream_pcm_dashscope", new=asr_mock):
                started, task = await listener._capture_utterance(silent_q, AsyncMock())
                self.assertFalse(started)
                self.assertIsNone(task)
                asr_mock.assert_not_called()

            # 2) 3 blocks pre-speech silence + real speech -> opens ASR lazily and flushes all 3 pre-roll blocks first
            speech = _load_wav_16k(WAKE_ACK_WAV) if WAKE_ACK_WAV.exists() else _synth_speech_like_signal(SAMPLE_RATE)
            speech = speech / (float(np.sqrt(np.mean(speech**2))) + 1e-8) * 0.03
            active_q: asyncio.Queue[Any] = asyncio.Queue()
            for _ in range(3):
                active_q.put_nowait(np.zeros((1600, 1), dtype=np.float32))
            for i in range(6):
                seg = speech[i * 1600 : (i + 1) * 1600]
                if len(seg) < 1600:
                    seg = np.pad(seg, (0, 1600 - len(seg)))
                active_q.put_nowait(seg.reshape(-1, 1))
            for _ in range(10):
                active_q.put_nowait(np.zeros((1600, 1), dtype=np.float32))

            received_chunks: list[bytes] = []

            async def _collect_asr(pcm_q: asyncio.Queue[bytes | None], on_partial: Any = None) -> str:
                while (chunk := await pcm_q.get()) is not None:
                    received_chunks.append(chunk)
                return "今天天气"

            with patch("app.services.voice_listener.asr_client.stream_pcm_dashscope", side_effect=_collect_asr):
                started2, task2 = await listener._capture_utterance(active_q, AsyncMock())
                self.assertTrue(started2)
                assert task2 is not None
                transcript = await task2
                self.assertEqual(transcript, "今天天气")
                # At least 3 pre-roll blocks + 6 speech blocks + silence blocks must have been streamed
                self.assertGreaterEqual(len(received_chunks), 9)

        asyncio.run(_scenario())

    def test_16_atomic_config_patch_preserves_bluetooth_audio_routing(self) -> None:
        import tempfile
        from app.config import config_store
        from app.services.hardware import hardware_service

        orig_cfg = config_store.config.model_copy(deep=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_cfg_path = Path(tmpdir) / "config.yaml"
            with (
                patch("app.config.CONFIG_PATH", tmp_cfg_path),
                patch("app.services.hardware.IS_LINUX", False),
                patch("app.services.mpv_player.HAS_MPV", False),
                patch.object(mpv_player, "_proc", None),
            ):
                client = TestClient(app)
                try:
                    # 1) Connect Bluetooth speaker -> updates music.audio_device via unified coordinator
                    bt_res = client.post("/api/system/bluetooth/connect", json={"mac": "AA:BB:CC:11:22:33"}).json()
                    self.assertTrue(bt_res["ok"])
                    self.assertIn("bluez_output", config_store.config.music.audio_device)
                    bt_audio_dev = config_store.config.music.audio_device

                    # 2) Partial PATCH (e.g. changing weather city preset in Settings) MUST NOT clobber Bluetooth audio_device
                    patched = client.patch(
                        "/api/system/config",
                        json={"weather": {"city": "Hangzhou", "latitude": 30.2741, "longitude": 120.1551}},
                    ).json()
                    self.assertEqual(patched["weather"]["city"], "Hangzhou")
                    self.assertEqual(patched["music"]["audio_device"], bt_audio_dev)

                    # 3) Disconnect Bluetooth -> cleanly restores the PipeWire speaker
                    disc_res = client.post("/api/system/bluetooth/disconnect", json={"mac": "AA:BB:CC:11:22:33"}).json()
                    self.assertTrue(disc_res["ok"])
                    self.assertEqual(config_store.config.music.audio_device, "pipewire")
                finally:
                    hardware_service._mock_bt_connected.clear()
                    hardware_service._mock_active_sink = "builtin"
                    config_store.config = orig_cfg

    def test_17_ha_concurrent_ttl_cache_avoids_serial_prompt_blocking(self) -> None:
        from app.config import config_store
        from app.services.ha_client import ha_client
        from app.services.voice_agent import voice_agent

        async def _scenario() -> None:
            orig_ha = config_store.config.home_assistant.model_copy(deep=True)
            ha_client.invalidate_cache()
            http_calls = 0

            class _FakeResp:
                status_code = 200

                def __init__(self, eid: str) -> None:
                    self._eid = eid

                def json(self) -> dict[str, Any]:
                    return {"entity_id": self._eid, "state": "on", "attributes": {"friendly_name": self._eid}}

            class _FakeClient:
                async def get(self, url: str, **_kwargs: Any) -> _FakeResp:
                    nonlocal http_calls
                    http_calls += 1
                    await asyncio.sleep(0.01)
                    return _FakeResp(url.rsplit("/", 1)[-1])

            try:
                config_store.config.home_assistant.enabled = True
                config_store.config.home_assistant.url = "http://ha.local:8123"
                config_store.config.home_assistant.token = "test-token"
                config_store.config.home_assistant.entities = ["light.living_room", "switch.desk_lamp", "fan.bedroom"]

                with patch("app.services.ha_client.get_http_client", return_value=_FakeClient()):
                    prompt1 = await voice_agent._build_system_prompt()
                    self.assertIn("light.living_room=on", prompt1)
                    self.assertEqual(http_calls, 3)

                    # Second prompt build within 15s TTL must hit memory cache (0 HTTP calls!)
                    prompt2 = await voice_agent._build_system_prompt()
                    self.assertIn("fan.bedroom=on", prompt2)
                    self.assertEqual(http_calls, 3)
            finally:
                config_store.config.home_assistant = orig_ha
                ha_client.invalidate_cache()

        asyncio.run(_scenario())

    def test_18_no_aec_returns_immediately_from_utterance_for_manual_barge_in(self) -> None:
        async def _scenario() -> None:
            listener = VoiceListener()
            listener._using_aec_mic = False  # No AEC (e.g. macOS or Bluetooth speaker mode)

            class _DummySpotter:
                def reset_stream(self, _s: Any) -> None:
                    pass

            # Feed silent timeout quickly via _stop_event so utterance ends immediately, while _complete_response_task sleeps 5s
            audio_q: asyncio.Queue[Any] = asyncio.Queue()
            listener._stop_event.set()

            async def _fake_asr_stream() -> str:
                return "你好"

            async def _fake_capture(*_a: Any, **_kw: Any) -> tuple[bool, asyncio.Task[str]]:
                return True, asyncio.create_task(_fake_asr_stream())

            slow_done = asyncio.Event()

            async def _slow_pipeline(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
                try:
                    await asyncio.sleep(5.0)
                    return {"ok": True}
                finally:
                    slow_done.set()

            with (
                patch.object(listener, "_capture_utterance", side_effect=_fake_capture),
                patch.object(listener, "_run_transcript_pipeline", side_effect=_slow_pipeline),
            ):
                # _handle_utterance_in_stream MUST return in < 0.3s instead of awaiting the 5s response task!
                await asyncio.wait_for(
                    listener._handle_utterance_in_stream(audio_q, [object()], _DummySpotter(), wake_label=""),
                    timeout=0.5,
                )
                await asyncio.sleep(0.02)
                self.assertIsNotNone(listener._response_task)
                assert listener._response_task is not None
                self.assertFalse(listener._response_task.done())
                # And manual interrupt cancels it immediately and restores duck_depth to 0
                await listener.interrupt_active_response()
                self.assertTrue(slow_done.is_set())
                self.assertEqual(mpv_player._duck_depth, 0)

        asyncio.run(_scenario())

    def test_19_ws_config_broadcast_masks_secrets_for_unauthed_lan_clients(self) -> None:
        import tempfile
        from types import SimpleNamespace
        from app.config import config_store
        from app.ws_hub import ws_hub

        async def _scenario() -> None:
            class _FakeWs:
                def __init__(self, host: str, pin: str = "") -> None:
                    self.client = SimpleNamespace(host=host)
                    self.query_params = {"pin": pin} if pin else {}
                    self.headers: dict[str, str] = {}
                    self.received: list[dict[str, Any]] = []

                async def accept(self) -> None:
                    pass

                async def send_json(self, msg: dict[str, Any]) -> None:
                    self.received.append(msg)

            orig_cfg = config_store.config.model_copy(deep=True)
            ws_loopback = _FakeWs("127.0.0.1")
            ws_lan_unauthed = _FakeWs("192.168.1.55")
            ws_lan_authed = _FakeWs("192.168.1.66", pin="8899")

            await ws_hub.connect(ws_loopback)  # type: ignore[arg-type]
            await ws_hub.connect(ws_lan_unauthed)  # type: ignore[arg-type]
            await ws_hub.connect(ws_lan_authed)  # type: ignore[arg-type]

            with tempfile.TemporaryDirectory() as tmpdir:
                with patch("app.config.CONFIG_PATH", Path(tmpdir) / "config.yaml"):
                    try:
                        await config_store.patch(
                            {
                                "server": {"lan_pin": "8899"},
                                "voice": {"dashscope_api_key": "sk-secret-bailian", "llm_api_key": "sk-secret-llm"},
                                "home_assistant": {"token": "ha-secret-token"},
                            }
                        )
                        # Loopback and PIN-authenticated LAN clients get full secrets
                        self.assertEqual(ws_loopback.received[-1]["payload"]["voice"]["dashscope_api_key"], "sk-secret-bailian")
                        self.assertEqual(ws_lan_authed.received[-1]["payload"]["voice"]["dashscope_api_key"], "sk-secret-bailian")

                        # Unauthenticated LAN client MUST receive masked empty secrets
                        unauthed_cfg = ws_lan_unauthed.received[-1]["payload"]
                        self.assertEqual(unauthed_cfg["server"]["lan_pin"], "")
                        self.assertEqual(unauthed_cfg["voice"]["dashscope_api_key"], "")
                        self.assertEqual(unauthed_cfg["voice"]["llm_api_key"], "")
                        self.assertEqual(unauthed_cfg["home_assistant"]["token"], "")

                        # Also verify only voice DSP changes trigger sync_frontend_config
                        with patch("app.services.voice_listener.voice_listener.sync_frontend_config", new=AsyncMock()) as sync_mock:
                            await config_store.patch({"weather": {"city": "Beijing"}})
                            sync_mock.assert_not_called()
                            await config_store.patch({"voice": {"vad_threshold": 0.52}})
                            sync_mock.assert_called_once()
                    finally:
                        await ws_hub.disconnect(ws_loopback)  # type: ignore[arg-type]
                        await ws_hub.disconnect(ws_lan_unauthed)  # type: ignore[arg-type]
                        await ws_hub.disconnect(ws_lan_authed)  # type: ignore[arg-type]
                        config_store.config = orig_cfg

        asyncio.run(_scenario())

    def test_20_non_kws_fallback_listen_is_interruptible_and_field_patch_preserves_secrets(self) -> None:
        import tempfile
        from app.config import config_store

        # 1) Field-level PATCH after masked GET /config preserves all untouched server secrets
        orig_cfg = config_store.config.model_copy(deep=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.config.CONFIG_PATH", Path(tmpdir) / "config.yaml"):
                client = TestClient(app)
                try:
                    config_store.config.server.lan_pin = "7788"
                    config_store.config.voice.dashscope_api_key = "sk-keep-me"
                    config_store.config.home_assistant.token = "ha-keep-me"

                    patched = client.patch(
                        "/api/system/config",
                        headers={"X-ThinkSmart-Pin": "7788"},
                        json={"voice": {"wake_word": "你好小智"}},
                    ).json()
                    self.assertEqual(patched["voice"]["wake_word"], "你好小智")
                    self.assertEqual(patched["voice"]["dashscope_api_key"], "sk-keep-me")
                    self.assertEqual(patched["home_assistant"]["token"], "ha-keep-me")
                    self.assertEqual(patched["server"]["lan_pin"], "7788")
                finally:
                    config_store.config = orig_cfg

        # 2) One-shot start_local_listen (kws_running=False) binds _response_task so stop_listening() cancels LLM/TTS
        async def _scenario() -> None:
            listener = VoiceListener()
            listener._kws_running = False

            class _DummyInputStream:
                def __init__(self, **_kwargs: Any) -> None:
                    pass

                def __enter__(self) -> "_DummyInputStream":
                    return self

                def __exit__(self, *_args: Any) -> None:
                    pass

            llm_cancelled = asyncio.Event()

            async def _slow_pipeline(_text: str, play_asr_ack: bool = True) -> dict[str, Any]:
                try:
                    await asyncio.sleep(5.0)
                    return {"ok": True}
                except asyncio.CancelledError:
                    llm_cancelled.set()
                    raise

            async def _fake_asr_task() -> str:
                return "明天天气怎么样"

            async def _fake_capture(*_a: Any, **_kw: Any) -> tuple[bool, asyncio.Task[str]]:
                return True, asyncio.create_task(_fake_asr_task())

            with (
                patch("app.services.voice_listener.sd.InputStream", _DummyInputStream),
                patch.object(listener, "_capture_utterance", side_effect=_fake_capture),
                patch.object(listener, "_run_transcript_pipeline", side_effect=_slow_pipeline),
            ):
                listen_call = asyncio.create_task(listener.start_local_listen())
                for _ in range(40):
                    if listener._response_task is not None:
                        break
                    await asyncio.sleep(0.05)
                self.assertIsNotNone(listener._response_task)
                await listener.stop_listening()
                res = await asyncio.wait_for(listen_call, timeout=1.0)
                self.assertTrue(llm_cancelled.is_set(), "In-flight LLM pipeline in non-KWS fallback was NOT cancelled!")
                self.assertTrue(res.get("interrupted"))
                self.assertEqual(mpv_player._duck_depth, 0)

        asyncio.run(_scenario())

    def test_21_stft_cola_flatness_and_voice_pipeline_fixes(self) -> None:
        from app.services.capability_registry import capability_registry
        from app.services.voice_agent import voice_agent

        # 1) COLA sqrt(hann) STFT beamformer preserves constant envelope without 125 Hz 6 dB AM ripple
        fe = AudioFrontend(mic_distance_m=0.07, vad_threshold=0.45)
        fe.start_asr_session(beamforming_enabled=True, lock_from_wake=False)
        t = np.arange(SAMPLE_RATE // 2, dtype=np.float64) / SAMPLE_RATE
        tone = (0.12 * np.sin(2.0 * math.pi * 600.0 * t)).astype(np.float32)
        stereo = np.column_stack((tone, tone))
        out = fe.beamformer.process_chunk(stereo, enable_tracking=False)
        # Inspect steady-state tail after overlap warm-up: envelope peak-to-peak across 128-sample blocks stays flat
        tail = out[1024:-1024]
        block_rms = np.array([float(np.sqrt(np.mean(tail[i : i + 64] ** 2))) for i in range(0, len(tail) - 64, 64)])
        ripple_ratio = float(block_rms.max() / max(block_rms.min(), 1e-6))
        self.assertLess(ripple_ratio, 1.05, f"STFT COLA ripple too high: {ripple_ratio:.3f}")

        # 2) Fast-path fixes: display_sleep "睡吧", explicit pause/resume, tomorrow weather
        self.assertEqual(capability_registry.match_fast_path("睡吧"), ("display_sleep", {}))
        self.assertEqual(capability_registry.match_fast_path("暂停"), ("music_toggle_pause", {"action": "pause"}))
        self.assertEqual(capability_registry.match_fast_path("继续播放"), ("music_toggle_pause", {"action": "resume"}))
        self.assertEqual(capability_registry.match_fast_path("明天天气怎么样"), ("weather_get", {"day": "tomorrow"}))

        async def _scenario() -> None:
            # 3) Explicit pause when already paused must NOT resume playback
            with (
                patch.object(mpv_player, "is_playing", False),
                patch.object(mpv_player, "toggle_pause", AsyncMock()) as toggle_mock,
            ):
                res = await voice_agent.execute_tool("music_toggle_pause", {"action": "pause"})
                self.assertIn("已经暂停", res["spoken"])
                toggle_mock.assert_not_awaited()

            # Explicit resume when already playing must NOT pause playback
            with (
                patch.object(mpv_player, "is_playing", True),
                patch.object(mpv_player, "toggle_pause", AsyncMock()) as toggle_mock,
            ):
                res = await voice_agent.execute_tool("music_toggle_pause", {"action": "resume"})
                self.assertIn("在播放", res["spoken"])
                toggle_mock.assert_not_awaited()

            # 4) Tomorrow weather spoken summary uses forecast data
            fake_weather = {
                "city": "深圳",
                "temp": 24,
                "condition": "多云",
                "temp_min": 20,
                "temp_max": 27,
                "tomorrow": {"condition": "小雨", "temp_min": 18, "temp_max": 23},
            }
            with patch("app.services.voice_agent.fetch_weather", AsyncMock(return_value=fake_weather)):
                res = await voice_agent.execute_tool("weather_get", {"day": "tomorrow"})
                self.assertIn("明天", res["spoken"])
                self.assertIn("小雨", res["spoken"])

            # 5) Punctuation-only ASR transcript dismisses silently instead of calling LLM
            listener = VoiceListener()
            with (
                patch("app.services.voice_listener.tts_service.play_dismiss_chime", AsyncMock()) as chime,
                patch.object(voice_agent, "handle_text_command", AsyncMock()) as llm_mock,
            ):
                res = await listener._run_transcript_pipeline("。")
                self.assertTrue(res.get("silent_dismiss"))
                chime.assert_awaited_once()
                llm_mock.assert_not_awaited()

        asyncio.run(_scenario())


if __name__ == "__main__":
    unittest.main()
