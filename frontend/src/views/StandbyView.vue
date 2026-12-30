<script setup lang="ts">
import { computed, onActivated, ref, watch } from "vue";
import {
  Blinds,
  ChevronDown,
  CloudSun,
  Droplets,
  Fan,
  Lightbulb,
  LoaderCircle,
  Pause,
  Play,
  Power,
  SkipBack,
  SkipForward,
  Thermometer,
  WifiOff,
} from "lucide-vue-next";
import type { HaEntity } from "../api/client";
import HalftoneGlow from "../components/HalftoneGlow.vue";
import VinylDisc from "../components/VinylDisc.vue";
import PhotoFrameCanvas from "../components/PhotoFrameCanvas.vue";
import { useAppStore } from "../stores/app";
import { deriveStandbyVoiceHint } from "../utils/voiceStatusSync";

const store = useAppStore();
const showForecast = ref(false);

const clockNow = computed(() =>
  store.activeTab === "standby" && store.screenOn ? store.now : null,
);

const timeHHMM = computed(() => {
  const now = clockNow.value;
  if (!now) return "";
  const h = String(now.getHours()).padStart(2, "0");
  const m = String(now.getMinutes()).padStart(2, "0");
  return `${h}:${m}`;
});

const timeSec = computed(() => (clockNow.value ? String(clockNow.value.getSeconds()).padStart(2, "0") : ""));

const dayKey = computed(() => {
  const d = clockNow.value;
  if (!d) return "";
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
});

const dateStr = computed(() => {
  if (!dayKey.value) return "";
  const [y, m, day] = dayKey.value.split("-").map(Number);
  const d = new Date(y, m, day);
  const datePart = `${y}年${m + 1}月${day}日`;
  const weekday = d.toLocaleDateString("zh-CN", { weekday: "long" });
  return `${datePart} ${weekday}`;
});

const standbyVoiceHint = computed(() =>
  deriveStandbyVoiceHint(store.voiceStatus, store.config.voice),
);
const showHaPanel = computed(() => store.haEnabled && store.haEntities.length > 0);
const hasTomorrow = computed(() => Boolean(store.weather?.tomorrow));
const halftoneTone = computed<"light" | "day">(() => (store.resolvedTheme === "day" ? "day" : "light"));

function entityIcon(entityId: string) {
  const domain = entityId.split(".")[0];
  if (domain === "light") return Lightbulb;
  if (domain === "climate") return Thermometer;
  if (domain === "fan") return Fan;
  if (domain === "cover") return Blinds;
  return Power;
}

function isEntityActive(entity: HaEntity): boolean {
  return ["on", "open", "opening", "heat", "cool", "auto", "playing"].includes(
    (entity.state || "").toLowerCase(),
  );
}

async function toggleMusic(event: Event) {
  event.stopPropagation();
  await store.togglePlayPause();
}

function stepPrev(event: Event) {
  event.stopPropagation();
  void store.prevTrack();
}

function stepNext(event: Event) {
  event.stopPropagation();
  void store.nextTrack();
}

onActivated(() => {
  showForecast.value = false;
  if (!store.weather || store.weather.error || store.weather.stale || store.weather.temp == null) {
    void store.refreshWeather();
  }
});

watch(
  () => store.screenOn,
  (on) => {
    if (!on) showForecast.value = false;
  },
);
</script>

<template>
  <PhotoFrameCanvas v-if="store.config.ui.standby_mode === 'photo_frame'" />
  <section
    v-if="store.config.ui.standby_mode === 'clock'"
    class="flex h-full w-full flex-col overflow-hidden md:flex-row"
  >
    <!-- Main Centered Standby Canvas (Container-Query Scaled for 320px Phones, 768px+HA Tablets, Short Landscape & 1280x800) -->
    <div
      style="container-type: size"
      class="standby-stage flex min-h-0 min-w-0 flex-1 flex-col justify-between px-4 py-4 sm:px-7 sm:py-6 md:px-11 md:py-7"
    >
      <!-- Top Bar: Silent when healthy; only surface connection warning when offline -->
      <header class="standby-header relative flex min-h-[12px] items-center justify-end sm:min-h-[24px]">
        <div
          v-if="!store.wsConnected"
          class="flex items-center gap-1.5 rounded-full border border-[var(--signal-warning-border)] bg-[var(--signal-warning-bg)] px-3 py-1 text-xs font-medium text-[var(--signal-warning)]"
        >
          <WifiOff :size="13" />
          <span>重连中…</span>
        </div>
      </header>

      <!-- Centerpiece: Compact 2-Line Weather Crown -> Giant Clock -> 1-Line Date -->
      <div class="standby-center my-auto flex w-full min-w-0 flex-col items-center justify-center pb-5 text-center sm:pb-8 md:pb-10">
        <!-- Top: Background-Removed 2-Line Centered Weather (Tap for Tomorrow Popover) -->
        <div class="relative z-20 flex max-w-full flex-col items-center">
          <div
            v-if="showForecast"
            data-ghost-click-guard
            class="fixed inset-0 z-10"
            @click="showForecast = false"
          />
          <button
            type="button"
            :aria-expanded="hasTomorrow ? showForecast : undefined"
            @click="hasTomorrow && (showForecast = !showForecast)"
            class="relative z-20 -my-1 flex min-h-[44px] flex-col items-center rounded-2xl px-3 py-1.5 text-center transition-colors active:scale-[0.98]"
            :class="hasTomorrow ? 'cursor-pointer hover:bg-white/6' : 'cursor-default'"
          >
            <div class="flex items-center justify-center gap-1.5 leading-tight sm:gap-2">
              <CloudSun :size="20" class="shrink-0 text-[var(--accent-text)] sm:h-[22px] sm:w-[22px]" />
              <span class="text-sm font-medium text-[var(--text-secondary)] sm:text-base md:text-lg">
                {{ store.weather?.city || store.config.weather.city }}
              </span>
              <span class="tabular-clock text-base font-semibold leading-none text-[var(--text-primary)] sm:text-lg md:text-xl">
                {{ store.weather?.temp != null ? `${Math.round(store.weather.temp)}°` : "--°" }}
              </span>
              <span class="text-sm font-medium text-[var(--text-primary)]/92 sm:text-base md:text-lg">
                {{ store.weather?.condition || (store.weather?.error ? "暂不可用" : "加载中…") }}
              </span>
              <ChevronDown
                v-if="hasTomorrow"
                :size="16"
                class="shrink-0 text-[var(--text-muted)] transition-transform duration-200"
                :class="showForecast ? 'rotate-180' : ''"
              />
            </div>

            <div class="mt-1 flex items-center justify-center gap-2 text-xs leading-tight text-[var(--text-secondary)] sm:text-sm">
              <span
                v-if="store.weather?.temp_min != null && store.weather?.temp_max != null"
                class="tabular-clock"
              >
                {{ Math.round(store.weather.temp_min) }}° / {{ Math.round(store.weather.temp_max) }}°
              </span>
              <span
                v-if="store.weather?.temp_min != null && store.weather?.temp_max != null && store.weather?.humidity != null"
                aria-hidden="true"
                class="text-[var(--text-muted)]"
              >
                ·
              </span>
              <span v-if="store.weather?.humidity != null" class="inline-flex items-center gap-1 tabular-clock">
                <Droplets :size="13" class="text-[var(--accent-text)]" />
                <span>{{ store.weather.humidity }}%</span>
              </span>
              <span v-if="store.weather?.stale" class="text-[var(--text-muted)]">缓存</span>
            </div>
          </button>

          <!-- Transient Tomorrow Forecast Popover (zero layout shift on clock) -->
          <div
            v-if="showForecast && store.weather?.tomorrow"
            class="surface-chrome absolute top-full left-1/2 z-30 mt-2 flex min-w-[216px] -translate-x-1/2 items-center justify-between gap-4 rounded-2xl px-4 py-3 text-left text-xs text-[var(--text-secondary)]"
            @click.stop
          >
            <div>
              <p class="font-semibold text-[var(--text-primary)]">明日预报</p>
              <p class="mt-0.5">{{ store.weather.tomorrow.condition || "—" }}</p>
            </div>
            <span
              v-if="store.weather.tomorrow.temp_min != null && store.weather.tomorrow.temp_max != null"
              class="tabular-clock shrink-0 text-sm font-semibold text-[var(--text-primary)]"
            >
              {{ Math.round(store.weather.tomorrow.temp_min) }}° / {{ Math.round(store.weather.tomorrow.temp_max) }}°
            </span>
          </div>
        </div>

        <!-- Center: Giant Unobstructed Sculpted Clock (scales to actual center content-box width & height; exact 248px at 1280x800) -->
        <div class="standby-clock-row mt-3.5 flex max-w-full items-baseline justify-center gap-2 sm:mt-4 sm:gap-4">
          <h1
            class="tabular-clock font-medium tracking-tight leading-[0.92] text-[var(--text-primary)]"
            style="font-size: clamp(64px, min(25.2cqi, 34cqh), 248px)"
          >
            {{ timeHHMM }}
          </h1>
          <span
            class="tabular-clock font-normal text-[var(--text-secondary)]"
            style="font-size: clamp(18px, min(5.3cqi, 7.1cqh), 52px)"
          >
            {{ timeSec }}
          </span>
        </div>

        <!-- Bottom: Clean 1-Line Date & Weekday -->
        <p class="standby-date mt-6 text-sm font-normal tracking-wide text-[var(--text-secondary)] sm:mt-8 md:mt-9 sm:text-base md:text-lg">
          {{ dateStr }}
        </p>
      </div>

      <!-- Bottom Floating Optical Liquid Glass Now-Playing Pill -->
      <footer class="standby-footer flex w-full min-w-0 items-center justify-center pt-2">
        <div
          v-if="store.music.track"
          role="button"
          tabindex="0"
          @click="store.vinylPlayerOpen = true"
          class="liquid-capsule relative flex w-full max-w-2xl cursor-pointer items-center gap-2.5 overflow-hidden rounded-[28px] px-3.5 py-2.5 transition-transform active:scale-[0.99] sm:gap-4 sm:rounded-full sm:px-5 sm:py-3"
        >
          <div class="liquid-capsule-chrome" aria-hidden="true">
            <span class="liquid-capsule-specular" />
            <span class="liquid-capsule-bottom-rim" />
          </div>

          <VinylDisc
            :cover="store.music.track.cover"
            :gradient="store.currentTrackCoverGradient"
            :playing="store.displayPlaying"
            size-class="relative z-10 h-10 w-10 sm:h-12 sm:w-12"
            padding-class="p-1.5 sm:p-2"
          />
          <div class="relative z-10 min-w-0 flex-1">
            <p class="truncate text-xs font-semibold text-[var(--text-primary)] sm:text-sm">{{ store.music.track.name }}</p>
            <p class="truncate text-[12px] text-[var(--text-secondary)] sm:text-xs">
              {{ store.music.track.artists }}
            </p>
          </div>

          <div class="relative z-10 flex shrink-0 items-center gap-0.5 sm:gap-1.5" @click.stop>
            <button
              type="button"
              aria-label="上一首"
              :disabled="store.playbackPending"
              @click="stepPrev"
              class="flex h-9 w-9 items-center justify-center rounded-full text-[var(--text-primary)] hover:bg-white/10 active:scale-95 disabled:opacity-50 sm:h-11 sm:w-11"
            >
              <LoaderCircle v-if="store.steppingDirection === 'prev'" :size="16" class="animate-spin sm:h-[18px] sm:w-[18px]" />
              <SkipBack v-else :size="18" class="fill-current sm:h-[20px] sm:w-[20px]" />
            </button>
            <button
              type="button"
              :aria-label="store.canCancelPlayback ? '取消加载' : store.displayPlaying ? '暂停' : '播放'"
              @click="toggleMusic"
              class="liquid-play-btn relative flex h-10 w-10 items-center justify-center rounded-full active:scale-95 sm:h-12 sm:w-12"
            >
              <HalftoneGlow v-if="store.displayPlaying" :size="78" :tone="halftoneTone" />
              <LoaderCircle v-if="store.canCancelPlayback" :size="18" class="relative z-10 animate-spin sm:h-[20px] sm:w-[20px]" />
              <Pause v-else-if="store.displayPlaying" :size="18" class="relative z-10 sm:h-[20px] sm:w-[20px]" />
              <Play v-else :size="18" class="relative z-10 translate-x-0.5 fill-current sm:h-[20px] sm:w-[20px]" />
            </button>
            <button
              type="button"
              aria-label="下一首"
              :disabled="store.playbackPending"
              @click="stepNext"
              class="flex h-9 w-9 items-center justify-center rounded-full text-[var(--text-primary)] hover:bg-white/10 active:scale-95 disabled:opacity-50 sm:h-11 sm:w-11"
            >
              <LoaderCircle v-if="store.steppingDirection === 'next'" :size="16" class="animate-spin sm:h-[18px] sm:w-[18px]" />
              <SkipForward v-else :size="18" class="fill-current sm:h-[20px] sm:w-[20px]" />
            </button>
          </div>
        </div>
        <div v-else class="truncate text-xs text-[var(--text-muted)]">
          {{ standbyVoiceHint }}
        </div>
      </footer>
    </div>

    <!-- Optional Right Slim Floating Optical Liquid Glass Rail: Home Assistant Quick Controls -->
    <aside
      v-if="showHaPanel"
      aria-label="Home Assistant 快捷控制"
      class="liquid-capsule relative z-20 flex shrink-0 items-center gap-2 overflow-x-auto px-3 py-2 md:my-auto md:mr-3.5 md:max-h-[90%] md:w-[88px] md:-translate-y-4 md:flex-col md:overflow-x-hidden md:overflow-y-auto md:rounded-[38px] md:px-2 md:py-4"
    >
      <div class="liquid-capsule-chrome" aria-hidden="true">
        <span class="liquid-capsule-specular" />
        <span class="liquid-capsule-bottom-rim" />
        <span class="liquid-capsule-left-rim hidden md:block" />
      </div>
      <button
        v-for="entity in store.haEntities"
        :key="entity.entity_id"
        type="button"
        :title="`${entity.name} (${entity.state})`"
        @click="store.toggleHaEntity(entity)"
        class="relative z-10 flex h-16 w-[74px] shrink-0 flex-col items-center justify-center gap-1 overflow-hidden rounded-[22px] px-1.5 transition-colors active:scale-95 md:h-[70px] md:w-[70px]"
        :class="
          isEntityActive(entity)
            ? 'liquid-nav-active'
            : 'text-[var(--text-secondary)] hover:bg-white/6'
        "
      >
        <HalftoneGlow v-if="isEntityActive(entity)" :size="82" :tone="halftoneTone" />
        <component :is="entityIcon(entity.entity_id)" :size="24" class="relative z-10" />
        <span class="relative z-10 w-full truncate text-center text-[12px] font-medium leading-none">
          {{ entity.name }}
        </span>
      </button>
    </aside>
  </section>
</template>

<style scoped>
@media (max-height: 520px) {
  .standby-stage {
    padding-top: 10px;
    padding-bottom: 10px;
  }
  .standby-header {
    min-height: 0;
  }
  .standby-center {
    padding-bottom: 6px;
  }
  .standby-clock-row {
    margin-top: 6px;
  }
  .standby-date {
    margin-top: 8px;
  }
  .standby-footer {
    padding-top: 4px;
  }
}
</style>
