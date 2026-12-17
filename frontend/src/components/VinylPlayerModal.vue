<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import {
  ChevronDown,
  Heart,
  ListMusic,
  Pause,
  Play,
  Repeat,
  SkipBack,
  SkipForward,
  Sparkles,
  Volume2,
} from "lucide-vue-next";
import { DEMO_TRACKS, findDemoTrack } from "../data/musicPreview";
import { useAppStore } from "../stores/app";

const store = useAppStore();

const rightPanel = ref<"lyrics" | "queue" | "similar">("lyrics");
const lyricContainer = ref<HTMLElement | null>(null);

const activeLyricIndex = computed(() => {
  const lines = store.currentLyrics;
  if (!lines.length) return -1;
  const pos = store.music.position;
  let active = 0;
  for (let i = 0; i < lines.length; i += 1) {
    if (pos >= lines[i].time) {
      active = i;
    } else {
      break;
    }
  }
  return active;
});

async function scrollToActiveLyric(behavior: ScrollBehavior = "smooth") {
  if (!store.vinylPlayerOpen || rightPanel.value !== "lyrics") return;
  const idx = activeLyricIndex.value;
  if (idx < 0) return;
  await nextTick();
  const container = lyricContainer.value;
  if (!container) return;
  const activeEl = container.querySelector<HTMLElement>(`[data-lyric-idx="${idx}"]`);
  if (activeEl) {
    const targetTop = activeEl.offsetTop - container.clientHeight * 0.42 + activeEl.clientHeight / 2;
    container.scrollTo({ top: Math.max(0, targetTop), behavior });
  }
}

watch(
  [activeLyricIndex, () => store.vinylPlayerOpen, rightPanel],
  ([, open, panel], [, prevOpen]) => {
    if (open && panel === "lyrics") {
      void scrollToActiveLyric(prevOpen ? "smooth" : "auto");
    }
  },
  { immediate: true },
);

const progressPct = computed(() => {
  if (!store.music.duration || store.music.duration <= 0) return 0;
  return Math.min(100, Math.max(0, (store.music.position / store.music.duration) * 100));
});

const currentTags = computed(() => {
  const t = store.music.track;
  if (!t) return [];
  const demo = findDemoTrack(t.id);
  return demo?.tags ?? ["SQ"];
});

const similarTracks = computed(() => {
  const curId = store.music.track?.id;
  return DEMO_TRACKS.filter((t) => t.id !== curId);
});

function formatTime(sec: number): string {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function handleProgressClick(event: MouseEvent) {
  const target = event.currentTarget as HTMLElement;
  const rect = target.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  store.seekPosition(ratio * (store.music.duration || 1));
}
</script>

<template>
  <Transition name="vinyl-slide">
    <div
      v-if="store.vinylPlayerOpen"
      class="vinyl-ambient-backdrop fixed inset-0 z-30 flex flex-col justify-between px-8 py-6 text-white"
    >
      <!-- Top Header -->
      <header class="flex items-center justify-between">
        <button
          type="button"
          @click="store.vinylPlayerOpen = false"
          class="flex h-11 w-11 items-center justify-center rounded-2xl bg-white/10 text-white/80 transition-colors hover:bg-white/20 active:scale-95"
          title="收起播放页"
        >
          <ChevronDown :size="24" />
        </button>

        <div class="flex items-center gap-2 text-xs text-white/60">
          <Sparkles :size="14" class="text-white/70" />
          <span>沉浸黑胶 · 封面氛围光</span>
          <span v-if="store.isDemoMusic" class="rounded-full bg-white/10 px-2.5 py-0.5 text-[11px] text-white/75">
            预览演示
          </span>
        </div>

        <div class="w-11" />
      </header>

      <!-- Main 2-Column Content (Matches NetEase macOS Fullscreen Vinyl + Lyrics Layout) -->
      <div class="grid min-h-0 flex-1 grid-cols-1 items-center gap-8 py-4 md:grid-cols-12">
        <!-- Left Half: Iconic Black Vinyl Record + Animated White Tonearm -->
        <div class="relative flex flex-col items-center justify-center md:col-span-5">
          <!-- Tonearm Pivot & Curved White Stylus Arm -->
          <div class="relative z-20 -mb-14 flex h-28 w-full justify-center">
            <!-- Pivot anchor dot -->
            <div
              class="absolute top-0 left-1/2 z-30 h-7 w-7 -translate-x-1/2 rounded-full border-4 border-white/25 bg-white shadow-md"
            />
            <!-- Rotating tonearm SVG -->
            <svg
              viewBox="0 0 140 160"
              class="pointer-events-none absolute top-3 left-1/2 h-40 w-36 origin-[16px_4px] -translate-x-4 transition-transform duration-500 ease-out"
              :style="{ transform: store.music.is_playing ? 'rotate(-7deg)' : 'rotate(-34deg)' }"
            >
              <path
                d="M 16 4 C 18 52, 28 84, 72 118"
                fill="none"
                stroke="#ffffff"
                stroke-width="5"
                stroke-linecap="round"
                opacity="0.95"
              />
              <!-- Stylus cartridge head -->
              <rect
                x="62"
                y="108"
                width="24"
                height="13"
                rx="3"
                transform="rotate(36 74 114)"
                fill="#ffffff"
              />
              <rect
                x="80"
                y="120"
                width="10"
                height="6"
                rx="2"
                transform="rotate(36 85 123)"
                fill="#e2e8f0"
              />
            </svg>
          </div>

          <!-- Outer Translucent Halo Ring -->
          <div
            class="relative flex h-[328px] w-[328px] items-center justify-center rounded-full border border-white/10 bg-white/[0.06] p-4 shadow-2xl"
          >
            <!-- Rotating Glossy Black Vinyl Disc -->
            <div
              class="vinyl-disc vinyl-spinning flex h-full w-full items-center justify-center rounded-full p-[52px]"
              :class="{ 'vinyl-paused': !store.music.is_playing }"
            >
              <!-- Centered Circular Album Art -->
              <div
                class="relative flex h-full w-full items-center justify-center overflow-hidden rounded-full border-[3px] border-black/80 shadow-inner"
                :style="store.music.track?.cover ? {} : { background: store.currentTrackCoverGradient }"
              >
                <img
                  v-if="store.music.track?.cover"
                  :src="store.music.track.cover"
                  alt="cover"
                  class="h-full w-full object-cover"
                />
                <div v-else class="flex flex-col items-center justify-center gap-7 px-4 text-center text-white">
                  <span class="text-lg font-bold tracking-wide drop-shadow">
                    {{ store.music.track?.name || "ThinkSmart" }}
                  </span>
                  <span class="text-xs font-medium text-white/85 drop-shadow">
                    {{ store.music.track?.artists || "Music" }}
                  </span>
                </div>
                <!-- Subtle center spindle dot -->
                <div class="absolute h-3.5 w-3.5 rounded-full border-2 border-white/40 bg-black/75" />
              </div>
            </div>
          </div>
        </div>

        <!-- Right Half: Track Info + Segmented Pill + Synced Scrolling Lyrics -->
        <div class="flex h-full min-h-0 flex-col justify-center md:col-span-7 md:pl-4">
          <!-- Title & Tags -->
          <div class="flex flex-wrap items-center gap-2.5">
            <h1 class="text-3xl font-semibold tracking-tight text-white">
              {{ store.music.track?.name || "暂无播放曲目" }}
            </h1>
            <span
              v-for="tag in currentTags"
              :key="tag"
              class="rounded border border-white/30 px-1.5 py-0.5 text-[10px] font-medium tracking-wider text-white/80"
            >
              {{ tag }}
            </span>
          </div>

          <!-- Album & Artist -->
          <div class="mt-2 flex flex-wrap items-center gap-5 text-sm text-white/60">
            <span>专辑：{{ store.music.track?.album || "未知专辑" }}</span>
            <span>歌手：{{ store.music.track?.artists || "未知歌手" }}</span>
          </div>

          <!-- Frosted Segmented Pill Switcher (歌词 / 播放队列 / 相似推荐) -->
          <div class="mt-5 inline-flex w-fit items-center rounded-full bg-white/10 p-1 text-xs">
            <button
              v-for="tab in [
                { key: 'lyrics', label: '歌词' },
                { key: 'queue', label: '播放队列' },
                { key: 'similar', label: '相似推荐' },
              ]"
              :key="tab.key"
              type="button"
              @click="rightPanel = tab.key as 'lyrics' | 'queue' | 'similar'"
              class="rounded-full px-4 py-1.5 font-medium transition-colors"
              :class="rightPanel === tab.key ? 'bg-white/20 text-white' : 'text-white/60 hover:text-white/85'"
            >
              {{ tab.label }}
            </button>
          </div>

          <!-- Panel 1: Synced Scrolling Lyrics -->
          <div
            v-if="rightPanel === 'lyrics'"
            ref="lyricContainer"
            class="lyric-mask relative mt-4 h-[350px] overflow-y-auto pr-4"
          >
            <div v-if="store.currentLyrics.length" class="space-y-4 py-16">
              <p
                v-for="(line, idx) in store.currentLyrics"
                :key="`${line.time}-${idx}`"
                :data-lyric-idx="idx"
                @click="store.seekPosition(line.time)"
                class="cursor-pointer transition-all duration-300"
                :class="
                  idx === activeLyricIndex
                    ? 'text-[26px] font-semibold leading-snug text-white'
                    : 'text-lg font-normal text-white/45 hover:text-white/70'
                "
              >
                {{ line.text }}
              </p>
            </div>
            <div v-else class="flex h-full items-center text-white/45">
              当前歌曲暂无滚动歌词
            </div>
          </div>

          <!-- Panel 2: Queue -->
          <div v-else-if="rightPanel === 'queue'" class="mt-4 h-[330px] space-y-2 overflow-y-auto pr-2">
            <button
              v-for="(song, idx) in store.music.queue"
              :key="song.id"
              type="button"
              @click="store.playTrack(song)"
              class="flex w-full items-center justify-between rounded-2xl px-4 py-3 text-left transition-colors"
              :class="idx === store.music.queue_index ? 'bg-white/16 text-white' : 'bg-white/[0.06] text-white/75 hover:bg-white/10'"
            >
              <div class="min-w-0">
                <p class="truncate text-sm font-medium">{{ song.name }}</p>
                <p class="truncate text-xs text-white/50">{{ song.artists }} · {{ song.album || "单曲" }}</p>
              </div>
              <span v-if="idx === store.music.queue_index" class="text-xs font-medium text-[#ff6b76]">
                正在播放
              </span>
            </button>
          </div>

          <!-- Panel 3: Similar Recommendations -->
          <div v-else class="mt-4 h-[330px] space-y-2 overflow-y-auto pr-2">
            <button
              v-for="song in similarTracks"
              :key="song.id"
              type="button"
              @click="store.playTrack(song)"
              class="flex w-full items-center justify-between rounded-2xl bg-white/[0.07] px-4 py-3 text-left transition-colors hover:bg-white/14"
            >
              <div class="flex min-w-0 items-center gap-3">
                <div
                  class="h-10 w-10 shrink-0 rounded-xl"
                  :style="{ background: song.coverGradient }"
                />
                <div class="min-w-0">
                  <p class="truncate text-sm font-medium text-white">{{ song.name }}</p>
                  <p class="truncate text-xs text-white/55">{{ song.artists }} · {{ song.album }}</p>
                </div>
              </div>
              <Play :size="16" class="shrink-0 text-white/70" />
            </button>
          </div>
        </div>
      </div>

      <!-- Bottom Transparent Transport Bar -->
      <footer class="mx-auto w-full max-w-4xl space-y-3 pt-2">
        <!-- Seekable Progress Line -->
        <div class="flex items-center gap-3">
          <span class="tabular-clock w-11 text-right text-xs text-white/55">
            {{ formatTime(store.music.position) }}
          </span>
          <div
            @click="handleProgressClick"
            class="group relative flex h-4 flex-1 cursor-pointer items-center"
          >
            <div class="h-1 w-full overflow-hidden rounded-full bg-white/15">
              <div
                class="h-full rounded-full bg-[#fc3d49] transition-all duration-300"
                :style="{ width: `${progressPct}%` }"
              />
            </div>
            <div
              class="absolute h-3 w-3 -translate-x-1/2 rounded-full bg-white shadow transition-transform group-hover:scale-125"
              :style="{ left: `${progressPct}%` }"
            />
          </div>
          <span class="tabular-clock w-11 text-xs text-white/55">
            {{ formatTime(store.music.duration) }}
          </span>
        </div>

        <!-- Controls Row -->
        <div class="flex items-center justify-between">
          <div class="flex items-center gap-4">
            <button
              type="button"
              @click="store.toggleLike(store.music.track?.id)"
              class="flex h-11 w-11 items-center justify-center rounded-full text-white/75 hover:bg-white/10"
            >
              <Heart
                :size="20"
                :class="store.isLiked(store.music.track?.id) ? 'fill-[#fc3d49] text-[#fc3d49]' : ''"
              />
            </button>
            <button
              type="button"
              class="flex h-11 w-11 items-center justify-center rounded-full text-white/60 hover:bg-white/10"
              title="循环播放"
            >
              <Repeat :size="18" />
            </button>
          </div>

          <div class="flex items-center gap-5">
            <button
              type="button"
              @click="store.prevTrack()"
              class="flex h-12 w-12 items-center justify-center rounded-full text-white/90 hover:bg-white/10 active:scale-95"
            >
              <SkipBack :size="24" />
            </button>

            <button
              type="button"
              @click="store.togglePlayPause()"
              class="flex h-14 w-14 items-center justify-center rounded-full bg-[#fc3d49] text-white shadow-lg shadow-[#fc3d49]/30 transition-transform active:scale-95"
            >
              <Pause v-if="store.music.is_playing" :size="24" />
              <Play v-else :size="24" class="translate-x-0.5" />
            </button>

            <button
              type="button"
              @click="store.nextTrack()"
              class="flex h-12 w-12 items-center justify-center rounded-full text-white/90 hover:bg-white/10 active:scale-95"
            >
              <SkipForward :size="24" />
            </button>
          </div>

          <div class="flex items-center gap-3">
            <button
              type="button"
              @click="rightPanel = rightPanel === 'queue' ? 'lyrics' : 'queue'"
              class="flex h-11 w-11 items-center justify-center rounded-full text-white/75 hover:bg-white/10"
              title="切换队列"
            >
              <ListMusic :size="20" />
            </button>
            <button
              type="button"
              @click="store.settingsSection = 'audio'; store.activeTab = 'settings'; store.vinylPlayerOpen = false"
              class="flex h-11 w-11 items-center justify-center rounded-full text-white/70 hover:bg-white/10"
              title="声音与蓝牙设置"
            >
              <Volume2 :size="20" />
            </button>
          </div>
        </div>
      </footer>
    </div>
  </Transition>
</template>

<style scoped>
.vinyl-slide-enter-active,
.vinyl-slide-leave-active {
  transition: transform 280ms cubic-bezier(0.22, 1, 0.36, 1), opacity 240ms ease;
}
.vinyl-slide-enter-from,
.vinyl-slide-leave-to {
  transform: translateY(36px);
  opacity: 0;
}
</style>
