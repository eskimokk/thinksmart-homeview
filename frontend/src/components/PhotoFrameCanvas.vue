<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { Clock, CloudSun, Image, ImagePlus, LoaderCircle, Pause, Play, SkipBack, SkipForward } from "lucide-vue-next";
import VinylDisc from "./VinylDisc.vue";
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
let lastGestureAt = 0;

function isInteractiveTarget(target: EventTarget | null): boolean {
  return target instanceof Element && Boolean(target.closest("button, a, input, [data-no-swipe]"));
}

function handlePointerDown(event: PointerEvent) {
  store.revealPhotoChrome();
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

    <!-- Auto-fading Top-Center Mode Switcher & Photo Counter (appears on touch, fades out after 5s) -->
    <div
      data-no-swipe
      class="pointer-events-none absolute inset-x-0 top-5 z-20 flex items-center justify-center gap-2.5 transition-opacity duration-300"
      :class="store.photoChromeVisible || store.photos.length === 0 ? 'opacity-100' : 'opacity-0'"
    >
      <div
        class="surface-clear-media pointer-events-auto inline-flex items-center rounded-full p-1 text-white"
        role="tablist"
        aria-label="待机模式切换"
      >
        <button
          type="button"
          role="tab"
          :aria-selected="false"
          @click="switchBackToClock"
          class="flex h-8 items-center gap-1.5 rounded-full px-3.5 text-xs font-medium text-white/80 hover:text-white"
        >
          <Clock :size="14" />
          <span>时钟</span>
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="true"
          class="flex h-8 items-center gap-1.5 rounded-full bg-white/22 px-3.5 text-xs font-semibold text-white"
        >
          <Image :size="14" />
          <span>相框</span>
        </button>
      </div>

      <span
        v-if="currentPhotoIndexLabel"
        class="surface-clear-media tabular-clock rounded-full px-3 py-1.5 text-xs font-medium text-white/90"
      >
        {{ currentPhotoIndexLabel }}
      </span>
    </div>

    <!-- Top-Right Clear Glass Weather Pill (with 56% dark scrim for legibility over bright skies) -->
    <div
      v-if="store.config.ui.photo_show_weather"
      class="surface-clear-media pointer-events-none absolute top-5 right-6 z-10 flex items-center gap-2.5 rounded-full px-4 py-2 text-white"
    >
      <CloudSun :size="20" class="shrink-0 text-[var(--accent-text)]" />
      <span class="text-sm font-medium">{{ store.weather?.city || store.config.weather.city }}</span>
      <span class="tabular-clock text-base font-semibold">
        {{ store.weather?.temp != null ? `${Math.round(store.weather.temp)}°` : "--°" }}
      </span>
      <span v-if="store.weather?.condition" class="text-xs text-white/85">
        {{ store.weather.condition }}
      </span>
      <span v-if="store.weather?.stale" class="text-xs text-white/70">缓存</span>
    </div>

    <!-- Bottom-Left Clock & Date + Bottom-Right Balanced Clear Glass Music Pill -->
    <div class="pointer-events-none absolute inset-x-7 bottom-6 z-10 flex items-end justify-between gap-6">
      <div
        v-if="store.config.ui.photo_show_clock"
        class="shrink-0 text-white"
        style="text-shadow: 0 2px 16px rgba(0, 0, 0, 0.78)"
      >
        <div class="tabular-clock text-[46px] font-medium leading-none tracking-tight">{{ timeHHMM }}</div>
        <p class="mt-1.5 text-xs font-medium text-white/90">{{ dateStr }}</p>
      </div>
      <div v-else />

      <div
        v-if="store.music.track"
        role="button"
        tabindex="0"
        data-no-swipe
        @click.stop="store.vinylPlayerOpen = true"
        class="surface-clear-media pointer-events-auto flex w-full max-w-[440px] cursor-pointer items-center gap-3 rounded-[26px] px-3.5 py-2.5 text-white transition-transform active:scale-[0.99]"
      >
        <VinylDisc
          :cover="store.music.track.cover"
          :gradient="store.currentTrackCoverGradient"
          :playing="store.displayPlaying"
        />
        <div class="min-w-0 flex-1">
          <p class="truncate text-sm font-semibold text-white">{{ store.music.track.name }}</p>
          <p class="truncate text-xs text-white/80">
            {{ store.music.track.artists }}
          </p>
        </div>
        <div class="flex shrink-0 items-center gap-1" @click.stop>
          <button
            type="button"
            aria-label="上一首"
            :disabled="store.playbackPending"
            @click="stepPrev"
            class="flex h-10 w-10 items-center justify-center rounded-full text-white/90 hover:bg-white/12 active:scale-95 disabled:opacity-50"
          >
            <LoaderCircle v-if="store.steppingDirection === 'prev'" :size="16" class="animate-spin" />
            <SkipBack v-else :size="18" class="fill-current" />
          </button>
          <button
            type="button"
            :aria-label="store.displayPlaying ? '暂停' : '播放'"
            @click="toggleMusic"
            class="flex h-11 w-11 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white shadow-sm active:scale-95"
          >
            <Pause v-if="store.displayPlaying" :size="18" />
            <Play v-else :size="18" class="translate-x-0.5 fill-current" />
          </button>
          <button
            type="button"
            aria-label="下一首"
            :disabled="store.playbackPending"
            @click="stepNext"
            class="flex h-10 w-10 items-center justify-center rounded-full text-white/90 hover:bg-white/12 active:scale-95 disabled:opacity-50"
          >
            <LoaderCircle v-if="store.steppingDirection === 'next'" :size="16" class="animate-spin" />
            <SkipForward v-else :size="18" class="fill-current" />
          </button>
        </div>
      </div>
    </div>
  </section>
</template>
