<script setup lang="ts">
import { onUnmounted, ref, watch } from "vue";
import { Mic, Radio, Send, Sparkles, Square, X } from "lucide-vue-next";
import { apiPost, apiUpload } from "../api/client";
import { useAppStore } from "../stores/app";

const store = useAppStore();
const input = ref("");
const recordingMode = ref<"none" | "browser" | "device">("none");
const audioLevel = ref(0);

const quickChips = ["暂停播放", "大声一点", "亮一点", "息屏"];

// Clear "device" listening badge as soon as backend transitions from listening -> thinking/done/idle
watch(
  () => store.voice.state,
  (nextState) => {
    if (recordingMode.value === "device" && nextState !== "listening") {
      recordingMode.value = "none";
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
    }>("/api/voice/audio", form);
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
  if (recordingMode.value === "device") {
    await apiPost("/api/voice/listen/stop").catch(() => {});
    recordingMode.value = "none";
  }

  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    audioCtx = new AudioContext();
    if (!audioCtx.audioWorklet) {
      throw new Error("当前浏览器不支持 AudioWorklet 录音");
    }
    const workletUrl = URL.createObjectURL(new Blob([PCM_WORKLET_SOURCE], { type: "application/javascript" }));
    try {
      await audioCtx.audioWorklet.addModule(workletUrl);
    } finally {
      URL.revokeObjectURL(workletUrl);
    }

    const source = audioCtx.createMediaStreamSource(mediaStream);
    workletNode = new AudioWorkletNode(audioCtx, "thinksmart-pcm-capture");
    silentGain = audioCtx.createGain();
    silentGain.gain.value = 0;

    pcmChunks = [];
    speechDetected = false;
    silenceMs = 0;
    elapsedMs = 0;
    recordingMode.value = "browser";

    store.setVoiceState({ state: "listening", text: "请说话（说完自动停顿识别）…" });

    const sampleRate = audioCtx.sampleRate;
    workletNode.port.onmessage = (ev: MessageEvent<Float32Array>) => {
      if (recordingMode.value !== "browser") return;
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
    cleanupBrowserMic();
    recordingMode.value = "none";
    store.setVoiceState({
      state: "done",
      reply: `无法打开浏览器麦克风：${err instanceof Error ? err.message : "请检查权限或使用右侧本机直录"}`,
    });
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

  recordingMode.value = "device";
  store.setVoiceState({ state: "listening", text: "本机麦克风聆听中（支持流式实时出字）…" });
  try {
    const res = await apiPost<{ ok?: boolean; error?: string; interrupted?: boolean; silent_dismiss?: boolean }>("/api/voice/listen/start");
    if (res.ok === false && res.error && !res.interrupted && !res.silent_dismiss) {
      store.setVoiceState({ state: "done", reply: res.error });
    }
  } catch (err) {
    store.setVoiceState({ state: "done", reply: err instanceof Error ? err.message : "录音失败" });
  } finally {
    recordingMode.value = "none";
  }
}

async function submitCommand(text?: string) {
  const cmd = (text ?? input.value).trim();
  if (!cmd) return;
  input.value = "";
  await store.sendVoiceText(cmd);
}

function handleClose() {
  if (recordingMode.value === "browser") {
    void finishBrowserRecording(false);
  } else {
    void apiPost("/api/voice/listen/stop").catch(() => {});
    recordingMode.value = "none";
  }
  store.closeVoiceOverlay();
}

onUnmounted(() => {
  cleanupBrowserMic();
});
</script>

<template>
  <Transition name="fade">
    <div
      v-if="store.voice.visible"
      class="fixed inset-x-4 bottom-6 z-40 mx-auto max-w-2xl rounded-3xl border border-white/15 bg-[#16161a]/95 p-5 text-slate-100 shadow-2xl"
    >
      <div class="flex items-start justify-between gap-4">
        <div class="flex items-center gap-3">
          <div
            class="flex h-11 w-11 items-center justify-center rounded-2xl"
            :class="
              recordingMode !== 'none'
                ? 'bg-[#fa2d48] text-white'
                : store.voice.state === 'thinking'
                  ? 'bg-amber-500/20 text-amber-300'
                  : 'bg-[#fa2d48]/20 text-[#fa2d48]'
            "
          >
            <Sparkles v-if="store.voice.state === 'thinking'" :size="22" class="animate-pulse" />
            <Mic v-else :size="22" :class="recordingMode !== 'none' ? 'animate-pulse' : ''" />
          </div>
          <div>
            <p class="text-xs font-medium tracking-wide text-slate-400">
              <span v-if="recordingMode === 'browser'">浏览器麦克风录音中（说完自动识别）</span>
              <span v-else-if="recordingMode === 'device'">本机麦克风聆听中（VAD 自动断句）</span>
              <span v-else-if="store.voice.state === 'thinking'">正在识别与执行…</span>
              <span v-else>语音助手（阿里云百炼 · {{ store.config.voice.dashscope_model }}）</span>
            </p>
            <p v-if="store.voice.text" class="mt-0.5 text-base font-medium text-white">
              {{ store.voice.text }}
            </p>
          </div>
        </div>

        <button
          type="button"
          @click="handleClose"
          class="flex h-10 w-10 items-center justify-center rounded-xl text-slate-400 hover:bg-white/10 hover:text-white"
        >
          <X :size="20" />
        </button>
      </div>

      <!-- Live Sound Level Bar when Recording -->
      <div v-if="recordingMode === 'browser'" class="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-white/10">
        <div
          class="h-full rounded-full bg-[#fa2d48] transition-all duration-75"
          :style="{ width: `${Math.max(8, Math.round(audioLevel * 100))}%` }"
        />
      </div>

      <p v-if="store.voice.reply" class="mt-3 text-sm leading-relaxed text-slate-200">
        {{ store.voice.reply }}
      </p>

      <div v-if="store.voice.actions.length" class="mt-3 flex flex-wrap gap-2">
        <span
          v-for="(act, idx) in store.voice.actions"
          :key="idx"
          class="rounded-lg bg-[#fa2d48]/15 px-2.5 py-1 text-xs text-[#ff6b7d]"
        >
          {{ act.tool }}
        </span>
      </div>

      <!-- Primary Voice Capture Controls -->
      <div class="mt-4 flex flex-wrap items-center gap-2.5">
        <button
          type="button"
          @click="toggleBrowserMic"
          class="flex h-11 items-center gap-2 rounded-2xl px-4 text-sm font-semibold transition-all active:scale-95"
          :class="
            recordingMode === 'browser'
              ? 'bg-white text-slate-950'
              : 'bg-[#fa2d48] text-white shadow-md shadow-[#fa2d48]/25'
          "
        >
          <Square v-if="recordingMode === 'browser'" :size="15" class="fill-current" />
          <Mic v-else :size="16" />
          <span>{{ recordingMode === "browser" ? "停止并识别" : "按此说话（自动断句）" }}</span>
        </button>

        <button
          type="button"
          @click="triggerDeviceMic"
          class="flex h-11 items-center gap-2 rounded-2xl border border-white/15 bg-white/5 px-4 text-xs font-medium text-slate-200 hover:bg-white/10 active:scale-95"
        >
          <Radio :size="15" :class="recordingMode === 'device' ? 'animate-pulse text-[#fa2d48]' : ''" />
          <span>{{ recordingMode === "device" ? "停止本机录音" : "本机麦克风直录" }}</span>
        </button>

        <div class="flex flex-wrap gap-1.5">
          <button
            v-for="chip in quickChips"
            :key="chip"
            type="button"
            @click="submitCommand(chip)"
            class="rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-slate-300 hover:bg-white/10"
          >
            {{ chip }}
          </button>
        </div>
      </div>

      <form class="mt-3 flex gap-2" @submit.prevent="submitCommand()">
        <input
          v-model="input"
          type="text"
          placeholder="也可直接输入文字指令测试…"
          class="h-11 flex-1 rounded-xl border border-white/15 bg-black/40 px-3.5 text-sm text-white placeholder-slate-500 outline-none focus:border-[#fa2d48]"
        />
        <button
          type="submit"
          class="flex h-11 items-center gap-1.5 rounded-xl bg-white/15 px-4 text-sm font-medium text-white hover:bg-white/20 active:scale-95"
        >
          <Send :size="16" />
          <span>发送</span>
        </button>
      </form>
    </div>
  </Transition>
</template>
