<script setup lang="ts">
import { computed, onDeactivated, ref, watch } from "vue";
import {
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
  Volume2,
} from "lucide-vue-next";
import AudioOutputPicker from "./AudioOutputPicker.vue";
import HalftoneGlow from "../HalftoneGlow.vue";
import VinylDisc from "../VinylDisc.vue";
import { usePlayerControls } from "../../composables/usePlayerControls";
import { useAppStore } from "../../stores/app";
import { useMusicStore } from "../../stores/music";

const appStore = useAppStore();
const musicStore = useMusicStore();
const { progressPct, playModeLabel, positionForDisplay, previewSeek, commitSeek, cancelSeek } = usePlayerControls();

const showQueueDrawer = ref(false);
const halftoneTone = computed<"light" | "day">(() => (appStore.resolvedTheme === "day" ? "day" : "light"));

onDeactivated(() => {
  showQueueDrawer.value = false;
});
watch(() => musicStore.vinylPlayerOpen, (open) => {
  if (open) showQueueDrawer.value = false;
});
watch(() => appStore.screenOn, (on) => {
  if (!on) showQueueDrawer.value = false;
});

function openAudioSettings() {
  showQueueDrawer.value = false;
  appStore.settingsSection = "audio";
  appStore.activeTab = "settings";
}
</script>

<template>
  <!-- Bottom Floating Optical Liquid Glass NetEase Player Capsule -->
  <footer
    @click="musicStore.vinylPlayerOpen = true"
    class="liquid-capsule relative z-20 mx-2.5 mb-2.5 flex h-[74px] shrink-0 cursor-pointer items-center justify-between gap-2 rounded-[28px] px-3.5 sm:mx-5 sm:mb-3.5 sm:h-[84px] sm:gap-3 sm:rounded-full sm:px-6"
    title="点击播放条展开黑胶唱盘与歌词"
  >
    <div class="liquid-capsule-chrome" aria-hidden="true">
      <span class="liquid-capsule-specular" />
      <span class="liquid-capsule-bottom-rim" />
    </div>

    <div
      @click.stop
      class="absolute inset-x-10 bottom-[5px] z-10 h-[3px] cursor-pointer overflow-hidden rounded-full bg-[var(--separator)] sm:inset-x-14"
    >
      <div
        class="liquid-progress-fill h-full w-full origin-left rounded-full"
        :style="{ transform: `scaleX(${Math.max(0, Math.min(1, progressPct / 100))})` }"
      />
      <input
        type="range" min="0" :max="musicStore.music.duration || 1" step="0.1"
        :value="positionForDisplay" :disabled="!musicStore.music.duration"
        aria-label="播放进度"
        class="absolute inset-x-0 -top-3.5 h-8 w-full cursor-pointer opacity-0 touch-none"
        @input="previewSeek" @change="commitSeek" @pointercancel="cancelSeek"
      />
    </div>

    <!-- Left: Rotating Mini Vinyl Disc + Track Title + Heart -->
    <div class="relative z-10 flex min-w-0 flex-1 items-center gap-2.5 sm:gap-3.5">
      <div class="group flex min-w-0 items-center gap-2.5 text-left sm:gap-3.5">
        <VinylDisc
          :cover="musicStore.music.track?.cover"
          :gradient="musicStore.currentTrackCoverGradient"
          :playing="musicStore.music.is_playing"
          size-class="h-10 w-10 sm:h-12 sm:w-12"
          padding-class="p-1.5 sm:p-2"
          class="transition-transform group-hover:scale-105"
        />

        <div class="min-w-0">
          <div class="flex items-center gap-1.5">
            <p class="truncate text-xs font-semibold text-[var(--text-primary)] sm:text-sm">
              {{ musicStore.music.track?.name || "暂无播放" }}
            </p>
            <span
              v-if="musicStore.music.track"
              class="hidden shrink-0 rounded border border-[var(--accent-text)]/45 px-1 text-[12px] font-semibold text-[var(--accent-text)] sm:inline"
            >
              SQ
            </span>
          </div>
          <p class="truncate text-[12px] text-[var(--text-secondary)] sm:text-xs">
            {{ musicStore.playbackPending && musicStore.pendingTrackId !== null ? "正在加载歌曲…" : musicStore.music.track?.artists || "点击上方卡片开始播放" }}
          </p>
        </div>
      </div>

      <button
        type="button"
        @click.stop="musicStore.toggleLike(musicStore.music.track)"
        class="hidden h-10 w-10 shrink-0 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-white/10 sm:flex"
      >
        <Heart :size="20" :class="musicStore.isLiked(musicStore.music.track?.id) ? 'fill-[var(--accent-text)] text-[var(--accent-text)]' : ''" />
      </button>
    </div>

    <!-- Center: Transport Controls -->
    <div class="relative z-10 flex shrink-0 items-center gap-1 sm:gap-4" @click.stop>
      <button
        type="button"
        @click="musicStore.cyclePlayMode()"
        class="hidden h-10 w-10 items-center justify-center rounded-full hover:bg-white/10 active:scale-95 sm:flex"
        :class="musicStore.playMode === 'list' ? 'text-[var(--text-muted)]' : 'text-[var(--accent-text)]'"
        :title="`播放模式：${playModeLabel}（点击切换）`"
      >
        <Repeat1 v-if="musicStore.playMode === 'single'" :size="18" />
        <Shuffle v-else-if="musicStore.playMode === 'shuffle'" :size="18" />
        <Repeat v-else :size="18" />
      </button>

      <button
        type="button"
        aria-label="上一首"
        :disabled="musicStore.playbackPending"
        @click="musicStore.prevTrack()"
        class="hidden h-10 w-10 items-center justify-center rounded-full text-[var(--text-primary)] active:scale-95 disabled:opacity-60 min-[390px]:flex"
      >
        <LoaderCircle v-if="musicStore.steppingDirection === 'prev'" :size="18" class="animate-spin" />
        <SkipBack v-else :size="19" class="fill-current sm:h-[20px] sm:w-[20px]" />
      </button>

      <button
        type="button"
        :aria-label="musicStore.canCancelPlayback ? '取消加载' : musicStore.displayPlaying ? '暂停' : '播放'"
        @click="musicStore.togglePlayPause()"
        class="liquid-play-btn relative flex h-10 w-10 items-center justify-center rounded-full transition-transform active:scale-95 sm:h-12 sm:w-12"
      >
        <HalftoneGlow v-if="musicStore.displayPlaying" :size="72" :tone="halftoneTone" />
        <LoaderCircle v-if="musicStore.canCancelPlayback" :size="18" class="relative z-10 animate-spin sm:h-[20px] sm:w-[20px]" />
        <Pause v-else-if="musicStore.displayPlaying" :size="18" class="relative z-10 sm:h-[20px] sm:w-[20px]" />
        <Play v-else :size="18" class="relative z-10 translate-x-0.5 fill-current sm:h-[20px] sm:w-[20px]" />
      </button>

      <button
        type="button"
        aria-label="下一首"
        :disabled="musicStore.playbackPending"
        @click="musicStore.nextTrack()"
        class="flex h-10 w-10 items-center justify-center rounded-full text-[var(--text-primary)] active:scale-95 disabled:opacity-60"
      >
        <LoaderCircle v-if="musicStore.steppingDirection === 'next'" :size="18" class="animate-spin" />
        <SkipForward v-else :size="19" class="fill-current sm:h-[20px] sm:w-[20px]" />
      </button>
    </div>

    <!-- Right: Lyrics ("词"), Queue Drawer, Shared In-Place Audio Output Picker, Volume -->
    <div class="relative z-10 flex shrink-0 items-center justify-end gap-0.5 sm:flex-1 sm:gap-2">
      <button
        type="button"
        @click.stop="musicStore.vinylPlayerOpen = true"
        class="hidden h-10 w-10 items-center justify-center rounded-xl text-sm font-semibold text-[var(--text-secondary)] hover:bg-white/10 hover:text-[var(--accent-text)] sm:flex"
        title="黑胶与歌词"
      >
        词
      </button>

      <button
        type="button"
        aria-label="播放队列"
        @click.stop="showQueueDrawer = !showQueueDrawer"
        class="flex h-10 w-10 items-center justify-center rounded-xl text-[var(--text-secondary)] hover:bg-white/10"
        :class="showQueueDrawer ? 'text-[var(--accent-text)]' : ''"
        title="播放队列"
      >
        <ListMusic :size="18" />
      </button>

      <AudioOutputPicker tone="theme" placement="top-right" compact @open-settings="showQueueDrawer = false" />

      <button
        type="button"
        aria-label="音量设置"
        @click.stop="openAudioSettings"
        class="hidden h-10 w-10 items-center justify-center rounded-xl text-[var(--text-secondary)] hover:bg-white/10 sm:flex"
        title="音量设置"
      >
        <Volume2 :size="18" />
      </button>
    </div>
  </footer>

  <!-- Click-outside backdrop + Compact Floating Queue Drawer -->
  <div
    v-if="showQueueDrawer"
    data-ghost-click-guard
    class="fixed inset-0 z-25"
    @click="showQueueDrawer = false"
  />
  <div
    v-if="showQueueDrawer"
    class="surface-chrome absolute right-5 bottom-[104px] z-30 w-80 rounded-3xl p-4"
    @click.stop
  >
    <div class="mb-3 flex items-center justify-between">
      <h4 class="text-sm font-semibold text-[var(--text-primary)]">
        播放队列 ({{ musicStore.music.queue.length }})
      </h4>
      <button type="button" @click="showQueueDrawer = false" class="rounded-lg px-2 py-1 text-xs text-[var(--text-secondary)]">
        关闭
      </button>
    </div>
    <div class="max-h-64 space-y-1.5 overflow-y-auto">
      <button
        v-for="(song, idx) in musicStore.music.queue"
        :key="song.id"
        type="button"
        @click="musicStore.playTrack(song)"
        class="flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-xs transition-colors hover:bg-white/10"
        :class="idx === musicStore.music.queue_index ? 'bg-[var(--accent-soft)] text-[var(--accent-text)]' : 'text-[var(--text-primary)]'"
      >
        <span class="truncate font-medium">{{ song.name }}</span>
        <LoaderCircle v-if="musicStore.pendingTrackId === song.id" :size="14" class="ml-2 shrink-0 animate-spin text-[var(--accent-text)]" />
        <span v-else class="ml-2 shrink-0 text-[var(--text-muted)]">{{ song.artists }}</span>
      </button>
    </div>
  </div>
</template>
