<script setup lang="ts">
import { onUnmounted } from "vue";
import { Check, Sparkles, SunMoon } from "lucide-vue-next";
import { apiPost, requireOperationSuccess, type OperationResult, type AppConfig } from "../../api/client";
import { useAppStore } from "../../stores/app";

const props = defineProps<{ draft: AppConfig }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();

let brightnessThrottleTimer: number | null = null;
let lastSentBrightness = -1;

async function selectThemeMode(mode: "ambient" | "auto_day_night") {
  props.draft.ui.theme_mode = mode;
  await store.setThemeMode(mode);
  emit("notify", mode === "ambient" ? "已切换为：专辑封面氛围光" : "已切换为：日夜自动切换");
}

async function applyBrightness(target = props.draft.screen.brightness) {
  if (brightnessThrottleTimer !== null) {
    window.clearTimeout(brightnessThrottleTimer);
    brightnessThrottleTimer = null;
  }
  lastSentBrightness = target;
  try {
    const res = await apiPost<OperationResult>("/api/system/brightness", { percent: target });
    requireOperationSuccess(res, "亮度调整失败");
  } catch (err) {
    await store.refreshConfig();
    props.draft.screen.brightness = store.config.screen.brightness;
    emit("notify", err instanceof Error ? err.message : "亮度调整失败");
  }
}

function previewBrightness() {
  const target = props.draft.screen.brightness;
  if (target === lastSentBrightness || brightnessThrottleTimer !== null) return;
  brightnessThrottleTimer = window.setTimeout(() => {
    brightnessThrottleTimer = null;
    void applyBrightness(props.draft.screen.brightness);
  }, 120);
}

onUnmounted(() => {
  if (brightnessThrottleTimer !== null) {
    window.clearTimeout(brightnessThrottleTimer);
    brightnessThrottleTimer = null;
  }
});
</script>

<template>
  <div class="space-y-6">
    <div>
      <h3 class="text-sm font-semibold text-[var(--text-primary)]">视觉风格（横屏 1280×800，点击即刻生效）</h3>
      <div class="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
        <button
          type="button"
          @click="selectThemeMode('ambient')"
          class="glass-card relative flex cursor-pointer items-start gap-3 rounded-2xl p-4 text-left transition-all active:scale-[0.99]"
          :class="
            draft.ui.theme_mode === 'ambient'
              ? 'glass-card-strong border-[var(--accent)] ring-2 ring-[var(--accent)]/60'
              : 'hover:border-white/25'
          "
        >
          <Sparkles :size="22" class="mt-0.5 shrink-0 text-[var(--accent)]" />
          <div class="min-w-0 flex-1 pr-6">
            <p class="text-sm font-semibold text-[var(--text-primary)]">专辑封面氛围光</p>
            <p class="mt-1 text-xs text-[var(--text-secondary)]">
              自动提取当前播放歌曲的专辑封面主色调，渲染成整屏柔和渐变氛围光（切歌时会跟着换色）。
            </p>
            <div class="mt-2.5 flex items-center gap-2 text-[16px] text-[var(--text-muted)]">
              <span
                class="h-3.5 w-10 rounded-full border border-white/20"
                style="
                  background: linear-gradient(
                    90deg,
                    rgb(var(--ambient-primary)) 0%,
                    rgb(var(--ambient-secondary)) 100%
                  );
                "
              />
              <span>当前取色：{{ store.music.track?.name || "默认星夜" }}</span>
            </div>
          </div>
          <span
            v-if="draft.ui.theme_mode === 'ambient'"
            class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent)] text-white"
          >
            <Check :size="14" />
          </span>
        </button>

        <button
          type="button"
          @click="selectThemeMode('auto_day_night')"
          class="glass-card relative flex cursor-pointer items-start gap-3 rounded-2xl p-4 text-left transition-all active:scale-[0.99]"
          :class="
            draft.ui.theme_mode === 'auto_day_night'
              ? 'glass-card-strong border-[var(--accent)] ring-2 ring-[var(--accent)]/60'
              : 'hover:border-white/25'
          "
        >
          <SunMoon :size="22" class="mt-0.5 shrink-0 text-[var(--accent)]" />
          <div class="min-w-0 flex-1 pr-6">
            <p class="text-sm font-semibold text-[var(--text-primary)]">日夜自动切换</p>
            <p class="mt-1 text-xs text-[var(--text-secondary)]">
              白天高对比暖白护眼，夜间自动切入低眩光暗夜主题。
            </p>
          </div>
          <span
            v-if="draft.ui.theme_mode === 'auto_day_night'"
            class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent)] text-white"
          >
            <Check :size="14" />
          </span>
        </button>
      </div>

      <div v-if="draft.ui.theme_mode === 'auto_day_night'" class="mt-3 grid grid-cols-2 gap-3">
        <label class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-sm">
          <span class="text-[var(--text-secondary)]">日间开始（点）</span>
          <input
            v-model.number="draft.ui.day_start_hour"
            type="number"
            min="0"
            max="23"
            class="w-16 rounded-lg bg-black/20 px-2 py-1 text-right text-[var(--text-primary)] outline-none"
          />
        </label>
        <label class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-sm">
          <span class="text-[var(--text-secondary)]">夜间开始（点）</span>
          <input
            v-model.number="draft.ui.night_start_hour"
            type="number"
            min="0"
            max="23"
            class="w-16 rounded-lg bg-black/20 px-2 py-1 text-right text-[var(--text-primary)] outline-none"
          />
        </label>
      </div>
    </div>

    <div class="space-y-4 border-t border-[var(--border-subtle)] pt-5">
      <div>
        <div class="flex justify-between text-sm">
          <span class="text-[var(--text-secondary)]">屏幕亮度</span>
          <span class="tabular-clock font-medium text-[var(--text-primary)]">{{ draft.screen.brightness }}%</span>
        </div>
        <input
          v-model.number="draft.screen.brightness"
          type="range"
          min="5"
          max="100"
          @input="previewBrightness"
          @change="applyBrightness()"
          class="mt-2 h-8 w-full cursor-pointer accent-[var(--accent)]"
        />
      </div>

      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-sm">
          <span class="text-[var(--text-secondary)]">自动息屏（秒，0 为常亮）</span>
          <input
            v-model.number="draft.screen.auto_sleep_seconds"
            type="number"
            min="0"
            step="30"
            class="w-20 rounded-lg bg-black/20 px-2 py-1 text-right text-[var(--text-primary)] outline-none"
          />
        </label>

        <label class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-sm">
          <span class="text-[var(--text-secondary)]">VCNL4200 接近阈值</span>
          <input
            v-model.number="draft.screen.proximity_threshold"
            type="number"
            min="5"
            max="5000"
            class="w-20 rounded-lg bg-black/20 px-2 py-1 text-right text-[var(--text-primary)] outline-none"
          />
        </label>
      </div>

      <div class="flex flex-wrap gap-6 pt-1 text-sm">
        <label class="flex cursor-pointer items-center gap-2.5">
          <input v-model="draft.screen.proximity_wake" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>走近桌面自动亮屏</span>
        </label>
        <label class="flex cursor-pointer items-center gap-2.5">
          <input v-model="draft.screen.auto_brightness" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
          <span>
            环境光自动亮度（VCNL4200
            <span v-if="store.systemInfo?.illuminance_raw != null" class="font-mono text-xs text-[var(--text-muted)]">
              · 当前照度 {{ store.systemInfo.illuminance_raw }}
            </span>）
          </span>
        </label>
      </div>
    </div>
  </div>
</template>
