import type { AppConfig, VoiceStatus } from "../api/client";

export type KwsLifecyclePhase = "running" | "starting" | "error" | "stopped" | "unknown";

export interface VoiceStatusPresentation {
  phase: KwsLifecyclePhase;
  switching: boolean;
  dotClass: string;
  pillText: string;
  engineBadge: string;
  modelBadge: string;
  activeWakeWord: string;
  configuredWakeWord: string;
}

const FIXED_WAKE_WORD = "小喵小喵";

export function normalizeWakeWord(word: string | undefined): string {
  return (word || "").trim() || FIXED_WAKE_WORD;
}

export function resolveKwsPhase(
  status: VoiceStatus | null,
  voiceCfg: Pick<AppConfig["voice"], "enabled" | "kws_enabled">,
): KwsLifecyclePhase {
  if (!status) return "unknown";
  if (!voiceCfg.enabled || !voiceCfg.kws_enabled) {
    if (status.kws_running) return "running";
    if (status.kws_state === "starting" || status.kws_starting) return "starting";
    return "stopped";
  }
  if (
    status.kws_state === "running" ||
    status.kws_state === "starting" ||
    status.kws_state === "error" ||
    status.kws_state === "stopped"
  ) {
    return status.kws_state;
  }
  if (status.kws_running) return "running";
  if (status.kws_starting) return "starting";
  if ((status.kws_error || "").trim()) return "error";
  if (status.kws_model_ready === true) return "starting";
  return "stopped";
}

export function isVoiceStatusTransitioning(
  status: VoiceStatus | null,
  voiceCfg: Pick<
    AppConfig["voice"],
    "enabled" | "kws_enabled" | "wake_word" | "mdtc_threshold" | "sherpa_threshold"
  >,
): boolean {
  if (!status) return false;
  const phase = resolveKwsPhase(status, voiceCfg);
  if (phase === "starting") return true;
  if (phase === "error") return false;

  const expectedEnabled = Boolean(voiceCfg.enabled && voiceCfg.kws_enabled);
  if (!expectedEnabled) {
    return Boolean(status.kws_running);
  }
  if (!status.kws_running) return false;

  const expectedWord = normalizeWakeWord(voiceCfg.wake_word);
  const activeWord = (status.active_wake_word || status.wake_word || "").trim();
  if (activeWord && activeWord !== expectedWord) {
    return true;
  }

  const activeEngine = (status.active_kws_engine || "").trim();
  if (typeof status.active_kws_threshold === "number" && activeEngine) {
    const expectedThr =
      activeEngine === "mdtc-onnx" ? voiceCfg.mdtc_threshold : voiceCfg.sherpa_threshold;
    if (Math.abs(status.active_kws_threshold - expectedThr) > 1e-6) {
      return true;
    }
  }
  return false;
}

export function deriveVoiceStatusPresentation(
  status: VoiceStatus | null,
  voiceCfg: Pick<
    AppConfig["voice"],
    "enabled" | "kws_enabled" | "wake_word" | "mdtc_threshold" | "sherpa_threshold"
  >,
  opts?: { pollExhausted?: boolean; lastPollFailed?: boolean },
): VoiceStatusPresentation | null {
  if (!status) return null;
  const phase = resolveKwsPhase(status, voiceCfg);
  const transitioning = isVoiceStatusTransitioning(status, voiceCfg);
  const pollExhausted = Boolean(opts?.pollExhausted);
  const lastPollFailed = Boolean(opts?.lastPollFailed);
  const activeWakeWord = status.kws_running ? (status.active_wake_word || status.wake_word || "").trim() : "";
  const activeEngine = status.kws_running ? (status.active_kws_engine || status.kws_engine || "").trim() : "";
  const activeModel = status.kws_running ? (status.active_kws_model || "").trim() : "";
  const configuredWakeWord = (status.configured_wake_word || normalizeWakeWord(voiceCfg.wake_word)).trim();
  const configuredEngine = (status.configured_kws_engine || "").trim();
  const configuredModel = (status.configured_kws_model || "").trim();

  if (phase === "starting" || (transitioning && phase === "running")) {
    const switching = !pollExhausted;
    const targetSuffix = configuredEngine ? ` (${configuredEngine})` : "";
    let pillText: string;
    if (pollExhausted && lastPollFailed) {
      pillText = `唤醒状态同步失败 · ${configuredWakeWord}${targetSuffix}（请稍后刷新）`;
    } else if (!voiceCfg.enabled || !voiceCfg.kws_enabled) {
      pillText = pollExhausted ? "正在停用常驻唤醒（请稍后刷新）" : "正在停用常驻唤醒…";
    } else if (phase === "running" && activeWakeWord && activeWakeWord !== configuredWakeWord) {
      pillText = pollExhausted
        ? `等待切换至 ${configuredWakeWord}（当前仍监听 ${activeWakeWord}，请稍后刷新）`
        : `唤醒切换中 · 目标 ${configuredWakeWord}（当前仍监听 ${activeWakeWord}）`;
    } else {
      pillText = pollExhausted
        ? `唤醒引擎仍在启动 · ${configuredWakeWord}${targetSuffix}（请稍后刷新）`
        : `唤醒切换中 · ${configuredWakeWord}${targetSuffix}`;
    }
    return {
      phase: "starting",
      switching,
      dotClass: switching ? "bg-[var(--accent-fill)] animate-pulse" : "bg-[var(--signal-warning)]",
      pillText,
      engineBadge: pollExhausted
        ? (lastPollFailed ? "状态同步超时" : (configuredEngine ? `启动超时 (${configuredEngine})` : "启动超时"))
        : (configuredEngine ? `切换中 (${configuredEngine})` : "切换中"),
      modelBadge: configuredModel ? `目标模型: ${configuredModel}` : "",
      activeWakeWord,
      configuredWakeWord,
    };
  }

  if (phase === "running") {
    const engineSuffix = activeEngine ? ` (${activeEngine})` : "";
    return {
      phase: "running",
      switching: false,
      dotClass: "bg-[var(--signal-positive)]",
      pillText: `唤醒监听中 · ${activeWakeWord || configuredWakeWord}${engineSuffix}`,
      engineBadge: activeEngine || "运行中",
      modelBadge: activeModel ? `模型: ${activeModel}` : "",
      activeWakeWord: activeWakeWord || configuredWakeWord,
      configuredWakeWord,
    };
  }

  if (phase === "error") {
    const errText = (status.kws_error || "").trim() || "唤醒未就绪";
    return {
      phase: "error",
      switching: false,
      dotClass: "bg-[var(--signal-danger)]",
      pillText: errText,
      engineBadge: configuredEngine ? `未运行（目标 ${configuredEngine}）` : "未就绪",
      modelBadge: configuredModel ? `目标模型: ${configuredModel}` : "",
      activeWakeWord: "",
      configuredWakeWord,
    };
  }

  const stoppedText = !voiceCfg.enabled
    ? "语音助手已停用"
    : !voiceCfg.kws_enabled
      ? "常驻唤醒已关闭"
      : (status.kws_error || "").trim() || "唤醒未运行";
  return {
    phase: "stopped",
    switching: false,
    dotClass: "bg-[var(--signal-warning)]",
    pillText: stoppedText,
    engineBadge: configuredEngine ? `未运行（配置 ${configuredEngine}）` : "未运行",
    modelBadge: configuredModel ? `配置模型: ${configuredModel}` : "",
    activeWakeWord: "",
    configuredWakeWord,
  };
}

export function deriveStandbyVoiceHint(
  status: VoiceStatus | null,
  voiceCfg: Pick<
    AppConfig["voice"],
    "enabled" | "kws_enabled" | "wake_word" | "mdtc_threshold" | "sherpa_threshold"
  >,
): string {
  if (!voiceCfg.enabled) {
    return "语音助手已停用，可在设置中开启";
  }
  const phase = resolveKwsPhase(status, voiceCfg);
  if (phase === "running" && status?.kws_running) {
    const activeWord = (status.active_wake_word || status.wake_word || "").trim();
    if (activeWord) {
      return `说 “${activeWord}” 或点击语音球发起控制`;
    }
  }
  if (phase === "starting") {
    return "语音唤醒切换中，可点击语音球发起控制";
  }
  if (!voiceCfg.kws_enabled) {
    return "点击语音球发起控制（常驻唤醒已关闭）";
  }
  if (phase === "error" || (status && !status.kws_running)) {
    return "点击语音球发起控制（常驻唤醒未就绪）";
  }
  return "点击语音球发起控制";
}

export interface VoiceStatusControllerDeps {
  fetchStatus: (signal: AbortSignal) => Promise<VoiceStatus>;
  getVoiceConfig: () => Pick<
    AppConfig["voice"],
    "enabled" | "kws_enabled" | "wake_word" | "mdtc_threshold" | "sherpa_threshold"
  >;
  onStatus: (status: VoiceStatus) => void;
  onError?: () => void;
  onStateChange?: (state: { polling: boolean; pollExhausted: boolean; lastPollFailed: boolean }) => void;
  pollDelaysMs?: number[];
  setTimer?: (fn: () => void, ms: number) => ReturnType<typeof setTimeout>;
  clearTimer?: (id: ReturnType<typeof setTimeout>) => void;
}

const DEFAULT_POLL_DELAYS_MS = [200, 350, 500, 750, 1000, 1000, 1000, 1000];

export function createVoiceStatusController(deps: VoiceStatusControllerDeps) {
  const pollDelays = deps.pollDelaysMs ?? DEFAULT_POLL_DELAYS_MS;
  const setTimer = deps.setTimer ?? ((fn, ms) => globalThis.setTimeout(fn, ms));
  const clearTimer = deps.clearTimer ?? ((id) => globalThis.clearTimeout(id));

  let active = false;
  let generation = 0;
  let pollAttempt = 0;
  let polling = false;
  let pollExhausted = false;
  let lastPollFailed = false;
  let lastKnownStatus: VoiceStatus | null = null;
  let timerId: ReturnType<typeof setTimeout> | null = null;
  let inFlight: AbortController | null = null;

  function emitState() {
    deps.onStateChange?.({ polling, pollExhausted, lastPollFailed });
  }

  function clearPendingTimer() {
    if (timerId !== null) {
      clearTimer(timerId);
      timerId = null;
    }
  }

  function abortInFlight() {
    if (inFlight !== null) {
      inFlight.abort();
      inFlight = null;
    }
  }

  function scheduleBoundedRetry() {
    if (!active) return;
    if (pollAttempt >= pollDelays.length) {
      polling = false;
      pollExhausted = true;
      clearPendingTimer();
      emitState();
      return;
    }
    const delay = pollDelays[pollAttempt];
    pollAttempt += 1;
    polling = true;
    pollExhausted = false;
    emitState();
    clearPendingTimer();
    const scheduledGen = generation;
    timerId = setTimer(() => {
      timerId = null;
      if (!active || scheduledGen !== generation) return;
      void runFetch(false);
    }, delay);
  }

  function scheduleNextPollIfNeeded(status: VoiceStatus) {
    if (!active) return;
    const transitioning = isVoiceStatusTransitioning(status, deps.getVoiceConfig());
    if (!transitioning) {
      polling = false;
      pollExhausted = false;
      lastPollFailed = false;
      pollAttempt = 0;
      clearPendingTimer();
      emitState();
      return;
    }
    scheduleBoundedRetry();
  }

  async function runFetch(resetAttempts: boolean): Promise<VoiceStatus | null> {
    if (!active) return null;
    generation += 1;
    const reqGen = generation;
    clearPendingTimer();
    abortInFlight();
    if (resetAttempts) {
      pollAttempt = 0;
      pollExhausted = false;
      lastPollFailed = false;
    }
    const controller = new AbortController();
    inFlight = controller;
    try {
      const status = await deps.fetchStatus(controller.signal);
      if (!active || reqGen !== generation || controller.signal.aborted) {
        return null;
      }
      if (inFlight === controller) inFlight = null;
      lastKnownStatus = status;
      lastPollFailed = false;
      deps.onStatus(status);
      scheduleNextPollIfNeeded(status);
      return status;
    } catch (err) {
      if (inFlight === controller) inFlight = null;
      if (!active || reqGen !== generation || controller.signal.aborted) {
        return null;
      }
      if (err instanceof DOMException && err.name === "AbortError") {
        return null;
      }
      lastPollFailed = true;
      deps.onError?.();
      if (lastKnownStatus && isVoiceStatusTransitioning(lastKnownStatus, deps.getVoiceConfig())) {
        scheduleBoundedRetry();
        return null;
      }
      polling = false;
      pollExhausted = false;
      emitState();
      return null;
    }
  }

  return {
    activate(initialStatus?: VoiceStatus | null) {
      active = true;
      pollExhausted = false;
      lastPollFailed = false;
      if (initialStatus !== undefined) {
        lastKnownStatus = initialStatus;
      }
      if (initialStatus && isVoiceStatusTransitioning(initialStatus, deps.getVoiceConfig())) {
        pollAttempt = 0;
        scheduleNextPollIfNeeded(initialStatus);
      }
      return runFetch(true);
    },
    deactivate() {
      active = false;
      generation += 1;
      polling = false;
      pollExhausted = false;
      lastPollFailed = false;
      pollAttempt = 0;
      clearPendingTimer();
      abortInFlight();
      emitState();
    },
    refreshNow() {
      return runFetch(true);
    },
    reconcileExternalStatus(status: VoiceStatus, opts?: { resetAttempts?: boolean }) {
      generation += 1;
      clearPendingTimer();
      abortInFlight();
      lastKnownStatus = status;
      lastPollFailed = false;
      if (opts?.resetAttempts) {
        pollAttempt = 0;
        pollExhausted = false;
      }
      deps.onStatus(status);
      if (active) {
        scheduleNextPollIfNeeded(status);
      }
    },
    onConfigChanged(currentStatus?: VoiceStatus | null) {
      if (!active) return Promise.resolve(null);
      if (currentStatus !== undefined) {
        lastKnownStatus = currentStatus;
      }
      return runFetch(true);
    },
    getState() {
      return { active, polling, pollExhausted, lastPollFailed, pollAttempt };
    },
  };
}
