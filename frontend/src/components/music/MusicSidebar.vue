<script setup lang="ts">
import { Calendar, Clock3, Compass, Disc3, Heart, Home, QrCode } from "lucide-vue-next";
import type { NetEasePlaylist } from "../../api/client";
import { RECOMMEND_PLAYLISTS, type PlaylistCardItem } from "../../data/musicPreview";
import { useMusicStore } from "../../stores/music";
import { coverThumbnail } from "../../utils/coverThumbnail";

export type MusicSubView = "discover" | "search" | "daily" | "liked" | "recent" | "playlist" | "qr";

defineProps<{
  subView: MusicSubView;
  activePlaylistKey: string;
}>();

const emit = defineEmits<{
  "update:subView": [view: MusicSubView];
  "open-real-playlist": [playlist: NetEasePlaylist];
  "open-demo-playlist": [playlist: PlaylistCardItem];
}>();

const musicStore = useMusicStore();
</script>

<template>
  <aside
    class="hidden w-[252px] shrink-0 flex-col justify-between border-r border-[var(--border-subtle)] px-4 py-5 md:flex"
    style="background: var(--music-sidebar)"
  >
    <div class="space-y-5 overflow-y-auto">
      <!-- Brand Mark -->
      <div class="flex items-center gap-3 px-2">
        <div class="flex h-9 w-9 items-center justify-center rounded-full bg-[#fc3d49] text-white shadow-sm">
          <Disc3 :size="20" />
        </div>
        <span class="text-base font-bold tracking-tight text-[var(--text-primary)]">网易云音乐</span>
      </div>

      <!-- Primary Nav -->
      <div class="space-y-1.5">
        <button
          v-for="item in [
            { key: 'discover' as MusicSubView, label: '推荐', icon: Home },
            { key: 'search' as MusicSubView, label: '搜索发现', icon: Compass },
          ]"
          :key="item.key"
          type="button"
          @click="emit('update:subView', item.key)"
          class="flex h-12 w-full items-center gap-3 rounded-xl px-3.5 text-sm font-medium transition-all"
          :class="
            subView === item.key
              ? 'bg-gradient-to-r from-[#fc3d49] to-[#ff546b] text-white shadow-sm'
              : 'text-[var(--text-secondary)] hover:bg-black/5 dark:hover:bg-white/5'
          "
        >
          <component :is="item.icon" :size="20" />
          <span>{{ item.label }}</span>
        </button>
      </div>

      <!-- My Library -->
      <div class="space-y-1.5 border-t border-[var(--border-subtle)] pt-4">
        <p class="px-3 pb-1 text-[16px] font-medium text-[var(--text-muted)]">我的</p>
        <button
          v-if="musicStore.dailySongs.length"
          type="button"
          @click="emit('update:subView', 'daily')"
          class="flex h-11 w-full items-center gap-3 rounded-xl px-3 text-sm transition-colors"
          :class="
            subView === 'daily'
              ? 'bg-[var(--netease-red-soft)] font-semibold text-[#fc3d49]'
              : 'text-[var(--text-secondary)] hover:bg-white/5'
          "
        >
          <Calendar :size="18" />
          <span class="truncate">每日推荐</span>
        </button>

        <button
          type="button"
          @click="emit('update:subView', 'liked')"
          class="flex h-11 w-full items-center gap-3 rounded-xl px-3 text-sm transition-colors"
          :class="
            subView === 'liked'
              ? 'bg-[var(--netease-red-soft)] font-semibold text-[#fc3d49]'
              : 'text-[var(--text-secondary)] hover:bg-white/5'
          "
        >
          <Heart :size="18" />
          <span class="truncate">我喜欢的音乐</span>
        </button>

        <button
          type="button"
          @click="emit('update:subView', 'recent')"
          class="flex h-11 w-full items-center gap-3 rounded-xl px-3 text-sm transition-colors"
          :class="
            subView === 'recent'
              ? 'bg-[var(--netease-red-soft)] font-semibold text-[#fc3d49]'
              : 'text-[var(--text-secondary)] hover:bg-white/5'
          "
        >
          <Clock3 :size="18" />
          <span class="truncate">最近播放</span>
        </button>
      </div>

      <!-- User Playlists -->
      <div class="space-y-1.5 border-t border-[var(--border-subtle)] pt-4">
        <p class="px-3 pb-1 text-[16px] font-medium text-[var(--text-muted)]">
          {{ musicStore.userPlaylists.length ? "我的歌单" : "推荐歌单" }}
        </p>
        <template v-if="musicStore.userPlaylists.length">
          <button
            v-for="pl in musicStore.userPlaylists.slice(0, 6)"
            :key="pl.id"
            type="button"
            @click="emit('open-real-playlist', pl)"
            class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2.5 text-left text-xs transition-colors"
            :class="
              subView === 'playlist' && activePlaylistKey === `playlist:${pl.id}`
                ? 'bg-[var(--netease-red-soft)] font-medium text-[#fc3d49]'
                : 'text-[var(--text-secondary)] hover:bg-white/5'
            "
          >
            <img v-if="pl.cover" :src="coverThumbnail(pl.cover, 96)" alt="" loading="lazy" decoding="async" class="h-8 w-8 shrink-0 rounded-lg object-cover" />
            <span class="line-clamp-1">{{ pl.name }}</span>
          </button>
        </template>
        <template v-else-if="musicStore.isDemoMusic">
          <button
            v-for="pl in RECOMMEND_PLAYLISTS.slice(0, 3)"
            :key="pl.id"
            type="button"
            @click="emit('open-demo-playlist', pl)"
            class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2.5 text-left text-xs transition-colors"
            :class="
              subView === 'playlist' && activePlaylistKey === `demo:${pl.id}`
                ? 'bg-[var(--netease-red-soft)] font-medium text-[#fc3d49]'
                : 'text-[var(--text-secondary)] hover:bg-white/5'
            "
          >
            <div class="h-8 w-8 shrink-0 rounded-lg" :style="{ background: pl.coverGradient }" />
            <span class="line-clamp-1">{{ pl.title }}</span>
          </button>
        </template>
      </div>
    </div>

    <!-- Bottom Account / QR Login Entry -->
    <button
      type="button"
      @click="emit('update:subView', 'qr')"
      class="glass-card mt-3 flex h-11 items-center justify-center gap-2 rounded-xl px-2.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
      :class="subView === 'qr' ? 'border-[#fc3d49]/50 text-[#fc3d49]' : ''"
    >
      <img
        v-if="musicStore.music.logged_in && musicStore.music.user?.avatar_url"
        :src="coverThumbnail(musicStore.music.user.avatar_url, 96)"
        alt=""
        class="h-6 w-6 rounded-full object-cover"
      />
      <QrCode v-else :size="15" />
      <span class="truncate">
        {{ musicStore.music.logged_in && musicStore.music.user ? musicStore.music.user.nickname : "扫码登录网易云" }}
      </span>
    </button>
  </aside>
</template>
