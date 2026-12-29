<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { Clock, CloudSun, ImagePlus, LoaderCircle, Pause, Play, SkipBack, SkipForward } from "lucide-vue-next";
import VinylDisc from "./VinylDisc.vue";
import HalftoneGlow from "./HalftoneGlow.vue";
import { useAppStore } from "../stores/app";

const store = useAppStore();

const activeLayer = ref<0 | 1>(0);
const layerUrls = ref<[string, string]>(["", ""]);
let pendingLayer: 0 | 1 | null = null;
const loadedUrls = ["", ""];
let slideTimer: number | null = null;
let consecutiveFailures = 0;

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

const currentPhotoIndexLabel = computed(() => {
  if (store.photos.length <= 1 || !store.currentPhoto) return "";
  const idx = store.photos.findIndex((p) => p.id === store.currentPhoto?.id);
  return idx >= 0 ? `${idx + 1} / ${store.photos.length}` : "";
});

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
let chromeWasHiddenOnDown = false;
let lastGestureAt = 0;

function isInteractiveTarget(target: EventTarget | null): boolean {
  return target instanceof Element && Boolean(target.closest("button, a, input, [data-no-swipe]"));
}

function handlePointerDown(event: PointerEvent) {
  const wasHidden = !store.photoChromeVisible;
  store.revealPhotoChrome();
  if (isInteractiveTarget(event.target)) {
    pointerStart = null;
    chromeWasHiddenOnDown = false;
    return;
  }
  chromeWasHiddenOnDown = wasHidden;
  if (store.photos.length <= 1 && !wasHidden) {
    pointerStart = null;
    return;
  }
  pointerStart = { x: event.clientX, y: event.clientY };
}

function handlePointerUp(event: PointerEvent) {
  const start = pointerStart;
  const wokeChrome = chromeWasHiddenOnDown;
  pointerStart = null;
  chromeWasHiddenOnDown = false;
  if (!start) return;

  const dx = event.clientX - start.x;
  const dy = event.clientY - start.y;

  // Explicit horizontal swipe always changes photo (left -> next, right -> prev)
  if (store.photos.length > 1 && Math.abs(dx) >= 40 && Math.abs(dx) >= Math.abs(dy)) {
    lastGestureAt = Date.now();
    stepPhoto(dx < 0 ? 1 : -1);
    restartTimer();
    return;
  }

  // First tap when chrome was faded ONLY reveals navigation/chrome — never triggers accidental photo switch
  if (wokeChrome) {
    lastGestureAt = Date.now();
    return;
  }

  // Vertical or diagonal drag: suppress subsequent synthetic click
  if (Math.abs(dx) >= 18 || Math.abs(dy) >= 18) {
    lastGestureAt = Date.now();
    return;
  }

  // Short tap when chrome is already visible steps left/right
  if (store.photos.length > 1 && !isInteractiveTarget(event.target)) {
    lastGestureAt = Date.now();
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
    const relX = (event.clientX - rect.left) / Math.max(1, rect.width);
    stepPhoto(relX < 0.35 ? -1 : 1);
    restartTimer();
  }
}

function handlePointerCancel() {
  pointerStart = null;
  chromeWasHiddenOnDown = false;
}

function handleFrameTap(event: MouseEvent) {
  if (Date.now() - lastGestureAt < 450) return;
  if (!store.photoChromeVisible) {
    store.revealPhotoChrome();
    return;
  }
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

function stepPrev(event: Event) {
  event.stopPropagation();
  void store.prevTrack();
}

function stepNext(event: Event) {
  event.stopPropagation();
  void store.nextTrack();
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
  photoVisible,
  (visible) => {
    if (visible) store.revealPhotoChrome();
  },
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

onActivated(() => {
  restartTimer();
  store.revealPhotoChrome();
});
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
    <!-- Full-bleed dual-layer crossfade photo stage (extends edge-to-edge under floating rail) -->
    <template v-if="store.photos.length > 0">
      <img
        v-if="layerUrls[0]"
        :src="layerUrls[0]"
        decoding="async"
        @load="photoLoaded(0)"
        @error="photoFailed(0)"
        alt=""
        draggable="false"
        class="pointer-events-none absolute inset-0 h-full w-full transition-opacity duration-300"
        :class="[fitClass, activeLayer === 0 ? 'opacity-100' : 'opacity-0']"
      />
      <img
        v-if="layerUrls[1]"
        :src="layerUrls[1]"
        decoding="async"
        @load="photoLoaded(1)"
        @error="photoFailed(1)"
        alt=""
        draggable="false"
        class="pointer-events-none absolute inset-0 h-full w-full transition-opacity duration-300"
        :class="[fitClass, activeLayer === 1 ? 'opacity-100' : 'opacity-0']"
      />

      <!-- Top & bottom subtle gradient scrims so Clear Glass pills remain legible over bright photos -->
      <div
        class="pointer-events-none absolute inset-x-0 top-0 h-32 bg-gradient-to-b from-black/45 via-black/15 to-transparent"
      />
      <div
        v-if="store.config.ui.photo_show_clock || store.music.track"
        class="pointer-events-none absolute inset-x-0 bottom-0 h-44 bg-gradient-to-t from-black/68 via-black/26 to-transparent"
      />
    </template>

    <!-- Empty gallery graceful guide -->
    <div
      v-else
      class="flex h-full w-full flex-col items-center justify-center gap-5 px-8 text-center md:pl-[112px]"
      @click.stop
    >
      <div class="flex h-20 w-20 items-center justify-center rounded-3xl bg-white/10 text-[var(--accent-text)]">
        <ImagePlus :size="38" />
      </div>
      <div class="space-y-2">
        <h2 class="text-2xl font-semibold text-white">还没有电子相框照片</h2>
        <p class="max-w-xl text-sm text-white/75">
          使用手机或电脑浏览器访问
          <span class="font-mono text-[var(--accent-text)]">
            http://{{ store.systemInfo?.ip || "设备IP" }}:{{ store.systemInfo?.port || 8765 }}
          </span>
          ，进入「设置 → 待机与相框」即可批量上传相册照片。
        </p>
      </div>
      <div class="flex flex-wrap items-center justify-center gap-3 pt-1">
        <button
          type="button"
          @click="openPhotoSettings"
          class="flex h-12 items-center gap-2 rounded-2xl bg-[var(--accent-fill)] px-6 text-sm font-semibold text-white active:scale-95"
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

    <!-- Auto-fading Top-Left Photo Index Badge (zero collision with top-right weather pill) -->
    <div
      v-if="currentPhotoIndexLabel"
      aria-hidden="true"
      class="pointer-events-none absolute top-5 left-4 z-20 transition-opacity duration-300 md:left-[112px]"
      :class="store.photoChromeVisible ? 'opacity-100' : 'opacity-0'"
    >
      <span class="surface-clear-media tabular-clock inline-flex rounded-full px-3 py-1.5 text-xs font-medium text-white/90">
        {{ currentPhotoIndexLabel }}
      </span>
    </div>

    <!-- Top-Right Optical Liquid Glass Weather Pill -->
    <div
      v-if="store.config.ui.photo_show_weather"
      class="liquid-capsule liquid-capsule-media pointer-events-none absolute top-5 right-4 z-10 flex max-w-[calc(100vw-112px)] items-center gap-2 overflow-hidden rounded-full px-3.5 py-2 text-white sm:right-6 sm:gap-2.5 sm:px-4"
    >
      <div class="liquid-capsule-chrome" aria-hidden="true">
        <span class="liquid-capsule-specular" />
        <span class="liquid-capsule-bottom-rim" />
      </div>
      <CloudSun :size="18" class="relative z-10 shrink-0 text-[var(--accent-text)] sm:h-[20px] sm:w-[20px]" />
      <span class="relative z-10 truncate text-xs font-medium sm:text-sm">{{ store.weather?.city || store.config.weather.city }}</span>
      <span class="tabular-clock relative z-10 shrink-0 text-sm font-semibold sm:text-base">
        {{ store.weather?.temp != null ? `${Math.round(store.weather.temp)}°` : "--°" }}
      </span>
      <span v-if="store.weather?.condition" class="relative z-10 hidden truncate text-xs text-white/85 min-[390px]:inline">
        {{ store.weather.condition }}
      </span>
      <span v-if="store.weather?.stale" class="relative z-10 shrink-0 text-xs text-white/70">缓存</span>
    </div>

    <!-- Bottom-Left Clock & Date + Bottom-Right Balanced Clear Glass Music Pill -->
    <div
      class="pointer-events-none absolute inset-x-4 bottom-5 z-10 flex flex-col items-start gap-3 transition-transform duration-300 sm:inset-x-7 sm:flex-row sm:items-end sm:justify-between sm:gap-6 md:bottom-6"
      :class="store.photoChromeVisible ? '-translate-y-[68px] md:translate-y-0' : 'translate-y-0'"
    >
      <div
        v-if="store.config.ui.photo_show_clock"
        class="shrink-0 text-white"
        style="text-shadow: 0 2px 16px rgba(0, 0, 0, 0.78)"
      >
        <div class="tabular-clock text-[36px] font-medium leading-none tracking-tight sm:text-[46px]">{{ timeHHMM }}</div>
        <p class="mt-1 text-xs font-medium text-white/90 sm:mt-1.5">{{ dateStr }}</p>
      </div>
      <div v-else />

      <div
        v-if="store.music.track"
        role="button"
        tabindex="0"
        data-no-swipe
        @click.stop="store.vinylPlayerOpen = true"
        class="liquid-capsule liquid-capsule-media pointer-events-auto relative flex w-full max-w-full cursor-pointer items-center gap-2.5 overflow-hidden rounded-[26px] px-3.5 py-2 text-white transition-transform active:scale-[0.99] sm:max-w-[440px] sm:gap-3 sm:rounded-full sm:px-4 sm:py-2.5"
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
          <p class="truncate text-xs font-semibold text-white sm:text-sm">{{ store.music.track.name }}</p>
          <p class="truncate text-[12px] text-white/80 sm:text-xs">
            {{ store.music.track.artists }}
          </p>
        </div>
        <div class="relative z-10 flex shrink-0 items-center gap-0.5 sm:gap-1" @click.stop>
          <button
            type="button"
            aria-label="上一首"
            :disabled="store.playbackPending"
            @click="stepPrev"
            class="flex h-9 w-9 items-center justify-center rounded-full text-white/90 hover:bg-white/12 active:scale-95 disabled:opacity-50 sm:h-10 sm:w-10"
          >
            <LoaderCircle v-if="store.steppingDirection === 'prev'" :size="16" class="animate-spin" />
            <SkipBack v-else :size="17" class="fill-current sm:h-[18px] sm:w-[18px]" />
          </button>
          <button
            type="button"
            :aria-label="store.canCancelPlayback ? '取消加载' : store.displayPlaying ? '暂停' : '播放'"
            @click="toggleMusic"
            class="liquid-play-btn relative flex h-10 w-10 items-center justify-center rounded-full active:scale-95 sm:h-11 sm:w-11"
          >
            <HalftoneGlow v-if="store.displayPlaying" :size="74" tone="light" />
            <LoaderCircle v-if="store.canCancelPlayback" :size="17" class="relative z-10 animate-spin" />
            <Pause v-else-if="store.displayPlaying" :size="17" class="relative z-10 sm:h-[18px] sm:w-[18px]" />
            <Play v-else :size="17" class="relative z-10 translate-x-0.5 fill-current sm:h-[18px] sm:w-[18px]" />
          </button>
          <button
            type="button"
            aria-label="下一首"
            :disabled="store.playbackPending"
            @click="stepNext"
            class="flex h-9 w-9 items-center justify-center rounded-full text-white/90 hover:bg-white/12 active:scale-95 disabled:opacity-50 sm:h-10 sm:w-10"
          >
            <LoaderCircle v-if="store.steppingDirection === 'next'" :size="16" class="animate-spin" />
            <SkipForward v-else :size="17" class="fill-current sm:h-[18px] sm:w-[18px]" />
          </button>
        </div>
      </div>
    </div>

    <!-- Subtle mobile bottom grabber hint when nav bar is faded out -->
    <div
      v-if="store.photos.length > 0 && !store.photoChromeVisible"
      aria-hidden="true"
      class="pointer-events-none fixed inset-x-0 bottom-2 z-20 flex justify-center md:hidden"
    >
      <span class="h-1 w-11 rounded-full bg-white/35" />
    </div>
  </section>
</template>
