<script setup lang="ts">
import { onActivated, onDeactivated, onMounted, ref } from "vue";
import { Check } from "lucide-vue-next";
import { apiGet, apiPost, type AppConfig } from "../../api/client";
import { useAppStore } from "../../stores/app";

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
  { value: "dual_channel", label: "双麦独立并行" },
  { value: "broadside", label: "双麦混合 (L+R)/2" },
];

const regeneratingKind = ref<"" | "wake" | "asr">("");

const voiceStatus = ref<{
  kws_running: boolean;
  kws_model_ready: boolean;
  kws_error: string;
  wake_word: string;
  audio_frontend?: {
    input_channels: number;
    beamforming_active: boolean;
    locked_doa_deg: number;
    enc_model_ready: boolean;
    enc_active: boolean;
    vad_backend: string;
    kws_input_mode: string;
    aec_enabled?: boolean;
    aec_active?: boolean;
    barge_in_enabled: boolean;
    barge_in_active?: boolean;
    quiet_barge_in_active?: boolean;
    barge_in_suppressed_reason?: string;
  };
} | null>(null);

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

async function refreshVoiceStatus() {
  try {
    const [st, caps] = await Promise.all([
      apiGet<NonNullable<typeof voiceStatus.value>>("/api/voice/status"),
      apiGet<{ capabilities: typeof voiceCapabilities.value }>("/api/voice/capabilities"),
    ]);
    voiceStatus.value = st;
    voiceCapabilities.value = caps.capabilities || [];
  } catch {
    voiceStatus.value = null;
  }
}

async function regenerateAck(kind: "wake" | "asr") {
  regeneratingKind.value = kind;
  const label = kind === "wake" ? "唤醒应答" : "识别后应答";
  const vc = props.draft.voice;
  const phrase = kind === "wake" ? vc.wake_ack_text : vc.asr_ack_text;
  const endpoint = kind === "wake" ? "/api/voice/wake-ack/regenerate" : "/api/voice/asr-ack/regenerate";
  emit("notify", `正在通过百炼 qwen3-tts-flash 生成并试听${label}…`);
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
        : res.error || "生成失败，请先填写阿里云百炼 API Key",
    );
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "生成失败");
  } finally {
    regeneratingKind.value = "";
  }
}

let needsRefresh = false;
onMounted(() => void refreshVoiceStatus());
onDeactivated(() => { needsRefresh = true; });
onActivated(() => {
  if (needsRefresh) void refreshVoiceStatus();
  needsRefresh = false;
});
</script>

<template>
  <div class="space-y-6 text-sm">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-5">
        <label class="flex cursor-pointer items-center gap-2.5 font-semibold text-[var(--text-primary)]">
          <input v-model="draft.voice.enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>启用语音控制</span>
        </label>
        <label class="flex cursor-pointer items-center gap-2 text-xs text-[var(--text-secondary)]">
          <input v-model="draft.voice.kws_enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>常驻免动手唤醒（sherpa-onnx）</span>
        </label>
        <label class="flex cursor-pointer items-center gap-2 text-xs text-[var(--text-secondary)]">
          <input v-model="draft.voice.tts_enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>简短语音播报（TTS）</span>
        </label>
      </div>

      <span v-if="voiceStatus" class="inline-flex items-center gap-1.5 rounded-full glass-card px-3 py-1 text-xs">
        <span class="h-2 w-2 rounded-full" :class="voiceStatus.kws_running ? 'bg-emerald-400' : 'bg-amber-400'" />
        <span>
          {{
            voiceStatus.kws_running
              ? `唤醒监听中：${voiceStatus.wake_word}`
              : voiceStatus.kws_error || "唤醒未运行"
          }}
        </span>
      </span>
    </div>

    <!-- 1. Aliyun Bailian Workspace Endpoint & Dual-Protocol Streaming ASR -->
    <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
      <div>
        <h3 class="font-semibold text-[var(--text-primary)]">1. 阿里云百炼业务空间与双协议流式 ASR</h3>
        <p class="mt-0.5 text-xs text-[var(--text-muted)]">
          支持百炼业务空间专属域名（<span class="font-mono">{WorkspaceId}.{region}.maas.aliyuncs.com</span>），ASR / 大模型 / TTS 共用同一业务空间与 API Key。
        </p>
      </div>

      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">阿里云百炼 API Key</span>
          <input
            v-model="draft.voice.dashscope_api_key"
            type="password"
            placeholder="sk-..."
            class="glass-card h-11 w-full rounded-xl px-3 outline-none"
          />
        </label>
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">百炼业务空间专属域名（留空自动从大模型 URL 提取）</span>
          <input
            v-model="draft.voice.dashscope_host"
            placeholder="ws-xxxx.cn-beijing.maas.aliyuncs.com"
            class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
          />
        </label>
      </div>

      <div class="space-y-1.5">
        <span class="text-xs text-[var(--text-secondary)]">选择百炼真流式 ASR 模型（双独立 WebSocket 协议）</span>
        <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          <button
            v-for="m in [
              { id: 'fun-asr-realtime', title: 'fun-asr-realtime（推荐）', desc: 'Inference WS 协议 · 放歌远场抗噪与方言口音鲁棒性最强' },
              { id: 'qwen3-asr-flash-realtime', title: 'qwen3-asr-flash-realtime', desc: 'Realtime WS 协议 · 千问 3 大模型底座，中英混说与点歌纠错最强' },
            ]"
            :key="m.id"
            type="button"
            @click="draft.voice.dashscope_model = m.id"
            class="glass-card relative rounded-xl p-3 text-left transition-all"
            :class="
              draft.voice.dashscope_model === m.id
                ? 'glass-card-strong border-[var(--accent)] ring-1 ring-[var(--accent)]'
                : ''
            "
          >
            <p class="text-xs font-semibold text-[var(--text-primary)]">{{ m.title }}</p>
            <p class="mt-0.5 text-[16px] text-[var(--text-secondary)]">{{ m.desc }}</p>
            <span
              v-if="draft.voice.dashscope_model === m.id"
              class="absolute top-3 right-3 flex h-5 w-5 items-center justify-center rounded-full bg-[var(--accent)] text-white"
            >
              <Check :size="12" />
            </span>
          </button>
        </div>
      </div>
    </div>

    <!-- 2. Far-field Dual-Mic Array, GTCRN ENC, Silero VAD & Barge-in -->
    <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 class="font-semibold text-[var(--text-primary)]">2. 远场双麦声学前端与语音打断（Linux 真机 5 米优化）</h3>
          <p class="mt-0.5 text-xs text-[var(--text-muted)]">
            PipeWire 双麦采集 → 扬声器参考 AEC → 唤醒词 DOA 锁定 → 双麦波束成形 + 相干后滤波 → GTCRN 流式 ENC → Silero VAD。无播报的思考阶段可用唤醒词打断；播报时需手动打断或有效 AEC 链路。
          </p>
        </div>
        <div v-if="voiceStatus?.audio_frontend" class="flex flex-wrap gap-1.5 text-[16px]">
          <span class="glass-card rounded-full px-2.5 py-0.5 text-[var(--text-secondary)]">
            {{ voiceStatus.audio_frontend.input_channels }}ch 采集
          </span>
          <span class="glass-card rounded-full px-2.5 py-0.5 text-[var(--text-secondary)]">
            ENC: {{ voiceStatus.audio_frontend.enc_model_ready ? "GTCRN 就绪" : "未下载模型" }}
          </span>
          <span class="glass-card rounded-full px-2.5 py-0.5 text-[var(--text-secondary)]">
            VAD: {{ voiceStatus.audio_frontend.vad_backend }}
          </span>
          <span class="glass-card rounded-full px-2.5 py-0.5" :class="voiceStatus.audio_frontend.aec_active ? 'text-emerald-400' : 'text-[var(--text-muted)]'">
            AEC: {{ voiceStatus.audio_frontend.aec_active ? "已接入扬声器参考" : voiceStatus.audio_frontend.aec_enabled ? "原始麦克风" : "已关闭" }}
          </span>
          <span v-if="voiceStatus.audio_frontend.beamforming_active" class="glass-card rounded-full px-2.5 py-0.5 text-[var(--accent)]">
            DOA {{ voiceStatus.audio_frontend.locked_doa_deg }}°
          </span>
          <span
            v-if="voiceStatus.audio_frontend.barge_in_enabled && !voiceStatus.audio_frontend.barge_in_active && voiceStatus.audio_frontend.barge_in_suppressed_reason"
            class="glass-card rounded-full px-2.5 py-0.5 text-amber-300"
            :title="voiceStatus.audio_frontend.barge_in_suppressed_reason"
          >
            {{ voiceStatus.audio_frontend.quiet_barge_in_active ? "思考期可打断 · 播报期保护" : "播报期打断保护（无 AEC）" }}
          </span>
        </div>
      </div>

      <div class="flex flex-wrap gap-5 text-xs text-[var(--text-secondary)]">
        <label class="flex cursor-pointer items-center gap-2">
          <input v-model="draft.voice.aec_enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>本机扬声器回声消除（含待机唤醒）</span>
        </label>
        <label class="flex cursor-pointer items-center gap-2">
          <input v-model="draft.voice.beamforming_enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>双麦阵列波束成形（GCC-PHAT + 相干后滤波）</span>
        </label>
        <label class="flex cursor-pointer items-center gap-2">
          <input v-model="draft.voice.enc_enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>GTCRN 流式神经背景降噪（仅唤醒后 ASR 阶段运行）</span>
        </label>
        <label class="flex cursor-pointer items-center gap-2">
          <input v-model="draft.voice.barge_in_enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>允许语音打断（思考期可唤醒，播报期需有效 AEC）</span>
        </label>
      </div>

      <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div class="space-y-1.5 sm:col-span-3">
          <span class="text-xs text-[var(--text-secondary)]">KWS 唤醒输入模式</span>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="opt in kwsInputModes"
              :key="opt.value"
              type="button"
              @click="draft.voice.kws_input_mode = opt.value"
              class="glass-card rounded-xl px-3.5 py-2 text-xs font-medium transition-colors"
              :class="
                draft.voice.kws_input_mode === opt.value
                  ? 'glass-card-strong border-[var(--accent)] text-[var(--accent)]'
                  : 'text-[var(--text-secondary)]'
              "
            >
              {{ opt.label }}
            </button>
          </div>
          <span class="block text-xs text-[var(--text-muted)]">只影响待机唤醒；唤醒后仍使用双麦远场识别。</span>
        </div>
        <label class="space-y-1 sm:col-span-1">
          <span class="text-xs text-[var(--text-secondary)]">双麦物理间距（米，默认 0.07）</span>
          <input
            v-model.number="draft.voice.mic_distance_m"
            type="number"
            min="0.02"
            max="0.5"
            step="0.01"
            class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
          />
        </label>
        <label class="space-y-1 sm:col-span-2">
          <span class="text-xs text-[var(--text-secondary)]">Silero VAD 阈值（5米推荐 0.40-0.45）</span>
          <input
            v-model.number="draft.voice.vad_threshold"
            type="number"
            min="0.1"
            max="0.95"
            step="0.05"
            class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
          />
        </label>
      </div>
    </div>

    <!-- 3. LLM & Wake Word -->
    <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
      <h3 class="font-semibold text-[var(--text-primary)]">3. 语义大模型与本地唤醒</h3>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">大模型 Base URL（百炼空间专属或任意 OpenAI 兼容）</span>
          <input
            v-model="draft.voice.llm_base_url"
            placeholder="https://ws-xxxx.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
            class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
          />
        </label>
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">大模型 API Key（同为百炼空间时留空自动复用）</span>
          <input
            v-model="draft.voice.llm_api_key"
            type="password"
            placeholder="留空则复用上方百炼 API Key"
            class="glass-card h-11 w-full rounded-xl px-3 outline-none"
          />
        </label>
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">模型名称 (Model)</span>
          <input
            v-model="draft.voice.llm_model"
            placeholder="qwen3.8-flash"
            class="glass-card h-11 w-full rounded-xl px-3 outline-none"
          />
        </label>
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">本地唤醒词（显示名）</span>
          <input
            v-model="draft.voice.wake_word"
            placeholder="你好小刘"
            class="glass-card h-11 w-full rounded-xl px-3 outline-none"
          />
        </label>
        <label class="space-y-1 sm:col-span-2">
          <span class="text-xs text-[var(--text-secondary)]">唤醒词声调拼音（sherpa-onnx 声韵母格式）</span>
          <input
            v-model="draft.voice.wake_word_pinyin"
            placeholder="n ǐ h ǎo x iǎo l iú"
            class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
          />
        </label>
      </div>
    </div>

    <!-- 4. Bailian Neural TTS & Fixed Wake Ack -->
    <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
      <div>
        <h3 class="font-semibold text-[var(--text-primary)]">4. 语音合成（阿里云百炼 qwen3-tts-flash）与固定唤醒应答</h3>
        <p class="mt-0.5 text-xs text-[var(--text-muted)]">
          共用上方百炼 API Key，24 kHz 高保真低延迟音色；唤醒应答会固化为本地 WAV 文件零延迟播放。
        </p>
      </div>

      <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        <button
          v-for="v in ttsVoicePresets"
          :key="v.id"
          type="button"
          @click="draft.voice.tts_voice = v.id"
          class="glass-card relative rounded-xl p-3 text-left transition-all"
          :class="
            draft.voice.tts_voice === v.id
              ? 'glass-card-strong border-[var(--accent)] ring-1 ring-[var(--accent)]'
              : ''
          "
        >
          <p class="text-xs font-semibold text-[var(--text-primary)]">{{ v.label }}</p>
          <p class="mt-0.5 text-[16px] text-[var(--text-secondary)]">{{ v.desc }}</p>
        </button>
      </div>

      <div class="space-y-3">
        <div class="flex flex-wrap items-end gap-3">
          <label class="min-w-[180px] flex-1 space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">唤醒后固定应答词</span>
            <input
              v-model="draft.voice.wake_ack_text"
              placeholder="我在哦"
              class="glass-card h-11 w-full rounded-xl px-3 outline-none"
            />
          </label>

          <button
            type="button"
            :disabled="Boolean(regeneratingKind)"
            @click="regenerateAck('wake')"
            class="h-11 shrink-0 rounded-xl bg-[var(--accent)] px-5 text-xs font-semibold text-white active:scale-95 disabled:opacity-60"
          >
            {{ regeneratingKind === "wake" ? "合成中…" : `用 ${draft.voice.tts_voice} 生成并试听「${draft.voice.wake_ack_text || '我在哦'}」` }}
          </button>
        </div>

        <div class="flex flex-wrap items-end gap-3">
          <label class="min-w-[180px] flex-1 space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">识别后固定应答词（进入云端大模型思考时并行播放）</span>
            <input
              v-model="draft.voice.asr_ack_text"
              placeholder="我看看！"
              class="glass-card h-11 w-full rounded-xl px-3 outline-none"
            />
          </label>

          <button
            type="button"
            :disabled="Boolean(regeneratingKind)"
            @click="regenerateAck('asr')"
            class="h-11 shrink-0 rounded-xl bg-[var(--accent)] px-5 text-xs font-semibold text-white active:scale-95 disabled:opacity-60"
          >
            {{ regeneratingKind === "asr" ? "合成中…" : `用 ${draft.voice.tts_voice} 生成并试听「${draft.voice.asr_ack_text || '我看看！'}」` }}
          </button>
        </div>
      </div>
    </div>

    <!-- 5. Live Voice Capability Metadata List (Synced from voice_capabilities.yaml) -->
    <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
      <div>
        <h3 class="font-semibold text-[var(--text-primary)]">
          5. 语音交互能力清单（共 {{ voiceCapabilities.length }} 项 · 读取自 voice_capabilities.yaml）
        </h3>
        <p class="mt-0.5 text-xs text-[var(--text-muted)]">
          所有界面操作与新增功能均统一维护在元数据文档中，语音交互实时自动同步。
        </p>
      </div>

      <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
        <div
          v-for="cap in voiceCapabilities"
          :key="cap.id"
          class="glass-card rounded-2xl px-3.5 py-2.5 text-xs"
          :class="cap.enabled ? '' : 'opacity-50'"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="font-semibold text-[var(--text-primary)]">{{ cap.title }}</span>
            <span class="font-mono text-[14px] text-[var(--text-muted)]">{{ cap.id }}</span>
          </div>
          <p v-if="cap.ui_sync" class="mt-0.5 text-[16px] text-[var(--text-muted)]">对应界面：{{ cap.ui_sync }}</p>
          <p v-if="cap.examples.length" class="mt-1 text-[16px] text-[var(--text-secondary)]">
            示例：“{{ cap.examples.slice(0, 2).join("” / “") }}”
          </p>
        </div>
      </div>
    </div>

    <div class="glass-card flex items-center justify-between gap-3 rounded-2xl px-4 py-3 text-xs text-[var(--text-secondary)]">
      <span>高频短指令（暂停/切歌/调音量/调亮度/息屏）走本地零延迟短路，复杂指令自动转发大模型。</span>
      <button
        type="button"
        @click="store.openVoiceOverlay()"
        class="shrink-0 rounded-xl bg-[var(--accent)] px-4 py-2 font-semibold text-white active:scale-95"
      >
        打开语音测试
      </button>
    </div>
  </div>
</template>
