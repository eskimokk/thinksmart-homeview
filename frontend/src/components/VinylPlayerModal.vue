<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import {
  Bluetooth,
  Check,
  ChevronDown,
  Heart,
  ListMusic,
  LoaderCircle,
  Pause,
  Play,
  Repeat,
  Repeat1,
  Shuffle,
  SkipBack,
  SkipForward,
  Speaker,
  Volume2,
  X,
} from "lucide-vue-next";
import { apiGet, apiPost, requireOperationSuccess, type AudioSink, type OperationResult } from "../api/client";
import { usePlayerControls } from "../composables/usePlayerControls";
import { findDemoTrack } from "../data/musicPreview";
import VinylDisc from "./VinylDisc.vue";
import { useAppStore } from "../stores/app";
import { coverThumbnail } from "../utils/coverThumbnail";

const store = useAppStore();
const { progressPct, playModeLabel, positionForDisplay, previewSeek, commitSeek, cancelSeek, formatClockDuration } = usePlayerControls();

const rightPanel = ref<"lyrics" | "queue" | "similar">("lyrics");
const lyricContainer = ref<HTMLElement | null>(null);
const visited = ref(store.vinylPlayerOpen);
const playerVisible = computed(() => store.vinylPlayerOpen && store.screenOn);

// 1-tap Audio Output Switcher (Task-specific option right in the player header)
const showOutputPopover = ref(false);
const audioSinks = ref<AudioSink[]>([]);
const switchingSinkId = ref("");

const activeSinkLabel = computed(() => {
  const def = audioSinks.value.find((s) => s.is_default);
  if (def) return def.is_bluetooth ? def.description : "本机扬声器";
  return store.config.music.audio_device.includes("bluez_output") ? "蓝牙音箱" : "本机扬声器";
});

const isBluetoothOutput = computed(() => {
  const def = audioSinks.value.find((s) => s.is_default);
  return def ? def.is_bluetooth : store.config.music.audio_device.includes("bluez_output");
});

const queuePositionLabel = computed(() => {
  const total = store.music.queue.length;
  if (!total) return "";
  const idx = store.music.queue_index >= 0 ? store.music.queue_index + 1 : 1;
  return `第 ${idx} / ${total} 首`;
});

async function refreshAudioSinks() {
  try {
    const res = await apiGet<{ sinks: AudioSink[] }>("/api/system/audio/sinks");
    audioSinks.value = res.sinks || [];
  } catch {
    // keep previous list
  }
}

async function toggleOutputPopover() {
  showOutputPopover.value = !showOutputPopover.value;
  if (showOutputPopover.value) {
    await refreshAudioSinks();
  }
}

async function pickSink(sink: AudioSink) {
  if (switchingSinkId.value) return;
  switchingSinkId.value = sink.id;
  try {
    const res = await apiPost<OperationResult>("/api/system/audio/output", {
      sink_id: sink.id,
      sink_name: sink.name,
      mpv_device: sink.mpv_device,
    });
    requireOperationSuccess(res, "音频输出切换失败");
    await refreshAudioSinks();
    showOutputPopover.value = false;
  } catch {
    // ignore transient error; user can retry or open full audio settings
  } finally {
    switchingSinkId.value = "";
  }
}

watch(() => store.vinylPlayerOpen, (open) => {
  if (open) {
    visited.value = true;
    void refreshAudioSinks();
  } else {
    showOutputPopover.value = false;
  }
});

const activeLyricIndex = computed(() => {
  if (!playerVisible.value) return -1;
  const lines = store.currentLyrics;
  if (!lines.length) return -1;
  const pos = positionForDisplay.value;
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
  if (!playerVisible.value || rightPanel.value !== "lyrics") return;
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
  [activeLyricIndex, playerVisible, rightPanel],
  ([, open, panel], [, prevOpen]) => {
    if (open && panel === "lyrics") {
      void scrollToActiveLyric(prevOpen ? "smooth" : "auto");
    }
  },
  { immediate: true },
);

const currentTags = computed(() => {
  const t = store.music.track;
  if (!t) return [];
  const demo = findDemoTrack(t.id);
  return demo?.tags ?? ["SQ"];
});
</script>

<template>
  <Transition name="vinyl-slide">
    <div
      v-if="visited"
      v-show="playerVisible"
      class="vinyl-ambient-backdrop fixed inset-0 z-30 flex flex-col justify-between px-8 py-6 text-white"
    >
      <!-- Top Header: Dismiss + Queue Context + 1-Tap Audio Output Switcher -->
      <header class="relative z-30 flex items-center justify-between gap-3">
        <button
          type="button"
          aria-label="收起播放页"
          @click="store.vinylPlayerOpen = false"
          class="flex h-11 w-11 items-center justify-center rounded-2xl bg-white/10 text-white/85 transition-colors hover:bg-white/20 active:scale-95"
          title="收起播放页"
        >
          <ChevronDown :size="24" />
        </button>

        <div class="flex items-center gap-2.5 text-xs text-white/75">
          <span v-if="queuePositionLabel" class="tabular-clock font-medium">{{ queuePositionLabel }}</span>
          <span v-if="store.isDemoMusic" class="rounded-full bg-white/12 px-2.5 py-0.5 text-xs text-white/85">
            预览演示
          </span>
        </div>

        <div class="relative">
          <button
            type="button"
            @click="toggleOutputPopover"
            class="flex h-10 items-center gap-2 rounded-full bg-white/12 px-3.5 text-xs font-medium text-white/90 transition-colors hover:bg-white/20 active:scale-95"
            title="切换音频输出设备"
          >
            <Bluetooth v-if="isBluetoothOutput" :size="15" class="text-sky-300" />
            <Speaker v-else :size="15" class="text-white/80" />
            <span class="max-w-[140px] truncate">{{ activeSinkLabel }}</span>
          </button>

          <div
            v-if="showOutputPopover"
            class="fixed inset-0 z-30"
            @click="showOutputPopover = false"
          />
          <div
            v-if="showOutputPopover"
            class="surface-chrome absolute top-12 right-0 z-40 w-64 rounded-2xl p-2 text-left text-white"
            @click.stop
          >
            <p class="px-2.5 py-1.5 text-[12px] font-medium text-white/60">切换音频输出</p>
            <div class="space-y-1">
              <button
                v-for="sink in audioSinks"
                :key="sink.id"
                type="button"
                :disabled="Boolean(switchingSinkId)"
                @click="pickSink(sink)"
                class="flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2.5 text-xs transition-colors hover:bg-white/10"
                :class="sink.is_default ? 'bg-white/14 font-semibold text-white' : 'text-white/80'"
              >
                <span class="flex min-w-0 items-center gap-2">
                  <Bluetooth v-if="sink.is_bluetooth" :size="14" class="shrink-0 text-sky-300" />
                  <Speaker v-else :size="14" class="shrink-0 text-white/75" />
                  <span class="truncate">{{ sink.description }}</span>
                </span>
                <LoaderCircle v-if="switchingSinkId === sink.id" :size="14" class="shrink-0 animate-spin" />
                <Check v-else-if="sink.is_default" :size="14" class="shrink-0 text-[var(--accent-text)]" />
              </button>
              <button
                type="button"
                @click="showOutputPopover = false; store.settingsSection = 'audio'; store.activeTab = 'settings'; store.vinylPlayerOpen = false"
                class="mt-1 flex w-full items-center justify-center rounded-xl border-t border-white/10 pt-2 pb-1 text-xs text-white/70 hover:text-white"
              >
                更多声音与蓝牙设置…
              </button>
            </div>
          </div>
        </div>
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
              :style="{ transform: store.displayPlaying ? 'rotate(-7deg)' : 'rotate(-34deg)' }"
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
            <VinylDisc
              :cover="store.music.track?.cover"
              :gradient="store.currentTrackCoverGradient"
              :playing="store.displayPlaying && playerVisible"
              size-class="h-full w-full"
              padding-class="p-[52px]"
              :title="store.music.track?.name || 'ThinkSmart'"
              :subtitle="store.music.track?.artists || 'Music'"
              show-spindle
            />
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
              class="rounded border border-white/30 px-1.5 py-0.5 text-[14px] font-medium tracking-wider text-white/80"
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

          <!-- Panel 1: Synced Scrolling Lyrics (GPU transform scale + opacity, zero layout reflow) -->
          <div
            v-if="rightPanel === 'lyrics'"
            ref="lyricContainer"
            class="lyric-mask relative mt-4 min-h-0 flex-1 overflow-y-auto pr-4"
          >
            <div v-if="store.currentLyrics.length" class="space-y-5 py-16">
              <p
                v-for="(line, idx) in store.currentLyrics"
                :key="`${line.time}-${idx}`"
                role="button"
                tabindex="0"
                :data-lyric-idx="idx"
                @click="store.seekPosition(line.time)"
                class="origin-left cursor-pointer text-[24px] leading-snug font-semibold text-white transition-[transform,opacity] duration-250 ease-out"
                :class="
                  idx === activeLyricIndex
                    ? 'scale-110 opacity-100'
                    : 'scale-90 opacity-45 hover:opacity-75'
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
          <div v-else-if="rightPanel === 'queue'" class="mt-4 min-h-0 flex-1 space-y-2 overflow-y-auto pr-2">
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
              <LoaderCircle v-if="store.pendingTrackId === song.id" :size="16" class="shrink-0 animate-spin text-[#ff6b76]" />
              <span v-else-if="idx === store.music.queue_index" class="shrink-0 text-xs font-medium text-[#ff6b76]">
                正在播放
              </span>
            </button>
          </div>

          <!-- Panel 3: Similar Recommendations -->
          <div v-else class="mt-4 min-h-0 flex-1 space-y-2 overflow-y-auto pr-2">
            <button
              v-for="song in store.similarTracks"
              :key="song.id"
              type="button"
              @click="store.playTrack(song)"
              class="flex w-full items-center justify-between rounded-2xl bg-white/[0.07] px-4 py-3 text-left transition-colors hover:bg-white/14"
            >
              <div class="flex min-w-0 items-center gap-3">
                <div
                  class="h-10 w-10 shrink-0 overflow-hidden rounded-xl"
                  :style="song.cover ? {} : { background: findDemoTrack(song.id)?.coverGradient || 'linear-gradient(135deg,#d9263e,#fb923c)' }"
                >
                  <img v-if="song.cover" :src="coverThumbnail(song.cover, 96)" alt="" loading="lazy" decoding="async" class="h-full w-full object-cover" />
                </div>
                <div class="min-w-0">
                  <p class="truncate text-sm font-medium text-white">{{ song.name }}</p>
                  <p class="truncate text-xs text-white/55">{{ song.artists }} · {{ song.album || "单曲" }}</p>
                </div>
              </div>
              <LoaderCircle v-if="store.pendingTrackId === song.id" :size="16" class="shrink-0 animate-spin text-[#ff6b76]" />
              <Play v-else :size="16" class="shrink-0 text-white/70" />
            </button>
          </div>
        </div>
      </div>

      <!-- Bottom Transparent Transport Bar -->
      <footer class="mx-auto w-full max-w-4xl space-y-3 pt-2">
        <div
          v-if="store.playError"
          class="flex items-center justify-between gap-2 rounded-2xl border border-amber-400/35 bg-amber-500/15 px-4 py-2 text-xs text-amber-200"
        >
          <span class="truncate">{{ store.playError }}</span>
          <button type="button" @click="store.clearPlayError()" class="flex h-6 w-6 shrink-0 items-center justify-center rounded-full hover:bg-white/10">
            <X :size="14" />
          </button>
        </div>

        <!-- Seekable Progress Line -->
        <div class="flex items-center gap-3">
          <span class="tabular-clock w-11 text-right text-xs text-white/55">
            {{ formatClockDuration(positionForDisplay) }}
          </span>
          <div
            class="group relative flex h-4 flex-1 cursor-pointer items-center"
          >
              <div class="h-1 w-full overflow-hidden rounded-full bg-white/15">
              <div
                class="h-full rounded-full bg-[var(--accent-fill)]"
                :style="{ width: `${progressPct}%` }"
              />
            </div>
            <div
              class="pointer-events-none absolute h-3 w-3 -translate-x-1/2 rounded-full bg-white shadow"
              :style="{ left: `${progressPct}%` }"
            />
            <input
              type="range" min="0" :max="store.music.duration || 1" step="0.1"
              :value="positionForDisplay" :disabled="!store.music.duration"
              aria-label="播放进度"
              class="absolute inset-x-0 -top-2 h-8 w-full cursor-pointer opacity-0 touch-none"
              @input="previewSeek" @change="commitSeek" @pointercancel="cancelSeek"
            />
          </div>
          <span class="tabular-clock w-11 text-xs text-white/55">
            {{ formatClockDuration(store.music.duration) }}
          </span>
        </div>

        <!-- Controls Row -->
        <div class="flex items-center justify-between">
          <div class="flex items-center gap-4">
            <button
              type="button"
              @click="store.toggleLike(store.music.track)"
              class="flex h-11 w-11 items-center justify-center rounded-full text-white/75 hover:bg-white/10"
            >
              <Heart
                :size="20"
                :class="store.isLiked(store.music.track?.id) ? 'fill-[var(--accent-text)] text-[var(--accent-text)]' : ''"
              />
            </button>
            <button
              type="button"
              @click="store.cyclePlayMode()"
              class="flex h-11 w-11 items-center justify-center rounded-full hover:bg-white/10 active:scale-95"
              :class="store.playMode === 'list' ? 'text-white/60' : 'text-[var(--accent-text)]'"
              :title="`播放模式：${playModeLabel}（点击切换）`"
            >
              <Repeat1 v-if="store.playMode === 'single'" :size="18" />
              <Shuffle v-else-if="store.playMode === 'shuffle'" :size="18" />
              <Repeat v-else :size="18" />
            </button>
          </div>

          <div class="flex items-center gap-5">
            <button
              type="button"
              :disabled="store.playbackPending"
              @click="store.prevTrack()"
              class="flex h-12 w-12 items-center justify-center rounded-full text-white/90 hover:bg-white/10 active:scale-95 disabled:opacity-60"
            >
              <LoaderCircle v-if="store.steppingDirection === 'prev'" :size="20" class="animate-spin" />
              <SkipBack v-else :size="24" />
            </button>

            <button
              type="button"
              @click="store.togglePlayPause()"
              class="flex h-14 w-14 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white shadow-lg transition-transform active:scale-95"
            >
              <LoaderCircle v-if="store.playbackPending && store.pendingTrackId !== null" :size="22" class="animate-spin" />
              <Pause v-else-if="store.displayPlaying" :size="24" />
              <Play v-else :size="24" class="translate-x-0.5" />
            </button>

            <button
              type="button"
              :disabled="store.playbackPending"
              @click="store.nextTrack()"
              class="flex h-12 w-12 items-center justify-center rounded-full text-white/90 hover:bg-white/10 active:scale-95 disabled:opacity-60"
            >
              <LoaderCircle v-if="store.steppingDirection === 'next'" :size="20" class="animate-spin" />
              <SkipForward v-else :size="24" />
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
  transition: opacity 100ms ease;
}
.vinyl-slide-enter-from,
.vinyl-slide-leave-to {
  opacity: 0;
}
</style>
