<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { CloudSun, ImagePlus, Pause, Play, Clock } from "lucide-vue-next";
import VinylDisc from "./VinylDisc.vue";
import { useAppStore } from "../stores/app";

const store = useAppStore();

const currentIndex = ref(0);
const shuffleBag = ref<string[]>([]);
const activeLayer = ref<0 | 1>(0);
const layerUrls = ref<[string, string]>(["", ""]);
let slideTimer: number | null = null;

const timeHHMM = computed(() => {
  const h = String(store.now.getHours()).padStart(2, "0");
  const m = String(store.now.getMinutes()).padStart(2, "0");
  return `${h}:${m}`;
});

const dateStr = computed(() => {
  const d = store.now;
  const datePart = `${d.getMonth() + 1}月${d.getDate()}日`;
  const weekday = d.toLocaleDateString("zh-CN", { weekday: "long" });
  return `${datePart} ${weekday}`;
});

const fitClass = computed(() =>
  store.config.ui.photo_fit === "contain" ? "object-contain" : "object-cover",
);

const currentPhoto = computed(() => {
  if (!store.photos.length) return null;
  const idx = ((currentIndex.value % store.photos.length) + store.photos.length) % store.photos.length;
  return store.photos[idx] ?? null;
});

function refillShuffleBag(excludeId?: string) {
  const ids = store.photos.map((p) => p.id);
  for (let i = ids.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [ids[i], ids[j]] = [ids[j], ids[i]];
  }
  if (excludeId && ids.length > 1 && ids[0] === excludeId) {
    const swapIdx = ids.length - 1;
    [ids[0], ids[swapIdx]] = [ids[swapIdx], ids[0]];
  }
  shuffleBag.value = ids;
}

function showPhotoUrl(url: string) {
  if (!url) {
    layerUrls.value = ["", ""];
    return;
  }
  if (layerUrls.value[activeLayer.value] === url) return;
  const nextLayer: 0 | 1 = activeLayer.value === 0 ? 1 : 0;
  layerUrls.value[nextLayer] = url;
  activeLayer.value = nextLayer;
}

function stepPhoto(delta: 1 | -1) {
  const total = store.photos.length;
  if (total <= 1) return;
  if (delta === 1 && store.config.ui.photo_order === "shuffle") {
    const curId = currentPhoto.value?.id;
    let remaining = shuffleBag.value.filter((id) => store.photos.some((p) => p.id === id) && id !== curId);
    if (!remaining.length) {
      refillShuffleBag(curId);
      remaining = shuffleBag.value.filter((id) => id !== curId);
    }
    const nextId = remaining.shift();
    shuffleBag.value = remaining;
    if (nextId) {
      const idx = store.photos.findIndex((p) => p.id === nextId);
      if (idx >= 0) {
        currentIndex.value = idx;
        return;
      }
    }
  }
  currentIndex.value = (currentIndex.value + delta + total) % total;
}

function selectPhotoById(photoId: string) {
  const idx = store.photos.findIndex((p) => p.id === photoId);
  if (idx >= 0) {
    currentIndex.value = idx;
    restartTimer();
  }
}

function restartTimer() {
  if (slideTimer !== null) {
    window.clearInterval(slideTimer);
    slideTimer = null;
  }
  const sec = store.config.ui.photo_interval_seconds;
  if (sec > 0 && store.photos.length > 1) {
    slideTimer = window.setInterval(() => stepPhoto(1), sec * 1000);
  }
}

let pointerStart: { x: number; y: number; time: number } | null = null;
let lastGestureAt = 0;

function isInteractiveTarget(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && Boolean(target.closest("button, a, input, [data-no-swipe]"));
}

function handlePointerDown(event: PointerEvent) {
  if (store.photos.length <= 1 || isInteractiveTarget(event.target)) return;
  pointerStart = { x: event.clientX, y: event.clientY, time: Date.now() };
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

  // Short tap fallback when swipe distance is tiny
  if (Math.abs(dx) < 18 && Math.abs(dy) < 18 && !isInteractiveTarget(event.target)) {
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
  currentPhoto,
  (photo) => {
    showPhotoUrl(photo?.url || "");
  },
  { immediate: true },
);

watch(
  () => [store.photos.length, store.config.ui.photo_interval_seconds, store.config.ui.photo_order],
  () => {
    if (store.photos.length > 0 && currentIndex.value >= store.photos.length) {
      currentIndex.value = 0;
    }
    refillShuffleBag(currentPhoto.value?.id);
    restartTimer();
  },
);

watch(
  () => store.photoControlTick.seq,
  () => {
    const cmd = store.photoControlTick;
    if (cmd.action === "select" && cmd.photo_id) {
      selectPhotoById(cmd.photo_id);
    } else if (cmd.action === "next") {
      stepPhoto(1);
      restartTimer();
    } else if (cmd.action === "prev") {
      stepPhoto(-1);
      restartTimer();
    }
  },
);

onMounted(() => {
  if (!store.photos.length) {
    void store.refreshPhotos();
  }
  refillShuffleBag(currentPhoto.value?.id);
  restartTimer();
});

onUnmounted(() => {
  if (slideTimer !== null) {
    window.clearInterval(slideTimer);
    slideTimer = null;
  }
});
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
        alt=""
        draggable="false"
        class="pointer-events-none absolute inset-0 h-full w-full transition-opacity duration-700"
        :class="[fitClass, activeLayer === 0 ? 'opacity-100' : 'opacity-0']"
      />
      <img
        v-if="layerUrls[1]"
        :src="layerUrls[1]"
        alt=""
        draggable="false"
        class="pointer-events-none absolute inset-0 h-full w-full transition-opacity duration-700"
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
          <Pause v-if="store.music.is_playing" :size="18" />
          <Play v-else :size="18" class="translate-x-0.5 fill-current" />
        </button>
      </div>

      <!-- Spacer to balance centered music bar when clock is visible and music is playing -->
      <div v-if="store.music.track && store.config.ui.photo_show_clock" class="hidden w-24 shrink-0 xl:block" />
    </div>
  </section>
</template>
