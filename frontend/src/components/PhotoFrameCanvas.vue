<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { CloudSun, ImagePlus, Pause, Play, Clock } from "lucide-vue-next";
import VinylDisc from "./VinylDisc.vue";
import { useAppStore } from "../stores/app";

const store = useAppStore();

const activeLayer = ref<0 | 1>(0);
const layerUrls = ref<[string, string]>(["", ""]);
let pendingLayer: 0 | 1 | null = null;
const loadedUrls = ["", ""];
let slideTimer: number | null = null;
const photoVisible = computed(() =>
  store.activeTab === "standby" && store.config.ui.standby_mode === "photo_frame" && store.screenOn,
);

const clockNow = computed(() => (photoVisible.value ? store.now : null));

const timeHHMM = computed(() => {
  const now = clockNow.value;
  if (!now) return "";
  const h = String(now.getHours()).padStart(2, "0");
  const m = String(now.getMinutes()).padStart(2, "0");
  return `${h}:${m}`;
});

const dayKey = computed(() => {
  const d = clockNow.value;
  if (!d) return "";
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
});

const dateStr = computed(() => {
  if (!dayKey.value) return "";
  const [y, m, day] = dayKey.value.split("-").map(Number);
  const d = new Date(y, m, day);
  const datePart = `${m + 1}月${day}日`;
  const weekday = d.toLocaleDateString("zh-CN", { weekday: "long" });
  return `${datePart} ${weekday}`;
});

const fitClass = computed(() =>
  store.config.ui.photo_fit === "contain" ? "object-contain" : "object-cover",
);

function showPhotoUrl(url: string) {
  if (!url) {
    layerUrls.value = ["", ""];
    loadedUrls[0] = loadedUrls[1] = "";
    pendingLayer = null;
    return;
  }
  if (layerUrls.value[activeLayer.value] === url) {
    pendingLayer = null;
    return;
  }
  const nextLayer: 0 | 1 = activeLayer.value === 0 ? 1 : 0;
  pendingLayer = nextLayer;
  if (loadedUrls[nextLayer] === url) {
    activeLayer.value = nextLayer;
    pendingLayer = null;
    return;
  }
  if (layerUrls.value[nextLayer] !== url) loadedUrls[nextLayer] = "";
  layerUrls.value[nextLayer] = url;
}

let consecutiveFailures = 0;

function photoLoaded(layer: 0 | 1) {
  consecutiveFailures = 0;
  loadedUrls[layer] = layerUrls.value[layer];
  if (pendingLayer === layer && layerUrls.value[layer] === store.currentPhoto?.url) {
    activeLayer.value = layer;
    pendingLayer = null;
  }
}

function photoFailed(layer: 0 | 1) {
  loadedUrls[layer] = "";
  const wasPending = pendingLayer === layer;
  if (wasPending) {
    pendingLayer = null;
    layerUrls.value[layer] = "";
  }
  if (store.photos.length > 1 && consecutiveFailures < Math.min(3, store.photos.length - 1)) {
    consecutiveFailures += 1;
    stepPhoto(1);
  }
}

function stepPhoto(delta: 1 | -1) {
  store.stepPhoto(delta);
}

function stopTimer() {
  if (slideTimer !== null) {
    window.clearInterval(slideTimer);
    slideTimer = null;
  }
}

function restartTimer() {
  stopTimer();
  const sec = store.config.ui.photo_interval_seconds;
  if (photoVisible.value && sec > 0 && store.photos.length > 1) {
    slideTimer = window.setInterval(() => stepPhoto(1), sec * 1000);
  }
}

let pointerStart: { x: number; y: number } | null = null;
let lastGestureAt = 0;

function isInteractiveTarget(target: EventTarget | null): boolean {
  return target instanceof Element && Boolean(target.closest("button, a, input, [data-no-swipe]"));
}

function handlePointerDown(event: PointerEvent) {
  if (store.photos.length <= 1 || isInteractiveTarget(event.target)) {
    pointerStart = null;
    return;
  }
  pointerStart = { x: event.clientX, y: event.clientY };
}

function handlePointerUp(event: PointerEvent) {
  if (!pointerStart || store.photos.length <= 1) {
    pointerStart = null;
    return;
  }
  const dx = event.clientX - pointerStart.x;
  const dy = event.clientY - pointerStart.y;
  pointerStart = null;

  // Horizontal swipe: left -> next photo, right -> previous photo
  if (Math.abs(dx) >= 40 && Math.abs(dx) >= Math.abs(dy)) {
    lastGestureAt = Date.now();
    stepPhoto(dx < 0 ? 1 : -1);
    restartTimer();
    return;
  }

  // Vertical or diagonal drag: suppress subsequent synthetic click
  if (Math.abs(dx) >= 18 || Math.abs(dy) >= 18) {
    lastGestureAt = Date.now();
    return;
  }

  // Short tap fallback when swipe distance is tiny
  if (!isInteractiveTarget(event.target)) {
    lastGestureAt = Date.now();
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
    const relX = (event.clientX - rect.left) / Math.max(1, rect.width);
    stepPhoto(relX < 0.35 ? -1 : 1);
    restartTimer();
  }
}

function handlePointerCancel() {
  pointerStart = null;
}

function handleFrameTap(event: MouseEvent) {
  if (Date.now() - lastGestureAt < 400) return;
  if (store.photos.length <= 1 || isInteractiveTarget(event.target)) return;
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
  const relX = (event.clientX - rect.left) / Math.max(1, rect.width);
  stepPhoto(relX < 0.35 ? -1 : 1);
  restartTimer();
}

async function toggleMusic(event: Event) {
  event.stopPropagation();
  await store.togglePlayPause();
}

function openPhotoSettings(event: Event) {
  event.stopPropagation();
  store.settingsSection = "standby";
  store.activeTab = "settings";
}

async function switchBackToClock(event: Event) {
  event.stopPropagation();
  await store.setStandbyMode("clock");
}

watch(
  [photoVisible, () => store.currentPhoto?.url],
  ([visible, url]) => {
    if (visible) showPhotoUrl(url || "");
  },
  { immediate: true },
);

watch(
  [photoVisible, () => store.photos.length, () => store.config.ui.photo_interval_seconds, () => store.config.ui.photo_order],
  restartTimer,
  { immediate: true },
);

watch(
  () => store.photoControlTick.seq,
  restartTimer,
);

onMounted(() => {
  if (!store.photos.length) {
    void store.refreshPhotos();
  }
});

function deactivatePhotoFrame() {
  pointerStart = null;
  stopTimer();
}

onActivated(restartTimer);
onDeactivated(deactivatePhotoFrame);
onUnmounted(deactivatePhotoFrame);
</script>

<template>
  <section
    class="relative h-full w-full touch-none overflow-hidden bg-[#0b0b0d] select-none"
    @pointerdown="handlePointerDown"
    @pointerup="handlePointerUp"
    @pointercancel="handlePointerCancel"
    @click="handleFrameTap"
  >
    <!-- Dual-layer opacity crossfade photo stage (Cairo/WebKitGTK friendly, zero heavy blur/zoom) -->
    <template v-if="store.photos.length > 0">
      <img
        v-if="layerUrls[0]"
        :src="layerUrls[0]"
        @load="photoLoaded(0)"
        @error="photoFailed(0)"
        alt=""
        draggable="false"
        class="pointer-events-none absolute inset-0 h-full w-full transition-opacity duration-250"
        :class="[fitClass, activeLayer === 0 ? 'opacity-100' : 'opacity-0']"
      />
      <img
        v-if="layerUrls[1]"
        :src="layerUrls[1]"
        @load="photoLoaded(1)"
        @error="photoFailed(1)"
        alt=""
        draggable="false"
        class="pointer-events-none absolute inset-0 h-full w-full transition-opacity duration-250"
        :class="[fitClass, activeLayer === 1 ? 'opacity-100' : 'opacity-0']"
      />

      <!-- Subtle top-right & bottom-edge gradient scrims so overlays stay readable over bright photos -->
      <div
        v-if="store.config.ui.photo_show_weather"
        class="pointer-events-none absolute inset-x-0 top-0 h-32 bg-gradient-to-b from-black/45 via-black/15 to-transparent"
      />
      <div
        v-if="store.config.ui.photo_show_clock || store.music.track"
        class="pointer-events-none absolute inset-x-0 bottom-0 h-44 bg-gradient-to-t from-black/65 via-black/25 to-transparent"
      />
    </template>

    <!-- Empty gallery graceful guide -->
    <div
      v-else
      class="flex h-full w-full flex-col items-center justify-center gap-5 px-8 text-center"
      @click.stop
    >
      <div class="flex h-20 w-20 items-center justify-center rounded-3xl bg-white/10 text-[var(--accent)]">
        <ImagePlus :size="38" />
      </div>
      <div class="space-y-2">
        <h2 class="text-2xl font-semibold text-white">还没有电子相框照片</h2>
        <p class="max-w-xl text-sm text-white/70">
          使用手机或电脑浏览器访问
          <span class="font-mono text-[var(--accent)]">
            http://{{ store.systemInfo?.ip || "设备IP" }}:{{ store.systemInfo?.port || 8765 }}
          </span>
          ，进入「设置 → 待机与相框」即可批量上传相册照片。
        </p>
      </div>
      <div class="flex flex-wrap items-center justify-center gap-3 pt-1">
        <button
          type="button"
          @click="openPhotoSettings"
          class="flex h-12 items-center gap-2 rounded-2xl bg-[var(--accent)] px-6 text-sm font-semibold text-white active:scale-95"
        >
          <ImagePlus :size="18" />
          <span>前往相册设置</span>
        </button>
        <button
          type="button"
          @click="switchBackToClock"
          class="flex h-12 items-center gap-2 rounded-2xl bg-white/15 px-6 text-sm font-medium text-white active:scale-95"
        >
          <Clock :size="18" />
          <span>切回时钟待机</span>
        </button>
      </div>
    </div>

    <!-- Plan B: Top-Right compact weather pill -->
    <div
      v-if="store.config.ui.photo_show_weather"
      class="pointer-events-none absolute top-6 right-7 z-10 flex items-center gap-2.5 rounded-2xl border border-white/15 bg-black/40 px-4 py-2 text-white shadow-lg"
    >
      <CloudSun :size="22" class="shrink-0 text-[var(--accent)]" />
      <span class="text-sm font-medium">{{ store.weather?.city || store.config.weather.city }}</span>
      <span class="tabular-clock text-base font-semibold">
        {{ store.weather?.temp != null ? `${Math.round(store.weather.temp)}°` : "--°" }}
      </span>
      <span v-if="store.weather?.condition" class="text-xs text-white/80">
        {{ store.weather.condition }}
      </span>
      <span v-if="store.weather?.stale" class="text-xs text-white/70">缓存</span>
    </div>

    <!-- Plan B: Bottom-Left compact clock & date + Bottom-Center mini music bar -->
    <div class="pointer-events-none absolute inset-x-7 bottom-6 z-10 flex items-end justify-between gap-6">
      <div
        v-if="store.config.ui.photo_show_clock"
        class="shrink-0 text-white"
        style="text-shadow: 0 2px 14px rgba(0, 0, 0, 0.72)"
      >
        <div class="tabular-clock text-4xl font-light leading-none tracking-tight">{{ timeHHMM }}</div>
        <p class="mt-1.5 text-xs font-medium text-white/85">{{ dateStr }}</p>
      </div>
      <div v-else />

      <!-- Bottom-Center / Right-aligned compact now-playing bar when music is active -->
      <div
        v-if="store.music.track"
        role="button"
        tabindex="0"
        data-no-swipe
        @click.stop="store.vinylPlayerOpen = true"
        class="pointer-events-auto flex max-w-lg flex-1 cursor-pointer items-center gap-3.5 rounded-3xl border border-white/15 bg-black/55 px-4 py-2.5 text-white shadow-xl transition-transform active:scale-[0.99]"
      >
        <VinylDisc
          :cover="store.music.track.cover"
          :gradient="store.currentTrackCoverGradient"
          :playing="store.music.is_playing"
        />
        <div class="min-w-0 flex-1">
          <p class="truncate text-sm font-semibold text-white">{{ store.music.track.name }}</p>
          <p class="truncate text-xs text-white/75">
            {{ store.music.track.artists }} · 点击展开歌词
          </p>
        </div>
        <button
          type="button"
          @click="toggleMusic"
          class="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-[#fc3d49] text-white shadow-sm"
        >
          <Pause v-if="store.displayPlaying" :size="18" />
          <Play v-else :size="18" class="translate-x-0.5 fill-current" />
        </button>
      </div>

      <!-- Spacer to balance centered music bar when clock is visible and music is playing -->
      <div v-if="store.music.track && store.config.ui.photo_show_clock" class="hidden w-24 shrink-0 xl:block" />
    </div>
  </section>
</template>
