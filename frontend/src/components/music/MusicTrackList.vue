<script setup lang="ts">
import { Heart, LoaderCircle, Play } from "lucide-vue-next";
import type { Track } from "../../api/client";
import { usePlayerControls } from "../../composables/usePlayerControls";
import { findDemoTrack } from "../../data/musicPreview";
import { useMusicStore } from "../../stores/music";
import { coverThumbnail } from "../../utils/coverThumbnail";

defineProps<{
  title: string;
  subtitle?: string;
  emptyText?: string;
  tracks: Track[];
  loading: boolean;
}>();

const musicStore = useMusicStore();
const { formatClockDuration } = usePlayerControls();
</script>

<template>
  <div class="space-y-4 pt-1">
    <div class="flex items-center justify-between">
      <div>
        <h2 class="text-xl font-bold text-[var(--text-primary)]">{{ title }}</h2>
        <p v-if="subtitle" class="mt-1 text-xs text-[var(--text-muted)]">{{ subtitle }}</p>
      </div>

      <button
        v-if="tracks.length"
        type="button"
        @click="musicStore.playTrack(tracks[0], false, { queue: tracks, skipUnavailable: true })"
        class="flex h-10 items-center gap-1.5 rounded-full bg-[var(--accent-fill)] px-5 text-xs font-semibold text-white shadow-sm active:scale-95"
      >
        <Play :size="14" class="fill-current" />
        <span>播放全部</span>
      </button>
    </div>

    <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
      <div
        v-for="(song, idx) in tracks"
        :key="song.id"
        role="button"
        @click="musicStore.playTrack(song, false, { queue: tracks })"
        class="flex cursor-pointer items-center justify-between gap-3 px-4 py-3 transition-colors hover:bg-white/5"
        :class="musicStore.pendingTrackId === song.id || musicStore.music.track?.id === song.id ? 'bg-[var(--accent-soft)]' : ''"
      >
        <div class="flex min-w-0 flex-1 items-center gap-3.5">
          <span class="tabular-clock w-6 text-center text-xs text-[var(--text-muted)]">
            {{ String(idx + 1).padStart(2, "0") }}
          </span>
          <div
            class="h-11 w-11 shrink-0 overflow-hidden rounded-xl"
            :style="
              song.cover
                ? {}
                : { background: findDemoTrack(song.id)?.coverGradient || 'linear-gradient(135deg,#d9263e,#fb923c)' }
            "
          >
            <img v-if="song.cover" :src="coverThumbnail(song.cover, 96)" alt="" loading="lazy" decoding="async" class="h-full w-full object-cover" />
          </div>
          <div class="min-w-0">
            <p
              class="truncate text-sm font-medium"
              :class="musicStore.music.track?.id === song.id ? 'text-[var(--accent-text)]' : 'text-[var(--text-primary)]'"
            >
              {{ song.name }}
            </p>
            <p class="truncate text-xs text-[var(--text-secondary)]">
              {{ song.artists }} <span v-if="song.album">· {{ song.album }}</span>
            </p>
          </div>
        </div>

        <div class="flex shrink-0 items-center gap-3">
          <button
            type="button"
            @click.stop="musicStore.toggleLike(song)"
            class="flex h-10 w-10 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-white/10"
          >
            <Heart :size="17" :class="musicStore.isLiked(song.id) ? 'fill-[var(--accent-text)] text-[var(--accent-text)]' : ''" />
          </button>
          <span class="tabular-clock hidden w-12 text-right text-xs text-[var(--text-muted)] sm:inline">
            {{ formatClockDuration(song.duration || findDemoTrack(song.id)?.duration, "--:--") }}
          </span>
          <button
            type="button"
            @click.stop="musicStore.playTrack(song, false, { queue: tracks })"
            class="flex h-10 w-10 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[var(--accent-text)]"
            title="播放"
          >
            <LoaderCircle v-if="musicStore.pendingTrackId === song.id" :size="17" class="animate-spin" />
            <Play v-else :size="15" class="translate-x-0.5 fill-current" />
          </button>
        </div>
      </div>

      <div
        v-if="!tracks.length"
        class="flex h-44 items-center justify-center text-sm text-[var(--text-muted)]"
      >
        {{ loading ? "加载中…" : emptyText || "暂无歌曲" }}
      </div>
    </div>
  </div>
</template>
