<script setup lang="ts">
import { computed, onUnmounted, watch } from "vue";
import { Check, ChevronRight, Sparkles, SunMoon } from "lucide-vue-next";
import { apiPost, requireOperationSuccess, type OperationResult, type AppConfig } from "../../api/client";
import AppleSwitch from "../AppleSwitch.vue";
import { useAppStore } from "../../stores/app";

const props = defineProps<{ draft: AppConfig }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();

const hourOptions = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, "0"));
const minuteOptions = Array.from({ length: 60 }, (_, i) => String(i).padStart(2, "0"));

function splitHhmm(raw: string | undefined, fallback: string): [string, string] {
  const parts = (raw || fallback).trim().split(":");
  const hRaw = (parts[0] || "").padStart(2, "0");
  const mRaw = (parts[1] || "").padStart(2, "0");
  const h = hourOptions.includes(hRaw) ? hRaw : fallback.slice(0, 2);
  const m = minuteOptions.includes(mRaw) ? mRaw : fallback.slice(3, 5);
  return [h, m];
}

const scheduleOnParts = computed(() => splitHhmm(props.draft.screen.schedule_on_time, "07:30"));
const scheduleOffParts = computed(() => splitHhmm(props.draft.screen.schedule_off_time, "23:00"));
const scheduleSameTime = computed(
  () =>
    props.draft.screen.schedule_enabled &&
    `${scheduleOnParts.value[0]}:${scheduleOnParts.value[1]}` ===
      `${scheduleOffParts.value[0]}:${scheduleOffParts.value[1]}`,
);

function updateSchedulePart(
  field: "schedule_on_time" | "schedule_off_time",
  part: "hour" | "minute",
  value: string,
) {
  const fallback = field === "schedule_on_time" ? "07:30" : "23:00";
  const [h, m] = splitHhmm(props.draft.screen[field], fallback);
  props.draft.screen[field] = part === "hour" ? `${value}:${m}` : `${h}:${value}`;
}

let isDraggingBrightness = false;
let hadPreviewInGesture = false;
let brightnessInFlight = false;
let pendingPreviewPercent: number | null = null;
let pendingCommitPercent: number | null = null;
let inFlightCommitPercent: number | null = null;
let restoreAfterInFlightCommit = false;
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
          if (
            restoreAfterInFlightCommit &&
            !isDraggingBrightness &&
            pendingCommitPercent === null &&
            pendingPreviewPercent === null &&
            !unmounted
          ) {
            restoreAfterInFlightCommit = false;
            props.draft.screen.brightness = req.percent;
          }
          if (!store.wsConnected && !unmounted) {
            await store.refreshConfig();
          }
        }
      } catch (err) {
        if (!req.preview) {
          restoreAfterInFlightCommit = false;
        }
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
  restoreAfterInFlightCommit = false;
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
  restoreAfterInFlightCommit = false;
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

  if (pendingCommitPercent !== null) {
    if (shouldRestorePreview) {
      props.draft.screen.brightness = pendingCommitPercent;
    }
    void drainBrightnessQueue();
    return;
  }

  if (inFlightCommitPercent !== null) {
    // Wait for the in-flight commit outcome instead of eagerly previewing an unconfirmed value.
    if (shouldRestorePreview) {
      restoreAfterInFlightCommit = true;
    }
    return;
  }

  if (shouldRestorePreview) {
    const confirmedTarget = lastConfirmedCommitPercent ?? store.config.screen.brightness;
    props.draft.screen.brightness = confirmedTarget;
    pendingPreviewPercent = confirmedTarget;
    void drainBrightnessQueue();
  }
}

onUnmounted(() => {
  unmounted = true;
  restoreAfterInFlightCommit = false;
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
            <p class="text-sm font-medium text-[var(--text-primary)]">定时开关屏</p>
            <p class="text-xs text-[var(--text-muted)]">
              <template v-if="draft.screen.schedule_enabled">
                每天 {{ scheduleOnParts[0] }}:{{ scheduleOnParts[1] }} 亮屏、{{ scheduleOffParts[0] }}:{{ scheduleOffParts[1] }} 息屏（仅到点触发，不抢手动开关，开机不强制黑屏）
              </template>
              <template v-else>
                按设定时间自动亮屏与息屏；开启后关闭无操作自动息屏
              </template>
            </p>
          </div>
          <AppleSwitch v-model="draft.screen.schedule_enabled" label="定时开关屏" />
        </div>

        <template v-if="draft.screen.schedule_enabled">
          <div class="flex min-h-[58px] flex-wrap items-center justify-between gap-3 px-4 py-3">
            <span class="text-sm font-medium text-[var(--text-primary)]">定时亮屏时间</span>
            <div class="flex items-center gap-1.5">
              <select
                aria-label="定时亮屏小时"
                :value="scheduleOnParts[0]"
                @change="updateSchedulePart('schedule_on_time', 'hour', ($event.target as HTMLSelectElement).value)"
                class="surface-field tabular-clock h-11 rounded-xl px-3 text-sm font-medium outline-none"
              >
                <option v-for="h in hourOptions" :key="h" :value="h">{{ h }} 时</option>
              </select>
              <span class="text-sm font-semibold text-[var(--text-muted)]">:</span>
              <select
                aria-label="定时亮屏分钟"
                :value="scheduleOnParts[1]"
                @change="updateSchedulePart('schedule_on_time', 'minute', ($event.target as HTMLSelectElement).value)"
                class="surface-field tabular-clock h-11 rounded-xl px-3 text-sm font-medium outline-none"
              >
                <option v-for="m in minuteOptions" :key="m" :value="m">{{ m }} 分</option>
              </select>
            </div>
          </div>

          <div class="flex min-h-[58px] flex-wrap items-center justify-between gap-3 px-4 py-3">
            <span class="text-sm font-medium text-[var(--text-primary)]">定时息屏时间</span>
            <div class="flex items-center gap-1.5">
              <select
                aria-label="定时息屏小时"
                :value="scheduleOffParts[0]"
                @change="updateSchedulePart('schedule_off_time', 'hour', ($event.target as HTMLSelectElement).value)"
                class="surface-field tabular-clock h-11 rounded-xl px-3 text-sm font-medium outline-none"
              >
                <option v-for="h in hourOptions" :key="h" :value="h">{{ h }} 时</option>
              </select>
              <span class="text-sm font-semibold text-[var(--text-muted)]">:</span>
              <select
                aria-label="定时息屏分钟"
                :value="scheduleOffParts[1]"
                @change="updateSchedulePart('schedule_off_time', 'minute', ($event.target as HTMLSelectElement).value)"
                class="surface-field tabular-clock h-11 rounded-xl px-3 text-sm font-medium outline-none"
              >
                <option v-for="m in minuteOptions" :key="m" :value="m">{{ m }} 分</option>
              </select>
            </div>
          </div>

          <div
            v-if="scheduleSameTime"
            class="px-4 py-2.5 text-xs font-medium text-[var(--signal-warning)]"
          >
            亮屏与息屏时间不能相同，请设置不同时间后再保存。
          </div>
        </template>

        <div
          class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3 transition-opacity"
          :class="draft.screen.schedule_enabled && !scheduleSameTime ? 'opacity-50' : ''"
        >
          <div>
            <p class="text-sm font-medium text-[var(--text-primary)]">无操作自动息屏（秒）</p>
            <p class="text-xs text-[var(--text-muted)]">
              {{
                draft.screen.schedule_enabled && !scheduleSameTime
                  ? "已开启定时开关屏，不会无操作自动息屏，仅到定时点息屏"
                  : "设为 0 表示常亮不息屏"
              }}
            </p>
          </div>
          <input
            v-model.number="draft.screen.auto_sleep_seconds"
            type="number"
            min="0"
            step="30"
            :disabled="draft.screen.schedule_enabled && !scheduleSameTime"
            class="surface-field w-24 rounded-xl px-3 py-1.5 text-right text-sm text-[var(--text-primary)] outline-none disabled:cursor-not-allowed"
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
