<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { Check, ChevronRight } from "lucide-vue-next";
import { apiGet, apiPost, type AppConfig, type VoiceStatus } from "../../api/client";
import AppleSwitch from "../AppleSwitch.vue";
import { useAppStore } from "../../stores/app";
import {
  createVoiceStatusController,
  deriveVoiceStatusPresentation,
  normalizeWakeWord,
} from "../../utils/voiceStatusSync";

const props = defineProps<{ draft: AppConfig }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();

const ttsVoicePresets = [
  { id: "Cherry", label: "Cherry · 芊悦", desc: "阳光自然、亲切甜美（推荐）" },
  { id: "Serena", label: "Serena · 苏瑶", desc: "温柔知性、柔和优雅" },
  { id: "Chelsie", label: "Chelsie · 千雪", desc: "清甜灵动、元气少女" },
  { id: "Ethan", label: "Ethan · 晨煦", desc: "清澈稳重、阳光暖男" },
];

const kwsInputModes: Array<{ value: "mono" | "dual_channel" | "broadside"; label: string }> = [
  { value: "mono", label: "左麦单路（默认）" },
  { value: "dual_channel", label: "双麦并行" },
  { value: "broadside", label: "双麦混合" },
];

const regeneratingKind = ref<"" | "wake" | "asr">("");

const voiceStatus = computed(() => store.voiceStatus);
const pollExhausted = ref(false);
const lastPollFailed = ref(false);

const statusPresentation = computed(() =>
  deriveVoiceStatusPresentation(voiceStatus.value, store.config.voice, {
    pollExhausted: pollExhausted.value,
    lastPollFailed: lastPollFailed.value,
  }),
);

const kwsToggleHint = computed(() => {
  const draftWord = normalizeWakeWord(props.draft.voice.wake_word);
  const pres = statusPresentation.value;
  if (!pres) return `目标唤醒词「${draftWord}」`;
  if (pres.phase === "running" && pres.activeWakeWord) {
    return draftWord !== pres.activeWakeWord
      ? `当前生效「${pres.activeWakeWord}」，保存后切换至「${draftWord}」`
      : `当前可说「${pres.activeWakeWord}」随时唤醒`;
  }
  if (pres.phase === "starting") {
    return `正在切换唤醒引擎至「${pres.configuredWakeWord}」…`;
  }
  return `目标唤醒词「${draftWord}」（当前未监听）`;
});

const aecStatusLabel = computed(() => {
  const status = voiceStatus.value?.audio_frontend;
  if (!status?.aec_enabled) return "已关闭";
  if (status.aec_active) return "已接入扬声器参考";
  if (status.aec_standby) return "待机，播放时接入";
  return "回退原始麦";
});

const voiceCapabilities = ref<
  Array<{
    id: string;
    module: string;
    title: string;
    ui_sync: string;
    examples: string[];
    enabled: boolean;
  }>
>([]);

let capsAbort: AbortController | null = null;
let capsGen = 0;

function abortCapabilities() {
  capsGen += 1;
  if (capsAbort) {
    capsAbort.abort();
    capsAbort = null;
  }
}

async function refreshCapabilities() {
  const reqGen = ++capsGen;
  if (capsAbort) capsAbort.abort();
  const controller = new AbortController();
  capsAbort = controller;
  try {
    const caps = await apiGet<{ capabilities: typeof voiceCapabilities.value }>("/api/voice/capabilities", {
      signal: controller.signal,
    });
    if (reqGen !== capsGen || controller.signal.aborted) return;
    if (capsAbort === controller) capsAbort = null;
    voiceCapabilities.value = caps.capabilities || [];
  } catch {
    if (capsAbort === controller) capsAbort = null;
  }
}

const statusController = createVoiceStatusController({
  fetchStatus: (signal) => apiGet<VoiceStatus>("/api/voice/status", { signal }),
  getVoiceConfig: () => store.config.voice,
  onStatus: (st) => {
    store.applyVoiceStatus(st, "controller");
  },
  onStateChange: (state) => {
    pollExhausted.value = state.pollExhausted;
    lastPollFailed.value = state.lastPollFailed;
  },
});

async function regenerateAck(kind: "wake" | "asr") {
  regeneratingKind.value = kind;
  const label = kind === "wake" ? "唤醒应答" : "识别后应答";
  const vc = props.draft.voice;
  const phrase = kind === "wake" ? vc.wake_ack_text : vc.asr_ack_text;
  const endpoint = kind === "wake" ? "/api/voice/wake-ack/regenerate" : "/api/voice/asr-ack/regenerate";
  emit("notify", `正在合成并试听${label}…`);
  try {
    await store.patchConfig({
      voice: {
        ...(vc.dashscope_api_key.trim() ? { dashscope_api_key: vc.dashscope_api_key } : {}),
        dashscope_host: vc.dashscope_host,
        llm_base_url: vc.llm_base_url,
        tts_voice: vc.tts_voice,
      },
    });
    const res = await apiPost<{ ok: boolean; voice?: string; error?: string }>(endpoint, {
      text: phrase,
      voice: vc.tts_voice,
    });
    emit(
      "notify",
      res.ok && !res.error
        ? `已用 ${res.voice} 音色更新${label}「${phrase}」`
        : res.error || "生成失败，请先填写百炼 API Key",
    );
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "生成失败");
  } finally {
    regeneratingKind.value = "";
  }
}

let lastReconciledConfigVersion = store.voiceConfigVersion;
watch(
  () => store.voiceStatusExternalSeq,
  () => {
    if (!statusController.getState().active || !store.voiceStatus) return;
    const resetAttempts = store.voiceConfigVersion !== lastReconciledConfigVersion;
    lastReconciledConfigVersion = store.voiceConfigVersion;
    statusController.reconcileExternalStatus(store.voiceStatus, { resetAttempts });
  },
);

function enterSection() {
  void statusController.activate(store.voiceStatus);
  void refreshCapabilities();
}

function leaveSection() {
  statusController.deactivate();
  abortCapabilities();
}

let wasDeactivated = false;
onMounted(() => {
  wasDeactivated = false;
  enterSection();
});
onDeactivated(() => {
  wasDeactivated = true;
  leaveSection();
});
onActivated(() => {
  if (wasDeactivated) {
    wasDeactivated = false;
    enterSection();
  }
});
onUnmounted(() => {
  leaveSection();
});
</script>

<template>
  <div class="space-y-6 text-sm">
    <!-- 1. Core Toggles & Live Status -->
    <section class="space-y-2.5">
      <div class="flex flex-wrap items-center justify-between gap-2 px-1">
        <h3 class="text-xs font-semibold tracking-wide text-[var(--text-muted)]">基本开关</h3>
        <span
          v-if="statusPresentation"
          class="surface-group inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs text-[var(--text-secondary)]"
        >
          <span class="h-2 w-2 rounded-full" :class="statusPresentation.dotClass" />
          <span>{{ statusPresentation.pillText }}</span>
        </span>
      </div>

      <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <div>
            <p class="font-medium text-[var(--text-primary)]">启用语音助手</p>
            <p class="text-xs text-[var(--text-muted)]">控制全部语音唤醒、对话与工具执行</p>
          </div>
          <AppleSwitch v-model="draft.voice.enabled" label="启用语音助手" />
        </div>
        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <div>
            <p class="font-medium text-[var(--text-primary)]">常驻免动手唤醒</p>
            <p class="text-xs text-[var(--text-muted)]">{{ kwsToggleHint }}</p>
          </div>
          <AppleSwitch v-model="draft.voice.kws_enabled" label="常驻免动手唤醒" />
        </div>
        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <div>
            <p class="font-medium text-[var(--text-primary)]">语音播报回复</p>
            <p class="text-xs text-[var(--text-muted)]">用自然人声简短播报执行结果</p>
          </div>
          <AppleSwitch v-model="draft.voice.tts_enabled" label="语音播报回复" />
        </div>
      </div>
    </section>

    <!-- 2. Voice & Fixed Replies -->
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">音色与固定应答</h3>
      <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        <button
          v-for="v in ttsVoicePresets"
          :key="v.id"
          type="button"
          @click="draft.voice.tts_voice = v.id"
          class="surface-group relative rounded-[20px] p-3.5 text-left transition-colors active:scale-[0.99]"
          :class="draft.voice.tts_voice === v.id ? 'border-[var(--accent-text)] bg-[var(--accent-soft)]' : ''"
        >
          <p class="text-sm font-semibold text-[var(--text-primary)]">{{ v.label }}</p>
          <p class="mt-0.5 text-xs text-[var(--text-secondary)]">{{ v.desc }}</p>
          <span
            v-if="draft.voice.tts_voice === v.id"
            class="absolute top-3 right-3 flex h-5 w-5 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white"
          >
            <Check :size="12" />
          </span>
        </button>
      </div>

      <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <div class="flex flex-wrap items-center gap-3 p-4">
          <div class="min-w-[180px] flex-1">
            <p class="text-xs text-[var(--text-secondary)]">唤醒应答词</p>
            <input
              v-model="draft.voice.wake_ack_text"
              placeholder="我在哦"
              class="surface-field mt-1.5 h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
            />
          </div>
          <button
            type="button"
            :disabled="Boolean(regeneratingKind)"
            @click="regenerateAck('wake')"
            class="mt-4 h-11 shrink-0 rounded-full bg-[var(--accent-fill)] px-4 text-xs font-semibold text-white active:scale-95 disabled:opacity-55"
          >
            {{ regeneratingKind === "wake" ? "合成中…" : `生成并试听「${draft.voice.wake_ack_text || '我在哦'}」` }}
          </button>
        </div>

        <div class="flex flex-wrap items-center gap-3 p-4">
          <div class="min-w-[180px] flex-1">
            <p class="text-xs text-[var(--text-secondary)]">思考过渡词</p>
            <input
              v-model="draft.voice.asr_ack_text"
              placeholder="我看看！"
              class="surface-field mt-1.5 h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
            />
          </div>
          <button
            type="button"
            :disabled="Boolean(regeneratingKind)"
            @click="regenerateAck('asr')"
            class="mt-4 h-11 shrink-0 rounded-full bg-[var(--accent-fill)] px-4 text-xs font-semibold text-white active:scale-95 disabled:opacity-55"
          >
            {{ regeneratingKind === "asr" ? "合成中…" : `生成并试听「${draft.voice.asr_ack_text || '我看看！'}」` }}
          </button>
        </div>
      </div>
    </section>

    <!-- 3. Cloud Service Credentials & ASR Model -->
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">阿里云百炼与大模型配置</h3>
      <div class="surface-group space-y-4 rounded-[22px] p-4">
        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">百炼 API Key</span>
            <input
              v-model="draft.voice.dashscope_api_key"
              type="password"
              placeholder="sk-..."
              class="surface-field h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">业务空间域名（留空自动提取）</span>
            <input
              v-model="draft.voice.dashscope_host"
              placeholder="ws-xxxx.cn-beijing.maas.aliyuncs.com"
              class="surface-field h-11 w-full rounded-xl px-3.5 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">大模型 Base URL</span>
            <input
              v-model="draft.voice.llm_base_url"
              placeholder="https://ws-xxxx.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
              class="surface-field h-11 w-full rounded-xl px-3.5 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">大模型名称</span>
            <input
              v-model="draft.voice.llm_model"
              placeholder="qwen3.8-flash"
              class="surface-field h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">大模型独立 API Key（可选）</span>
            <input
              v-model="draft.voice.llm_api_key"
              type="password"
              placeholder="留空复用百炼 API Key"
              class="surface-field h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">唤醒词（默认「小喵小喵」走专用 MDTC 模型）</span>
            <input
              v-model="draft.voice.wake_word"
              placeholder="小喵小喵"
              class="surface-field h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
            />
          </label>
        </div>

        <div class="space-y-1.5 border-t border-[var(--separator)] pt-3.5">
          <span class="text-xs text-[var(--text-secondary)]">实时语音识别模型</span>
          <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            <button
              v-for="m in [
                { id: 'fun-asr-realtime', title: 'fun-asr-realtime（推荐）', desc: '放歌远场抗噪与方言口音鲁棒性更强' },
                { id: 'qwen3-asr-flash-realtime', title: 'qwen3-asr-flash-realtime', desc: '千问 3 底座，中英混说与点歌纠错更强' },
              ]"
              :key="m.id"
              type="button"
              @click="draft.voice.dashscope_model = m.id"
              class="surface-field relative rounded-2xl p-3 text-left transition-colors"
              :class="draft.voice.dashscope_model === m.id ? 'border-[var(--accent-text)] bg-[var(--accent-soft)]' : ''"
            >
              <p class="text-xs font-semibold text-[var(--text-primary)]">{{ m.title }}</p>
              <p class="mt-0.5 text-xs text-[var(--text-secondary)]">{{ m.desc }}</p>
              <span
                v-if="draft.voice.dashscope_model === m.id"
                class="absolute top-3 right-3 flex h-5 w-5 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white"
              >
                <Check :size="12" />
              </span>
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- 4. Progressive Disclosure: Far-Field Acoustic DSP & Engineering Options -->
    <details class="surface-group group rounded-[22px] px-4 py-3.5">
      <summary class="flex cursor-pointer list-none items-center justify-between text-xs font-medium text-[var(--text-secondary)]">
        <span>高级远场声学与唤醒参数</span>
        <ChevronRight :size="16" class="transition-transform group-open:rotate-90" />
      </summary>

      <div class="mt-3.5 space-y-4 border-t border-[var(--separator)] pt-3.5">
        <div v-if="voiceStatus?.audio_frontend && statusPresentation" class="flex flex-wrap gap-1.5 text-xs">
          <span class="surface-field rounded-full px-2.5 py-1 text-[var(--accent-text)]">
            KWS: {{ statusPresentation.engineBadge }}
          </span>
          <span v-if="statusPresentation.modelBadge" class="surface-field rounded-full px-2.5 py-1 text-[var(--text-secondary)]">
            {{ statusPresentation.modelBadge }}
          </span>
          <span class="surface-field rounded-full px-2.5 py-1 text-[var(--text-secondary)]">
            {{ voiceStatus.audio_frontend.input_channels }}ch 采音
          </span>
          <span class="surface-field rounded-full px-2.5 py-1 text-[var(--text-secondary)]">
            ENC: {{ voiceStatus.audio_frontend.enc_model_ready ? "GTCRN 就绪" : "未安装" }}
          </span>
          <span class="surface-field rounded-full px-2.5 py-1 text-[var(--text-secondary)]">
            VAD: {{ voiceStatus.audio_frontend.vad_backend }}
          </span>
          <span
            class="surface-field rounded-full px-2.5 py-1"
            :class="voiceStatus.audio_frontend.aec_active ? 'text-[var(--signal-positive)]' : 'text-[var(--text-muted)]'"
          >
            AEC: {{ aecStatusLabel }}
          </span>
          <span v-if="voiceStatus.audio_frontend.beamforming_active" class="surface-field rounded-full px-2.5 py-1 text-[var(--accent-text)]">
            DOA {{ voiceStatus.audio_frontend.locked_doa_deg }}°
          </span>
        </div>

        <div class="divide-y divide-[var(--separator)]">
          <div class="flex min-h-[52px] items-center justify-between gap-4 py-2.5">
            <span class="text-sm text-[var(--text-primary)]">本机扬声器回声消除（AEC）</span>
            <AppleSwitch v-model="draft.voice.aec_enabled" label="回声消除" />
          </div>
          <div class="flex min-h-[52px] items-center justify-between gap-4 py-2.5">
            <span class="text-sm text-[var(--text-primary)]">双麦波束成形定向拾音</span>
            <AppleSwitch v-model="draft.voice.beamforming_enabled" label="双麦波束成形" />
          </div>
          <div class="flex min-h-[52px] items-center justify-between gap-4 py-2.5">
            <span class="text-sm text-[var(--text-primary)]">流式神经背景降噪（GTCRN）</span>
            <AppleSwitch v-model="draft.voice.enc_enabled" label="背景降噪" />
          </div>
          <div class="flex min-h-[52px] items-center justify-between gap-4 py-2.5">
            <span class="text-sm text-[var(--text-primary)]">允许语音打断</span>
            <AppleSwitch v-model="draft.voice.barge_in_enabled" label="允许语音打断" />
          </div>
        </div>

        <div class="space-y-2 border-t border-[var(--separator)] pt-3">
          <span class="text-xs text-[var(--text-secondary)]">待机唤醒输入模式</span>
          <div class="segmented-track inline-flex flex-wrap items-center rounded-full p-1">
            <button
              v-for="opt in kwsInputModes"
              :key="opt.value"
              type="button"
              @click="draft.voice.kws_input_mode = opt.value"
              class="h-8 rounded-full px-3.5 text-xs font-medium transition-colors"
              :class="draft.voice.kws_input_mode === opt.value ? 'segmented-pill-active font-semibold' : 'text-[var(--text-secondary)]'"
            >
              {{ opt.label }}
            </button>
          </div>
        </div>

        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">MDTC 阈值（小喵小喵，默认 0.55）</span>
            <input
              v-model.number="draft.voice.mdtc_threshold"
              type="number"
              min="0.05"
              max="0.99"
              step="0.05"
              class="surface-field h-10 w-full rounded-xl px-3 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">Sherpa 阈值（自定义词，默认 0.25）</span>
            <input
              v-model.number="draft.voice.sherpa_threshold"
              type="number"
              min="0.05"
              max="0.99"
              step="0.05"
              class="surface-field h-10 w-full rounded-xl px-3 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">自定义拼音（非小喵小喵时）</span>
            <input
              v-model="draft.voice.wake_word_pinyin"
              placeholder="x iǎo m iāo x iǎo m iāo"
              class="surface-field h-10 w-full rounded-xl px-3 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">双麦间距（米）</span>
            <input
              v-model.number="draft.voice.mic_distance_m"
              type="number"
              min="0.02"
              max="0.5"
              step="0.01"
              class="surface-field h-10 w-full rounded-xl px-3 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">VAD 阈值</span>
            <input
              v-model.number="draft.voice.vad_threshold"
              type="number"
              min="0.1"
              max="0.95"
              step="0.05"
              class="surface-field h-10 w-full rounded-xl px-3 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
        </div>
      </div>
    </details>

    <!-- 5. Progressive Disclosure: Voice Capabilities Catalog -->
    <details class="surface-group group rounded-[22px] px-4 py-3.5">
      <summary class="flex cursor-pointer list-none items-center justify-between text-xs font-medium text-[var(--text-secondary)]">
        <span>支持的语音指令清单（共 {{ voiceCapabilities.length }} 项）</span>
        <ChevronRight :size="16" class="transition-transform group-open:rotate-90" />
      </summary>
      <div class="mt-3 grid grid-cols-1 gap-2 border-t border-[var(--separator)] pt-3 sm:grid-cols-2">
        <div
          v-for="cap in voiceCapabilities"
          :key="cap.id"
          class="surface-field rounded-2xl px-3.5 py-2.5 text-xs"
          :class="cap.enabled ? '' : 'opacity-50'"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="font-semibold text-[var(--text-primary)]">{{ cap.title }}</span>
            <span class="font-mono text-[12px] text-[var(--text-muted)]">{{ cap.id }}</span>
          </div>
          <p v-if="cap.examples.length" class="mt-1 text-xs text-[var(--text-secondary)]">
            “{{ cap.examples.slice(0, 2).join("” / “") }}”
          </p>
        </div>
      </div>
    </details>

    <div class="surface-group flex items-center justify-between gap-3 rounded-[22px] px-4 py-3 text-xs text-[var(--text-secondary)]">
      <span>高频短指令走本地零延迟响应，复杂对话自动转发云端大模型。</span>
      <button
        type="button"
        @click="store.openVoiceOverlay()"
        class="h-10 shrink-0 rounded-full bg-[var(--accent-fill)] px-4 font-semibold text-white active:scale-95"
      >
        语音测试
      </button>
    </div>
  </div>
</template>
