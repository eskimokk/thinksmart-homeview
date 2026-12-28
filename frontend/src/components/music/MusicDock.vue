<script setup lang="ts">
import { onDeactivated, ref, watch } from "vue";
import {
  Bluetooth,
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
import VinylDisc from "../VinylDisc.vue";
import { usePlayerControls } from "../../composables/usePlayerControls";
import { useAppStore } from "../../stores/app";
import { useMusicStore } from "../../stores/music";

const appStore = useAppStore();
const musicStore = useMusicStore();
const { progressPct, playModeLabel, positionForDisplay, previewSeek, commitSeek, cancelSeek } = usePlayerControls();

const showQueueDrawer = ref(false);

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
  <!-- Bottom Persistent NetEase Player Dock -->
  <footer
    @click="musicStore.vinylPlayerOpen = true"
    class="relative z-20 flex h-[96px] shrink-0 cursor-pointer items-center justify-between border-t border-[var(--border-subtle)] px-5"
    style="background: var(--music-dock)"
    title="点击播放条展开黑胶唱盘与歌词"
  >
    <div
      @click.stop
      class="absolute inset-x-0 top-0 h-1.5 cursor-pointer bg-black/10 dark:bg-white/10"
    >
      <div class="h-full bg-[var(--accent-fill)]" :style="{ width: `${progressPct}%` }" />
      <input
        type="range" min="0" :max="musicStore.music.duration || 1" step="0.1"
        :value="positionForDisplay" :disabled="!musicStore.music.duration"
        aria-label="播放进度"
        class="absolute inset-x-0 -top-3 h-8 w-full cursor-pointer opacity-0 touch-none"
        @input="previewSeek" @change="commitSeek" @pointercancel="cancelSeek"
      />
    </div>

    <!-- Left: Rotating Mini Vinyl Disc + Track Title + Heart -->
    <div class="flex min-w-0 flex-1 items-center gap-3.5">
      <div class="group flex min-w-0 items-center gap-3.5 text-left">
        <VinylDisc
          :cover="musicStore.music.track?.cover"
          :gradient="musicStore.currentTrackCoverGradient"
          :playing="musicStore.music.is_playing"
          class="transition-transform group-hover:scale-105"
        />

        <div class="min-w-0">
          <div class="flex items-center gap-1.5">
            <p class="truncate text-sm font-semibold text-[var(--text-primary)]">
              {{ musicStore.music.track?.name || "暂无播放" }}
            </p>
            <span
              v-if="musicStore.music.track"
              class="shrink-0 rounded border border-[var(--accent-text)]/45 px-1 text-[13px] font-semibold text-[var(--accent-text)]"
            >
              SQ
            </span>
          </div>
          <p class="truncate text-xs text-[var(--text-secondary)]">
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
    <div class="flex shrink-0 items-center gap-4" @click.stop>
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
        :disabled="musicStore.playbackPending"
        @click="musicStore.prevTrack()"
        class="flex h-10 w-10 items-center justify-center rounded-full text-[var(--text-primary)] active:scale-95 disabled:opacity-60"
      >
        <LoaderCircle v-if="musicStore.steppingDirection === 'prev'" :size="18" class="animate-spin" />
        <SkipBack v-else :size="20" class="fill-current" />
      </button>

      <button
        type="button"
        @click="musicStore.togglePlayPause()"
        class="flex h-12 w-12 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white shadow-md transition-transform active:scale-95"
      >
        <LoaderCircle v-if="musicStore.playbackPending && musicStore.pendingTrackId !== null" :size="20" class="animate-spin" />
        <Pause v-else-if="musicStore.displayPlaying" :size="20" />
        <Play v-else :size="20" class="translate-x-0.5 fill-current" />
      </button>

      <button
        type="button"
        :disabled="musicStore.playbackPending"
        @click="musicStore.nextTrack()"
        class="flex h-10 w-10 items-center justify-center rounded-full text-[var(--text-primary)] active:scale-95 disabled:opacity-60"
      >
        <LoaderCircle v-if="musicStore.steppingDirection === 'next'" :size="18" class="animate-spin" />
        <SkipForward v-else :size="20" class="fill-current" />
      </button>
    </div>

    <!-- Right: Lyrics ("词"), Queue Drawer, Bluetooth, Volume -->
    <div class="flex flex-1 items-center justify-end gap-2">
      <button
        type="button"
        @click.stop="musicStore.vinylPlayerOpen = true"
        class="flex h-10 w-10 items-center justify-center rounded-xl text-sm font-semibold text-[var(--text-secondary)] hover:bg-white/10 hover:text-[var(--accent-text)]"
        title="黑胶与歌词"
      >
        词
      </button>

      <button
        type="button"
        @click.stop="showQueueDrawer = !showQueueDrawer"
        class="flex h-10 w-10 items-center justify-center rounded-xl text-[var(--text-secondary)] hover:bg-white/10"
        :class="showQueueDrawer ? 'text-[var(--accent-text)]' : ''"
        title="播放队列"
      >
        <ListMusic :size="18" />
      </button>

      <button
        type="button"
        @click.stop="openAudioSettings"
        class="hidden h-10 w-10 items-center justify-center rounded-xl text-[var(--text-secondary)] hover:bg-white/10 hover:text-[var(--accent-text)] sm:flex"
        title="蓝牙音箱与音频输出"
      >
        <Bluetooth :size="17" />
      </button>

      <button
        type="button"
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
