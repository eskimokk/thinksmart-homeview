<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { CloudSun, Disc3, Keyboard, Mic, Pin, Radio, Send, Sparkles, Square, Sun, Volume2, X } from "lucide-vue-next";
import { apiPost, apiUpload, type VoiceCommandResult } from "../api/client";
import { encodeWav16k } from "../utils/voicePcm";
import { useAppStore } from "../stores/app";
import HalftoneGlow from "./HalftoneGlow.vue";
import SiriAuroraRibbon from "./SiriAuroraRibbon.vue";

const store = useAppStore();
const input = ref("");
const stopError = ref("");
const browserMicAvailable =
  window.isSecureContext && typeof navigator.mediaDevices?.getUserMedia === "function";
const recordingMode = ref<"none" | "browser" | "device">("none");
const audioLevel = ref(0);
const showControls = ref(false);
const stageInsets = ref({ left: 0, right: 0 });
let sessionGen = 0;
let scrimGuardUntil = 0;
let scrimPointerDown = false;
let activeDeviceListenPromise: Promise<void> | null = null;
let stoppingForCommand = false;

const isFullBleedPhoto = computed(
  () => store.activeTab === "standby" && store.config.ui.standby_mode === "photo_frame",
);

const glassTone = computed<"media" | "theme">(() =>
  isFullBleedPhoto.value || store.vinylPlayerOpen ? "media" : "theme",
);

async function syncStageInsets() {
  await nextTick();
  if (store.vinylPlayerOpen || isFullBleedPhoto.value) {
    stageInsets.value = { left: 0, right: 0 };
    return;
  }
  const mainEl = document.querySelector("main");
  if (!mainEl) {
    stageInsets.value = { left: 0, right: 0 };
    return;
  }
  const rect = mainEl.getBoundingClientRect();
  if (rect.width <= 0) return;
  const styles = window.getComputedStyle(mainEl);
  const padL = parseFloat(styles.paddingLeft) || 0;
  const padR = parseFloat(styles.paddingRight) || 0;
  stageInsets.value = {
    left: Math.max(0, Math.round(rect.left + padL)),
    right: Math.max(0, Math.round(window.innerWidth - rect.right + padR)),
  };
}

const stageSlotStyle = computed(() => ({
  paddingLeft: `${stageInsets.value.left}px`,
  paddingRight: `${stageInsets.value.right}px`,
}));

const quickChips = ["暂停播放", "下一首", "大声一点", "亮一点", "息屏"];

// Generic placeholder texts sent by backend before real ASR words arrive.
const GENERIC_LISTEN_TEXTS = new Set([
  "",
  "请说话…",
  "本机麦克风聆听中，请说话…",
  "本机麦克风聆听中（支持流式实时出字）…",
  "请说话（说完自动停顿识别）…",
]);

const isActiveListening = computed(
  () => recordingMode.value !== "none" || store.voice.state === "listening",
);
const isThinking = computed(() => store.voice.state === "thinking");
const isDone = computed(() => store.voice.state === "done");

const siriPhase = computed<"listening" | "thinking" | "done">(() => {
  if (isThinking.value) return "thinking";
  if (isActiveListening.value) return "listening";
  return "done";
});

// Show only the single most relevant line — zero redundant status labels or tool badges.
const primaryText = computed(() => {
  if (isDone.value) {
    return store.voice.reply || store.voice.text || "已完成";
  }
  if (isThinking.value) {
    const t = store.voice.text.trim();
    return t && t !== "正在语音识别…" && t !== "正在上传并语音识别…" ? t : "思考中…";
  }
  const t = store.voice.text.trim();
  if (!GENERIC_LISTEN_TEXTS.has(t)) return t;
  return "聆听中…";
});

const isGenericListening = computed(
  () => isActiveListening.value && GENERIC_LISTEN_TEXTS.has(store.voice.text.trim()),
);

// Compact inline result snippet (Apple Intelligence Snippets style) for key tools
const resultSnippet = computed<{ kind: "weather" | "music" | "volume" | "brightness"; label: string } | null>(() => {
  if (!isDone.value || !store.voice.actions?.length) return null;
  for (let i = store.voice.actions.length - 1; i >= 0; i -= 1) {
    const act = store.voice.actions[i];
    const res = act.result || {};
    if (act.tool === "weather_get") {
      const city = String(res.city || "");
      const wantTomorrow = act.args?.day === "tomorrow";
      if (wantTomorrow) {
        const tomorrow = res.tomorrow as
          | { condition?: string; temp_min?: number | null; temp_max?: number | null }
          | null
          | undefined;
        if (!tomorrow) {
          return {
            kind: "weather",
            label: `${city ? `${city} ` : ""}明日预报不可用`.trim(),
          };
        }
        const cond = String(tomorrow.condition || "");
        const range =
          tomorrow.temp_min != null && tomorrow.temp_max != null
            ? `${Math.round(Number(tomorrow.temp_min))}°/${Math.round(Number(tomorrow.temp_max))}°`
            : "";
        if (!range && !cond) {
          return {
            kind: "weather",
            label: `${city ? `${city} ` : ""}明日预报不可用`.trim(),
          };
        }
        return {
          kind: "weather",
          label: `${city} 明日 · ${[range, cond].filter(Boolean).join(" ")}`.trim(),
        };
      }
      if (res.temp != null) {
        const cond = String(res.condition || "");
        return { kind: "weather", label: `${city} · ${Math.round(Number(res.temp))}° ${cond}`.trim() };
      }
    }
    if (["music_play", "music_next", "music_prev"].includes(act.tool)) {
      const track = res.track as { name?: string; artists?: string } | undefined;
      if (track?.name) {
        return { kind: "music", label: track.artists ? `${track.name} · ${track.artists}` : track.name };
      }
    }
    if (act.tool === "audio_set_volume" && typeof res.volume === "number") {
      return { kind: "volume", label: `音量 ${res.volume}%` };
    }
    if (act.tool === "display_set_brightness" && typeof res.brightness === "number") {
      return { kind: "brightness", label: `亮度 ${res.brightness}%` };
    }
  }
  return null;
});

// Dynamic orb scale driven by live browser mic level when available.
const orbScaleStyle = computed(() => {
  if (recordingMode.value !== "browser") return undefined;
  const s = 1 + Math.min(0.24, audioLevel.value * 0.28);
  return { transform: `scale(${s.toFixed(3)})` };
});

// Unified wake & manual-tap UX: always start compact; user can tap Keyboard anytime.
watch(
  () => store.voice.visible,
  (visible) => {
    if (visible) {
      scrimGuardUntil = performance.now() + 400;
      scrimPointerDown = false;
      void syncStageInsets();
    }
    showControls.value = false;
    stopError.value = "";
  },
);

watch(
  () => store.voiceManualListenSeq,
  (seq) => {
    if (seq > 0 && recordingMode.value !== "device") {
      void triggerDeviceMic();
    }
  },
);

watch(
  [
    () => store.vinylPlayerOpen,
    () => store.screenOn,
    () => store.activeTab,
    () => store.config.ui.standby_mode,
    () => store.haEnabled,
    () => store.haEntities.length,
  ],
  () => {
    if (store.voice.visible && store.screenOn) void syncStageInsets();
  },
);

watch(
  () => store.voice.state,
  (nextState) => {
    if (recordingMode.value === "device" && nextState !== "listening") {
      recordingMode.value = "none";
    }
    if (nextState === "thinking") {
      showControls.value = false;
    }
  },
);

let mediaStream: MediaStream | null = null;
let audioCtx: AudioContext | null = null;
let workletNode: AudioWorkletNode | null = null;
let silentGain: GainNode | null = null;
let pcmChunks: Float32Array[] = [];
let browserClientTurnId: string | null = null;
let speechDetected = false;
let silenceMs = 0;
let elapsedMs = 0;

const PCM_WORKLET_SOURCE = `
class PcmCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._buf = new Float32Array(2048);
    this._offset = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    let idx = 0;
    while (idx < ch.length) {
      const take = Math.min(ch.length - idx, this._buf.length - this._offset);
      this._buf.set(ch.subarray(idx, idx + take), this._offset);
      this._offset += take;
      idx += take;
      if (this._offset >= this._buf.length) {
        this.port.postMessage(this._buf.slice());
        this._offset = 0;
      }
    }
    return true;
  }
}
registerProcessor("thinksmart-pcm-capture", PcmCaptureProcessor);
`;

function cleanupBrowserMic() {
  if (workletNode) {
    workletNode.port.onmessage = null;
    workletNode.disconnect();
    workletNode = null;
  }
  silentGain?.disconnect();
  silentGain = null;
  void audioCtx?.close();
  audioCtx = null;
  mediaStream?.getTracks().forEach((t) => t.stop());
  mediaStream = null;
  audioLevel.value = 0;
}

async function finishBrowserRecording(sendAudio: boolean) {
  const gen = sessionGen;
  const sampleRate = audioCtx?.sampleRate || 48000;
  const chunks = pcmChunks;
  const cid = browserClientTurnId;
  browserClientTurnId = null;
  pcmChunks = [];
  recordingMode.value = "none";
  cleanupBrowserMic();

  if (!sendAudio || !cid) return;
  if (!chunks.length) {
    store.dismissVoiceTurnIfActive({ client_turn_id: cid });
    return;
  }

  const totalLen = chunks.reduce((acc, c) => acc + c.length, 0);
  const merged = new Float32Array(totalLen);
  let pos = 0;
  for (const c of chunks) {
    merged.set(c, pos);
    pos += c.length;
  }

  const wavBlob = encodeWav16k(merged, sampleRate);
  store.setVoiceState({ state: "thinking", text: "正在上传并语音识别…", client_turn_id: cid });

  try {
    const form = new FormData();
    form.append("file", wavBlob, "voice.wav");
    form.append("client_turn_id", cid);
    const data = await apiUpload<VoiceCommandResult>("/api/voice/audio", form, 140000);
    if (gen !== sessionGen) return;
    if (store.applyVoiceResult(data, cid)) await store.refreshSystemInfo();
  } catch (err) {
    if (gen !== sessionGen) return;
    store.applyVoiceRequestError(cid, err, "上传语音失败");
  }
}

async function toggleBrowserMic() {
  if (recordingMode.value === "browser") {
    await finishBrowserRecording(true);
    return;
  }
  if (!browserMicAvailable) return;
  const gen = ++sessionGen;
  if (recordingMode.value === "device" || store.voice.state === "listening") {
    const stopped = await stopActiveCaptureForCommand();
    if (gen !== sessionGen) return;
    if (!stopped.ok) {
      stopError.value = stopped.error || "麦克风仍在录音中，暂无法切换浏览器麦，请重试";
      showControls.value = true;
      return;
    }
  }

  let stream: MediaStream | null = null;
  let context: AudioContext | null = null;
  let installed = false;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    if (gen !== sessionGen) return;
    context = new AudioContext();
    if (!context.audioWorklet) {
      throw new Error("当前浏览器不支持 AudioWorklet 录音");
    }
    const workletUrl = URL.createObjectURL(new Blob([PCM_WORKLET_SOURCE], { type: "application/javascript" }));
    try {
      await context.audioWorklet.addModule(workletUrl);
    } finally {
      URL.revokeObjectURL(workletUrl);
    }
    if (gen !== sessionGen) return;

    mediaStream = stream;
    audioCtx = context;
    installed = true;
    const source = audioCtx.createMediaStreamSource(mediaStream);
    workletNode = new AudioWorkletNode(audioCtx, "thinksmart-pcm-capture");
    silentGain = audioCtx.createGain();
    silentGain.gain.value = 0;

    pcmChunks = [];
    speechDetected = false;
    silenceMs = 0;
    elapsedMs = 0;
    recordingMode.value = "browser";
    showControls.value = false;

    browserClientTurnId = store.nextClientTurnId();
    store.setVoiceState({
      state: "listening", text: "请说话（说完自动停顿识别）…", client_turn_id: browserClientTurnId,
    });

    const sampleRate = audioCtx.sampleRate;
    workletNode.port.onmessage = (ev: MessageEvent<Float32Array>) => {
      if (gen !== sessionGen || recordingMode.value !== "browser") return;
      const data = ev.data;
      if (!data || !data.length) return;
      pcmChunks.push(data);

      let sum = 0;
      for (let i = 0; i < data.length; i += 1) sum += data[i] * data[i];
      const rms = Math.sqrt(sum / data.length);
      audioLevel.value = Math.min(1, rms * 8);
      const chunkMs = (data.length / sampleRate) * 1000;
      elapsedMs += chunkMs;

      if (rms > 0.018) {
        speechDetected = true;
        silenceMs = 0;
      } else if (speechDetected) {
        silenceMs += chunkMs;
      }

      if (elapsedMs >= 10000 || (speechDetected && silenceMs >= 1000)) {
        void finishBrowserRecording(true);
      }
    };

    source.connect(workletNode);
    workletNode.connect(silentGain);
    silentGain.connect(audioCtx.destination);
  } catch (err) {
    if (gen !== sessionGen) return;
    if (installed) cleanupBrowserMic();
    recordingMode.value = "none";
    store.setVoiceState({
      state: "done",
      reply: `无法打开浏览器麦克风：${err instanceof Error ? err.message : "请检查权限或使用本机直录"}`,
    });
  } finally {
    if (!installed) {
      stream?.getTracks().forEach((track) => track.stop());
      void context?.close().catch(() => {});
    }
  }
}

function buildCurrentStopBody(): {
  turn_id?: number;
  turn_epoch?: string;
  client_turn_id?: string;
} | undefined {
  const body: { turn_id?: number; turn_epoch?: string; client_turn_id?: string } = {};
  if (typeof store.voice.turn_id === "number") body.turn_id = store.voice.turn_id;
  if (store.voice.turn_epoch) body.turn_epoch = store.voice.turn_epoch;
  if (store.voice.client_turn_id) body.client_turn_id = store.voice.client_turn_id;
  return Object.keys(body).length ? body : undefined;
}

async function stopActiveCaptureForCommand(): Promise<{ ok: boolean; error?: string }> {
  if (recordingMode.value === "browser") {
    await finishBrowserRecording(false);
    return { ok: true };
  }
  const shouldStopDevice = recordingMode.value === "device" || store.voice.state === "listening";
  const pendingListen = activeDeviceListenPromise;
  if (!shouldStopDevice && !pendingListen) {
    return { ok: true };
  }

  const stopBody = buildCurrentStopBody();
  stoppingForCommand = true;
  try {
    try {
      const res = await apiPost<{
        ok?: boolean;
        listening?: boolean;
        released?: boolean;
        superseded?: boolean;
        error?: string;
      }>("/api/voice/listen/stop", stopBody);
      if (res.ok === false || res.listening === true || res.released === false || res.superseded === true) {
        return {
          ok: false,
          error:
            res.error ||
            (res.superseded ? "新一轮语音已接管，请稍后再发送文字指令" : "麦克风仍在录音中，暂无法发送文字指令，请重试"),
        };
      }
    } catch (err) {
      return { ok: false, error: err instanceof Error ? err.message : "停止录音失败，请重试" };
    }

    recordingMode.value = "none";
    if (pendingListen) {
      let released = false;
      await Promise.race([
        pendingListen.catch(() => {}).then(() => {
          released = true;
        }),
        new Promise<void>((resolve) => window.setTimeout(resolve, 2000)),
      ]);
      if (!released) {
        return { ok: false, error: "等待录音结束超时，请重试" };
      }
    }
    return { ok: true };
  } finally {
    stoppingForCommand = false;
  }
}

async function stopRemoteVoiceSession(stopBody?: {
  turn_id?: number;
  turn_epoch?: string;
  client_turn_id?: string;
}): Promise<void> {
  if (recordingMode.value === "browser") {
    await finishBrowserRecording(false);
  }
  recordingMode.value = "none";
  await apiPost("/api/voice/listen/stop", stopBody).catch(() => {});
}

async function triggerDeviceMic() {
  stopError.value = "";
  if (recordingMode.value === "device") {
    const stopBody = buildCurrentStopBody();
    sessionGen += 1;
    void stopRemoteVoiceSession(stopBody);
    store.closeVoiceOverlay();
    return;
  }
  if (recordingMode.value === "browser") {
    await finishBrowserRecording(false);
  }

  const gen = ++sessionGen;
  const cid = store.consumePendingManualClientTurnId();
  recordingMode.value = "device";
  showControls.value = false;
  store.setVoiceState({ state: "listening", text: "请说话…", client_turn_id: cid });

  let run: Promise<void> | null = null;
  run = (async () => {
    try {
      const res = await apiPost<VoiceCommandResult>("/api/voice/listen/start", { client_turn_id: cid });
      if (gen !== sessionGen) return;
      if (store.applyVoiceResult(res, cid, { keepOpenOnDismiss: stoppingForCommand })) {
        await store.refreshSystemInfo();
      }
    } catch (err) {
      if (gen !== sessionGen) return;
      store.applyVoiceRequestError(cid, err, "录音失败");
    } finally {
      if (gen === sessionGen) recordingMode.value = "none";
      if (activeDeviceListenPromise === run) activeDeviceListenPromise = null;
    }
  })();

  activeDeviceListenPromise = run;
  await run;
}

function handleOrbTap() {
  stopError.value = "";
  if (recordingMode.value === "browser") {
    void finishBrowserRecording(true);
    return;
  }
  if (recordingMode.value === "device" || store.voice.state === "listening" || store.voice.state === "thinking") {
    const stopBody = buildCurrentStopBody();
    sessionGen += 1;
    void stopRemoteVoiceSession(stopBody);
    store.closeVoiceOverlay();
    return;
  }
  if (isDone.value) {
    void triggerDeviceMic();
  }
}

function handleScrimPointerDown() {
  scrimPointerDown = true;
}

function handleScrimClick(event: MouseEvent) {
  const fromGenuinePointer = scrimPointerDown;
  scrimPointerDown = false;
  // Block only stray ghost clicks without a pointerdown on the scrim during opening;
  // genuine taps/clicks anywhere on the scrim (or keyboard detail===0) always dismiss immediately.
  if (!fromGenuinePointer && event.detail !== 0 && performance.now() < scrimGuardUntil) return;
  handleClose();
}

async function submitCommand(text?: string) {
  const fromInput = text === undefined;
  const rawSnapshot = fromInput ? input.value : "";
  const cmd = (text ?? rawSnapshot).trim();
  if (!cmd) return;
  stopError.value = "";
  const beforeGen = sessionGen;
  const stopped = await stopActiveCaptureForCommand();
  if (beforeGen !== sessionGen) return;
  if (!stopped.ok) {
    stopError.value = stopped.error || "停止录音失败，请重试";
    showControls.value = true;
    return;
  }
  sessionGen += 1;
  if (fromInput && input.value === rawSnapshot) {
    input.value = "";
  }
  showControls.value = false;
  await store.sendVoiceText(cmd);
}

function handleClose() {
  const stopBody = buildCurrentStopBody();
  sessionGen += 1;
  stopError.value = "";
  void stopRemoteVoiceSession(stopBody);
  store.closeVoiceOverlay();
}

onMounted(() => {
  window.addEventListener("resize", syncStageInsets, { passive: true });
});

onUnmounted(() => {
  sessionGen += 1;
  window.removeEventListener("resize", syncStageInsets);
  cleanupBrowserMic();
});
</script>

<template>
  <Transition name="siri-overlay">
    <div
      v-if="store.voice.visible && store.screenOn"
      class="siri-stage fixed inset-0 z-40 flex flex-col justify-start overflow-hidden"
      :data-phase="siriPhase"
      :data-glass-tone="glassTone"
      role="dialog"
      aria-label="语音助手"
    >
      <!-- Subtle tap-outside scrim to dismiss -->
      <div
        class="siri-scrim absolute inset-0"
        data-ghost-click-guard
        @pointerdown.passive="handleScrimPointerDown"
        @click="handleScrimClick"
      />

      <!-- Align top capsule horizontally to the active <main> content area (auto-accounts for left NavRail & right HA rail) -->
      <div class="pointer-events-none relative z-10 flex w-full justify-center" :style="stageSlotStyle">
        <!-- Floating Top-Center Aurora Ribbon + Smoked Liquid Glass Capsule -->
        <div
          class="siri-capsule-stage pointer-events-none relative mt-5 flex flex-col items-center px-3 transition-all duration-200 sm:mt-7"
          :class="showControls ? 'w-full max-w-[min(94%,680px)]' : 'w-fit min-w-0 max-w-full sm:min-w-[340px] sm:max-w-[min(90%,640px)]'"
        >
          <!-- Flowing WebGL/Canvas Neon Aurora Silk Ribbons behind the smoked glass capsule -->
          <div class="siri-aurora-backdrop pointer-events-none" aria-hidden="true">
            <SiriAuroraRibbon :phase="siriPhase" :audio-level="audioLevel" />
          </div>

          <div
            class="siri-glass-shell pointer-events-auto relative w-full overflow-hidden"
            :class="showControls || isDone ? 'rounded-[30px] px-4 py-3.5' : 'rounded-full py-2.5 pr-3.5 pl-3'"
          >
            <div class="siri-glass-specular pointer-events-none" aria-hidden="true" />
            <div class="siri-glass-bottom-rim pointer-events-none" aria-hidden="true" />

            <!-- Minimal Main Row: Halftone-Lit Voice Focus Button + Single Clean Line + 44px Controls -->
            <div class="relative z-10 flex items-center gap-3.5">
              <!-- Focal Voice Trigger with Signature Radial Halftone Dot-Matrix Specular Glow -->
              <button
                type="button"
                @click="handleOrbTap"
                :title="isActiveListening ? '轻触停止' : '轻触继续说话'"
                :aria-label="isActiveListening ? '停止聆听' : '继续说话'"
                class="siri-focus-btn relative flex h-[54px] w-[54px] shrink-0 items-center justify-center rounded-full active:scale-95"
                :style="orbScaleStyle"
              >
                <HalftoneGlow :size="112" pulse />

                <!-- Crisp Monochrome Center Icon (Symmetrical Optical Voice Bars / Sparkles / Mic) -->
                <span
                  v-if="isActiveListening"
                  class="siri-wave relative z-10 flex h-6 items-center gap-[3.5px]"
                  aria-hidden="true"
                >
                  <span class="siri-wave-bar siri-wave-bar-1" />
                  <span class="siri-wave-bar siri-wave-bar-2" />
                  <span class="siri-wave-bar siri-wave-bar-3" />
                  <span class="siri-wave-bar siri-wave-bar-4" />
                  <span class="siri-wave-bar siri-wave-bar-5" />
                </span>
                <Sparkles
                  v-else-if="isThinking"
                  :size="22"
                  class="siri-thinking-spark relative z-10 text-white"
                />
                <Mic
                  v-else
                  :size="21"
                  class="relative z-10 text-white/95"
                />
              </button>

              <!-- Single Clean Text Line + Optional Compact Result Snippet (tap in done state to pin) -->
              <div class="min-w-0 flex-1" aria-live="polite" @click="isDone && store.pauseVoiceAutoHide()">
                <p
                  class="leading-snug font-medium tracking-tight"
                  :class="[
                    isDone ? 'line-clamp-3 text-base' : 'line-clamp-2 text-[17px]',
                    isGenericListening ? 'siri-text-muted' : 'siri-text-primary',
                  ]"
                >
                  {{ primaryText }}
                </p>
                <div v-if="resultSnippet || store.voicePinned" class="mt-1.5 flex max-w-full flex-wrap items-center gap-2">
                  <span
                    v-if="resultSnippet"
                    class="siri-snippet-chip inline-flex max-w-full min-w-0 items-center gap-1.5 overflow-hidden rounded-full px-2.5 py-0.5 text-xs font-medium"
                  >
                    <CloudSun v-if="resultSnippet.kind === 'weather'" :size="14" class="siri-snippet-weather shrink-0" />
                    <Disc3 v-else-if="resultSnippet.kind === 'music'" :size="14" class="siri-snippet-music shrink-0" />
                    <Volume2 v-else-if="resultSnippet.kind === 'volume'" :size="14" class="siri-snippet-volume shrink-0" />
                    <Sun v-else :size="14" class="siri-snippet-brightness shrink-0" />
                    <span class="min-w-0 truncate">{{ resultSnippet.label }}</span>
                  </span>
                  <span
                    v-if="store.voicePinned"
                    class="siri-pin-chip inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[12px]"
                  >
                    <Pin :size="11" />
                    <span>已固定</span>
                  </span>
                </div>
              </div>

              <!-- Subtle Thinking Shimmer Dots -->
              <div v-if="isThinking" class="siri-thinking-dots flex shrink-0 items-center gap-1.5 pr-1" aria-hidden="true">
                <span class="siri-think-dot siri-think-dot-1" />
                <span class="siri-think-dot siri-think-dot-2" />
                <span class="siri-think-dot siri-think-dot-3" />
              </div>

              <!-- 44x44 Touch Targets: Smoked Glass Keyboard Toggle + Close -->
              <button
                v-if="!isThinking"
                type="button"
                @click="showControls = !showControls"
                :title="showControls ? '收起快捷控制' : '展开快捷指令与键盘'"
                :aria-label="showControls ? '收起快捷控制' : '展开快捷指令与键盘'"
                :aria-expanded="showControls"
                class="siri-icon-btn relative flex h-11 w-11 shrink-0 items-center justify-center rounded-full active:scale-95"
                :class="showControls ? 'siri-icon-btn-active' : ''"
              >
                <Keyboard :size="19" class="relative z-10" />
              </button>
              <button
                type="button"
                @click="handleClose"
                title="关闭"
                aria-label="关闭语音助手"
                class="siri-icon-btn flex h-11 w-11 shrink-0 items-center justify-center rounded-full active:scale-95"
              >
                <X :size="19" />
              </button>
            </div>

            <!-- Live Browser Audio Level Ribbon -->
            <div v-if="recordingMode === 'browser'" class="siri-level-track relative z-10 mt-3 h-1 w-full overflow-hidden rounded-full">
              <div
                class="siri-level-fill h-full rounded-full transition-transform duration-75"
                :style="{ transform: `scaleX(${Math.max(0.06, audioLevel)})` }"
              />
            </div>

            <!-- Expandable Compact Controls (Only shown when manually expanded via Keyboard button) -->
            <div v-if="showControls" class="siri-controls-divider relative z-10 mt-3.5 space-y-3 border-t pt-3.5">
              <div class="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  @click="triggerDeviceMic"
                  class="siri-primary-btn flex h-11 items-center gap-2 rounded-full px-4 text-xs font-semibold text-white active:scale-95"
                >
                  <Square v-if="recordingMode === 'device'" :size="13" class="fill-current" />
                  <Radio v-else :size="15" />
                  <span>{{ recordingMode === "device" ? "停止录音" : "本机说话" }}</span>
                </button>

                <button
                  type="button"
                  @click="toggleBrowserMic"
                  :disabled="!browserMicAvailable"
                  :aria-describedby="browserMicAvailable ? undefined : 'browser-mic-unavailable'"
                  class="siri-chip-btn flex h-11 items-center gap-2 rounded-full px-4 text-xs font-medium active:scale-95 disabled:opacity-60"
                >
                  <Square v-if="recordingMode === 'browser'" :size="13" class="fill-current text-[var(--siri-active-ink)]" />
                  <Mic v-else :size="15" />
                  <span>{{ recordingMode === "browser" ? "停止并识别" : "浏览器麦" }}</span>
                </button>

                <button
                  v-for="chip in quickChips"
                  :key="chip"
                  type="button"
                  @click="submitCommand(chip)"
                  class="siri-chip-btn flex min-h-[40px] items-center rounded-full px-3.5 py-2 text-xs font-medium active:scale-95"
                >
                  {{ chip }}
                </button>
              </div>
              <p v-if="!browserMicAvailable" id="browser-mic-unavailable" class="text-xs">
                浏览器录音需要 HTTPS 或本机地址。可用本机说话或输入指令。
              </p>

              <form class="flex gap-2" @submit.prevent="submitCommand()">
                <input
                  v-model="input"
                  type="text"
                  placeholder="输入指令…"
                  aria-label="输入语音指令"
                  class="siri-text-input h-11 flex-1 rounded-full px-4 text-sm outline-none"
                />
                <button
                  type="submit"
                  class="siri-primary-btn flex h-11 items-center gap-1.5 rounded-full px-4 text-xs font-semibold text-white active:scale-95"
                >
                  <Send :size="14" />
                  <span>发送</span>
                </button>
              </form>
              <p
                v-if="stopError"
                role="alert"
                class="text-xs font-medium text-[var(--siri-active-ink)]"
              >
                {{ stopError }}
              </p>
            </div>
          </div>
        </div>
      </div>
    </div>
  </Transition>
</template>
