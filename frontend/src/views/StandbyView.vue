<script setup lang="ts">
import { computed, onActivated } from "vue";
import {
  Blinds,
  CloudSun,
  Droplets,
  Fan,
  Lightbulb,
  Pause,
  Play,
  Power,
  Thermometer,
} from "lucide-vue-next";
import type { HaEntity } from "../api/client";
import VinylDisc from "../components/VinylDisc.vue";
import PhotoFrameCanvas from "../components/PhotoFrameCanvas.vue";
import { useAppStore } from "../stores/app";

const store = useAppStore();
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

const timeSec = computed(() => clockNow.value ? String(clockNow.value.getSeconds()).padStart(2, "0") : "");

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

onActivated(() => {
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
    <div class="flex min-h-0 min-w-0 flex-1 flex-col justify-between p-6 md:p-10">
      <!-- Top subtle status bar -->
      <header class="flex items-center justify-end text-xs text-[var(--text-secondary)]">
        <div class="flex items-center gap-2">
          <span
            class="h-2 w-2 rounded-full"
            :class="store.wsConnected ? 'bg-emerald-400' : 'bg-amber-400'"
          />
          <span class="text-[var(--text-muted)]">{{ store.wsConnected ? "已连接" : "重连中" }}</span>
        </div>
      </header>

      <!-- Centered Clock + Weather Core -->
      <div class="my-auto flex w-full flex-col items-center text-center">
        <div class="flex items-baseline gap-3">
          <h1 class="tabular-clock text-[152px] font-light tracking-tight leading-none text-[var(--text-primary)] xl:text-[184px]">
            {{ timeHHMM }}
          </h1>
          <span class="tabular-clock text-3xl font-light text-[var(--text-muted)]">
            {{ timeSec }}
          </span>
        </div>

        <p class="mt-7 text-base font-normal tracking-wide text-[var(--text-secondary)] md:text-lg">
          {{ dateStr }}
        </p>

        <!-- Weather Pill Card -->
        <div class="glass-card mt-8 flex flex-wrap items-center justify-center gap-6 rounded-3xl px-7 py-5">
          <div class="flex items-center gap-3.5">
            <CloudSun :size="34" class="text-[var(--accent)]" />
            <div class="text-left">
              <p class="text-xs text-[var(--text-muted)]">{{ store.weather?.city || store.config.weather.city }}</p>
              <p class="text-base font-medium text-[var(--text-primary)]">
                {{ store.weather?.condition || (store.weather?.error ? "暂不可用" : "加载中…") }}
                <span v-if="store.weather?.stale" class="ml-1 text-xs text-[var(--text-muted)]">缓存</span>
              </p>
            </div>
          </div>

          <div class="h-10 w-px bg-[var(--border-subtle)]" />

          <div class="flex items-center gap-2.5 text-left">
            <Thermometer :size="20" class="text-[var(--text-muted)]" />
            <span class="tabular-clock text-2xl font-semibold text-[var(--text-primary)]">
              {{ store.weather?.temp != null ? `${Math.round(store.weather.temp)}°` : "--°" }}
            </span>
            <span
              v-if="store.weather?.temp_min != null && store.weather?.temp_max != null"
              class="tabular-clock text-xs text-[var(--text-muted)]"
            >
              {{ Math.round(store.weather.temp_min) }}° / {{ Math.round(store.weather.temp_max) }}°
            </span>
          </div>

          <div v-if="store.weather?.humidity != null" class="flex items-center gap-2 text-sm text-[var(--text-secondary)]">
            <Droplets :size="18" class="text-[var(--accent)]" />
            <span class="tabular-clock">{{ store.weather.humidity }}%</span>
          </div>
        </div>
      </div>

      <!-- Bottom Now-Playing Mini Bar -->
      <footer class="flex items-center justify-center">
        <div
          v-if="store.music.track"
          role="button"
          tabindex="0"
          @click="store.vinylPlayerOpen = true"
          class="glass-card-strong flex w-full max-w-2xl cursor-pointer items-center gap-4 rounded-3xl px-5 py-3.5 transition-transform active:scale-[0.99]"
        >
          <VinylDisc
            :cover="store.music.track.cover"
            :gradient="store.currentTrackCoverGradient"
            :playing="store.music.is_playing"
          />
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-semibold text-[var(--text-primary)]">{{ store.music.track.name }}</p>
            <p class="truncate text-xs text-[var(--text-secondary)]">
              {{ store.music.track.artists }} · 点击展开黑胶歌词页
            </p>
          </div>
          <button
            type="button"
            @click="toggleMusic"
            class="flex h-12 w-12 items-center justify-center rounded-full bg-[#fc3d49] text-white shadow-sm"
          >
            <Pause v-if="store.displayPlaying" :size="20" />
            <Play v-else :size="20" class="translate-x-0.5 fill-current" />
          </button>
        </div>
        <div v-else class="text-xs text-[var(--text-muted)]">
          说 “{{ store.config.voice.wake_word }}” 或点击左侧麦克风发起控制
        </div>
      </footer>
    </div>

    <!-- Optional Right Slim Rail: Home Assistant Quick Controls (mirrors NavRail) -->
    <aside
      v-if="showHaPanel"
      aria-label="Home Assistant 快捷控制"
      class="glass-card z-20 flex shrink-0 items-center gap-2.5 overflow-x-auto px-3 py-2.5 md:h-full md:w-[112px] md:flex-col md:overflow-x-hidden md:overflow-y-auto md:px-0 md:py-6"
    >
      <div class="flex items-center gap-2.5 md:my-auto md:flex-col md:gap-3.5">
        <button
          v-for="entity in store.haEntities"
          :key="entity.entity_id"
          type="button"
          :title="`${entity.name} (${entity.state})`"
          @click="store.toggleHaEntity(entity)"
          class="flex h-16 w-[84px] shrink-0 flex-col items-center justify-center gap-1.5 rounded-2xl px-1.5 transition-colors active:scale-95 md:h-[82px] md:w-[84px]"
          :class="
            isEntityActive(entity)
              ? 'glass-card-strong text-[var(--accent)]'
              : 'text-[var(--text-secondary)] hover:bg-white/5'
          "
        >
          <component :is="entityIcon(entity.entity_id)" :size="26" />
          <span class="w-full truncate text-center text-[13px] font-medium leading-none">
            {{ entity.name }}
          </span>
        </button>
      </div>
    </aside>
  </section>
</template>
