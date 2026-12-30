"""Lightweight streaming Causal MDTC wake-word engine (ONNX Runtime + pure-NumPy Fbank).

Drop-in replacement for sherpa_onnx.KeywordSpotter implementing the exact 5-method stream interface
expected by VoiceListener (`create_stream`, `is_ready`, `decode_streams`, `get_result`, `reset_stream`)
without modifying any downstream audio capture, AEC, DOA lock, beamforming, VAD, ASR, or TTS logic.
"""

from __future__ import annotations

from collections import deque
import hashlib
from pathlib import Path
from typing import Any, Callable, NamedTuple

import numpy as np

try:
    import onnxruntime as ort  # type: ignore

    HAS_ONNXRUNTIME = True
except Exception:
    HAS_ONNXRUNTIME = False

try:
    import sherpa_onnx  # type: ignore  # noqa: F401

    HAS_SHERPA = True
except Exception:
    HAS_SHERPA = False

MODELS_DIR = Path(__file__).resolve().parent.parent.parent / "models"
DEFAULT_MDTC_MODEL = MODELS_DIR / "kws_mdtc_xiaomiao.onnx"
DEFAULT_KWS_MODEL_DIR = MODELS_DIR / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
DEFAULT_MDTC_MODEL_VERSION = "mdtc-v3-quiet-guard"
DEFAULT_MDTC_MODEL_SHA256 = "7fce30cdfee5bb555c2543d98c382c2af320e042d01ef86450ae1853da1cd253"
FIXED_WAKE_WORD = "小喵小喵"
FIXED_WAKE_WORD_PINYIN = "x iǎo m iāo x iǎo m iāo"
LEGACY_DEFAULT_WAKE_WORD = "你好小刘"
LEGACY_DEFAULT_WAKE_WORD_PINYIN = "n ǐ h ǎo x iǎo l iú"
DEFAULT_MDTC_THRESHOLD = 0.55
DEFAULT_SHERPA_THRESHOLD = 0.25


class KwsPlan(NamedTuple):
    ready: bool
    engine: str  # "mdtc-onnx" | "sherpa-onnx" | ""
    model_path: Path | None
    wake_word: str
    threshold: float
    error: str = ""


def verify_default_mdtc_model(path: Path = DEFAULT_MDTC_MODEL) -> tuple[bool, str]:
    """Verify the bundled default MDTC ONNX runtime weight against its pinned SHA-256."""
    if not path.is_file():
        return False, f"缺少默认 MDTC 唤醒模型文件：{path}"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != DEFAULT_MDTC_MODEL_SHA256:
        return False, f"MDTC 模型 SHA-256 不匹配（实际 {digest[:12]}，期望 {DEFAULT_MDTC_MODEL_SHA256[:12]}）"
    return True, digest


def is_valid_sherpa_dir(model_dir: Path) -> bool:
    if not model_dir.is_dir():
        return False
    if not (model_dir / "tokens.txt").is_file():
        return False
    return all(
        bool(list(model_dir.glob(f"{prefix}*.onnx")))
        for prefix in ("encoder", "decoder", "joiner")
    )


def validate_sherpa_pinyin(configured_word: str, raw_pinyin: str) -> tuple[str, str]:
    """Returns (resolved_pinyin, error). Fixed wake word always uses its pinned pinyin."""
    if configured_word == FIXED_WAKE_WORD:
        return FIXED_WAKE_WORD_PINYIN, ""
    pinyin = raw_pinyin.strip()
    if not pinyin:
        return "", f"自定义唤醒词「{configured_word}」缺少声调拼音（wake_word_pinyin），请补充拼音或改回默认唤醒词「{FIXED_WAKE_WORD}」"
    if pinyin == FIXED_WAKE_WORD_PINYIN:
        return "", f"自定义唤醒词「{configured_word}」的声调拼音仍为默认「{FIXED_WAKE_WORD}」拼音，请同步修改 wake_word_pinyin"
    return pinyin, ""


def resolve_kws_plan(
    *,
    wake_word: str,
    wake_word_pinyin: str,
    mdtc_threshold: float | None,
    sherpa_threshold: float | None,
    kws_model_dir: str,
    has_onnxruntime: bool | None = None,
    has_sherpa: bool | None = None,
    default_mdtc_model: Path | None = None,
    default_sherpa_dir: Path | None = None,
    verify_default_mdtc: Callable[[Path], tuple[bool, str]] | None = None,
) -> KwsPlan:
    """Single source of truth for KWS engine/model/threshold selection."""
    ort_ok = HAS_ONNXRUNTIME if has_onnxruntime is None else has_onnxruntime
    sherpa_ok = HAS_SHERPA if has_sherpa is None else has_sherpa
    mdtc_default = DEFAULT_MDTC_MODEL if default_mdtc_model is None else default_mdtc_model
    sherpa_default = DEFAULT_KWS_MODEL_DIR if default_sherpa_dir is None else default_sherpa_dir
    verify_fn = verify_default_mdtc_model if verify_default_mdtc is None else verify_default_mdtc

    configured_word = wake_word.strip() or FIXED_WAKE_WORD
    mdtc_thr = float(mdtc_threshold if mdtc_threshold is not None else DEFAULT_MDTC_THRESHOLD)
    sherpa_thr = float(sherpa_threshold if sherpa_threshold is not None else DEFAULT_SHERPA_THRESHOLD)
    override_raw = kws_model_dir.strip()

    if override_raw:
        p = Path(override_raw).expanduser()
        if p.suffix.lower() == ".onnx":
            if configured_word != FIXED_WAKE_WORD:
                return KwsPlan(
                    False, "", None, configured_word, mdtc_thr,
                    f"MDTC ONNX 引擎仅支持固定唤醒词「{FIXED_WAKE_WORD}」，自定义词「{configured_word}」请使用 sherpa-onnx 模型目录与声调拼音（不复用/重标固定词 ONNX 模型）",
                )
            if not ort_ok:
                return KwsPlan(
                    False, "", None, configured_word, mdtc_thr,
                    "已指定 MDTC ONNX 模型，但未安装 onnxruntime（请运行 pip install 'onnxruntime>=1.19.0'）",
                )
            if not p.is_file():
                return KwsPlan(False, "", None, configured_word, mdtc_thr, f"指定的 MDTC 模型文件不存在：{p}")
            try:
                is_builtin_fixed = mdtc_default.exists() and p.resolve() == mdtc_default.resolve()
            except OSError:
                is_builtin_fixed = p == mdtc_default
            if is_builtin_fixed:
                ok_sha, sha_msg = verify_fn(p)
                if not ok_sha:
                    return KwsPlan(False, "", None, configured_word, mdtc_thr, sha_msg)
            return KwsPlan(True, "mdtc-onnx", p, FIXED_WAKE_WORD, mdtc_thr)

        if not sherpa_ok:
            return KwsPlan(
                False, "", None, configured_word, sherpa_thr,
                "指定的 sherpa-onnx 模型目录需要安装 sherpa-onnx 依赖（当前未安装）",
            )
        if not is_valid_sherpa_dir(p):
            return KwsPlan(
                False, "", None, configured_word, sherpa_thr,
                f"指定的 sherpa-onnx 唤醒模型目录无效或缺少 tokens/encoder/decoder/joiner：{p}",
            )
        _, pinyin_err = validate_sherpa_pinyin(configured_word, wake_word_pinyin)
        if pinyin_err:
            return KwsPlan(False, "", None, configured_word, sherpa_thr, pinyin_err)
        return KwsPlan(True, "sherpa-onnx", p, configured_word, sherpa_thr)

    if configured_word == FIXED_WAKE_WORD:
        if ort_ok and mdtc_default.is_file():
            ok_sha, sha_msg = verify_fn(mdtc_default)
            if ok_sha:
                return KwsPlan(True, "mdtc-onnx", mdtc_default, FIXED_WAKE_WORD, mdtc_thr)
            if sherpa_ok and is_valid_sherpa_dir(sherpa_default):
                return KwsPlan(True, "sherpa-onnx", sherpa_default, FIXED_WAKE_WORD, sherpa_thr)
            return KwsPlan(False, "", None, FIXED_WAKE_WORD, mdtc_thr, sha_msg)
        if sherpa_ok and is_valid_sherpa_dir(sherpa_default):
            return KwsPlan(True, "sherpa-onnx", sherpa_default, FIXED_WAKE_WORD, sherpa_thr)
        if not ort_ok and mdtc_default.is_file():
            return KwsPlan(
                False, "", None, FIXED_WAKE_WORD, mdtc_thr,
                "默认「小喵小喵」MDTC 模型已就绪，但未安装 onnxruntime（请运行 pip install 'onnxruntime>=1.19.0'）",
            )
        return KwsPlan(
            False, "", None, FIXED_WAKE_WORD, mdtc_thr,
            f"未找到默认唤醒模型 {mdtc_default.name}，也未找到可用的 sherpa-onnx 通用唤醒模型",
        )

    # Custom wake word: NEVER silently load the fixed "小喵小喵" MDTC model.
    if not sherpa_ok:
        return KwsPlan(
            False, "", None, configured_word, sherpa_thr,
            f"自定义唤醒词「{configured_word}」需要 sherpa-onnx 引擎（当前未安装）；请安装 sherpa-onnx 或改回默认唤醒词「{FIXED_WAKE_WORD}」",
        )
    if not is_valid_sherpa_dir(sherpa_default):
        return KwsPlan(
            False, "", None, configured_word, sherpa_thr,
            f"自定义唤醒词「{configured_word}」需要 sherpa-onnx 通用模型目录（{sherpa_default.name} 缺失或不完整）；请下载该模型或改回默认唤醒词「{FIXED_WAKE_WORD}」",
        )
    _, pinyin_err = validate_sherpa_pinyin(configured_word, wake_word_pinyin)
    if pinyin_err:
        return KwsPlan(False, "", None, configured_word, sherpa_thr, pinyin_err)
    return KwsPlan(True, "sherpa-onnx", sherpa_default, configured_word, sherpa_thr)

SAMPLE_RATE = 16000
FBANK_N_MELS = 40
FBANK_FRAME_LEN = 400    # 25 ms
FBANK_FRAME_SHIFT = 160  # 10 ms
FBANK_N_FFT = 512
FBANK_PREEMPH = 0.97
FBANK_FMIN = 20.0
FBANK_FMAX = 7600.0


def _hz_to_mel(hz: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)


def _mel_to_hz(mel: np.ndarray | float) -> np.ndarray | float:
    return 700.0 * (np.power(10.0, np.asarray(mel, dtype=np.float64) / 2595.0) - 1.0)


def _build_mel_filterbank() -> np.ndarray:
    n_bins = FBANK_N_FFT // 2 + 1
    fft_freqs = np.linspace(0.0, SAMPLE_RATE / 2.0, n_bins, dtype=np.float64)
    mel_points = np.linspace(float(_hz_to_mel(FBANK_FMIN)), float(_hz_to_mel(FBANK_FMAX)), FBANK_N_MELS + 2)
    hz_points = _mel_to_hz(mel_points)
    fb = np.zeros((n_bins, FBANK_N_MELS), dtype=np.float64)
    for m in range(FBANK_N_MELS):
        left, center, right = hz_points[m], hz_points[m + 1], hz_points[m + 2]
        up = (fft_freqs - left) / max(1e-10, center - left)
        down = (right - fft_freqs) / max(1e-10, right - center)
        fb[:, m] = np.maximum(0.0, np.minimum(up, down))
    return fb.astype(np.float32)


def _build_povey_window() -> np.ndarray:
    n = np.arange(FBANK_FRAME_LEN, dtype=np.float64)
    hann = 0.5 - 0.5 * np.cos(2.0 * np.pi * n / (FBANK_FRAME_LEN - 1))
    return np.power(np.maximum(hann, 0.0), 0.85).astype(np.float32)


_MEL_FB = _build_mel_filterbank()
_POVEY_WIN = _build_povey_window()


class _WideCausalAGC:
    """KWS-internal causal RMS normalizer spanning ThinkSmart View's far-field (-63 dBFS) to close-talk range."""

    def __init__(
        self,
        target_rms: float = 0.08,
        max_gain: float = 120.0,
        noise_floor: float = 0.00015,
        init_gain: float = 15.0,
        attack: float = 0.60,
        lift: float = 0.35,
    ) -> None:
        self.target_rms = target_rms
        self.max_gain = max_gain
        self.noise_floor = noise_floor
        self.init_gain = init_gain
        self.attack = attack
        self.lift = lift
        self._gain = init_gain

    def reset(self) -> None:
        self._gain = self.init_gain

    def process(self, samples: np.ndarray) -> np.ndarray:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return x
        rms = float(np.sqrt(np.mean(x * x)))
        if rms > self.noise_floor:
            desired = min(self.max_gain, max(0.5, self.target_rms / (rms + 1e-8)))
        else:
            desired = min(self._gain, self.init_gain)
        coeff = self.attack if desired < self._gain else self.lift
        self._gain += coeff * (desired - self._gain)
        out = x * self._gain
        peak = float(np.max(np.abs(out)))
        if peak > 0.92:
            out = np.tanh(out / 0.95) * 0.95
        return out.astype(np.float32, copy=False)


class _StreamingFbank:
    """Chunk-by-chunk 40-dim Kaldi log-Mel Fbank extractor."""

    def __init__(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)

    def accept_waveform(self, samples: np.ndarray) -> np.ndarray:
        wav = np.asarray(samples, dtype=np.float32).reshape(-1)
        if wav.size == 0:
            return np.zeros((0, FBANK_N_MELS), dtype=np.float32)
        buf = np.concatenate((self._buf, wav)) if self._buf.size else wav
        if buf.size < FBANK_FRAME_LEN:
            self._buf = buf.copy()
            return np.zeros((0, FBANK_N_MELS), dtype=np.float32)
        n_frames = 1 + (buf.size - FBANK_FRAME_LEN) // FBANK_FRAME_SHIFT
        idx = (
            np.arange(n_frames, dtype=np.int64)[:, None] * FBANK_FRAME_SHIFT
            + np.arange(FBANK_FRAME_LEN, dtype=np.int64)[None, :]
        )
        frames = buf[idx].astype(np.float32, copy=True)
        frames -= np.mean(frames, axis=1, keepdims=True)
        frames[:, 1:] -= FBANK_PREEMPH * frames[:, :-1]
        frames[:, 0] *= 1.0 - FBANK_PREEMPH
        frames *= _POVEY_WIN[None, :]
        spec = np.fft.rfft(frames, n=FBANK_N_FFT, axis=1)
        power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
        mel = np.matmul(power, _MEL_FB)
        self._buf = buf[n_frames * FBANK_FRAME_SHIFT :].copy()
        return np.log(np.maximum(mel, 1e-16)).astype(np.float32)


class MdtcKwsStream:
    """Per-channel streaming state (AGC + Fbank buffer + causal conv cache + smoothing window + quiet energy gate)."""

    def __init__(self, cache_shape: tuple[int, int, int], smooth_frames: int = 5) -> None:
        self._cache_shape = cache_shape
        self._smooth_frames = max(1, int(smooth_frames))
        self._agc = _WideCausalAGC()
        self._fbank = _StreamingFbank()
        self.cache = np.zeros(cache_shape, dtype=np.float32)
        self.pending_feats: list[np.ndarray] = []
        self.prob_window: deque[float] = deque(maxlen=self._smooth_frames)
        self.recent_rms: deque[float] = deque(maxlen=12)  # 1.2 s pre-AGC speech window
        self.floor_rms: deque[float] = deque(maxlen=50)   # 5.0 s causal ambient floor window
        self.last_score: float = 0.0
        self.triggered_label: str = ""

    def reset(self) -> None:
        self._agc.reset()
        self._fbank.reset()
        self.cache.fill(0.0)
        self.pending_feats.clear()
        self.prob_window.clear()
        self.recent_rms.clear()
        self.floor_rms.clear()
        self.last_score = 0.0
        self.triggered_label = ""

    def accept_waveform(self, sample_rate: int, samples: Any) -> None:
        if sample_rate != SAMPLE_RATE:
            raise ValueError(f"MdtcKwsStream expects {SAMPLE_RATE} Hz audio, got {sample_rate}")
        raw = np.asarray(samples, dtype=np.float32).reshape(-1)
        if raw.size > 0:
            # Record 100 ms pre-AGC RMS statistics so quiet-room floor boosted 120x by AGC cannot false-trigger.
            step = 1600
            for start in range(0, raw.size, step):
                seg = raw[start : start + step]
                rms = float(np.sqrt(np.mean(seg * seg)))
                self.recent_rms.append(rms)
                self.floor_rms.append(rms)
        leveled = self._agc.process(raw)
        feats = self._fbank.accept_waveform(leveled)
        if feats.shape[0] > 0:
            self.pending_feats.append(feats)


class MdtcKwsSpotter:
    """Streaming Causal MDTC wake-word detector compatible with VoiceListener's sherpa-onnx spotter API."""

    DEFAULT_MIN_PEAK_RMS = 0.0018
    DEFAULT_MIN_SNR_RATIO = 2.8
    DEFAULT_SNR_BYPASS_RMS = 0.020

    def __init__(
        self,
        model_path: Path | str = DEFAULT_MDTC_MODEL,
        *,
        label: str = FIXED_WAKE_WORD,
        threshold: float = 0.55,
        smooth_frames: int = 5,
        num_threads: int = 1,
        min_peak_rms: float = DEFAULT_MIN_PEAK_RMS,
        min_snr_ratio: float = DEFAULT_MIN_SNR_RATIO,
        snr_bypass_rms: float = DEFAULT_SNR_BYPASS_RMS,
    ) -> None:
        if not HAS_ONNXRUNTIME:
            raise RuntimeError("onnxruntime 未安装，无法加载 MDTC 唤醒模型")
        path = Path(model_path)
        if not path.exists():
            raise FileNotFoundError(f"未找到 MDTC 唤醒模型: {path}")

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, int(num_threads))
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self._session = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])

        cache_meta = self._session.get_inputs()[1]
        self._cache_shape = (1, int(cache_meta.shape[1]), int(cache_meta.shape[2]))
        self._in_feats_name = self._session.get_inputs()[0].name
        self._in_cache_name = cache_meta.name
        self.label = label.strip() or FIXED_WAKE_WORD
        self.threshold = float(max(0.05, min(0.99, threshold)))
        self.smooth_frames = max(1, int(smooth_frames))
        self.min_peak_rms = float(max(0.0, min_peak_rms))
        self.min_snr_ratio = float(max(0.0, min_snr_ratio))
        self.snr_bypass_rms = float(max(0.0, snr_bypass_rms))

    def _speech_energy_ok(self, stream: MdtcKwsStream) -> bool:
        if not stream.recent_rms:
            return True
        win_max = max(stream.recent_rms)
        if win_max < self.min_peak_rms:
            return False
        if self.min_snr_ratio <= 0.0 or win_max >= self.snr_bypass_rms:
            return True
        if not stream.floor_rms:
            return True
        ordered = sorted(stream.floor_rms)
        ambient = ordered[max(0, int(len(ordered) * 0.20) - 1)]
        return win_max >= ambient * self.min_snr_ratio

    def create_stream(self) -> MdtcKwsStream:
        return MdtcKwsStream(self._cache_shape, smooth_frames=self.smooth_frames)

    def reset_stream(self, stream: MdtcKwsStream) -> None:
        stream.reset()

    def is_ready(self, stream: MdtcKwsStream) -> bool:
        return bool(stream.pending_feats)

    def decode_stream(self, stream: MdtcKwsStream) -> None:
        if not stream.pending_feats:
            return
        feats = np.concatenate(stream.pending_feats, axis=0) if len(stream.pending_feats) > 1 else stream.pending_feats[0]
        stream.pending_feats.clear()
        probs, next_cache = self._session.run(
            None,
            {self._in_feats_name: feats[None, :, :], self._in_cache_name: stream.cache},
        )
        stream.cache = next_cache
        energy_ok = self._speech_energy_ok(stream)
        for p in probs[0]:
            stream.prob_window.append(float(p))
            if len(stream.prob_window) >= self.smooth_frames:
                score = sum(stream.prob_window) / len(stream.prob_window)
                stream.last_score = score
                if energy_ok and score >= self.threshold:
                    stream.triggered_label = self.label

    def decode_streams(self, streams: list[MdtcKwsStream]) -> None:
        for st in streams:
            self.decode_stream(st)

    def get_result(self, stream: MdtcKwsStream) -> str:
        return stream.triggered_label
