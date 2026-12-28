<script setup lang="ts">
import { computed, onActivated, ref } from "vue";
import {
  Blinds,
  ChevronDown,
  Clock,
  CloudSun,
  Droplets,
  Fan,
  Image,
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
    <div class="flex min-h-0 min-w-0 flex-1 flex-col justify-between px-6 py-5 md:px-10 md:py-7">
      <!-- Top Bar: Explicit Standby Mode Segmented Control + Offline-Only Alert -->
      <header class="relative flex min-h-[42px] items-center justify-center">
        <div
          class="segmented-track inline-flex items-center rounded-full p-1"
          role="tablist"
          aria-label="待机模式切换"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="true"
            class="segmented-pill-active flex h-9 items-center gap-1.5 rounded-full px-4 text-xs font-semibold"
          >
            <Clock :size="15" />
            <span>时钟</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="false"
            @click="store.setStandbyMode('photo_frame')"
            class="flex h-9 items-center gap-1.5 rounded-full px-4 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
          >
            <Image :size="15" />
            <span>相框</span>
          </button>
        </div>

        <!-- Silent when healthy; only surface connection warning when offline -->
        <div
          v-if="!store.wsConnected"
          class="surface-chrome absolute right-0 flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-xs font-medium text-amber-400"
        >
          <WifiOff :size="14" />
          <span>重连中…</span>
        </div>
      </header>

      <!-- Centered Clock + Interactive Weather Core -->
      <div class="my-auto flex w-full flex-col items-center text-center">
        <div class="flex items-baseline gap-3">
          <h1 class="tabular-clock text-[154px] font-medium tracking-tight leading-none text-[var(--text-primary)] xl:text-[184px]">
            {{ timeHHMM }}
          </h1>
          <span class="tabular-clock text-3xl font-normal text-[var(--text-secondary)]">
            {{ timeSec }}
          </span>
        </div>

        <p class="mt-6 text-base font-normal tracking-wide text-[var(--text-secondary)] md:text-lg">
          {{ dateStr }}
        </p>

        <!-- Weather Pill Card (tappable for 2-day forecast) -->
        <div class="mt-7 flex flex-col items-center">
          <button
            type="button"
            @click="hasTomorrow && (showForecast = !showForecast)"
            class="surface-group flex flex-wrap items-center justify-center gap-5 rounded-[26px] px-7 py-4 text-left transition-transform active:scale-[0.99]"
            :class="hasTomorrow ? 'cursor-pointer' : 'cursor-default'"
          >
            <div class="flex items-center gap-3">
              <CloudSun :size="30" class="text-[var(--accent-text)]" />
              <div>
                <p class="text-xs text-[var(--text-muted)]">{{ store.weather?.city || store.config.weather.city }}</p>
                <p class="text-base font-semibold text-[var(--text-primary)]">
                  {{ store.weather?.condition || (store.weather?.error ? "暂不可用" : "加载中…") }}
                  <span v-if="store.weather?.stale" class="ml-1 text-xs font-normal text-[var(--text-muted)]">缓存</span>
                </p>
              </div>
            </div>

            <div class="h-9 w-px bg-[var(--separator)]" />

            <div class="flex items-baseline gap-2.5">
              <span class="tabular-clock text-2xl font-semibold text-[var(--text-primary)]">
                {{ store.weather?.temp != null ? `${Math.round(store.weather.temp)}°` : "--°" }}
              </span>
              <span
                v-if="store.weather?.temp_min != null && store.weather?.temp_max != null"
                class="tabular-clock text-xs text-[var(--text-secondary)]"
              >
                {{ Math.round(store.weather.temp_min) }}° / {{ Math.round(store.weather.temp_max) }}°
              </span>
            </div>

            <div v-if="store.weather?.humidity != null" class="flex items-center gap-1.5 text-sm text-[var(--text-secondary)]">
              <Droplets :size="17" class="text-[var(--accent-text)]" />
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
            class="surface-chrome mt-2.5 flex items-center gap-4 rounded-2xl px-5 py-2.5 text-xs text-[var(--text-secondary)]"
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
      <footer class="flex items-center justify-center">
        <div
          v-if="store.music.track"
          role="button"
          tabindex="0"
          @click="store.vinylPlayerOpen = true"
          class="surface-chrome relative flex w-full max-w-2xl cursor-pointer items-center gap-4 overflow-hidden rounded-[28px] px-4 py-3 transition-transform active:scale-[0.99]"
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
          />
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-semibold text-[var(--text-primary)]">{{ store.music.track.name }}</p>
            <p class="truncate text-xs text-[var(--text-secondary)]">
              {{ store.music.track.artists }}
            </p>
          </div>

          <div class="flex shrink-0 items-center gap-1.5" @click.stop>
            <button
              type="button"
              aria-label="上一首"
              :disabled="store.playbackPending"
              @click="stepPrev"
              class="flex h-11 w-11 items-center justify-center rounded-full text-[var(--text-primary)] hover:bg-white/10 active:scale-95 disabled:opacity-50"
            >
              <LoaderCircle v-if="store.steppingDirection === 'prev'" :size="18" class="animate-spin" />
              <SkipBack v-else :size="20" class="fill-current" />
            </button>
            <button
              type="button"
              :aria-label="store.displayPlaying ? '暂停' : '播放'"
              @click="toggleMusic"
              class="flex h-12 w-12 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white shadow-md active:scale-95"
            >
              <LoaderCircle v-if="store.playbackPending && store.pendingTrackId !== null" :size="20" class="animate-spin" />
              <Pause v-else-if="store.displayPlaying" :size="20" />
              <Play v-else :size="20" class="translate-x-0.5 fill-current" />
            </button>
            <button
              type="button"
              aria-label="下一首"
              :disabled="store.playbackPending"
              @click="stepNext"
              class="flex h-11 w-11 items-center justify-center rounded-full text-[var(--text-primary)] hover:bg-white/10 active:scale-95 disabled:opacity-50"
            >
              <LoaderCircle v-if="store.steppingDirection === 'next'" :size="18" class="animate-spin" />
              <SkipForward v-else :size="20" class="fill-current" />
            </button>
          </div>
        </div>
        <div v-else class="text-xs text-[var(--text-muted)]">
          说 “{{ store.config.voice.wake_word }}” 或点击左侧语音球发起控制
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
