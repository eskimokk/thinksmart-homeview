<script setup lang="ts">
import { computed, onActivated, ref } from "vue";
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
import VinylDisc from "../components/VinylDisc.vue";
import PhotoFrameCanvas from "../components/PhotoFrameCanvas.vue";
import { usePlayerControls } from "../composables/usePlayerControls";
import { useAppStore } from "../stores/app";

const store = useAppStore();
const { progressPct } = usePlayerControls();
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

const showHaPanel = computed(() => store.haEnabled && store.haEntities.length > 0);
const hasTomorrow = computed(() => Boolean(store.weather?.tomorrow));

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
</script>

<template>
  <KeepAlive>
    <PhotoFrameCanvas v-if="store.config.ui.standby_mode === 'photo_frame'" />
  </KeepAlive>
  <section
    v-if="store.config.ui.standby_mode === 'clock'"
    class="flex h-full w-full flex-col overflow-hidden md:flex-row"
  >
    <!-- Main Centered Standby Canvas -->
    <div class="flex min-h-0 min-w-0 flex-1 flex-col justify-between px-4 py-3 sm:px-6 sm:py-5 md:px-10 md:py-6">
      <!-- Top Bar: Silent when healthy; only surface connection warning when offline -->
      <header class="relative flex min-h-[12px] items-center justify-end sm:min-h-[28px]">
        <div
          v-if="!store.wsConnected"
          class="flex items-center gap-1.5 rounded-full border border-[var(--signal-warning-border)] bg-[var(--signal-warning-bg)] px-3.5 py-1.5 text-xs font-medium text-[var(--signal-warning)]"
        >
          <WifiOff :size="14" />
          <span>重连中…</span>
        </div>
      </header>

      <!-- Centered Clock + Interactive Weather Core -->
      <div class="my-auto flex w-full min-w-0 flex-col items-center text-center">
        <div class="flex max-w-full items-baseline justify-center gap-1.5 sm:gap-3">
          <h1 class="tabular-clock text-[64px] font-medium tracking-tight leading-none text-[var(--text-primary)] min-[390px]:text-[82px] sm:text-[124px] md:text-[152px] xl:text-[184px]">
            {{ timeHHMM }}
          </h1>
          <span class="tabular-clock text-lg font-normal text-[var(--text-secondary)] min-[390px]:text-xl sm:text-2xl md:text-3xl">
            {{ timeSec }}
          </span>
        </div>

        <p class="mt-3 text-sm font-normal tracking-wide text-[var(--text-secondary)] sm:mt-5 sm:text-base md:text-lg">
          {{ dateStr }}
        </p>

        <!-- Weather Pill Card (tappable for 2-day forecast) -->
        <div class="mt-4 flex max-w-full flex-col items-center sm:mt-7">
          <button
            type="button"
            @click="hasTomorrow && (showForecast = !showForecast)"
            class="surface-group flex max-w-full flex-wrap items-center justify-center gap-3 rounded-[24px] px-4 py-2.5 text-left transition-transform active:scale-[0.99] sm:gap-5 sm:rounded-[26px] sm:px-7 sm:py-4"
            :class="hasTomorrow ? 'cursor-pointer' : 'cursor-default'"
          >
            <div class="flex items-center gap-2.5 sm:gap-3">
              <CloudSun :size="26" class="shrink-0 text-[var(--accent-text)] sm:h-[30px] sm:w-[30px]" />
              <div>
                <p class="text-xs text-[var(--text-muted)]">{{ store.weather?.city || store.config.weather.city }}</p>
                <p class="text-sm font-semibold text-[var(--text-primary)] sm:text-base">
                  {{ store.weather?.condition || (store.weather?.error ? "暂不可用" : "加载中…") }}
                  <span v-if="store.weather?.stale" class="ml-1 text-xs font-normal text-[var(--text-muted)]">缓存</span>
                </p>
              </div>
            </div>

            <div class="hidden h-9 w-px bg-[var(--separator)] min-[390px]:block" />

            <div class="flex items-baseline gap-2 sm:gap-2.5">
              <span class="tabular-clock text-xl font-semibold text-[var(--text-primary)] sm:text-2xl">
                {{ store.weather?.temp != null ? `${Math.round(store.weather.temp)}°` : "--°" }}
              </span>
              <span
                v-if="store.weather?.temp_min != null && store.weather?.temp_max != null"
                class="tabular-clock text-xs text-[var(--text-secondary)]"
              >
                {{ Math.round(store.weather.temp_min) }}° / {{ Math.round(store.weather.temp_max) }}°
              </span>
            </div>

            <div v-if="store.weather?.humidity != null" class="flex items-center gap-1 text-xs text-[var(--text-secondary)] sm:gap-1.5 sm:text-sm">
              <Droplets :size="16" class="text-[var(--accent-text)]" />
              <span class="tabular-clock">{{ store.weather.humidity }}%</span>
            </div>

            <ChevronDown
              v-if="hasTomorrow"
              :size="18"
              class="text-[var(--text-muted)] transition-transform duration-200"
              :class="showForecast ? 'rotate-180' : ''"
            />
          </button>

          <!-- Compact Tomorrow Forecast Expansion -->
          <div
            v-if="showForecast && store.weather?.tomorrow"
            class="surface-chrome mt-2.5 flex flex-wrap items-center justify-center gap-3 rounded-2xl px-4 py-2 text-xs text-[var(--text-secondary)] sm:gap-4 sm:px-5 sm:py-2.5"
          >
            <span class="font-semibold text-[var(--text-primary)]">明日预报</span>
            <span>{{ store.weather.tomorrow.condition || "—" }}</span>
            <span
              v-if="store.weather.tomorrow.temp_min != null && store.weather.tomorrow.temp_max != null"
              class="tabular-clock font-medium text-[var(--text-primary)]"
            >
              {{ Math.round(store.weather.tomorrow.temp_min) }}° / {{ Math.round(store.weather.tomorrow.temp_max) }}°
            </span>
          </div>
        </div>
      </div>

      <!-- Bottom Floating Now-Playing Pill with Direct Transport & Thin Progress Line -->
      <footer class="flex w-full min-w-0 items-center justify-center pt-2">
        <div
          v-if="store.music.track"
          role="button"
          tabindex="0"
          @click="store.vinylPlayerOpen = true"
          class="surface-chrome relative flex w-full max-w-2xl cursor-pointer items-center gap-2.5 overflow-hidden rounded-[24px] px-3 py-2.5 transition-transform active:scale-[0.99] sm:gap-4 sm:rounded-[28px] sm:px-4 sm:py-3"
        >
          <!-- Thin GPU-composited top progress line -->
          <div class="pointer-events-none absolute inset-x-4 top-0 h-[2px] overflow-hidden rounded-full bg-white/10">
            <div
              class="h-full w-full origin-left bg-[var(--accent-text)]"
              :style="{ transform: `scaleX(${progressPct / 100})` }"
            />
          </div>

          <VinylDisc
            :cover="store.music.track.cover"
            :gradient="store.currentTrackCoverGradient"
            :playing="store.displayPlaying"
            size-class="h-10 w-10 sm:h-12 sm:w-12"
            padding-class="p-1.5 sm:p-2"
          />
          <div class="min-w-0 flex-1">
            <p class="truncate text-xs font-semibold text-[var(--text-primary)] sm:text-sm">{{ store.music.track.name }}</p>
            <p class="truncate text-[12px] text-[var(--text-secondary)] sm:text-xs">
              {{ store.music.track.artists }}
            </p>
          </div>

          <div class="flex shrink-0 items-center gap-0.5 sm:gap-1.5" @click.stop>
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
              :aria-label="store.displayPlaying ? '暂停' : '播放'"
              @click="toggleMusic"
              class="flex h-10 w-10 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white shadow-md active:scale-95 sm:h-12 sm:w-12"
            >
              <LoaderCircle v-if="store.playbackPending && store.pendingTrackId !== null" :size="18" class="animate-spin sm:h-[20px] sm:w-[20px]" />
              <Pause v-else-if="store.displayPlaying" :size="18" class="sm:h-[20px] sm:w-[20px]" />
              <Play v-else :size="18" class="translate-x-0.5 fill-current sm:h-[20px] sm:w-[20px]" />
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
          说 “{{ store.config.voice.wake_word }}” 或点击语音球发起控制
        </div>
      </footer>
    </div>

    <!-- Optional Right Slim Floating Rail: Home Assistant Quick Controls -->
    <aside
      v-if="showHaPanel"
      aria-label="Home Assistant 快捷控制"
      class="surface-chrome z-20 flex shrink-0 items-center gap-2 overflow-x-auto px-3 py-2 md:my-auto md:mr-3.5 md:max-h-[90%] md:w-[88px] md:flex-col md:overflow-x-hidden md:overflow-y-auto md:rounded-[34px] md:px-2 md:py-4"
    >
      <button
        v-for="entity in store.haEntities"
        :key="entity.entity_id"
        type="button"
        :title="`${entity.name} (${entity.state})`"
        @click="store.toggleHaEntity(entity)"
        class="flex h-16 w-[74px] shrink-0 flex-col items-center justify-center gap-1 rounded-[20px] px-1.5 transition-colors active:scale-95 md:h-[70px] md:w-[70px]"
        :class="
          isEntityActive(entity)
            ? 'bg-[var(--accent-soft)] text-[var(--accent-text)]'
            : 'text-[var(--text-secondary)] hover:bg-white/5'
        "
      >
        <component :is="entityIcon(entity.entity_id)" :size="24" />
        <span class="w-full truncate text-center text-[12px] font-medium leading-none">
          {{ entity.name }}
        </span>
      </button>
    </aside>
  </section>
</template>
