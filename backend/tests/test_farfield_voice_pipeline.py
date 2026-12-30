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
from types import SimpleNamespace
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

        diffuse_noise = rng.normal(0, 0.02, (SAMPLE_RATE, 2)).astype(np.float32)
        self.assertEqual(bf.estimate_tdoa_gcc_phat(diffuse_noise), (0.0, 0.0))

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
                patch("app.services.voice_listener.asr_client.start_prewarm"),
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
            listener._echo = SimpleNamespace(reference_fresh=True)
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
        ids = [c["id"] for c in caps]
        self.assertEqual(len(ids), len(set(ids)))
        for required_id in (
            "weather_get",
            "ui_navigate",
            "ui_set_standby_mode",
            "display_sleep",
            "display_wake",
            "display_set_schedule",
            "voice_set_audio_options",
        ):
            self.assertIn(required_id, ids)
        self.assertEqual(capability_registry.match_fast_path("开启背景降噪"), ("voice_set_audio_options", {"enc_enabled": True}))
        self.assertEqual(capability_registry.match_fast_path("关闭语音打断"), ("voice_set_audio_options", {"barge_in_enabled": False}))
        self.assertEqual(capability_registry.match_fast_path("切换到左麦唤醒"), ("voice_set_audio_options", {"kws_input_mode": "mono"}))
        self.assertEqual(capability_registry.match_fast_path("开启双麦唤醒"), ("voice_set_audio_options", {"kws_input_mode": "dual_channel"}))
        self.assertEqual(capability_registry.match_fast_path("开启回声消除"), ("voice_set_audio_options", {"aec_enabled": True}))
        self.assertEqual(capability_registry.match_fast_path("开启定时开关屏"), ("display_set_schedule", {"enabled": True}))
        self.assertEqual(capability_registry.match_fast_path("关闭定时开关屏"), ("display_set_schedule", {"enabled": False}))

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
                patch("app.services.voice_listener.asr_client.start_prewarm"),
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
                    self.config_received = asyncio.Event()

                async def accept(self) -> None:
                    pass

                async def send_json(self, msg: dict[str, Any]) -> None:
                    self.received.append(msg)
                    if msg["type"] == "config":
                        self.config_received.set()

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
                        for peer in (ws_loopback, ws_lan_unauthed, ws_lan_authed):
                            await asyncio.wait_for(peer.config_received.wait(), 1)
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
                patch("app.services.voice_listener.asr_client.start_prewarm"),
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
                patch.object(mpv_player, "_send_cmd", AsyncMock()) as send_mock,
            ):
                res = await voice_agent.execute_tool("music_toggle_pause", {"action": "pause"})
                self.assertIn("已经暂停", res["spoken"])
                send_mock.assert_not_awaited()

            # Explicit resume when already playing must NOT pause playback
            with (
                patch.object(mpv_player, "is_playing", True),
                patch.object(mpv_player, "_send_cmd", AsyncMock()) as send_mock,
            ):
                res = await voice_agent.execute_tool("music_toggle_pause", {"action": "resume"})
                self.assertIn("在播放", res["spoken"])
                send_mock.assert_not_awaited()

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

    def test_22_asr_prewarm_reuses_socket_discards_on_silence_and_falls_back_on_stale_drop(self) -> None:
        import json
        from app.services.asr_client import AsrClient

        class _FakeWs:
            def __init__(self, events: list[dict[str, Any]], *, fail_first_send: bool = False) -> None:
                self.events = events
                self.fail_first_send = fail_first_send
                self.closed = False
                self.sent: list[Any] = []

            async def __aenter__(self) -> "_FakeWs":
                return self

            async def __aexit__(self, *_args: Any) -> None:
                self.closed = True

            async def send(self, data: Any) -> None:
                if self.fail_first_send:
                    self.fail_first_send = False
                    raise ConnectionError("idle socket reset")
                self.sent.append(data)

            async def recv(self) -> str:
                return json.dumps({"header": {"event": "task-started"}})

            async def __aiter__(self):
                for ev in self.events:
                    yield json.dumps(ev)

        async def _scenario() -> None:
            orig_voice = config_store.config.voice.model_copy(deep=True)
            try:
                config_store.config.voice.dashscope_api_key = "sk-prewarm-test"
                config_store.config.voice.dashscope_host = "dashscope.aliyuncs.com"
                config_store.config.voice.dashscope_model = "fun-asr-realtime"

                ok_events = [
                    {"header": {"event": "result-generated"}, "payload": {"output": {"sentence": {"text": "今天天气", "sentence_end": True}}}},
                    {"header": {"event": "task-finished"}},
                ]

                # 1) Prewarmed socket is reused -> only ONE websockets.connect call total
                client = AsrClient()
                ws1 = _FakeWs(ok_events)
                connect_mock = unittest.mock.MagicMock(return_value=ws1)
                with patch("websockets.connect", connect_mock):
                    client.start_prewarm()
                    await asyncio.sleep(0.02)
                    self.assertEqual(connect_mock.call_count, 1)
                    q: asyncio.Queue[bytes | None] = asyncio.Queue()
                    q.put_nowait(b"\x00" * 3200)
                    q.put_nowait(None)
                    text = await client.stream_pcm_dashscope(q)
                    self.assertEqual(text, "今天天气")
                    self.assertEqual(connect_mock.call_count, 1)
                    self.assertTrue(ws1.closed)

                # 2) Unused prewarmed socket is cleanly closed on discard_prewarm()
                ws2 = _FakeWs(ok_events)
                with patch("websockets.connect", return_value=ws2):
                    client.start_prewarm()
                    await asyncio.sleep(0.02)
                    self.assertFalse(ws2.closed)
                    await client.discard_prewarm()
                    self.assertTrue(ws2.closed)

                # 3) If prewarmed socket drops on initial run-task send, falls back once to fresh connect
                stale_ws = _FakeWs(ok_events, fail_first_send=True)
                fresh_ws = _FakeWs(ok_events)
                connect_seq = unittest.mock.MagicMock(side_effect=[stale_ws, fresh_ws])
                with patch("websockets.connect", connect_seq):
                    client.start_prewarm()
                    await asyncio.sleep(0.02)
                    q2: asyncio.Queue[bytes | None] = asyncio.Queue()
                    q2.put_nowait(b"\x00" * 3200)
                    q2.put_nowait(None)
                    text2 = await client.stream_pcm_dashscope(q2)
                    self.assertEqual(text2, "今天天气")
                    self.assertEqual(connect_seq.call_count, 2)
                    self.assertTrue(stale_ws.closed)
                    self.assertTrue(fresh_ws.closed)
            finally:
                config_store.config.voice = orig_voice

        asyncio.run(_scenario())

    def test_23_prewarm_cancellation_qwen_fallback_ttl_expiry_and_stop_release(self) -> None:
        import json
        from app.services.asr_client import AsrClient
        import app.services.asr_client as asr_mod

        class _PendingWs:
            def __init__(self, unblock: asyncio.Event) -> None:
                self.unblock = unblock
                self.closed = False
                self.sent: list[Any] = []

            async def __aenter__(self) -> "_PendingWs":
                await self.unblock.wait()
                return self

            async def __aexit__(self, *_args: Any) -> None:
                self.closed = True

            async def send(self, data: Any) -> None:
                self.sent.append(data)

        class _QwenWs:
            def __init__(self, events: list[dict[str, Any]]) -> None:
                self.events = events
                self.closed = False
                self.sent: list[Any] = []

            async def __aenter__(self) -> "_QwenWs":
                return self

            async def __aexit__(self, *_args: Any) -> None:
                self.closed = True

            async def send(self, data: Any) -> None:
                self.sent.append(data)

            async def __aiter__(self):
                for ev in self.events:
                    yield json.dumps(ev)

        async def _scenario() -> None:
            orig_voice = config_store.config.voice.model_copy(deep=True)
            try:
                config_store.config.voice.dashscope_api_key = "sk-prewarm-test"
                config_store.config.voice.dashscope_host = "dashscope.aliyuncs.com"
                config_store.config.voice.dashscope_model = "fun-asr-realtime"

                # 1) Cancelling official ASR while prewarm handshake is pending MUST propagate CancelledError
                #    and NEVER open a second cold WebSocket or send PCM.
                client = AsrClient()
                unblock = asyncio.Event()
                pending_ws = _PendingWs(unblock)
                connect_mock = unittest.mock.MagicMock(return_value=pending_ws)
                with patch("websockets.connect", connect_mock):
                    client.start_prewarm()
                    await asyncio.sleep(0.02)
                    q: asyncio.Queue[bytes | None] = asyncio.Queue()
                    q.put_nowait(b"\x01" * 3200)
                    q.put_nowait(None)
                    asr_task = asyncio.create_task(client.stream_pcm_dashscope(q))
                    await asyncio.sleep(0.02)
                    asr_task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asr_task
                    self.assertEqual(connect_mock.call_count, 1)
                    self.assertEqual(pending_ws.sent, [])
                    self.assertFalse(q.empty())

                # 2) Qwen prewarmed socket closes cleanly or terminates with session.created -> session.finished
                #    before session.updated -> ZERO PCM consumed, falls back once to fresh connect and succeeds.
                config_store.config.voice.dashscope_model = "qwen3-asr-flash-realtime"
                for stale_events in (
                    [],
                    [{"type": "session.created"}, {"type": "session.finished"}],
                ):
                    closed_prewarm = _QwenWs(stale_events)
                    fresh_qwen = _QwenWs(
                        [
                            {"type": "session.updated"},
                            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "打开音乐"},
                            {"type": "session.finished"},
                        ]
                    )
                    qwen_connect = unittest.mock.MagicMock(side_effect=[closed_prewarm, fresh_qwen])
                    with patch("websockets.connect", qwen_connect):
                        client.start_prewarm()
                        await asyncio.sleep(0.02)
                        q2: asyncio.Queue[bytes | None] = asyncio.Queue()
                        q2.put_nowait(b"\x02" * 3200)
                        q2.put_nowait(None)
                        text = await client.stream_pcm_dashscope(q2)
                        self.assertEqual(text, "打开音乐")
                        self.assertEqual(qwen_connect.call_count, 2)
                        # Only session.update was sent on stale prewarm socket; PCM went to fresh socket!
                        self.assertEqual(len(closed_prewarm.sent), 1)
                        self.assertGreaterEqual(len(fresh_qwen.sent), 3)

                # 3) Qwen real server error on prewarmed socket MUST raise immediately (no silent retry)
                err_prewarm = _QwenWs([{"type": "error", "error": {"message": "invalid model"}}])
                err_connect = unittest.mock.MagicMock(return_value=err_prewarm)
                with patch("websockets.connect", err_connect):
                    client.start_prewarm()
                    await asyncio.sleep(0.02)
                    q3: asyncio.Queue[bytes | None] = asyncio.Queue()
                    q3.put_nowait(None)
                    with self.assertRaises(RuntimeError):
                        await client.stream_pcm_dashscope(q3)
                    self.assertEqual(err_connect.call_count, 1)

                # 4) TTL expiry timer closes unused prewarmed socket automatically without needing another turn
                idle_ws = _QwenWs([])
                with (
                    patch.object(asr_mod, "PREWARM_TTL_SEC", 0.05),
                    patch("websockets.connect", return_value=idle_ws),
                ):
                    client.start_prewarm()
                    await asyncio.sleep(0.01)
                    self.assertFalse(idle_ws.closed)
                    await asyncio.sleep(0.1)
                    self.assertTrue(idle_ws.closed)

                # 5) stop_listening() awaits capture release and honestly reports timeout if still listening
                listener = VoiceListener()
                listener._listening = True
                listener._capture_idle.clear()

                async def _delayed_capture_exit() -> None:
                    await asyncio.sleep(0.05)
                    listener._listening = False
                    listener._capture_idle.set()

                exit_task = asyncio.create_task(_delayed_capture_exit())
                stop_ok = await listener.stop_listening()
                await exit_task
                self.assertTrue(stop_ok["ok"])
                self.assertFalse(stop_ok["listening"])
                self.assertTrue(stop_ok["released"])
                self.assertFalse(listener._listening)
                self.assertTrue(listener._capture_idle.is_set())

                # Timeout case: capture refuses to release -> MUST report released=False, listening=True
                listener._listening = True
                listener._capture_idle.clear()
                async def _fast_timeout(coro: Any, **_kwargs: Any) -> Any:
                    coro.close()
                    raise asyncio.TimeoutError()
                with patch("app.services.voice_listener.asyncio.wait_for", side_effect=_fast_timeout):
                    stop_timeout = await listener.stop_listening()
                self.assertFalse(stop_timeout["ok"])
                self.assertTrue(stop_timeout["listening"])
                self.assertFalse(stop_timeout["released"])
                self.assertIn("error", stop_timeout)
            finally:
                config_store.config.voice = orig_voice

        asyncio.run(_scenario())

    def test_24_voice_broadcasts_carry_monotonic_turn_id_across_lifecycle(self) -> None:
        from app.services.hardware import hardware_service
        from app.services.voice_agent import voice_agent
        from app.ws_hub import ws_hub

        async def _scenario() -> None:
            listener = VoiceListener()
            events: list[dict[str, Any]] = []

            async def _capture_broadcast(event_type: str, payload: dict[str, Any]) -> None:
                if event_type == "voice":
                    events.append(dict(payload))

            with (
                patch.object(ws_hub, "broadcast", side_effect=_capture_broadcast),
                patch.object(hardware_service, "adjust_volume_async", AsyncMock(return_value={"volume": 40, "error": None})),
                patch.object(tts_service, "speak_text", AsyncMock(return_value=True)),
            ):
                res1 = await listener.handle_text_command("降低音量", client_turn_id="c-1")
                res2 = await listener.handle_text_command("现在几点了", client_turn_id="c-2")

            turn1_events = [e for e in events if e.get("turn_id") == res1["turn_id"]]
            turn2_events = [e for e in events if e.get("turn_id") == res2["turn_id"]]
            self.assertIsInstance(res1.get("turn_id"), int)
            self.assertIsInstance(res2.get("turn_id"), int)
            self.assertTrue(bool(res1.get("turn_epoch")))
            self.assertEqual(res1["turn_epoch"], res2["turn_epoch"])
            self.assertEqual(res1.get("client_turn_id"), "c-1")
            self.assertEqual(res2.get("client_turn_id"), "c-2")
            self.assertGreater(res2["turn_id"], res1["turn_id"])
            self.assertEqual([e["state"] for e in turn1_events], ["thinking", "done"])
            self.assertEqual([e["state"] for e in turn2_events], ["thinking", "done"])
            self.assertTrue(all(e.get("turn_epoch") == res1["turn_epoch"] for e in turn1_events + turn2_events))
            self.assertTrue(all(e.get("client_turn_id") == "c-1" for e in turn1_events))

            # Delayed stop_listening() bound to old turn_id must NOT tag idle with a newer turn or report released=True
            # when a newer capture starts during cleanup.
            events.clear()
            old_turn = listener._next_turn_id()
            listener._listening = True
            listener._active_capture_turn_id = old_turn
            listener._capture_idle.clear()

            async def _swap_to_newer_turn() -> None:
                await asyncio.sleep(0.03)
                new_turn = listener._next_turn_id()
                listener._active_capture_turn_id = new_turn
                listener._listening = True
                listener._capture_idle.set()

            swap_task = asyncio.create_task(_swap_to_newer_turn())
            with patch.object(ws_hub, "broadcast", side_effect=_capture_broadcast):
                stop_res = await listener.stop_listening()
            await swap_task
            self.assertTrue(stop_res.get("superseded"))
            self.assertEqual(stop_res.get("turn_id"), old_turn)
            self.assertTrue(stop_res.get("listening"))
            self.assertFalse(stop_res.get("released"))
            self.assertEqual(events, [], "Superseded stop MUST NOT broadcast idle tagged with newer turn")

            # Rejected text request during active recording A MUST NOT make stop_listening(A) think a new turn started!
            events.clear()
            rec_turn = listener._next_turn_id()
            listener._mark_turn_started(rec_turn)
            listener._listening = True
            listener._active_capture_turn_id = rec_turn
            listener._active_capture_client_turn_id = "c-rec-a"
            listener._capture_idle.clear()
            listener._stop_event.clear()

            rejected = await listener.handle_text_command("提高亮度", client_turn_id="c-rej-1")
            self.assertFalse(rejected["ok"])
            self.assertIn("正在聆听", rejected["error"])

            async def _exit_rec_on_stop() -> None:
                while not listener._stop_event.is_set():
                    await asyncio.sleep(0.01)
                listener._listening = False
                listener._active_capture_turn_id = None
                listener._active_capture_client_turn_id = None
                listener._capture_idle.set()

            exiter = asyncio.create_task(_exit_rec_on_stop())
            with patch.object(ws_hub, "broadcast", side_effect=_capture_broadcast):
                stop_a = await listener.stop_listening(target_turn_id=rec_turn, target_turn_epoch=listener._turn_epoch)
            await exiter
            self.assertTrue(stop_a["ok"])
            self.assertFalse(stop_a.get("superseded", False))
            self.assertTrue(stop_a["released"])
            self.assertFalse(stop_a["listening"])

            # Pre-cancellation: stop arrives BEFORE request with same client_turn_id -> request aborts immediately!
            pre_stop = await listener.stop_listening(target_client_turn_id="c-early-cancel")
            self.assertTrue(pre_stop["ok"])
            early_res = await listener.handle_text_command("打开音乐", client_turn_id="c-early-cancel")
            self.assertTrue(early_res.get("interrupted"))

            # Race during final discard_prewarm await: if Turn B starts during discard_prewarm, stop MUST report released=False!
            events.clear()
            turn_x = listener._next_turn_id()
            listener._mark_turn_started(turn_x)
            listener._listening = False
            listener._active_capture_turn_id = None
            listener._capture_idle.set()

            async def _start_b_during_discard() -> None:
                turn_b = listener._next_turn_id()
                listener._mark_turn_started(turn_b)
                listener._listening = True
                listener._active_capture_turn_id = turn_b
                listener._capture_idle.clear()

            with (
                patch("app.services.voice_listener.asr_client.discard_prewarm", side_effect=_start_b_during_discard),
                patch.object(ws_hub, "broadcast", side_effect=_capture_broadcast),
            ):
                stop_x = await listener.stop_listening(target_turn_id=turn_x)
            self.assertTrue(stop_x.get("superseded"))
            self.assertTrue(stop_x["listening"])
            self.assertFalse(stop_x["released"])
            self.assertEqual(events, [])
            listener._listening = False
            listener._active_capture_turn_id = None
            listener._capture_idle.set()

            # Stop arriving during _run_tracked_session's duck() preparation MUST abort before runner executes
            # and cleanly restore mpv duck depth to 0!
            mpv_player.is_playing = True
            mpv_player._duck_depth = 0
            duck_entered = asyncio.Event()
            release_duck = asyncio.Event()
            runner_called = False
            orig_duck = mpv_player.duck

            async def _slow_duck() -> None:
                await orig_duck()
                duck_entered.set()
                await release_duck.wait()

            async def _spy_handle(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
                nonlocal runner_called
                runner_called = True
                return {"reply": "should not run", "actions": []}

            interrupt_called = 0
            orig_interrupt = listener.interrupt_active_response

            async def _spy_interrupt() -> bool:
                nonlocal interrupt_called
                interrupt_called += 1
                return await orig_interrupt()

            with (
                patch.object(mpv_player, "duck", side_effect=_slow_duck),
                patch.object(listener, "interrupt_active_response", side_effect=_spy_interrupt),
                patch.object(voice_agent, "handle_text_command", side_effect=_spy_handle),
            ):
                cmd_task = asyncio.create_task(listener.handle_text_command("打开音乐", client_turn_id="c-prep-cancel"))
                await asyncio.wait_for(duck_entered.wait(), timeout=1.0)
                stop_prep = await listener.stop_listening(target_client_turn_id="c-prep-cancel")
                self.assertTrue(stop_prep["ok"])
                release_duck.set()
                prep_res = await cmd_task
            self.assertTrue(prep_res.get("interrupted"))
            self.assertFalse(runner_called, "Runner MUST NOT execute after stop arrived during duck() preparation")
            self.assertEqual(interrupt_called, 0, "Cancelled request in duck() MUST NOT call interrupt_active_response()")
            self.assertEqual(mpv_player._duck_depth, 0)

            # Cancel registered response task BEFORE its first coroutine step executes:
            # outer _run_tracked_session finally MUST still unduck() and clear response owner!
            runner_called = False
            mpv_player._duck_depth = 0
            stop_early_task: asyncio.Task[dict[str, Any]] | None = None
            orig_create_task = asyncio.create_task

            def _intercept_create_task(coro: Any, *args: Any, **kwargs: Any) -> asyncio.Task[Any]:
                nonlocal stop_early_task
                if stop_early_task is None:
                    # Queue stop FIRST so it cancels the newly registered runner task BEFORE its very first step!
                    stop_early_task = orig_create_task(
                        listener.stop_listening(target_client_turn_id="c-before-step")
                    )
                return orig_create_task(coro, *args, **kwargs)

            with (
                patch.object(asyncio, "create_task", side_effect=_intercept_create_task),
                patch.object(voice_agent, "handle_text_command", side_effect=_spy_handle),
            ):
                early_res = await listener.handle_text_command("打开音乐", client_turn_id="c-before-step")
            if stop_early_task is not None:
                await stop_early_task
            self.assertTrue(early_res.get("interrupted"))
            self.assertFalse(runner_called, "Pre-first-step cancelled runner MUST NOT run")
            self.assertEqual(mpv_player._duck_depth, 0, "mpv duck depth MUST be restored even if child task never stepped")
            self.assertIsNone(listener._active_response_turn_id)
            self.assertIsNone(listener._active_response_client_turn_id)
            self.assertIsNone(listener._response_task)

            # KWS / always-on stream manual mic handoff: cancel _complete_response_task BEFORE its first step!
            # MUST still unduck mpv, cancel ASR stream_task, resolve manual HTTP result_future, and clear owner!
            mpv_player._duck_depth = 0
            unduck_count = 0
            orig_unduck_kws = mpv_player.unduck

            async def _spy_unduck_kws() -> None:
                nonlocal unduck_count
                unduck_count += 1
                await orig_unduck_kws()

            asr_never_finishes = asyncio.Event()

            async def _hang_asr() -> str:
                await asr_never_finishes.wait()
                return "never"

            kws_stream_task = asyncio.create_task(_hang_asr())
            manual_future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()

            async def _fake_capture(_audio_q: Any, _on_partial: Any) -> tuple[bool, asyncio.Task[str]]:
                return True, kws_stream_task

            class _FakeSpotter:
                def reset_stream(self, _s: Any) -> None:
                    pass

            stop_kws_early: asyncio.Task[dict[str, Any]] | None = None
            orig_spawn = listener._spawn_response_task

            def _intercept_spawn(*args: Any, **kwargs: Any) -> Any:
                nonlocal stop_kws_early
                stop_kws_early = asyncio.create_task(
                    listener.stop_listening(target_client_turn_id="c-kws-early")
                )
                return orig_spawn(*args, **kwargs)

            with (
                patch.object(mpv_player, "unduck", side_effect=_spy_unduck_kws),
                patch.object(listener, "_capture_utterance", side_effect=_fake_capture),
                patch.object(listener, "_spawn_response_task", side_effect=_intercept_spawn),
                patch.object(tts_service, "play_wake_ack", AsyncMock()),
                patch.object(tts_service, "wait_for_echo_tail", AsyncMock()),
                patch.object(ws_hub, "broadcast", AsyncMock()),
                patch("app.services.voice_listener.asr_client.start_prewarm"),
                patch("app.services.voice_listener.asr_client.discard_prewarm", AsyncMock()),
            ):
                await listener._handle_utterance_in_stream(
                    audio_q=asyncio.Queue(),
                    spotter=_FakeSpotter(),
                    kws_streams=[object()],
                    wake_label="",
                    result_future=manual_future,
                    client_turn_id="c-kws-early",
                )
                assert stop_kws_early is not None
                stop_kws_res = await stop_kws_early
            self.assertTrue(stop_kws_res["released"])
            self.assertEqual(unduck_count, 1, "mpv_player.unduck() MUST run even if KWS response task never stepped")
            self.assertEqual(mpv_player._duck_depth, 0)
            self.assertTrue(manual_future.done(), "Manual HTTP future MUST be resolved on pre-step cancellation")
            self.assertTrue(manual_future.result().get("interrupted"))
            self.assertTrue(kws_stream_task.done(), "ASR stream_task MUST be cancelled on pre-step cancellation")
            self.assertIsNone(listener._active_response_turn_id)
            self.assertIsNone(listener._active_response_client_turn_id)
            self.assertIsNone(listener._response_task)
            mpv_player.is_playing = False

            # Race during final ws_hub.broadcast("voice", idle) await: if Turn B starts during broadcast,
            # stop MUST still report listening=True / released=False / superseded=True!
            turn_y = listener._next_turn_id()
            listener._mark_turn_started(turn_y)
            listener._listening = False
            listener._active_capture_turn_id = None
            listener._capture_idle.set()

            async def _start_b_during_idle_broadcast(_ev_type: str, _payload: dict[str, Any]) -> None:
                turn_b = listener._next_turn_id()
                listener._mark_turn_started(turn_b)
                listener._listening = True
                listener._active_capture_turn_id = turn_b
                listener._capture_idle.clear()

            with patch.object(ws_hub, "broadcast", side_effect=_start_b_during_idle_broadcast):
                stop_y = await listener.stop_listening(target_turn_id=turn_y)
            self.assertTrue(stop_y.get("superseded"))
            self.assertTrue(stop_y["listening"])
            self.assertFalse(stop_y["released"])
            listener._listening = False
            listener._active_capture_turn_id = None
            listener._capture_idle.set()

        asyncio.run(_scenario())

    def test_25_cancelled_stop_does_not_cancel_response_cleanup(self) -> None:
        from app.services.asr_client import asr_client
        from app.ws_hub import ws_hub

        async def _scenario() -> None:
            listener = VoiceListener()
            turn_id = listener._next_turn_id()
            listener._mark_turn_started(turn_id)
            restoring = asyncio.Event()
            allow_restore = asyncio.Event()
            restored = asyncio.Event()

            async def restore_volume() -> None:
                restoring.set()
                await allow_restore.wait()
                restored.set()

            with (
                patch.object(mpv_player, "unduck", AsyncMock(side_effect=restore_volume)) as unduck,
                patch.object(tts_service, "stop_playback", return_value=False),
                patch.object(asr_client, "discard_prewarm", AsyncMock()),
                patch.object(ws_hub, "broadcast", AsyncMock()),
            ):
                asr = asyncio.create_task(asyncio.Event().wait())
                stop = asyncio.create_task(listener.stop_listening(target_turn_id=turn_id))
                response, _ = listener._spawn_response_task(True, asr, turn_id=turn_id)
                await asyncio.wait_for(restoring.wait(), timeout=1)
                stop.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await stop

                retry = asyncio.create_task(listener.stop_listening(target_turn_id=turn_id))
                await asyncio.sleep(0)
                try:
                    self.assertFalse(retry.done(), "A second stop must wait for the shared cleanup")
                finally:
                    allow_restore.set()
                self.assertTrue((await asyncio.wait_for(retry, timeout=1))["released"])
                self.assertTrue(restored.is_set())
                unduck.assert_awaited_once()
                self.assertTrue(asr.cancelled())
                self.assertTrue(response.cancelled())
                self.assertIsNone(listener._response_task)
                self.assertIsNone(listener._active_response_turn_id)
                self.assertEqual(listener._response_cleanups, {})

        asyncio.run(_scenario())


class VoiceCapabilityValidationTests(unittest.TestCase):
    def test_argumentless_cloud_tool_accepts_omitted_or_blank_arguments(self) -> None:
        from types import SimpleNamespace
        from app.services.voice_agent import VoiceAgent

        async def scenario() -> None:
            agent = VoiceAgent()
            for arguments in ({}, {"arguments": ""}, {"arguments": "  "}):
                next_track = AsyncMock(return_value={"ok": True})
                response = SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {"choices": [{"message": {"tool_calls": [{
                        "id": "next", "function": {"name": "music_next", **arguments},
                    }]}}]},
                )
                with (
                    patch.object(agent, "_resolve_llm_key", return_value="mock"),
                    patch.object(agent, "_build_system_prompt", new=AsyncMock(return_value="test")),
                    patch("app.services.voice_agent.get_http_client", return_value=SimpleNamespace(post=AsyncMock(return_value=response))),
                    patch("app.services.voice_agent.mpv_player.next_track", new=next_track),
                    patch("app.services.voice_agent.ws_hub.broadcast", new=AsyncMock()),
                ):
                    result = await agent.handle_text_command("这首听完了，麻烦换一首我还没听的歌")
                    next_track.assert_awaited_once()
                    self.assertTrue(result["actions"][0]["result"]["ok"])

        asyncio.run(scenario())

    def test_invalid_cloud_tool_arguments_never_change_device(self) -> None:
        from app.services.voice_agent import VoiceAgent

        async def scenario() -> None:
            agent = VoiceAgent()
            calls = ("", "{", "[]", "{}", '{"percent":true}', '{"percent":101}', '{"percent":40,"delta":5}')
            for args in calls:
                message = {"tool_calls": [{
                    "id": "invalid-volume",
                    "function": {"name": "audio_set_volume", "arguments": args},
                }]}
                from types import SimpleNamespace
                response = SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {"choices": [{"message": message}]},
                )
                client = SimpleNamespace(post=AsyncMock(return_value=response))
                with (
                    patch.object(agent, "_resolve_llm_key", return_value="mock"),
                    patch.object(agent, "_build_system_prompt", new=AsyncMock(return_value="test")),
                    patch("app.services.voice_agent.get_http_client", return_value=client),
                    patch("app.services.voice_agent.hardware_service.set_volume_async", new=AsyncMock()) as set_volume,
                    patch("app.services.voice_agent.hardware_service.adjust_volume_async", new=AsyncMock()) as adjust_volume,
                    patch("app.services.voice_agent.ws_hub.broadcast", new=AsyncMock()),
                ):
                    result = await agent.handle_text_command("请按你理解的舒适程度调一下声音")
                    self.assertFalse(result["actions"][0]["result"]["ok"])
                    set_volume.assert_not_awaited()
                    adjust_volume.assert_not_awaited()
                    client.post.assert_awaited_once()

        asyncio.run(scenario())

    def test_invalid_hot_reload_preserves_tool_schemas_and_fast_paths(self) -> None:
        import tempfile
        from app.services.capability_registry import CAPABILITIES_PATH, CapabilityRegistry

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "capabilities.yaml"
            path.write_bytes(CAPABILITIES_PATH.read_bytes())
            with patch("app.services.capability_registry.CAPABILITIES_PATH", path):
                registry = CapabilityRegistry()
                tools = registry.build_tool_schemas()
                fast = registry.match_fast_path("降低音量")
                self.assertIsNotNone(fast)
                path.write_text("capabilities: [{id: audio_set_volume, parameters: 123}]")
                self.assertEqual(registry.build_tool_schemas(), tools)
                self.assertEqual(registry.match_fast_path("降低音量"), fast)

    def test_mdtc_kws_spotter_interface_and_noise_rejection(self) -> None:
        from app.services.kws_engine import (
            DEFAULT_MDTC_MODEL,
            FIXED_WAKE_WORD,
            HAS_ONNXRUNTIME,
            MdtcKwsSpotter,
        )
        from app.services.voice_listener import _decode_kws_streams

        if not (HAS_ONNXRUNTIME and DEFAULT_MDTC_MODEL.exists()):
            self.skipTest("onnxruntime or kws_mdtc_xiaomiao.onnx not installed")

        spotter = MdtcKwsSpotter(DEFAULT_MDTC_MODEL, label=FIXED_WAKE_WORD, threshold=0.55, num_threads=1)
        streams = [spotter.create_stream(), spotter.create_stream()]
        rng = np.random.default_rng(7)
        # Feed 2.0 s of quiet room noise + silence in 100 ms blocks (must NOT false-trigger)
        for _ in range(20):
            chunk = rng.normal(0.0, 0.002, 1600).astype(np.float32)
            detected = _decode_kws_streams(spotter, streams, [chunk])
            self.assertEqual(detected, "")

        # Verify pre-AGC energy & ambient-floor SNR gate suppresses quiet-room floor even if threshold is low
        quiet_spotter = MdtcKwsSpotter(DEFAULT_MDTC_MODEL, label=FIXED_WAKE_WORD, threshold=0.05, num_threads=1)
        quiet_stream = quiet_spotter.create_stream()
        for _ in range(60):
            # ThinkSmart View typical dead-quiet mic floor (~0.00045 RMS)
            quiet_chunk = rng.normal(0.0, 0.00045, 1600).astype(np.float32)
            quiet_stream.accept_waveform(16000, quiet_chunk)
            if quiet_spotter.is_ready(quiet_stream):
                quiet_spotter.decode_stream(quiet_stream)
                self.assertEqual(quiet_spotter.get_result(quiet_stream), "")
        self.assertFalse(quiet_spotter._speech_energy_ok(quiet_stream))
        # A genuine far-field speech burst (~0.0035 RMS over 0.00045 floor) passes the gate cleanly
        speech_chunk = rng.normal(0.0, 0.0035, 1600).astype(np.float32)
        quiet_stream.accept_waveform(16000, speech_chunk)
        self.assertTrue(quiet_spotter._speech_energy_ok(quiet_stream))

        # Verify VoiceListener auto-selects mdtc-onnx for the fixed wake word without changing the pipeline
        orig_cfg = config_store.config.model_copy(deep=True)
        try:
            config_store.config.voice = VoiceConfig()
            listener = VoiceListener()
            built = listener._build_spotter()
            self.assertIsInstance(built, MdtcKwsSpotter)
            status = listener.get_status()
            self.assertEqual(status["configured_kws_engine"], "mdtc-onnx")
            self.assertEqual(status["configured_kws_model"], DEFAULT_MDTC_MODEL.name)
            self.assertAlmostEqual(status["configured_kws_threshold"], 0.55)
            # Not actively listening yet -> active_* must remain empty
            self.assertEqual(status["active_kws_engine"], "")
            self.assertEqual(status["active_wake_word"], "")
        finally:
            config_store.config = orig_cfg

    def test_mdtc_default_model_checksum_and_corruption_guard(self) -> None:
        import tempfile
        from app.services.kws_engine import (
            DEFAULT_MDTC_MODEL,
            DEFAULT_MDTC_MODEL_SHA256,
            HAS_ONNXRUNTIME,
            verify_default_mdtc_model,
        )

        if not (HAS_ONNXRUNTIME and DEFAULT_MDTC_MODEL.exists()):
            self.skipTest("onnxruntime or kws_mdtc_xiaomiao.onnx not installed")

        ok, digest = verify_default_mdtc_model(DEFAULT_MDTC_MODEL)
        self.assertTrue(ok)
        self.assertEqual(digest, DEFAULT_MDTC_MODEL_SHA256)
        sha_file = DEFAULT_MDTC_MODEL.with_suffix(".sha256")
        self.assertTrue(sha_file.is_file())
        self.assertIn(DEFAULT_MDTC_MODEL_SHA256, sha_file.read_text(encoding="utf-8"))

        orig_cfg = config_store.config.model_copy(deep=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            corrupted = Path(tmpdir) / "kws_mdtc_xiaomiao.onnx"
            corrupted.write_bytes(b"corrupted-onnx-bytes")
            missing_sherpa = Path(tmpdir) / "no-sherpa"
            try:
                config_store.config.voice = VoiceConfig()
                listener = VoiceListener()
                with (
                    patch("app.services.voice_listener.DEFAULT_MDTC_MODEL", corrupted),
                    patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", missing_sherpa),
                ):
                    status = listener.get_status()
                    self.assertFalse(status["kws_model_ready"])
                    self.assertIn("SHA-256", status["kws_error"])
            finally:
                config_store.config = orig_cfg

    def test_kws_selection_strict_custom_word_and_overrides(self) -> None:
        import shutil
        import tempfile
        from app.services.kws_engine import DEFAULT_MDTC_MODEL, FIXED_WAKE_WORD, FIXED_WAKE_WORD_PINYIN, HAS_ONNXRUNTIME, MdtcKwsSpotter

        orig_cfg = config_store.config.model_copy(deep=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            missing_dir = tmp / "missing-sherpa"
            empty_dir = tmp / "empty-sherpa"
            empty_dir.mkdir()
            valid_sherpa = tmp / "valid-sherpa"
            valid_sherpa.mkdir()
            (valid_sherpa / "tokens.txt").write_text("<blk> 0\n", encoding="utf-8")
            for pfx in ("encoder", "decoder", "joiner"):
                (valid_sherpa / f"{pfx}-dummy.int8.onnx").write_bytes(b"x")

            try:
                listener = VoiceListener()

                # 1) Custom wake word WITHOUT Sherpa dir MUST NOT fall back to fixed 小喵小喵 MDTC model
                config_store.config.voice = VoiceConfig(wake_word="你好管家", wake_word_pinyin="n ǐ h ǎo g uǎn j iā")
                with patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", missing_dir):
                    st = listener.get_status()
                    self.assertFalse(st["kws_model_ready"])
                    self.assertEqual(st["configured_wake_word"], "你好管家")
                    self.assertEqual(st["configured_kws_engine"], "")
                    self.assertEqual(st["active_wake_word"], "")
                    self.assertEqual(st["active_kws_engine"], "")
                    self.assertIn("你好管家", st["kws_error"])
                    with self.assertRaises(FileNotFoundError):
                        listener._build_spotter()

                # 2) Custom wake word WITH Sherpa dir + valid pinyin -> selects sherpa-onnx with sherpa_threshold (0.25)
                with (
                    patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", valid_sherpa),
                    patch("app.services.voice_listener.HAS_SHERPA", True),
                ):
                    st = listener.get_status()
                    self.assertTrue(st["kws_model_ready"])
                    self.assertEqual(st["configured_kws_engine"], "sherpa-onnx")
                    self.assertAlmostEqual(st["configured_kws_threshold"], 0.25)

                    # 2b) Missing pinyin or stale default 小喵小喵 pinyin is rejected cleanly
                    config_store.config.voice.wake_word_pinyin = ""
                    st_empty = listener.get_status()
                    self.assertFalse(st_empty["kws_model_ready"])
                    self.assertIn("拼音", st_empty["kws_error"])

                    config_store.config.voice.wake_word_pinyin = FIXED_WAKE_WORD_PINYIN
                    st_stale = listener.get_status()
                    self.assertFalse(st_stale["kws_model_ready"])
                    self.assertIn("wake_word_pinyin", st_stale["kws_error"])

                # 3) Custom wake word WITH Sherpa dependency unavailable -> rejected with actionable error
                config_store.config.voice = VoiceConfig(wake_word="你好管家", wake_word_pinyin="n ǐ h ǎo g uǎn j iā")
                with (
                    patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", valid_sherpa),
                    patch("app.services.voice_listener.HAS_SHERPA", False),
                ):
                    st = listener.get_status()
                    self.assertFalse(st["kws_model_ready"])
                    self.assertIn("sherpa-onnx", st["kws_error"])

                # 4) Default word without onnxruntime falls back to Sherpa (0.25) when Sherpa dir exists, else errors cleanly
                config_store.config.voice = VoiceConfig(wake_word=FIXED_WAKE_WORD)
                with (
                    patch("app.services.voice_listener.HAS_ONNXRUNTIME", False),
                    patch("app.services.voice_listener.HAS_SHERPA", True),
                    patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", valid_sherpa),
                ):
                    st = listener.get_status()
                    self.assertTrue(st["kws_model_ready"])
                    self.assertEqual(st["configured_kws_engine"], "sherpa-onnx")
                    self.assertAlmostEqual(st["configured_kws_threshold"], 0.25)
                with (
                    patch("app.services.voice_listener.HAS_ONNXRUNTIME", False),
                    patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", missing_dir),
                ):
                    st = listener.get_status()
                    self.assertFalse(st["kws_model_ready"])
                    self.assertIn("onnxruntime", st["kws_error"])

                # 5) Explicit override paths (.onnx vs directory)
                if HAS_ONNXRUNTIME and DEFAULT_MDTC_MODEL.is_file():
                    # Built-in fixed .onnx rejected for non-fixed wake word
                    config_store.config.voice = VoiceConfig(
                        wake_word="你好管家",
                        wake_word_pinyin="n ǐ h ǎo g uǎn j iā",
                        kws_model_dir=str(DEFAULT_MDTC_MODEL),
                    )
                    st = listener.get_status()
                    self.assertFalse(st["kws_model_ready"])
                    self.assertIn(FIXED_WAKE_WORD, st["kws_error"])

                    # Copied fixed .onnx at another path MUST ALSO be rejected for custom wake words (never relabel fixed model)
                    copied_onnx = tmp / "custom_guanjia.onnx"
                    shutil.copy2(DEFAULT_MDTC_MODEL, copied_onnx)
                    config_store.config.voice = VoiceConfig(
                        wake_word="你好管家",
                        wake_word_pinyin="n ǐ h ǎo g uǎn j iā",
                        mdtc_threshold=0.61,
                        kws_model_dir=str(copied_onnx),
                    )
                    st = listener.get_status()
                    self.assertFalse(st["kws_model_ready"])
                    self.assertEqual(st["configured_kws_engine"], "")
                    self.assertIn(FIXED_WAKE_WORD, st["kws_error"])
                    with self.assertRaises(FileNotFoundError):
                        listener._build_spotter()

                    # Explicit .onnx override at another path IS accepted for the fixed wake word 小喵小喵
                    config_store.config.voice = VoiceConfig(
                        wake_word=FIXED_WAKE_WORD,
                        mdtc_threshold=0.61,
                        kws_model_dir=str(copied_onnx),
                    )
                    st = listener.get_status()
                    self.assertTrue(st["kws_model_ready"])
                    self.assertEqual(st["configured_kws_engine"], "mdtc-onnx")
                    self.assertAlmostEqual(st["configured_kws_threshold"], 0.61)
                    built = listener._build_spotter()
                    self.assertIsInstance(built, MdtcKwsSpotter)
                    self.assertEqual(built.label, FIXED_WAKE_WORD)

                # Invalid override directory rejected cleanly
                config_store.config.voice = VoiceConfig(
                    wake_word="你好管家",
                    wake_word_pinyin="n ǐ h ǎo g uǎn j iā",
                    kws_model_dir=str(empty_dir),
                )
                st = listener.get_status()
                self.assertFalse(st["kws_model_ready"])
                self.assertIn("无效", st["kws_error"])
            finally:
                config_store.config = orig_cfg

    def test_kws_config_switch_clears_active_state_and_recovers(self) -> None:
        import tempfile

        async def _scenario() -> None:
            orig_cfg = config_store.config.model_copy(deep=True)
            with tempfile.TemporaryDirectory() as tmpdir:
                missing_dir = Path(tmpdir) / "missing-sherpa"
                try:
                    config_store.config.voice = VoiceConfig()
                    listener = VoiceListener()
                    # Simulate actively listening on fixed 小喵小喵 MDTC
                    listener._kws_running = True
                    listener._active_kws_engine = "mdtc-onnx"
                    listener._active_kws_model = "kws_mdtc_xiaomiao.onnx"
                    listener._active_wake_word = "小喵小喵"
                    listener._active_kws_threshold = 0.55

                    st_before = listener.get_status()
                    self.assertTrue(st_before["kws_running"])
                    self.assertEqual(st_before["active_wake_word"], "小喵小喵")
                    self.assertEqual(st_before["active_kws_engine"], "mdtc-onnx")

                    prev = config_store.config.model_copy(deep=True)
                    config_store.config.voice.wake_word = "你好管家"
                    config_store.config.voice.wake_word_pinyin = "n ǐ h ǎo g uǎn j iā"
                    saved = config_store.config.model_copy(deep=True)

                    with (
                        patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", missing_dir),
                        patch("app.services.voice_listener.ws_hub.broadcast", new=AsyncMock()),
                    ):
                        await listener.on_config_updated(prev, saved)
                        st_broken = listener.get_status()
                        self.assertFalse(st_broken["kws_running"])
                        self.assertFalse(st_broken["kws_model_ready"])
                        self.assertEqual(st_broken["configured_wake_word"], "你好管家")
                        self.assertEqual(st_broken["active_wake_word"], "")
                        self.assertEqual(st_broken["active_kws_engine"], "")
                        self.assertEqual(st_broken["active_kws_model"], "")
                        self.assertIsNone(st_broken["active_kws_threshold"])
                        self.assertIn("你好管家", st_broken["kws_error"])

                        # Switch back to default 小喵小喵 -> recovers plan & launches KWS task
                        prev2 = saved
                        config_store.config.voice.wake_word = "小喵小喵"
                        saved2 = config_store.config.model_copy(deep=True)
                        with patch.object(listener, "_kws_loop", new=AsyncMock()):
                            await listener.on_config_updated(prev2, saved2)
                            if listener._kws_task:
                                await listener._kws_task
                            st_rec = listener.get_status()
                            self.assertTrue(st_rec["kws_model_ready"])
                            self.assertEqual(st_rec["configured_kws_engine"], "mdtc-onnx")
                            self.assertEqual(st_rec["kws_error"], "")
                finally:
                    config_store.config = orig_cfg

        asyncio.run(_scenario())

    def test_legacy_kws_threshold_migration_and_engine_isolation(self) -> None:
        import shutil
        import tempfile
        import yaml
        from pydantic import ValidationError
        from app.config import AppConfig, ConfigStore, migrate_disk_config
        from app.services.kws_engine import DEFAULT_MDTC_MODEL, FIXED_WAKE_WORD, HAS_ONNXRUNTIME

        # --- Part A: Disk YAML compatibility layer (Finding 1) ---
        # 1) Legacy Sherpa config (你好小刘 @ 0.25) keeps sherpa=0.25 and default mdtc=0.55
        cfg_old = AppConfig.model_validate(migrate_disk_config({"voice": {"wake_word": "你好小刘", "kws_threshold": 0.25}}))
        self.assertAlmostEqual(cfg_old.voice.sherpa_threshold, 0.25)
        self.assertAlmostEqual(cfg_old.voice.mdtc_threshold, 0.55)
        self.assertEqual(cfg_old.voice.wake_word_pinyin, "n ǐ h ǎo x iǎo l iú")
        self.assertNotIn("kws_threshold", cfg_old.model_dump()["voice"])

        # 2) Legacy disk YAML with kws_threshold=0 (legal in 268db80, runtime fallback 0.25) and voice.enabled=False
        #    MUST load cleanly on startup without losing unrelated settings or existing new fields!
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_yaml = Path(tmpdir) / "config.yaml"
            legacy_yaml.write_text(
                yaml.safe_dump(
                    {
                        "server": {"port": 9999},
                        "weather": {"city": "杭州"},
                        "voice": {
                            "enabled": False,
                            "wake_word": "你好小刘",
                            "kws_threshold": 0,
                            "dashscope_api_key": "sk-keep-me",
                        },
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            with patch("app.config.CONFIG_PATH", legacy_yaml):
                loaded = ConfigStore().config
            self.assertEqual(loaded.server.port, 9999)
            self.assertEqual(loaded.weather.city, "杭州")
            self.assertFalse(loaded.voice.enabled)
            self.assertEqual(loaded.voice.dashscope_api_key, "sk-keep-me")
            self.assertEqual(loaded.voice.wake_word, "你好小刘")
            self.assertEqual(loaded.voice.wake_word_pinyin, "n ǐ h ǎo x iǎo l iú")
            self.assertAlmostEqual(loaded.voice.sherpa_threshold, 0.25)
            self.assertAlmostEqual(loaded.voice.mdtc_threshold, 0.55)

            # Out-of-range / invalid legacy disk kws_threshold must preserve existing new fields and never crash startup
            for bad_disk_val in (0, 0.0, -0.2, 0.01, 1.5, "bad", True):
                legacy_yaml.write_text(
                    yaml.safe_dump(
                        {
                            "weather": {"city": "南京"},
                            "voice": {
                                "enabled": False,
                                "wake_word": "小喵小喵",
                                "mdtc_threshold": 0.61,
                                "sherpa_threshold": 0.29,
                                "kws_threshold": bad_disk_val,
                            },
                        },
                        allow_unicode=True,
                    ),
                    encoding="utf-8",
                )
                with patch("app.config.CONFIG_PATH", legacy_yaml):
                    loaded2 = ConfigStore().config
                self.assertEqual(loaded2.weather.city, "南京")
                self.assertAlmostEqual(loaded2.voice.mdtc_threshold, 0.61)
                self.assertAlmostEqual(loaded2.voice.sherpa_threshold, 0.29)

            # Legacy custom wake word omitting wake_word_pinyin on disk must NOT silently stamp default 小喵小喵 pinyin
            legacy_yaml.write_text(
                yaml.safe_dump(
                    {"voice": {"wake_word": "你好管家", "kws_threshold": 0.18}},
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            with patch("app.config.CONFIG_PATH", legacy_yaml):
                loaded_custom = ConfigStore().config
            self.assertEqual(loaded_custom.voice.wake_word, "你好管家")
            self.assertEqual(loaded_custom.voice.wake_word_pinyin, "")
            self.assertAlmostEqual(loaded_custom.voice.sherpa_threshold, 0.18)
            self.assertAlmostEqual(loaded_custom.voice.mdtc_threshold, 0.55)

        # 3) Conservative disk-only heuristics when wake_word omitted or early MDTC/explicit paths on disk
        cfg_omitted = AppConfig.model_validate(migrate_disk_config({"voice": {"kws_threshold": 0.25}}))
        self.assertAlmostEqual(cfg_omitted.voice.sherpa_threshold, 0.25)
        self.assertAlmostEqual(cfg_omitted.voice.mdtc_threshold, 0.55)

        cfg_mdtc = AppConfig.model_validate(migrate_disk_config({"voice": {"wake_word": "小喵小喵", "kws_threshold": 0.62}}))
        self.assertAlmostEqual(cfg_mdtc.voice.mdtc_threshold, 0.62)
        self.assertAlmostEqual(cfg_mdtc.voice.sherpa_threshold, 0.25)

        cfg_onnx = AppConfig.model_validate(migrate_disk_config({"voice": {"kws_model_dir": "/tmp/x.onnx", "kws_threshold": 0.42}}))
        self.assertAlmostEqual(cfg_onnx.voice.mdtc_threshold, 0.42)
        self.assertAlmostEqual(cfg_onnx.voice.sherpa_threshold, 0.25)
        cfg_dir = AppConfig.model_validate(migrate_disk_config({"voice": {"kws_model_dir": "/tmp/sherpa", "kws_threshold": 0.31}}))
        self.assertAlmostEqual(cfg_dir.voice.sherpa_threshold, 0.31)
        self.assertAlmostEqual(cfg_dir.voice.mdtc_threshold, 0.55)

        # --- Part B: Live PATCH & PUT routing via unified resolve_kws_plan (Finding 2) ---
        async def _live_patch_check() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                sherpa_dir = tmp / "sherpa-kws"
                sherpa_dir.mkdir()
                (sherpa_dir / "tokens.txt").write_text("<blk> 0\n", encoding="utf-8")
                for pfx in ("encoder", "decoder", "joiner"):
                    (sherpa_dir / f"{pfx}-dummy.int8.onnx").write_bytes(b"x")
                missing_dir = tmp / "missing-sherpa"
                extra_onnx = tmp / "alt_mdtc.onnx"
                if DEFAULT_MDTC_MODEL.is_file():
                    shutil.copy2(DEFAULT_MDTC_MODEL, extra_onnx)
                else:
                    extra_onnx.write_bytes(b"fake-onnx")

                with (
                    patch("app.config.CONFIG_PATH", tmp / "config.yaml"),
                    patch("app.config.ws_hub.broadcast", new=AsyncMock()),
                ):
                    store = ConfigStore()
                    # Seed non-default sherpa_threshold to prove MDTC patches never clobber it
                    store.config.voice.sherpa_threshold = 0.19

                    if HAS_ONNXRUNTIME and DEFAULT_MDTC_MODEL.is_file():
                        # 1) MDTC active: PATCH 0.30 (< 0.35!) MUST route to mdtc_threshold, NOT sherpa_threshold!
                        c_30 = await store.patch({"voice": {"kws_threshold": 0.30}})
                        self.assertAlmostEqual(c_30.voice.mdtc_threshold, 0.30)
                        self.assertAlmostEqual(c_30.voice.sherpa_threshold, 0.19)

                        # 2) MDTC active: PATCH 0.55 routes to mdtc_threshold, preserves sherpa_threshold=0.19
                        c_55 = await store.patch({"voice": {"kws_threshold": 0.55}})
                        self.assertAlmostEqual(c_55.voice.mdtc_threshold, 0.55)
                        self.assertAlmostEqual(c_55.voice.sherpa_threshold, 0.19)

                        # 3) New-field precedence: explicit mdtc_threshold beats legacy kws_threshold
                        c_prec = await store.patch({"voice": {"mdtc_threshold": 0.66, "kws_threshold": 0.30}})
                        self.assertAlmostEqual(c_prec.voice.mdtc_threshold, 0.66)
                        self.assertAlmostEqual(c_prec.voice.sherpa_threshold, 0.19)

                        # 4) Explicit sherpa_threshold + legacy kws_threshold while MDTC active updates both cleanly
                        c_both = await store.patch({"voice": {"sherpa_threshold": 0.21, "kws_threshold": 0.44}})
                        self.assertAlmostEqual(c_both.voice.mdtc_threshold, 0.44)
                        self.assertAlmostEqual(c_both.voice.sherpa_threshold, 0.21)

                        # 5) Explicit .onnx override routes 0.30 to mdtc_threshold
                        c_onnx_ov = await store.patch({
                            "voice": {"wake_word": FIXED_WAKE_WORD, "kws_model_dir": str(extra_onnx), "kws_threshold": 0.30}
                        })
                        self.assertAlmostEqual(c_onnx_ov.voice.mdtc_threshold, 0.30)
                        self.assertAlmostEqual(c_onnx_ov.voice.sherpa_threshold, 0.21)
                        await store.patch({"voice": {"kws_model_dir": ""}})

                    # 6) Default word in Sherpa fallback (HAS_ONNXRUNTIME=False): PATCH 0.55 MUST route to sherpa_threshold!
                    with (
                        patch("app.services.voice_listener.HAS_ONNXRUNTIME", False),
                        patch("app.services.voice_listener.HAS_SHERPA", True),
                        patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", sherpa_dir),
                    ):
                        store.config.voice.mdtc_threshold = 0.62
                        c_fb = await store.patch({"voice": {"wake_word": FIXED_WAKE_WORD, "kws_threshold": 0.55}})
                        self.assertAlmostEqual(c_fb.voice.sherpa_threshold, 0.55)
                        self.assertAlmostEqual(c_fb.voice.mdtc_threshold, 0.62)

                    # 7) Same-request word change to custom word + valid pinyin routes 0.55 to sherpa_threshold
                    with (
                        patch("app.services.voice_listener.HAS_SHERPA", True),
                        patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", sherpa_dir),
                    ):
                        store.config.voice.mdtc_threshold = 0.68
                        c_word = await store.patch({
                            "voice": {
                                "wake_word": "你好管家",
                                "wake_word_pinyin": "n ǐ h ǎo g uǎn j iā",
                                "kws_threshold": 0.55,
                            }
                        })
                        self.assertAlmostEqual(c_word.voice.sherpa_threshold, 0.55)
                        self.assertAlmostEqual(c_word.voice.mdtc_threshold, 0.68)

                        # Same-request explicit Sherpa dir override with fixed word routes 0.48 to sherpa_threshold
                        c_sdir = await store.patch({
                            "voice": {
                                "wake_word": FIXED_WAKE_WORD,
                                "kws_model_dir": str(sherpa_dir),
                                "kws_threshold": 0.48,
                            }
                        })
                        self.assertAlmostEqual(c_sdir.voice.sherpa_threshold, 0.48)
                        self.assertAlmostEqual(c_sdir.voice.mdtc_threshold, 0.68)

                    # 8) No available engine -> legacy kws_threshold MUST fail validation (422), NOT guess an engine;
                    #    unless BOTH explicit new thresholds are supplied (new fields win).
                    with (
                        patch("app.services.voice_listener.HAS_ONNXRUNTIME", False),
                        patch("app.services.voice_listener.HAS_SHERPA", False),
                        patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", missing_dir),
                    ):
                        await store.patch({"voice": {"wake_word": FIXED_WAKE_WORD, "kws_model_dir": ""}})
                        with self.assertRaises(ValidationError):
                            await store.patch({"voice": {"kws_threshold": 0.30}})
                        # New fields explicitly provided still succeed even when no engine is available
                        c_new_only = await store.patch({
                            "voice": {"mdtc_threshold": 0.63, "sherpa_threshold": 0.24, "kws_threshold": 0.30}
                        })
                        self.assertAlmostEqual(c_new_only.voice.mdtc_threshold, 0.63)
                        self.assertAlmostEqual(c_new_only.voice.sherpa_threshold, 0.24)

                    # 9) Strict validation rejects 0, None, bool, strings, out-of-range
                    for bad_val in (0, 0.0, None, "bad", True, 1.5, 0.01):
                        with self.assertRaises(ValidationError):
                            await store.patch({"voice": {"kws_threshold": bad_val}})

        asyncio.run(_live_patch_check())

        # --- Part C: HTTP PATCH & PUT /api/system/config return 422 on invalid / unroutable legacy kws_threshold ---
        orig_cfg = config_store.config.model_copy(deep=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            missing_dir = tmp / "missing-sherpa"
            with patch("app.config.CONFIG_PATH", tmp / "config.yaml"):
                client = TestClient(app)
                try:
                    for bad_val in (0, 0.0, None, "bad", True, 1.5, 0.01):
                        resp = client.patch("/api/system/config", json={"voice": {"kws_threshold": bad_val}})
                        self.assertEqual(resp.status_code, 422, f"Expected 422 for PATCH kws_threshold={bad_val!r}, got {resp.status_code}")
                        put_resp = client.put("/api/system/config", json={"voice": {"kws_threshold": bad_val}})
                        self.assertEqual(put_resp.status_code, 422, f"Expected 422 for PUT kws_threshold={bad_val!r}, got {put_resp.status_code}")

                    # Unroutable live PATCH when no engine is available -> HTTP 422
                    with (
                        patch("app.services.voice_listener.HAS_ONNXRUNTIME", False),
                        patch("app.services.voice_listener.HAS_SHERPA", False),
                        patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", missing_dir),
                    ):
                        resp_no_eng = client.patch("/api/system/config", json={"voice": {"kws_threshold": 0.30}})
                        self.assertEqual(resp_no_eng.status_code, 422)

                    if HAS_ONNXRUNTIME and DEFAULT_MDTC_MODEL.is_file():
                        config_store.config.voice = VoiceConfig(
                            wake_word=FIXED_WAKE_WORD, mdtc_threshold=0.55, sherpa_threshold=0.18
                        )
                        resp_ok = client.patch("/api/system/config", json={"voice": {"kws_threshold": 0.30}})
                        self.assertEqual(resp_ok.status_code, 200)
                        body = resp_ok.json()
                        self.assertAlmostEqual(body["voice"]["mdtc_threshold"], 0.30)
                        self.assertAlmostEqual(body["voice"]["sherpa_threshold"], 0.18)
                finally:
                    config_store.config = orig_cfg

    def test_kws_lifecycle_status_states_and_ws_broadcast(self) -> None:
        import threading
        from app.services.kws_engine import DEFAULT_MDTC_MODEL, FIXED_WAKE_WORD, HAS_ONNXRUNTIME

        if not (HAS_ONNXRUNTIME and DEFAULT_MDTC_MODEL.is_file()):
            self.skipTest("MDTC runtime model unavailable")

        orig_cfg = config_store.config.model_copy(deep=True)
        events: list[tuple[str, dict[str, Any]]] = []

        async def _capture_broadcast(event_type: str, payload: dict[str, Any], **_kwargs: Any) -> None:
            events.append((event_type, dict(payload)))

        async def _scenario() -> None:
            try:
                config_store.config.voice = VoiceConfig(
                    enabled=True,
                    kws_enabled=True,
                    wake_word=FIXED_WAKE_WORD,
                    mdtc_threshold=0.55,
                )
                listener = VoiceListener()
                entered = threading.Event()
                release = threading.Event()

                def _slow_build(plan: Any, raw_pinyin: str) -> tuple[Any, Any]:
                    entered.set()
                    release.wait(timeout=5.0)
                    return object(), plan

                stream_entered = asyncio.Event()
                stop_stream = asyncio.Event()

                async def _fake_stream(_spotter: Any, plan: Any = None, generation: int | None = None) -> None:
                    if listener._is_current_kws_generation(generation or 0) and plan is not None:
                        listener._publish_active_kws_state(plan)
                        await listener._broadcast_kws_status()
                    stream_entered.set()
                    await stop_stream.wait()

                with (
                    patch("app.services.voice_listener.HAS_SOUNDDEVICE", True),
                    patch("app.services.voice_listener.ws_hub.broadcast", side_effect=_capture_broadcast),
                    patch.object(listener, "_build_spotter_with_plan", side_effect=_slow_build),
                    patch.object(listener, "_run_kws_stream", side_effect=_fake_stream),
                ):
                    await listener.start_kws_daemon()
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2.0))

                    # While model is still loading: kws_state == "starting", active fields remain empty
                    st_loading = listener.get_status()
                    self.assertEqual(st_loading["kws_state"], "starting")
                    self.assertTrue(st_loading["kws_starting"])
                    self.assertFalse(st_loading["kws_running"])
                    self.assertEqual(st_loading["active_wake_word"], "")
                    self.assertEqual(st_loading["configured_wake_word"], FIXED_WAKE_WORD)

                    release.set()
                    await asyncio.wait_for(stream_entered.wait(), timeout=2.0)

                    # Once stream opens: kws_state == "running", active fields populated
                    st_running = listener.get_status()
                    self.assertEqual(st_running["kws_state"], "running")
                    self.assertFalse(st_running["kws_starting"])
                    self.assertTrue(st_running["kws_running"])
                    self.assertEqual(st_running["active_wake_word"], FIXED_WAKE_WORD)
                    self.assertEqual(st_running["active_kws_engine"], "mdtc-onnx")

                    stop_stream.set()
                    await listener.stop_kws_daemon()
                    st_stopped = listener.get_status()
                    self.assertEqual(st_stopped["kws_state"], "stopped")
                    self.assertFalse(st_stopped["kws_running"])
                    self.assertEqual(st_stopped["active_wake_word"], "")

                voice_status_states = [p.get("kws_state") for t, p in events if t == "voice_status"]
                self.assertIn("starting", voice_status_states)
                self.assertIn("running", voice_status_states)
                self.assertIn("stopped", voice_status_states)
            finally:
                config_store.config = orig_cfg

        asyncio.run(_scenario())

    def test_fixed_word_sherpa_fallback_uses_fixed_pinyin_not_stale_custom_pinyin(self) -> None:
        import tempfile
        from app.services.kws_engine import FIXED_WAKE_WORD, FIXED_WAKE_WORD_PINYIN

        orig_cfg = config_store.config.model_copy(deep=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            sherpa_dir = tmp / "sherpa-kws"
            sherpa_dir.mkdir()
            (sherpa_dir / "tokens.txt").write_text("<blk> 0\n", encoding="utf-8")
            for pfx in ("encoder", "decoder", "joiner"):
                (sherpa_dir / f"{pfx}-dummy.int8.onnx").write_bytes(b"x")

            captured: dict[str, Any] = {}

            class _FakeSherpaSpotter:
                def __init__(self, **kwargs: Any) -> None:
                    captured["kwargs"] = kwargs
                    kw_path = Path(kwargs["keywords_file"])
                    captured["kw_path"] = kw_path
                    captured["keywords_text"] = kw_path.read_text(encoding="utf-8")

            try:
                # Repro: user switched back from "你好管家" to default "小喵小喵" while stale custom pinyin remained,
                # and onnxruntime is unavailable so default word falls back to sherpa-onnx.
                config_store.config.voice = VoiceConfig(
                    wake_word=FIXED_WAKE_WORD,
                    wake_word_pinyin="n ǐ h ǎo g uǎn j iā",
                    sherpa_threshold=0.25,
                )
                listener = VoiceListener()
                with (
                    patch("app.services.voice_listener.HAS_ONNXRUNTIME", False),
                    patch("app.services.voice_listener.HAS_SHERPA", True),
                    patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", sherpa_dir),
                    patch("app.services.voice_listener.sherpa_onnx.KeywordSpotter", _FakeSherpaSpotter),
                ):
                    spotter = listener._build_spotter()
                    self.assertIsInstance(spotter, _FakeSherpaSpotter)
                    self.assertEqual(captured["keywords_text"].strip(), f"{FIXED_WAKE_WORD_PINYIN} @{FIXED_WAKE_WORD}")
                    self.assertAlmostEqual(captured["kwargs"]["keywords_threshold"], 0.25)
                    self.assertFalse(captured["kw_path"].exists())
            finally:
                config_store.config = orig_cfg

    def test_concurrent_sherpa_builds_use_isolated_keywords_files_and_clean_up(self) -> None:
        import tempfile
        import threading

        orig_cfg = config_store.config.model_copy(deep=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            sherpa_dir = Path(tmpdir) / "sherpa-kws"
            sherpa_dir.mkdir()
            (sherpa_dir / "tokens.txt").write_text("<blk> 0\n", encoding="utf-8")
            for pfx in ("encoder", "decoder", "joiner"):
                (sherpa_dir / f"{pfx}-dummy.int8.onnx").write_bytes(b"x")

            old_entered = threading.Event()
            new_entered = threading.Event()
            old_done = threading.Event()
            seen: dict[str, tuple[Path, str]] = {}

            class _InterleavedSherpaSpotter:
                def __init__(self, **kwargs: Any) -> None:
                    kw_path = Path(kwargs["keywords_file"])
                    content = kw_path.read_text(encoding="utf-8").strip()
                    if "你好管家" in content:
                        old_entered.set()
                        # Wait until new worker has also written its own keywords file
                        self.assert_ok = new_entered.wait(timeout=3.0)
                        # Re-read right before construction finishes to prove no cross-overwrite
                        seen["old"] = (kw_path, kw_path.read_text(encoding="utf-8").strip())
                        old_done.set()
                    else:
                        new_entered.set()
                        # Wait until old worker has finished & cleaned up before new worker reads its file
                        self.assert_ok = old_done.wait(timeout=3.0)
                        seen["new"] = (kw_path, kw_path.read_text(encoding="utf-8").strip())

            try:
                listener = VoiceListener()
                with (
                    patch("app.services.voice_listener.HAS_SHERPA", True),
                    patch("app.services.voice_listener.DEFAULT_KWS_MODEL_DIR", sherpa_dir),
                    patch("app.services.voice_listener.sherpa_onnx.KeywordSpotter", _InterleavedSherpaSpotter),
                ):
                    config_store.config.voice = VoiceConfig(wake_word="你好管家", wake_word_pinyin="n ǐ h ǎo g uǎn j iā")
                    old_plan = listener._resolve_kws_plan()
                    config_store.config.voice = VoiceConfig(wake_word="你好助手", wake_word_pinyin="n ǐ h ǎo zh ù sh ǒu")
                    new_plan = listener._resolve_kws_plan()

                    errors: list[BaseException] = []

                    def _run(plan: Any, pinyin: str) -> None:
                        try:
                            listener._build_spotter_with_plan(plan, pinyin)
                        except BaseException as exc:
                            errors.append(exc)

                    t_old = threading.Thread(target=_run, args=(old_plan, "n ǐ h ǎo g uǎn j iā"))
                    t_new = threading.Thread(target=_run, args=(new_plan, "n ǐ h ǎo zh ù sh ǒu"))
                    t_old.start()
                    self.assertTrue(old_entered.wait(timeout=3.0))
                    t_new.start()
                    t_old.join(timeout=5.0)
                    t_new.join(timeout=5.0)

                    self.assertEqual(errors, [])
                    self.assertIn("old", seen)
                    self.assertIn("new", seen)
                    self.assertNotEqual(seen["old"][0], seen["new"][0])
                    self.assertEqual(seen["old"][1], "n ǐ h ǎo g uǎn j iā @你好管家")
                    self.assertEqual(seen["new"][1], "n ǐ h ǎo zh ù sh ǒu @你好助手")
                    self.assertFalse(seen["old"][0].exists())
                    self.assertFalse(seen["new"][0].exists())
            finally:
                old_entered.set()
                new_entered.set()
                old_done.set()
                config_store.config = orig_cfg

    def test_slow_kws_model_load_cannot_clobber_newer_active_model_on_hot_switch(self) -> None:
        import shutil
        import tempfile
        import threading
        from contextlib import asynccontextmanager
        from app.services.kws_engine import DEFAULT_MDTC_MODEL, FIXED_WAKE_WORD, HAS_ONNXRUNTIME

        if not (HAS_ONNXRUNTIME and DEFAULT_MDTC_MODEL.is_file()):
            self.skipTest("onnxruntime or kws_mdtc_xiaomiao.onnx not installed")

        async def _scenario() -> None:
            orig_cfg = config_store.config.model_copy(deep=True)
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                old_onnx = tmp / "old.onnx"
                new_onnx = tmp / "new.onnx"
                shutil.copy2(DEFAULT_MDTC_MODEL, old_onnx)
                shutil.copy2(DEFAULT_MDTC_MODEL, new_onnx)

                old_started = threading.Event()
                release_old = threading.Event()
                old_finished = threading.Event()

                class _FakeSpotter:
                    def __init__(self, model_path: Path, **_kwargs: Any) -> None:
                        self.name = Path(model_path).name
                        if self.name == "old.onnx":
                            old_started.set()
                            release_old.wait(timeout=5.0)
                            old_finished.set()

                    def create_stream(self) -> object:
                        return object()

                    def reset_stream(self, _st: object) -> None:
                        pass

                @asynccontextmanager
                async def _fake_open_stream(**_kwargs: Any):
                    yield object()

                try:
                    listener = VoiceListener()
                    config_store.config.voice = VoiceConfig(
                        wake_word=FIXED_WAKE_WORD,
                        kws_model_dir=str(old_onnx),
                        mdtc_threshold=0.55,
                    )

                    with (
                        patch("app.services.voice_listener.HAS_SOUNDDEVICE", True),
                        patch("app.services.voice_listener.MdtcKwsSpotter", _FakeSpotter),
                        patch("app.services.voice_listener._select_capture_device", new=AsyncMock(return_value=(None, 2, False))),
                        patch("app.services.voice_listener._open_input_stream", side_effect=_fake_open_stream),
                        patch("app.services.voice_listener.hardware_service.ensure_builtin_microphone", new=AsyncMock()),
                        patch("app.services.voice_listener.ws_hub.broadcast", new=AsyncMock()),
                    ):
                        await listener.start_kws_daemon()
                        self.assertTrue(
                            await asyncio.to_thread(old_started.wait, 3.0),
                            "old.onnx worker thread never started",
                        )

                        # Stop old task while old.onnx thread is still blocked, then switch to new.onnx
                        await listener.stop_kws_daemon()
                        config_store.config.voice.kws_model_dir = str(new_onnx)
                        config_store.config.voice.mdtc_threshold = 0.62
                        await listener.start_kws_daemon()

                        # Wait until new.onnx opens capture and publishes active state
                        for _ in range(100):
                            if listener.get_status()["kws_running"]:
                                break
                            await asyncio.sleep(0.02)

                        st_new = listener.get_status()
                        self.assertTrue(st_new["kws_running"])
                        self.assertEqual(st_new["active_kws_model"], "new.onnx")
                        self.assertEqual(st_new["active_kws_engine"], "mdtc-onnx")
                        self.assertEqual(st_new["active_wake_word"], FIXED_WAKE_WORD)
                        self.assertAlmostEqual(st_new["active_kws_threshold"], 0.62)

                        # Release blocked old.onnx worker thread and verify active state never regresses
                        release_old.set()
                        self.assertTrue(await asyncio.to_thread(old_finished.wait, 3.0))
                        await asyncio.sleep(0.08)

                        st_after = listener.get_status()
                        self.assertTrue(st_after["kws_running"])
                        self.assertEqual(st_after["active_kws_model"], "new.onnx")
                        self.assertEqual(st_after["active_kws_engine"], "mdtc-onnx")
                        self.assertEqual(st_after["active_wake_word"], FIXED_WAKE_WORD)
                        self.assertAlmostEqual(st_after["active_kws_threshold"], 0.62)

                        await listener.stop_kws_daemon()
                finally:
                    release_old.set()
                    config_store.config = orig_cfg

        asyncio.run(_scenario())


if __name__ == "__main__":
    unittest.main()
