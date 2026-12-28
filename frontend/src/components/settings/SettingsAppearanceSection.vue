<script setup lang="ts">
import { onUnmounted, watch } from "vue";
import { Check, ChevronRight, Sparkles, SunMoon } from "lucide-vue-next";
import { apiPost, requireOperationSuccess, type OperationResult, type AppConfig } from "../../api/client";
import AppleSwitch from "../AppleSwitch.vue";
import { useAppStore } from "../../stores/app";

const props = defineProps<{ draft: AppConfig }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();

let isDraggingBrightness = false;
let hadPreviewInGesture = false;
let brightnessInFlight = false;
let pendingPreviewPercent: number | null = null;
let pendingCommitPercent: number | null = null;
let inFlightCommitPercent: number | null = null;
let lastConfirmedCommitPercent: number | null = null;
let gestureLastPreviewPercent = -1;
let unmounted = false;

watch(
  [() => store.config.screen.brightness, () => store.systemInfo?.brightness],
  ([cfgBrightness]) => {
    if (lastConfirmedCommitPercent !== null && cfgBrightness === lastConfirmedCommitPercent) {
      lastConfirmedCommitPercent = null;
    } else if (!isDraggingBrightness && pendingCommitPercent === null && inFlightCommitPercent === null) {
      lastConfirmedCommitPercent = null;
    }
    if (!isDraggingBrightness) {
      gestureLastPreviewPercent = -1;
    }
  },
);

async function selectThemeMode(mode: "ambient" | "auto_day_night") {
  props.draft.ui.theme_mode = mode;
  await store.setThemeMode(mode);
  emit("notify", mode === "ambient" ? "已切换为：专辑封面氛围光" : "已切换为：日夜自动切换");
}

function nextBrightnessRequest(): { percent: number; preview: boolean } | null {
  if (pendingPreviewPercent !== null) {
    const percent = pendingPreviewPercent;
    pendingPreviewPercent = null;
    return { percent, preview: true };
  }
  if (!isDraggingBrightness && pendingCommitPercent !== null) {
    const percent = pendingCommitPercent;
    pendingCommitPercent = null;
    return { percent, preview: false };
  }
  return null;
}

async function drainBrightnessQueue() {
  if (brightnessInFlight) return;
  brightnessInFlight = true;
  try {
    while (!unmounted) {
      const req = nextBrightnessRequest();
      if (!req) break;

      if (req.preview && req.percent === gestureLastPreviewPercent) {
        continue;
      }

      if (!req.preview) {
        inFlightCommitPercent = req.percent;
      }

      try {
        const res = await apiPost<OperationResult>("/api/system/brightness", {
          percent: req.percent,
          preview: req.preview,
        });
        requireOperationSuccess(res, "亮度调整失败");
        if (req.preview) {
          gestureLastPreviewPercent = req.percent;
        } else {
          lastConfirmedCommitPercent = req.percent;
          gestureLastPreviewPercent = -1;
          if (!store.wsConnected && !unmounted) {
            await store.refreshConfig();
          }
        }
      } catch (err) {
        // Preview failure must never drop a newer preview or pending final commit
        if (pendingPreviewPercent !== null || (!isDraggingBrightness && pendingCommitPercent !== null)) {
          continue;
        }
        if (!isDraggingBrightness && pendingCommitPercent === null && !unmounted) {
          await store.refreshConfig();
          props.draft.screen.brightness = store.config.screen.brightness;
        }
        if (!unmounted && (!req.preview || !isDraggingBrightness)) {
          emit("notify", err instanceof Error ? err.message : "亮度调整失败");
        }
      } finally {
        if (!req.preview) {
          inFlightCommitPercent = null;
        }
      }
    }
  } finally {
    brightnessInFlight = false;
    if (!unmounted && (pendingPreviewPercent !== null || (!isDraggingBrightness && pendingCommitPercent !== null))) {
      void drainBrightnessQueue();
    }
  }
}

function onBrightnessPointerDown() {
  isDraggingBrightness = true;
  hadPreviewInGesture = false;
  gestureLastPreviewPercent = -1;
}

function onBrightnessPointerUp() {
  isDraggingBrightness = false;
  if (pendingCommitPercent !== null) {
    void drainBrightnessQueue();
  }
}

function onBrightnessInput() {
  hadPreviewInGesture = true;
  pendingPreviewPercent = props.draft.screen.brightness;
  void drainBrightnessQueue();
}

function onBrightnessCommit() {
  isDraggingBrightness = false;
  hadPreviewInGesture = false;
  gestureLastPreviewPercent = -1;
  pendingPreviewPercent = null;
  pendingCommitPercent = props.draft.screen.brightness;
  void drainBrightnessQueue();
}

function onBrightnessPointerCancel() {
  const shouldRestorePreview = hadPreviewInGesture;
  isDraggingBrightness = false;
  hadPreviewInGesture = false;
  gestureLastPreviewPercent = -1;
  pendingPreviewPercent = null;
  const recoveryTarget =
    pendingCommitPercent ??
    inFlightCommitPercent ??
    lastConfirmedCommitPercent ??
    store.config.screen.brightness;
  if (shouldRestorePreview) {
    props.draft.screen.brightness = recoveryTarget;
    if (pendingCommitPercent === null) {
      pendingPreviewPercent = recoveryTarget;
    }
  }
  if (pendingCommitPercent !== null || pendingPreviewPercent !== null) {
    void drainBrightnessQueue();
  }
}

onUnmounted(() => {
  unmounted = true;
  pendingPreviewPercent = null;
  pendingCommitPercent = null;
});
</script>

<template>
  <div class="space-y-6">
    <!-- Section 1: Theme Style -->
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">视觉风格（点击即刻生效）</h3>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <button
          type="button"
          @click="selectThemeMode('ambient')"
          class="surface-group relative flex cursor-pointer items-start gap-3.5 rounded-[22px] p-4 text-left transition-colors active:scale-[0.99]"
          :class="
            draft.ui.theme_mode === 'ambient'
              ? 'border-[var(--accent-text)] bg-[var(--accent-soft)]'
              : ''
          "
        >
          <Sparkles :size="22" class="mt-0.5 shrink-0 text-[var(--accent-text)]" />
          <div class="min-w-0 flex-1 pr-6">
            <p class="text-sm font-semibold text-[var(--text-primary)]">专辑封面氛围光</p>
            <p class="mt-1 text-xs text-[var(--text-secondary)]">
              提取当前播放歌曲封面主色调，呈现整屏柔和渐变光晕。
            </p>
            <div class="mt-2.5 flex items-center gap-2 text-xs text-[var(--text-muted)]">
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
              <span class="truncate">{{ store.music.track?.name || "默认星夜" }}</span>
            </div>
          </div>
          <span
            v-if="draft.ui.theme_mode === 'ambient'"
            class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white"
          >
            <Check :size="14" />
          </span>
        </button>

        <button
          type="button"
          @click="selectThemeMode('auto_day_night')"
          class="surface-group relative flex cursor-pointer items-start gap-3.5 rounded-[22px] p-4 text-left transition-colors active:scale-[0.99]"
          :class="
            draft.ui.theme_mode === 'auto_day_night'
              ? 'border-[var(--accent-text)] bg-[var(--accent-soft)]'
              : ''
          "
        >
          <SunMoon :size="22" class="mt-0.5 shrink-0 text-[var(--accent-text)]" />
          <div class="min-w-0 flex-1 pr-6">
            <p class="text-sm font-semibold text-[var(--text-primary)]">日夜自动切换</p>
            <p class="mt-1 text-xs text-[var(--text-secondary)]">
              白天暖白护眼，夜间自动切入低眩光暗夜主题。
            </p>
          </div>
          <span
            v-if="draft.ui.theme_mode === 'auto_day_night'"
            class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white"
          >
            <Check :size="14" />
          </span>
        </button>
      </div>

      <div v-if="draft.ui.theme_mode === 'auto_day_night'" class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <div class="flex min-h-[56px] items-center justify-between px-4 py-3 text-sm">
          <span class="text-[var(--text-primary)]">日间开始时间（小时）</span>
          <input
            v-model.number="draft.ui.day_start_hour"
            type="number"
            min="0"
            max="23"
            class="surface-field w-20 rounded-xl px-3 py-1.5 text-right text-sm text-[var(--text-primary)] outline-none"
          />
        </div>
        <div class="flex min-h-[56px] items-center justify-between px-4 py-3 text-sm">
          <span class="text-[var(--text-primary)]">夜间开始时间（小时）</span>
          <input
            v-model.number="draft.ui.night_start_hour"
            type="number"
            min="0"
            max="23"
            class="surface-field w-20 rounded-xl px-3 py-1.5 text-right text-sm text-[var(--text-primary)] outline-none"
          />
        </div>
      </div>
    </section>

    <!-- Section 2: Brightness & Auto-Sleep Grouped List -->
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">显示与亮屏</h3>
      <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <div class="px-4 py-3.5">
          <div class="flex justify-between text-sm">
            <span class="font-medium text-[var(--text-primary)]">屏幕亮度</span>
            <span class="tabular-clock font-semibold text-[var(--text-primary)]">{{ draft.screen.brightness }}%</span>
          </div>
          <input
            v-model.number="draft.screen.brightness"
            type="range"
            min="5"
            max="100"
            @pointerdown="onBrightnessPointerDown"
            @pointerup="onBrightnessPointerUp"
            @input="onBrightnessInput"
            @change="onBrightnessCommit"
            @pointercancel="onBrightnessPointerCancel"
            class="mt-2 h-8 w-full cursor-pointer accent-[var(--accent-fill)]"
          />
        </div>

        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <div>
            <p class="text-sm font-medium text-[var(--text-primary)]">走近桌面自动亮屏</p>
            <p class="text-xs text-[var(--text-muted)]">息屏时红外传感器检测到靠近自动点亮</p>
          </div>
          <AppleSwitch v-model="draft.screen.proximity_wake" label="走近桌面自动亮屏" />
        </div>

        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <div>
            <p class="text-sm font-medium text-[var(--text-primary)]">环境光自动调光</p>
            <p class="text-xs text-[var(--text-muted)]">
              根据室内光线平滑调整亮度
              <span v-if="store.systemInfo?.illuminance_raw != null" class="font-mono">
                · 当前 {{ store.systemInfo.illuminance_raw }} lx
              </span>
            </p>
          </div>
          <AppleSwitch v-model="draft.screen.auto_brightness" label="环境光自动调光" />
        </div>

        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <div>
            <p class="text-sm font-medium text-[var(--text-primary)]">无操作自动息屏（秒）</p>
            <p class="text-xs text-[var(--text-muted)]">设为 0 表示常亮不息屏</p>
          </div>
          <input
            v-model.number="draft.screen.auto_sleep_seconds"
            type="number"
            min="0"
            step="30"
            class="surface-field w-24 rounded-xl px-3 py-1.5 text-right text-sm text-[var(--text-primary)] outline-none"
          />
        </div>
      </div>
    </section>

    <!-- Progressive Disclosure: Hardware Sensor Calibration -->
    <details class="surface-group group rounded-[22px] px-4 py-3 text-sm">
      <summary class="flex cursor-pointer list-none items-center justify-between text-xs font-medium text-[var(--text-secondary)]">
        <span>高级传感器参数</span>
        <ChevronRight :size="16" class="transition-transform group-open:rotate-90" />
      </summary>
      <div class="mt-3 flex items-center justify-between border-t border-[var(--separator)] pt-3">
        <div>
          <p class="text-sm text-[var(--text-primary)]">VCNL4200 接近触发阈值</p>
          <p class="text-xs text-[var(--text-muted)]">数值越小越灵敏，默认 35</p>
        </div>
        <input
          v-model.number="draft.screen.proximity_threshold"
          type="number"
          min="5"
          max="5000"
          class="surface-field w-24 rounded-xl px-3 py-1.5 text-right text-sm text-[var(--text-primary)] outline-none"
        />
      </div>
    </details>
  </div>
</template>
