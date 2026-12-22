<script setup lang="ts">
import { computed, ref } from "vue";
import { Calendar, ChevronRight, Headphones, Mic, Play, QrCode, RefreshCw, Search } from "lucide-vue-next";
import { apiGet, type NetEasePlaylist, type Track } from "../api/client";
import NetEaseQrPanel from "../components/NetEaseQrPanel.vue";
import MusicDock from "../components/music/MusicDock.vue";
import MusicSidebar, { type MusicSubView } from "../components/music/MusicSidebar.vue";
import MusicTrackList from "../components/music/MusicTrackList.vue";
import { usePlayerControls } from "../composables/usePlayerControls";
import {
  DEMO_TRACKS,
  FEATURE_CARDS,
  RECOMMEND_PLAYLISTS,
  findDemoTrack,
  type PlaylistCardItem,
} from "../data/musicPreview";
import { useAppStore } from "../stores/app";
import { useMusicStore } from "../stores/music";

const appStore = useAppStore();
const musicStore = useMusicStore();
const { formatPlayCount } = usePlayerControls();

const subView = ref<MusicSubView>("discover");
const activePlaylistTitle = ref<string>("");
const activePlaylistSongs = ref<Track[]>([]);
const playlistLoading = ref(false);

const query = ref("");
const searching = ref(false);
const searchResults = ref<Track[]>([]);
const searchNote = ref("");

const featureCards = FEATURE_CARDS;

const displayTrackList = computed<Track[]>(() => {
  if (subView.value === "daily") return musicStore.isDemoMusic ? DEMO_TRACKS : musicStore.dailySongs;
  if (subView.value === "liked") return musicStore.likedTracks;
  if (subView.value === "recent") return musicStore.isDemoMusic ? musicStore.music.queue : musicStore.music.recent_tracks || [];
  if (subView.value === "playlist") return activePlaylistSongs.value;
  return searchResults.value;
});

const trackListTitle = computed(() => {
  if (subView.value === "daily") return "每日歌曲推荐";
  if (subView.value === "liked") return "我喜欢的音乐";
  if (subView.value === "recent") return "最近播放";
  if (subView.value === "playlist") return activePlaylistTitle.value || "精选歌单";
  return "搜索结果";
});

async function doSearch() {
  const q = query.value.trim();
  if (!q) return;
  subView.value = "search";
  searching.value = true;
  searchNote.value = "";
  try {
    const res = await apiGet<{ songs: Track[] }>(`/api/music/search?q=${encodeURIComponent(q)}`);
    if (!musicStore.isDemoMusic || res.songs?.length) {
      searchResults.value = res.songs || [];
      searchNote.value = searchResults.value.length ? "" : "没有找到匹配的歌曲";
      return;
    }
  } catch {
    if (!musicStore.isDemoMusic) {
      searchResults.value = [];
      searchNote.value = "搜索失败，请检查网络后重试";
      return;
    }
  } finally {
    searching.value = false;
  }

  const lowered = q.toLowerCase();
  const matched = DEMO_TRACKS.filter(
    (t) =>
      t.name.toLowerCase().includes(lowered) ||
      t.artists.toLowerCase().includes(lowered) ||
      (t.album || "").toLowerCase().includes(lowered),
  );
  searchResults.value = matched.length ? matched : DEMO_TRACKS;
  searchNote.value = "离线预览匹配结果（启动后端即可搜索完整网易云曲库）";
}

async function openFeatureCard(cardId: string, trackId: number) {
  if (!musicStore.isDemoMusic) {
    if (cardId === "daily") {
      subView.value = "daily";
    } else if (cardId === "heartbeat") {
      activePlaylistTitle.value = "心动模式";
      activePlaylistSongs.value = [
        ...new Map([...musicStore.likedTracks, ...musicStore.similarTracks].map((track) => [track.id, track])).values(),
      ];
      subView.value = "playlist";
    } else if (cardId === "similar") {
      activePlaylistTitle.value = "相似歌曲";
      activePlaylistSongs.value = musicStore.similarTracks;
      subView.value = "playlist";
    } else if (cardId === "roam" || cardId === "radar") {
      activePlaylistTitle.value = cardId === "roam" ? "私人漫游" : "私人雷达";
      activePlaylistSongs.value = [];
      subView.value = "playlist";
      playlistLoading.value = true;
      try {
        const path = cardId === "roam" ? "/api/music/personal-fm" : "/api/music/radar";
        const res = await apiGet<{ songs: Track[] }>(path);
        activePlaylistSongs.value = res.songs || [];
      } catch {
        activePlaylistSongs.value = [];
      } finally {
        playlistLoading.value = false;
      }
    }
    return;
  }
  const track = findDemoTrack(trackId);
  if (track) void musicStore.playTrack(track, false);
}

async function openRealPlaylist(pl: NetEasePlaylist) {
  activePlaylistTitle.value = pl.name;
  subView.value = "playlist";
  playlistLoading.value = true;
  activePlaylistSongs.value = [];
  try {
    const res = await apiGet<{ songs: Track[] }>(`/api/music/playlist/${pl.id}`);
    activePlaylistSongs.value = res.songs || [];
  } finally {
    playlistLoading.value = false;
  }
}

function openDemoPlaylist(pl: PlaylistCardItem) {
  activePlaylistTitle.value = pl.title;
  activePlaylistSongs.value = pl.trackIds
    .map((id) => findDemoTrack(id))
    .filter((t): t is NonNullable<typeof t> => Boolean(t));
  subView.value = "playlist";
}
</script>

<template>
  <section class="relative flex h-full w-full flex-col overflow-hidden">
    <!-- Upper Area: NetEase Left Sidebar + Main Scrollable Discovery/List Canvas -->
    <div class="flex min-h-0 flex-1 overflow-hidden">
      <MusicSidebar
        :sub-view="subView"
        :active-playlist-title="activePlaylistTitle"
        @update:sub-view="subView = $event"
        @open-real-playlist="openRealPlaylist"
        @open-demo-playlist="openDemoPlaylist"
      />

      <!-- Main Right Canvas -->
      <div class="flex min-w-0 flex-1 flex-col overflow-hidden" style="background: var(--music-canvas)">
        <!-- Top Search & Mobile Account Bar -->
        <header class="flex shrink-0 items-center justify-between gap-3 px-6 pt-5 pb-3">
          <form class="flex max-w-md flex-1 items-center gap-2" @submit.prevent="doSearch">
            <div class="glass-card flex h-10 flex-1 items-center gap-2 rounded-full px-3.5">
              <Search :size="16" class="shrink-0 text-[var(--text-muted)]" />
              <input
                v-model="query"
                type="text"
                placeholder="搜索歌名、歌手，如：陈奕迅 / 赵雷"
                class="w-full bg-transparent text-sm text-[var(--text-primary)] placeholder-[var(--text-muted)] outline-none"
              />
            </div>
            <button
              type="button"
              @click="appStore.openVoiceOverlay()"
              class="glass-card flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-[var(--text-secondary)] active:scale-95"
              title="语音点歌"
            >
              <Mic :size="16" />
            </button>
          </form>

          <button
            type="button"
            @click="subView = 'qr'"
            class="glass-card flex h-9 items-center gap-2 rounded-full px-3 text-xs text-[var(--text-secondary)] md:hidden"
          >
            <img
              v-if="musicStore.music.logged_in && musicStore.music.user?.avatar_url"
              :src="musicStore.music.user.avatar_url"
              alt=""
              class="h-5 w-5 rounded-full object-cover"
            />
            <QrCode v-else :size="14" />
            <span>{{ musicStore.music.logged_in && musicStore.music.user ? musicStore.music.user.nickname : "扫码登录" }}</span>
          </button>
        </header>

        <!-- Error Toast -->
        <div
          v-if="musicStore.playError"
          class="mx-6 mb-2 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-300"
        >
          {{ musicStore.playError }}
        </div>

        <!-- Scrollable Content Body -->
        <div class="min-h-0 flex-1 overflow-y-auto px-6 pb-6">
          <!-- 1. Discover View -->
          <div v-if="subView === 'discover'" class="space-y-6 pt-1">
            <!-- Row 1: 5 Tall Feature Recommendation Cards -->
            <div class="grid grid-cols-2 gap-3.5 sm:grid-cols-3 lg:grid-cols-5">
              <button
                v-for="card in featureCards"
                :key="card.id"
                type="button"
                @click="openFeatureCard(card.id, card.trackId)"
                class="group relative flex h-[220px] flex-col justify-between overflow-hidden rounded-2xl text-left shadow-sm transition-transform active:scale-[0.98]"
                :style="{ background: card.coverGradient }"
              >
                <div class="flex items-center gap-1.5 p-3 text-xs font-semibold text-white drop-shadow">
                  <Calendar v-if="card.id === 'daily'" :size="14" />
                  <span>{{ card.badge }}</span>
                </div>

                <div class="px-3 text-center">
                  <p
                    class="text-base font-bold tracking-wide drop-shadow"
                    :class="card.id === 'daily' ? 'text-slate-700' : 'text-white/95'"
                  >
                    {{
                      card.id === "daily" && musicStore.dailySongs.length
                        ? musicStore.dailySongs[0].artists
                        : musicStore.isDemoMusic ? card.title : card.badge
                    }}
                  </p>
                </div>

                <div class="relative px-3 py-2.5 text-white" :style="{ background: card.footerBg }">
                  <p class="line-clamp-2 text-[16px] leading-relaxed font-medium text-white/95">
                    {{
                      card.id === "daily" && musicStore.dailySongs.length
                        ? `每日推荐 | 从「${musicStore.dailySongs[0].name}」听起`
                        : musicStore.isDemoMusic
                          ? card.subtitle
                          : card.id === "heartbeat"
                            ? "我喜欢的音乐"
                            : card.id === "similar"
                              ? "根据当前歌曲推荐"
                              : card.id === "roam"
                                ? "登录后获取私人 FM"
                                : card.id === "radar"
                                  ? "登录后获取雷达歌单"
                                  : "登录后获取每日推荐"
                    }}
                  </p>
                </div>
              </button>
            </div>

            <!-- Row 2: 推荐歌单 > -->
            <div>
              <div class="mb-3.5 flex items-center justify-between">
                <span class="flex items-center gap-1 text-lg font-bold text-[var(--text-primary)]">
                  <span>推荐歌单</span>
                  <ChevronRight :size="18" class="text-[var(--text-muted)]" />
                </span>
                <button
                  type="button"
                  @click="musicStore.refreshMusic()"
                  class="flex h-8 w-8 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-white/10"
                  title="刷新推荐"
                >
                  <RefreshCw :size="15" />
                </button>
              </div>

              <div
                v-if="musicStore.recommendPlaylists.length"
                class="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5"
              >
                <button
                  v-for="pl in musicStore.recommendPlaylists.slice(0, 10)"
                  :key="pl.id"
                  type="button"
                  @click="openRealPlaylist(pl)"
                  class="group text-left transition-transform active:scale-[0.98]"
                >
                  <div class="relative aspect-square w-full overflow-hidden rounded-2xl bg-black/20 shadow-sm">
                    <img :src="pl.cover" alt="" class="h-full w-full object-cover" />
                    <span
                      v-if="pl.play_count"
                      class="absolute top-2.5 left-2.5 inline-flex items-center gap-1 rounded-full bg-black/45 px-2 py-0.5 text-[14px] font-medium text-white"
                    >
                      <Headphones :size="10" />
                      {{ formatPlayCount(pl.play_count) }}
                    </span>
                    <span
                      class="absolute right-2.5 bottom-2.5 flex h-8 w-8 items-center justify-center rounded-full bg-white/90 text-[#fc3d49] opacity-90 shadow transition-transform group-hover:scale-105"
                    >
                      <Play :size="14" class="translate-x-0.5 fill-current" />
                    </span>
                  </div>
                  <p class="mt-2 line-clamp-2 text-xs leading-snug font-medium text-[var(--text-primary)]">
                    {{ pl.name }}
                  </p>
                </button>
              </div>

              <div v-else-if="musicStore.isDemoMusic" class="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5">
                <button
                  v-for="pl in RECOMMEND_PLAYLISTS"
                  :key="pl.id"
                  type="button"
                  @click="openDemoPlaylist(pl)"
                  class="group text-left transition-transform active:scale-[0.98]"
                >
                  <div
                    class="relative aspect-square w-full overflow-hidden rounded-2xl p-3 shadow-sm"
                    :style="{ background: pl.coverGradient }"
                  >
                    <span
                      class="inline-flex items-center gap-1 rounded-full bg-black/35 px-2 py-0.5 text-[14px] font-medium text-white"
                    >
                      <Headphones :size="10" />
                      {{ pl.playCount }}
                    </span>
                    <div class="absolute inset-x-3 bottom-3 flex items-end justify-between">
                      <span class="text-xs font-bold tracking-wider text-white/85 drop-shadow">
                        {{ pl.accentText }}
                      </span>
                      <span
                        class="flex h-8 w-8 items-center justify-center rounded-full bg-white/90 text-[#fc3d49] opacity-90 shadow transition-transform group-hover:scale-105"
                      >
                        <Play :size="14" class="translate-x-0.5 fill-current" />
                      </span>
                    </div>
                  </div>
                  <p class="mt-2 line-clamp-2 text-xs leading-snug font-medium text-[var(--text-primary)]">
                    {{ pl.title }}
                  </p>
                </button>
              </div>
            </div>
          </div>

          <!-- 2. QR Login / Account View -->
          <div v-else-if="subView === 'qr'" class="flex h-full items-center justify-center">
            <NetEaseQrPanel @done="subView = 'discover'" />
          </div>

          <!-- 3. Track List View -->
          <MusicTrackList
            v-else
            :title="trackListTitle"
            :subtitle="subView === 'search' ? searchNote : ''"
            :tracks="displayTrackList"
            :loading="searching || playlistLoading"
          />
        </div>
      </div>
    </div>

    <MusicDock />
  </section>
</template>
