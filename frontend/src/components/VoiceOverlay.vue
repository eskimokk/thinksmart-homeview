<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { CloudSun, Disc3, Keyboard, Mic, Pin, Radio, Send, Sparkles, Square, Sun, Volume2, X } from "lucide-vue-next";
import { apiPost, apiUpload } from "../api/client";
import { useAppStore } from "../stores/app";

const store = useAppStore();
const input = ref("");
const recordingMode = ref<"none" | "browser" | "device">("none");
const audioLevel = ref(0);
const showControls = ref(false);
const stageInsets = ref({ left: 0, right: 0 });
let sessionGen = 0;

async function syncStageInsets() {
  await nextTick();
  const isFullBleedPhoto =
    store.activeTab === "standby" && store.config.ui.standby_mode === "photo_frame";
  if (store.vinylPlayerOpen || isFullBleedPhoto) {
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

// Hands-free wake stays ultra-minimal; manual click on sidebar Mic opens compact controls.
watch(
  () => store.voice.visible,
  (visible) => {
    if (visible) {
      void syncStageInsets();
      showControls.value = store.voice.state === "listening" && !store.voice.text && recordingMode.value === "none";
    } else {
      showControls.value = false;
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

function encodeWav16k(samples: Float32Array, inputSampleRate: number): Blob {
  const targetRate = 16000;
  const ratio = inputSampleRate / targetRate;
  const outLength = Math.max(1, Math.floor(samples.length / ratio));
  const buffer = new ArrayBuffer(44 + outLength * 2);
  const view = new DataView(buffer);

  const writeStr = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i += 1) {
      view.setUint8(offset + i, str.charCodeAt(i));
    }
  };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + outLength * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, targetRate, true);
  view.setUint32(28, targetRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, outLength * 2, true);

  let offset = 44;
  for (let i = 0; i < outLength; i += 1) {
    const idx = Math.min(samples.length - 1, Math.floor(i * ratio));
    const s = Math.max(-1, Math.min(1, samples[idx]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    offset += 2;
  }
  return new Blob([buffer], { type: "audio/wav" });
}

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
  pcmChunks = [];
  recordingMode.value = "none";
  cleanupBrowserMic();

  if (!sendAudio || !chunks.length) return;

  const totalLen = chunks.reduce((acc, c) => acc + c.length, 0);
  const merged = new Float32Array(totalLen);
  let pos = 0;
  for (const c of chunks) {
    merged.set(c, pos);
    pos += c.length;
  }

  const wavBlob = encodeWav16k(merged, sampleRate);
  store.setVoiceState({ state: "thinking", text: "正在上传并语音识别…" });

  try {
    const form = new FormData();
    form.append("file", wavBlob, "voice.wav");
    const data = await apiUpload<{
      silent_dismiss?: boolean;
      text?: string;
      reply?: string;
      actions?: Array<{ tool: string; args: Record<string, unknown>; result: Record<string, unknown> }>;
    }>("/api/voice/audio", form, 140000);
    if (gen !== sessionGen) return;
    if (data.silent_dismiss) {
      store.closeVoiceOverlay();
      return;
    }
    store.setVoiceState({
      state: "done",
      text: data.text || "",
      reply: data.reply || "已完成。",
      actions: data.actions || [],
    });
    await store.refreshSystemInfo();
  } catch (err) {
    if (gen !== sessionGen) return;
    store.setVoiceState({
      state: "done",
      text: "",
      reply: err instanceof Error ? err.message : "上传语音失败",
    });
  }
}

async function toggleBrowserMic() {
  if (recordingMode.value === "browser") {
    await finishBrowserRecording(true);
    return;
  }
  const gen = ++sessionGen;
  if (recordingMode.value === "device") {
    await apiPost("/api/voice/listen/stop").catch(() => {});
    if (gen !== sessionGen) return;
    recordingMode.value = "none";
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

    store.setVoiceState({ state: "listening", text: "请说话（说完自动停顿识别）…" });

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

async function triggerDeviceMic() {
  if (recordingMode.value === "device") {
    await apiPost("/api/voice/listen/stop").catch(() => {});
    recordingMode.value = "none";
    return;
  }
  if (recordingMode.value === "browser") {
    await finishBrowserRecording(false);
  }

  const gen = ++sessionGen;
  recordingMode.value = "device";
  showControls.value = false;
  store.setVoiceState({ state: "listening", text: "请说话…" });
  try {
    const res = await apiPost<{ ok?: boolean; error?: string; interrupted?: boolean; silent_dismiss?: boolean }>("/api/voice/listen/start");
    if (gen !== sessionGen) return;
    if (res.ok === false && res.error && !res.interrupted && !res.silent_dismiss) {
      store.setVoiceState({ state: "done", reply: res.error });
    }
  } catch (err) {
    if (gen !== sessionGen) return;
    store.setVoiceState({ state: "done", reply: err instanceof Error ? err.message : "录音失败" });
  } finally {
    if (gen === sessionGen) recordingMode.value = "none";
  }
}

function handleOrbTap() {
  if (recordingMode.value === "browser") {
    void finishBrowserRecording(true);
    return;
  }
  if (recordingMode.value === "device" || store.voice.state === "listening") {
    void apiPost("/api/voice/listen/stop").catch(() => {});
    recordingMode.value = "none";
    return;
  }
  if (isDone.value) {
    void triggerDeviceMic();
  }
}

async function submitCommand(text?: string) {
  const cmd = (text ?? input.value).trim();
  if (!cmd) return;
  input.value = "";
  showControls.value = false;
  await store.sendVoiceText(cmd);
}

function handleClose() {
  sessionGen += 1;
  if (recordingMode.value === "browser") {
    void finishBrowserRecording(false);
  } else {
    void apiPost("/api/voice/listen/stop").catch(() => {});
    recordingMode.value = "none";
  }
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
      class="siri-stage fixed inset-0 z-40 flex flex-col justify-start"
      :data-phase="siriPhase"
    >
      <!-- Transparent tap-outside scrim to dismiss (no distracting screen-edge marquee) -->
      <div class="siri-scrim absolute inset-0" @click="handleClose" />

      <!-- Align top capsule horizontally to the active <main> content area (auto-accounts for left NavRail & any future right sidebar) -->
      <div class="pointer-events-none relative z-10 flex w-full justify-center" :style="stageSlotStyle">
        <!-- Floating Top-Center Liquid Glass Siri Capsule -->
        <div
          class="pointer-events-auto relative mt-4 px-3 transition-all duration-200 sm:mt-6"
          :class="showControls ? 'w-full max-w-[min(94%,680px)]' : 'w-fit min-w-0 max-w-full sm:min-w-[290px] sm:max-w-[min(90%,640px)]'"
        >
        <div class="siri-capsule-halo pointer-events-none" aria-hidden="true" />

        <div
          class="siri-glass-shell relative overflow-hidden text-white"
          :class="showControls || isDone ? 'rounded-[32px] px-5 py-3.5' : 'rounded-full py-2.5 pr-4 pl-3'"
        >
          <div class="siri-glass-specular pointer-events-none" aria-hidden="true" />

          <!-- Minimal Main Row: Living Siri Liquid Glass Orb + Single Clean Line + Wave/Dots + Dismiss -->
          <div class="relative z-10 flex items-center gap-3.5">
            <!-- Showstopper Siri AI Liquid Glass Orb -->
            <button
              type="button"
              @click="handleOrbTap"
              :title="isActiveListening ? '轻触停止' : '轻触继续说话'"
              class="siri-orb-wrap relative flex h-[60px] w-[60px] shrink-0 items-center justify-center rounded-full active:scale-95"
              :style="orbScaleStyle"
            >
              <span class="siri-orb-aura" aria-hidden="true" />
              <span class="siri-orb-ring" aria-hidden="true" />
              <span class="siri-orb-core" aria-hidden="true">
                <span class="siri-orb-ribbon siri-orb-ribbon-1" />
                <span class="siri-orb-ribbon siri-orb-ribbon-2" />
                <span class="siri-orb-ribbon siri-orb-ribbon-3" />
                <span class="siri-orb-ribbon siri-orb-ribbon-4" />
                <span class="siri-orb-heart" />
                <span class="siri-orb-caustic" />
                <span class="siri-orb-gloss" />
              </span>
              <Sparkles
                v-if="isThinking"
                :size="20"
                class="pointer-events-none absolute z-10 text-white"
              />
            </button>

            <!-- Single Clean Text Line + Optional Compact Snippet Chip (tap in done state to pin) -->
            <div class="min-w-0 flex-1" @click="isDone && store.pauseVoiceAutoHide()">
              <p
                class="leading-snug font-medium tracking-tight"
                :class="[
                  isDone ? 'line-clamp-3 text-base text-white/95' : 'line-clamp-2 text-lg',
                  isGenericListening ? 'text-white/75' : 'text-white',
                ]"
              >
                {{ primaryText }}
              </p>
              <div v-if="resultSnippet || store.voicePinned" class="mt-1.5 flex max-w-full flex-wrap items-center gap-2">
                <span
                  v-if="resultSnippet"
                  class="inline-flex max-w-full min-w-0 items-center gap-1.5 overflow-hidden rounded-full bg-white/12 px-2.5 py-0.5 text-xs font-medium text-white/90"
                >
                  <CloudSun v-if="resultSnippet.kind === 'weather'" :size="13" class="shrink-0 text-sky-300" />
                  <Disc3 v-else-if="resultSnippet.kind === 'music'" :size="13" class="shrink-0 text-rose-300" />
                  <Volume2 v-else-if="resultSnippet.kind === 'volume'" :size="13" class="shrink-0 text-emerald-300" />
                  <Sun v-else :size="13" class="shrink-0 text-amber-300" />
                  <span class="min-w-0 truncate">{{ resultSnippet.label }}</span>
                </span>
                <span
                  v-if="store.voicePinned"
                  class="inline-flex shrink-0 items-center gap-1 rounded-full bg-white/10 px-2 py-0.5 text-[12px] text-white/70"
                >
                  <Pin :size="11" />
                  <span>已固定</span>
                </span>
              </div>
            </div>

            <!-- Live Listening Waveform or Thinking Shimmer Dots -->
            <div v-if="isActiveListening" class="siri-wave flex h-5 shrink-0 items-center gap-[3px] pr-1" aria-hidden="true">
              <span class="siri-wave-bar siri-wave-bar-1" />
              <span class="siri-wave-bar siri-wave-bar-2" />
              <span class="siri-wave-bar siri-wave-bar-3" />
              <span class="siri-wave-bar siri-wave-bar-4" />
              <span class="siri-wave-bar siri-wave-bar-5" />
            </div>

            <div v-else-if="isThinking" class="siri-thinking-dots flex shrink-0 items-center gap-1.5 pr-1" aria-hidden="true">
              <span class="siri-think-dot siri-think-dot-1" />
              <span class="siri-think-dot siri-think-dot-2" />
              <span class="siri-think-dot siri-think-dot-3" />
            </div>

            <!-- Subtle Keyboard Toggle (always reachable unless thinking) + Close -->
            <button
              v-if="!isThinking"
              type="button"
              @click="showControls = !showControls"
              :title="showControls ? '收起快捷控制' : '展开快捷指令与键盘'"
              class="siri-icon-btn flex h-9 w-9 shrink-0 items-center justify-center rounded-full active:scale-95"
              :class="showControls ? 'siri-icon-btn-active' : ''"
            >
              <Keyboard :size="17" />
            </button>
            <button
              type="button"
              @click="handleClose"
              title="关闭"
              class="siri-icon-btn flex h-9 w-9 shrink-0 items-center justify-center rounded-full active:scale-95"
            >
              <X :size="17" />
            </button>
          </div>

          <!-- Live Browser Audio Level Ribbon -->
          <div v-if="recordingMode === 'browser'" class="relative z-10 mt-3 h-1 w-full overflow-hidden rounded-full bg-white/10">
            <div
              class="siri-level-fill h-full rounded-full transition-transform duration-75"
              :style="{ transform: `scaleX(${Math.max(0.06, audioLevel)})` }"
            />
          </div>

          <!-- Expandable Compact Controls (Only shown when manually opened via sidebar Mic) -->
          <div v-if="showControls" class="relative z-10 mt-3.5 space-y-2.5 border-t border-white/12 pt-3.5">
            <div class="flex flex-wrap items-center gap-2">
              <button
                type="button"
                @click="triggerDeviceMic"
                class="siri-primary-btn flex h-10 items-center gap-2 rounded-full px-4 text-xs font-semibold text-white active:scale-95"
              >
                <Square v-if="recordingMode === 'device'" :size="13" class="fill-current" />
                <Radio v-else :size="15" />
                <span>{{ recordingMode === "device" ? "停止录音" : "本机说话" }}</span>
              </button>

              <button
                type="button"
                @click="toggleBrowserMic"
                class="siri-chip-btn flex h-10 items-center gap-2 rounded-full px-3.5 text-xs font-medium text-white/90 active:scale-95"
              >
                <Square v-if="recordingMode === 'browser'" :size="13" class="fill-current text-[#ff5a8a]" />
                <Mic v-else :size="14" />
                <span>{{ recordingMode === "browser" ? "停止并识别" : "浏览器麦" }}</span>
              </button>

              <button
                v-for="chip in quickChips"
                :key="chip"
                type="button"
                @click="submitCommand(chip)"
                class="siri-chip-btn rounded-full px-3 py-1.5 text-xs font-medium text-white/85 active:scale-95"
              >
                {{ chip }}
              </button>
            </div>

            <form class="flex gap-2" @submit.prevent="submitCommand()">
              <input
                v-model="input"
                type="text"
                placeholder="输入指令…"
                class="siri-text-input h-10 flex-1 rounded-full px-4 text-sm text-white placeholder-white/45 outline-none"
              />
              <button
                type="submit"
                class="siri-primary-btn flex h-10 items-center gap-1.5 rounded-full px-4 text-xs font-semibold text-white active:scale-95"
              >
                <Send :size="14" />
                <span>发送</span>
              </button>
            </form>
          </div>
        </div>
        </div>
      </div>
    </div>
  </Transition>
</template>
