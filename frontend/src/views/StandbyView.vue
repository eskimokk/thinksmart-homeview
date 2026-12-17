<script setup lang="ts">
import { computed } from "vue";
import {
  CloudSun,
  Droplets,
  Home,
  Pause,
  Play,
  Power,
  Sparkles,
  SunMoon,
  Thermometer,
} from "lucide-vue-next";
import { useAppStore } from "../stores/app";

const store = useAppStore();

const timeHHMM = computed(() => {
  const h = String(store.now.getHours()).padStart(2, "0");
  const m = String(store.now.getMinutes()).padStart(2, "0");
  return `${h}:${m}`;
});

const timeSec = computed(() => String(store.now.getSeconds()).padStart(2, "0"));

const dateStr = computed(() => {
  const d = store.now;
  const datePart = `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`;
  const weekday = d.toLocaleDateString("zh-CN", { weekday: "long" });
  return `${datePart} ${weekday}`;
});

const themeLabel = computed(() => {
  if (store.config.ui.theme_mode === "ambient") return "专辑氛围光";
  return store.resolvedTheme === "day" ? "日夜自动 · 日间" : "日夜自动 · 夜间";
});

const showHaPanel = computed(() => store.haEnabled && store.haEntities.length > 0);

async function toggleMusic(event: Event) {
  event.stopPropagation();
  await store.togglePlayPause();
}
</script>

<template>
  <section class="flex h-full w-full flex-col justify-between p-6 md:p-10">
    <!-- Top subtle status bar -->
    <header class="flex items-center justify-between text-xs text-[var(--text-secondary)]">
      <div class="flex items-center gap-3">
        <span class="inline-flex items-center gap-1.5 rounded-full glass-card px-3 py-1">
          <Sparkles v-if="store.config.ui.theme_mode === 'ambient'" :size="13" class="text-[var(--accent)]" />
          <SunMoon v-else :size="13" class="text-[var(--accent)]" />
          <span>{{ themeLabel }}</span>
        </span>
        <span v-if="store.systemInfo?.ip" class="hidden sm:inline text-[var(--text-muted)]">
          {{ store.systemInfo.ip }}:{{ store.systemInfo.port }}
        </span>
      </div>

      <div class="flex items-center gap-2">
        <span
          class="h-2 w-2 rounded-full"
          :class="store.wsConnected ? 'bg-emerald-400' : 'bg-amber-400'"
        />
        <span class="text-[var(--text-muted)]">{{ store.wsConnected ? "已连接" : "重连中" }}</span>
      </div>
    </header>

    <!-- Main Landscape Grid: Auto-centers when Home Assistant is disabled -->
    <div
      class="my-auto grid w-full gap-8"
      :class="showHaPanel ? 'grid-cols-1 lg:grid-cols-12 items-center' : 'grid-cols-1 place-items-center text-center'"
    >
      <!-- Clock + Weather Core -->
      <div :class="showHaPanel ? 'lg:col-span-7 flex flex-col items-start' : 'flex flex-col items-center'">
        <div class="flex items-baseline gap-3">
          <h1
            class="tabular-clock font-light tracking-tight leading-none text-[var(--text-primary)]"
            :class="showHaPanel ? 'text-[112px] xl:text-[136px]' : 'text-[136px] xl:text-[168px]'"
          >
            {{ timeHHMM }}
          </h1>
          <span class="tabular-clock text-3xl font-light text-[var(--text-muted)]">
            {{ timeSec }}
          </span>
        </div>

        <p class="mt-3 text-base font-normal tracking-wide text-[var(--text-secondary)] md:text-lg">
          {{ dateStr }}
        </p>

        <!-- Weather Pill Card -->
        <div
          class="glass-card mt-8 flex flex-wrap items-center gap-5 rounded-3xl px-6 py-4"
          :class="showHaPanel ? '' : 'justify-center'"
        >
          <div class="flex items-center gap-3">
            <CloudSun :size="30" class="text-[var(--accent)]" />
            <div class="text-left">
              <p class="text-xs text-[var(--text-muted)]">{{ store.weather?.city || store.config.weather.city }}</p>
              <p class="text-base font-medium text-[var(--text-primary)]">
                {{ store.weather?.condition || (store.weather?.error ? "暂不可用" : "加载中…") }}
              </p>
            </div>
          </div>

          <div class="h-8 w-px bg-[var(--border-subtle)]" />

          <div class="flex items-center gap-2 text-left">
            <Thermometer :size="18" class="text-[var(--text-muted)]" />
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

          <div v-if="store.weather?.humidity != null" class="flex items-center gap-1.5 text-sm text-[var(--text-secondary)]">
            <Droplets :size="16" class="text-[var(--accent)]" />
            <span class="tabular-clock">{{ store.weather.humidity }}%</span>
          </div>
        </div>
      </div>

      <!-- Optional Right Panel: Home Assistant Quick Cards -->
      <div v-if="showHaPanel" class="lg:col-span-5">
        <div class="mb-3 flex items-center gap-2 text-sm font-medium text-[var(--text-secondary)]">
          <Home :size="16" class="text-[var(--accent)]" />
          <span>智能家居快捷控制</span>
        </div>
        <div class="grid grid-cols-2 gap-3.5">
          <button
            v-for="entity in store.haEntities.slice(0, 6)"
            :key="entity.entity_id"
            type="button"
            @click="store.toggleHaEntity(entity)"
            class="glass-card flex h-28 flex-col justify-between rounded-3xl p-4 text-left transition-all active:scale-95"
            :class="entity.state === 'on' ? 'glass-card-strong border-[var(--accent)]/40' : ''"
          >
            <div class="flex items-center justify-between">
              <span
                class="flex h-9 w-9 items-center justify-center rounded-2xl"
                :class="
                  entity.state === 'on'
                    ? 'bg-[var(--accent)]/20 text-[var(--accent)]'
                    : 'bg-white/5 text-[var(--text-muted)]'
                "
              >
                <Power :size="18" />
              </span>
              <span class="text-xs font-medium uppercase text-[var(--text-muted)]">{{ entity.state }}</span>
            </div>
            <p class="truncate text-sm font-medium text-[var(--text-primary)]">{{ entity.name }}</p>
          </button>
        </div>
      </div>
    </div>

    <!-- Bottom Now-Playing Mini Bar -->
    <footer class="flex items-center justify-center">
      <div
        v-if="store.music.track"
        @click="store.vinylPlayerOpen = true"
        class="glass-card-strong flex w-full max-w-xl cursor-pointer items-center gap-4 rounded-3xl px-4 py-3 transition-transform active:scale-[0.99]"
      >
        <div
          class="vinyl-disc vinyl-spinning flex h-12 w-12 shrink-0 items-center justify-center rounded-full p-2"
          :class="{ 'vinyl-paused': !store.music.is_playing }"
        >
          <div
            class="h-full w-full overflow-hidden rounded-full"
            :style="store.music.track.cover ? {} : { background: store.currentTrackCoverGradient }"
          >
            <img
              v-if="store.music.track.cover"
              :src="store.music.track.cover"
              alt="cover"
              class="h-full w-full object-cover"
            />
          </div>
        </div>
        <div class="min-w-0 flex-1">
          <p class="truncate text-sm font-semibold text-[var(--text-primary)]">{{ store.music.track.name }}</p>
          <p class="truncate text-xs text-[var(--text-secondary)]">
            {{ store.music.track.artists }} · 点击展开黑胶歌词页
          </p>
        </div>
        <button
          type="button"
          @click="toggleMusic"
          class="flex h-11 w-11 items-center justify-center rounded-full bg-[#fc3d49] text-white shadow-sm"
        >
          <Pause v-if="store.music.is_playing" :size="18" />
          <Play v-else :size="18" class="translate-x-0.5 fill-current" />
        </button>
      </div>
      <div v-else class="text-xs text-[var(--text-muted)]">
        说 “{{ store.config.voice.wake_word }}” 或点击左侧麦克风发起控制
      </div>
    </footer>
  </section>
</template>
