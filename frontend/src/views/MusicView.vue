<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import {
  Bluetooth,
  Calendar,
  ChevronRight,
  Clock3,
  Compass,
  Disc3,
  Headphones,
  Heart,
  Home,
  ListMusic,
  LogOut,
  Mic,
  Pause,
  Play,
  QrCode,
  RefreshCw,
  Repeat,
  Search,
  SkipBack,
  SkipForward,
  Volume2,
} from "lucide-vue-next";
import { apiGet, apiPost, type NetEasePlaylist, type Track } from "../api/client";
import {
  DEMO_TRACKS,
  FEATURE_CARDS,
  RECOMMEND_PLAYLISTS,
  findDemoTrack,
  type PlaylistCardItem,
} from "../data/musicPreview";
import { useAppStore } from "../stores/app";

const store = useAppStore();

type MusicSubView = "discover" | "search" | "daily" | "liked" | "recent" | "playlist" | "qr";
const subView = ref<MusicSubView>("discover");
const activePlaylistTitle = ref<string>("");
const activePlaylistSongs = ref<Track[]>([]);
const playlistLoading = ref(false);
const showQueueDrawer = ref(false);

const query = ref("");
const searching = ref(false);
const searchResults = ref<Track[]>([]);
const searchNote = ref("");

const qrImage = ref("");
const qrUrl = ref("");
const qrStatus = ref("");
const qrUnikey = ref("");
let qrPollTimer: number | null = null;

function stopQrPolling() {
  if (qrPollTimer !== null) {
    window.clearInterval(qrPollTimer);
    qrPollTimer = null;
  }
}

watch(subView, (next) => {
  if (next !== "qr") {
    stopQrPolling();
  } else if (!store.music.logged_in && !qrImage.value) {
    void fetchQrCode();
  }
});

onUnmounted(() => {
  stopQrPolling();
});

const progressPct = computed(() => {
  if (!store.music.duration || store.music.duration <= 0) return 0;
  return Math.min(100, Math.max(0, (store.music.position / store.music.duration) * 100));
});

const likedTracks = computed(() =>
  DEMO_TRACKS.filter((t) => store.likedTrackIds.includes(t.id)),
);

const displayTrackList = computed<Track[]>(() => {
  if (subView.value === "daily") return store.dailySongs.length ? store.dailySongs : DEMO_TRACKS;
  if (subView.value === "liked") return likedTracks.value;
  if (subView.value === "recent") return store.music.queue;
  if (subView.value === "playlist") return activePlaylistSongs.value;
  return searchResults.value;
});

function formatPlayCount(count?: number): string {
  if (!count) return "";
  if (count >= 100000000) return `${(count / 100000000).toFixed(1)}亿`;
  if (count >= 10000) return `${(count / 10000).toFixed(1)}万`;
  return String(count);
}

function formatDuration(sec?: number): string {
  if (!sec || sec <= 0) return "--:--";
  const s = Math.floor(sec);
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

async function doSearch() {
  const q = query.value.trim();
  if (!q) return;
  subView.value = "search";
  searching.value = true;
  searchNote.value = "";
  try {
    const res = await apiGet<{ songs: Track[] }>(`/api/music/search?q=${encodeURIComponent(q)}`);
    if (res.songs && res.songs.length) {
      searchResults.value = res.songs;
      return;
    }
  } catch {
    // fallback to local preview filter below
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

function openFeatureCard(cardId: string, trackId: number) {
  if (cardId === "daily" && store.dailySongs.length) {
    subView.value = "daily";
    return;
  }
  const track = findDemoTrack(trackId);
  if (track) {
    void store.playTrack(track, false);
  }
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

function handleDockProgressClick(event: MouseEvent) {
  const target = event.currentTarget as HTMLElement;
  const rect = target.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  store.seekPosition(ratio * (store.music.duration || 1));
}

async function fetchQrCode() {
  stopQrPolling();
  qrStatus.value = "正在生成网易云登录二维码…";
  qrImage.value = "";
  try {
    const res = await apiGet<{
      available: boolean;
      unikey?: string;
      qr_url?: string;
      qr_image?: string;
      error?: string;
    }>("/api/music/qr/new");
    if (!res.available || res.error) {
      qrStatus.value = res.error || "后端未安装 pyncm";
      return;
    }
    qrUnikey.value = res.unikey || "";
    qrUrl.value = res.qr_url || "";
    qrImage.value = res.qr_image || "";
    qrStatus.value = "请打开手机网易云音乐 App 扫码登录";

    qrPollTimer = window.setInterval(() => {
      void checkQrStatus();
    }, 2000);
  } catch {
    qrStatus.value = "当前后端未运行，启动 FastAPI 后端后即可获取真实网易云二维码";
  }
}

async function checkQrStatus() {
  if (!qrUnikey.value) return;
  try {
    const res = await apiGet<{ code?: number; message?: string; logged_in?: boolean }>(
      `/api/music/qr/check?unikey=${encodeURIComponent(qrUnikey.value)}`,
    );
    qrStatus.value = res.message || `状态码：${res.code ?? "未知"}`;
    if (res.code === 803 || res.logged_in) {
      stopQrPolling();
      await store.refreshMusic();
      subView.value = "discover";
    } else if (res.code === 800) {
      stopQrPolling();
    }
  } catch {
    // ignore transient poll error
  }
}

async function handleLogout() {
  await apiPost("/api/music/logout");
  qrImage.value = "";
  qrUnikey.value = "";
  await store.refreshMusic();
  await fetchQrCode();
}
</script>

<template>
  <section class="relative flex h-full w-full flex-col overflow-hidden">
    <!-- Upper Area: NetEase Left Sidebar + Main Scrollable Discovery/List Canvas -->
    <div class="flex min-h-0 flex-1 overflow-hidden">
      <!-- NetEase-style Left Secondary Sidebar -->
      <aside
        class="hidden w-[198px] shrink-0 flex-col justify-between border-r border-[var(--border-subtle)] px-3.5 py-5 md:flex"
        style="background: var(--music-sidebar)"
      >
        <div class="space-y-5 overflow-y-auto">
          <!-- Brand Mark -->
          <div class="flex items-center gap-2.5 px-2">
            <div class="flex h-8 w-8 items-center justify-center rounded-full bg-[#fc3d49] text-white shadow-sm">
              <Disc3 :size="18" />
            </div>
            <span class="text-base font-bold tracking-tight text-[var(--text-primary)]">网易云音乐</span>
          </div>

          <!-- Primary Nav -->
          <div class="space-y-1">
            <button
              v-for="item in [
                { key: 'discover', label: '推荐', icon: Home },
                { key: 'search', label: '搜索发现', icon: Compass },
              ]"
              :key="item.key"
              type="button"
              @click="subView = item.key as MusicSubView"
              class="flex h-11 w-full items-center gap-3 rounded-xl px-3.5 text-sm font-medium transition-all"
              :class="
                subView === item.key
                  ? 'bg-gradient-to-r from-[#fc3d49] to-[#ff546b] text-white shadow-sm'
                  : 'text-[var(--text-secondary)] hover:bg-black/5 dark:hover:bg-white/5'
              "
            >
              <component :is="item.icon" :size="18" />
              <span>{{ item.label }}</span>
            </button>
          </div>

          <!-- My Library -->
          <div class="space-y-1 border-t border-[var(--border-subtle)] pt-4">
            <p class="px-3 pb-1 text-[11px] font-medium text-[var(--text-muted)]">我的</p>
            <button
              v-if="store.dailySongs.length"
              type="button"
              @click="subView = 'daily'"
              class="flex h-10 w-full items-center gap-3 rounded-xl px-3 text-sm transition-colors"
              :class="
                subView === 'daily'
                  ? 'bg-[var(--netease-red-soft)] font-semibold text-[#fc3d49]'
                  : 'text-[var(--text-secondary)] hover:bg-white/5'
              "
            >
              <Calendar :size="16" />
              <span class="truncate">每日推荐</span>
            </button>

            <button
              type="button"
              @click="subView = 'liked'"
              class="flex h-10 w-full items-center gap-3 rounded-xl px-3 text-sm transition-colors"
              :class="
                subView === 'liked'
                  ? 'bg-[var(--netease-red-soft)] font-semibold text-[#fc3d49]'
                  : 'text-[var(--text-secondary)] hover:bg-white/5'
              "
            >
              <Heart :size="16" />
              <span class="truncate">我喜欢的音乐</span>
            </button>

            <button
              type="button"
              @click="subView = 'recent'"
              class="flex h-10 w-full items-center gap-3 rounded-xl px-3 text-sm transition-colors"
              :class="
                subView === 'recent'
                  ? 'bg-[var(--netease-red-soft)] font-semibold text-[#fc3d49]'
                  : 'text-[var(--text-secondary)] hover:bg-white/5'
              "
            >
              <Clock3 :size="16" />
              <span class="truncate">最近播放</span>
            </button>
          </div>

          <!-- User Playlists (Real when logged in, fallback otherwise) -->
          <div class="space-y-1 border-t border-[var(--border-subtle)] pt-4">
            <p class="px-3 pb-1 text-[11px] font-medium text-[var(--text-muted)]">
              {{ store.userPlaylists.length ? "我的歌单" : "推荐歌单" }}
            </p>
            <template v-if="store.userPlaylists.length">
              <button
                v-for="pl in store.userPlaylists.slice(0, 6)"
                :key="pl.id"
                type="button"
                @click="openRealPlaylist(pl)"
                class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left text-xs transition-colors"
                :class="
                  subView === 'playlist' && activePlaylistTitle === pl.name
                    ? 'bg-[var(--netease-red-soft)] font-medium text-[#fc3d49]'
                    : 'text-[var(--text-secondary)] hover:bg-white/5'
                "
              >
                <img v-if="pl.cover" :src="pl.cover" alt="" class="h-7 w-7 shrink-0 rounded-lg object-cover" />
                <span class="line-clamp-1">{{ pl.name }}</span>
              </button>
            </template>
            <template v-else>
              <button
                v-for="pl in RECOMMEND_PLAYLISTS.slice(0, 3)"
                :key="pl.id"
                type="button"
                @click="openDemoPlaylist(pl)"
                class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left text-xs transition-colors"
                :class="
                  subView === 'playlist' && activePlaylistTitle === pl.title
                    ? 'bg-[var(--netease-red-soft)] font-medium text-[#fc3d49]'
                    : 'text-[var(--text-secondary)] hover:bg-white/5'
                "
              >
                <div class="h-7 w-7 shrink-0 rounded-lg" :style="{ background: pl.coverGradient }" />
                <span class="line-clamp-1">{{ pl.title }}</span>
              </button>
            </template>
          </div>
        </div>

        <!-- Bottom Account / QR Login Entry -->
        <button
          type="button"
          @click="subView = 'qr'"
          class="glass-card mt-3 flex h-11 items-center justify-center gap-2 rounded-xl px-2.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
          :class="subView === 'qr' ? 'border-[#fc3d49]/50 text-[#fc3d49]' : ''"
        >
          <img
            v-if="store.music.logged_in && store.music.user?.avatar_url"
            :src="store.music.user.avatar_url"
            alt=""
            class="h-6 w-6 rounded-full object-cover"
          />
          <QrCode v-else :size="15" />
          <span class="truncate">
            {{ store.music.logged_in && store.music.user ? store.music.user.nickname : "扫码登录网易云" }}
          </span>
        </button>
      </aside>

      <!-- Main Right Canvas -->
      <div class="flex min-w-0 flex-1 flex-col overflow-hidden" style="background: var(--music-canvas)">
        <!-- Top Search & Account Bar -->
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
              @click="store.openVoiceOverlay()"
              class="glass-card flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-[var(--text-secondary)] active:scale-95"
              title="语音点歌"
            >
              <Mic :size="16" />
            </button>
          </form>

          <!-- Compact mobile-only account button (sidebar is hidden below md) -->
          <button
            type="button"
            @click="subView = 'qr'"
            class="glass-card flex h-9 items-center gap-2 rounded-full px-3 text-xs text-[var(--text-secondary)] md:hidden"
          >
            <img
              v-if="store.music.logged_in && store.music.user?.avatar_url"
              :src="store.music.user.avatar_url"
              alt=""
              class="h-5 w-5 rounded-full object-cover"
            />
            <QrCode v-else :size="14" />
            <span>{{ store.music.logged_in && store.music.user ? store.music.user.nickname : "扫码登录" }}</span>
          </button>
        </header>

        <!-- Error Toast -->
        <div
          v-if="store.playError"
          class="mx-6 mb-2 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-300"
        >
          {{ store.playError }}
        </div>

        <!-- Scrollable Content Body -->
        <div class="min-h-0 flex-1 overflow-y-auto px-6 pb-6">
          <!-- 1. Discover View -->
          <div v-if="subView === 'discover'" class="space-y-6 pt-1">
            <!-- Row 1: 5 Tall Feature Recommendation Cards -->
            <div class="grid grid-cols-2 gap-3.5 sm:grid-cols-3 lg:grid-cols-5">
              <button
                v-for="card in FEATURE_CARDS"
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
                      card.id === "daily" && store.dailySongs.length
                        ? store.dailySongs[0].artists
                        : card.title
                    }}
                  </p>
                </div>

                <div class="relative px-3 py-2.5 text-white" :style="{ background: card.footerBg }">
                  <p class="line-clamp-2 text-[11px] leading-relaxed font-medium text-white/95">
                    {{
                      card.id === "daily" && store.dailySongs.length
                        ? `每日推荐 | 从「${store.dailySongs[0].name}」听起`
                        : card.subtitle
                    }}
                  </p>
                </div>
              </button>
            </div>

            <!-- Row 2: 推荐歌单 > (Real NetEase playlists when available, fallback demo otherwise) -->
            <div>
              <div class="mb-3.5 flex items-center justify-between">
                <span class="flex items-center gap-1 text-lg font-bold text-[var(--text-primary)]">
                  <span>推荐歌单</span>
                  <ChevronRight :size="18" class="text-[var(--text-muted)]" />
                </span>
                <button
                  type="button"
                  @click="store.refreshMusic()"
                  class="flex h-8 w-8 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-white/10"
                  title="刷新推荐"
                >
                  <RefreshCw :size="15" />
                </button>
              </div>

              <!-- Real NetEase Recommended Playlists -->
              <div
                v-if="store.recommendPlaylists.length"
                class="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5"
              >
                <button
                  v-for="pl in store.recommendPlaylists.slice(0, 10)"
                  :key="pl.id"
                  type="button"
                  @click="openRealPlaylist(pl)"
                  class="group text-left transition-transform active:scale-[0.98]"
                >
                  <div class="relative aspect-square w-full overflow-hidden rounded-2xl bg-black/20 shadow-sm">
                    <img :src="pl.cover" alt="" class="h-full w-full object-cover" />
                    <span
                      v-if="pl.play_count"
                      class="absolute top-2.5 left-2.5 inline-flex items-center gap-1 rounded-full bg-black/45 px-2 py-0.5 text-[10px] font-medium text-white"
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

              <!-- Fallback Demo Playlists -->
              <div v-else class="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5">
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
                      class="inline-flex items-center gap-1 rounded-full bg-black/35 px-2 py-0.5 text-[10px] font-medium text-white"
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
          <div v-else-if="subView === 'qr'" class="flex h-full flex-col items-center justify-center gap-4 text-center">
            <div v-if="store.music.logged_in && store.music.user" class="glass-card max-w-md rounded-3xl p-8">
              <img
                v-if="store.music.user.avatar_url"
                :src="store.music.user.avatar_url"
                alt=""
                class="mx-auto h-20 w-20 rounded-full object-cover shadow-lg"
              />
              <h3 class="mt-4 text-xl font-semibold text-[var(--text-primary)]">
                {{ store.music.user.nickname }}
              </h3>
              <p class="mt-1 text-xs text-[var(--text-secondary)]">
                已登录网易云音乐 · 会话已持久化（重启自动保持登录）
              </p>
              <div class="mt-6 flex justify-center gap-3">
                <button
                  type="button"
                  @click="store.refreshMusic(); subView = 'discover'"
                  class="h-10 rounded-full bg-[#fc3d49] px-5 text-xs font-semibold text-white"
                >
                  同步歌单并返回
                </button>
                <button
                  type="button"
                  @click="handleLogout"
                  class="glass-card flex h-10 items-center gap-1.5 rounded-full px-5 text-xs text-[var(--text-secondary)]"
                >
                  <LogOut :size="14" />
                  <span>退出登录</span>
                </button>
              </div>
            </div>

            <div v-else class="glass-card max-w-md rounded-3xl p-8">
              <h3 class="text-lg font-semibold text-[var(--text-primary)]">网易云音乐扫码登录</h3>
              <p class="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
                {{ qrStatus || "请使用手机网易云音乐 App 扫描下方二维码" }}
              </p>

              <div v-if="qrImage" class="mx-auto mt-5 flex h-52 w-52 items-center justify-center rounded-2xl bg-white p-3 shadow-lg">
                <img :src="qrImage" alt="网易云登录二维码" class="h-full w-full" />
              </div>

              <div class="mt-5 flex justify-center gap-3">
                <button
                  type="button"
                  @click="fetchQrCode"
                  class="h-11 rounded-full bg-[#fc3d49] px-6 text-sm font-semibold text-white active:scale-95"
                >
                  {{ qrImage ? "刷新二维码" : "获取二维码" }}
                </button>
              </div>
            </div>
          </div>

          <!-- 3. Track List View (Search / Daily / Liked / Recent / Playlist Detail) -->
          <div v-else class="space-y-4 pt-1">
            <div class="flex items-center justify-between">
              <div>
                <h2 class="text-xl font-bold text-[var(--text-primary)]">
                  <span v-if="subView === 'daily'">每日歌曲推荐</span>
                  <span v-else-if="subView === 'liked'">我喜欢的音乐</span>
                  <span v-else-if="subView === 'recent'">最近播放</span>
                  <span v-else-if="subView === 'playlist'">{{ activePlaylistTitle || "精选歌单" }}</span>
                  <span v-else>搜索结果</span>
                </h2>
                <p v-if="searchNote && subView === 'search'" class="mt-1 text-xs text-[var(--text-muted)]">
                  {{ searchNote }}
                </p>
              </div>

              <button
                v-if="displayTrackList.length"
                type="button"
                @click="store.playTrack(displayTrackList[0], false)"
                class="flex h-10 items-center gap-1.5 rounded-full bg-[#fc3d49] px-5 text-xs font-semibold text-white active:scale-95"
              >
                <Play :size="14" class="fill-current" />
                <span>播放全部</span>
              </button>
            </div>

            <div class="space-y-1.5">
              <div
                v-for="(song, idx) in displayTrackList"
                :key="song.id"
                @click="store.playTrack(song, false)"
                class="flex cursor-pointer items-center justify-between gap-3 rounded-2xl px-3.5 py-2.5 transition-colors hover:bg-white/5"
                :class="store.music.track?.id === song.id ? 'glass-card-strong' : ''"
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
                        : { background: findDemoTrack(song.id)?.coverGradient || 'linear-gradient(135deg,#fc3d49,#fb923c)' }
                    "
                  >
                    <img v-if="song.cover" :src="song.cover" alt="" class="h-full w-full object-cover" />
                  </div>
                  <div class="min-w-0">
                    <p
                      class="truncate text-sm font-medium"
                      :class="store.music.track?.id === song.id ? 'text-[#fc3d49]' : 'text-[var(--text-primary)]'"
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
                    @click.stop="store.toggleLike(song.id)"
                    class="flex h-9 w-9 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-white/10"
                  >
                    <Heart :size="16" :class="store.isLiked(song.id) ? 'fill-[#fc3d49] text-[#fc3d49]' : ''" />
                  </button>
                  <span class="tabular-clock hidden w-12 text-right text-xs text-[var(--text-muted)] sm:inline">
                    {{ formatDuration(song.duration || findDemoTrack(song.id)?.duration) }}
                  </span>
                  <button
                    type="button"
                    @click.stop="store.playTrack(song, false)"
                    class="flex h-9 w-9 items-center justify-center rounded-full bg-[#fc3d49]/15 text-[#fc3d49]"
                    title="播放"
                  >
                    <Play :size="15" class="translate-x-0.5 fill-current" />
                  </button>
                </div>
              </div>

              <div
                v-if="!displayTrackList.length"
                class="flex h-48 items-center justify-center text-sm text-[var(--text-muted)]"
              >
                {{ searching || playlistLoading ? "加载中…" : "输入关键词按回车搜索歌曲" }}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Bottom Persistent NetEase Player Dock (Clicking bar switches to Vinyl Turntable view) -->
    <footer
      @click="store.vinylPlayerOpen = true"
      class="relative z-20 flex h-[78px] shrink-0 cursor-pointer items-center justify-between border-t border-[var(--border-subtle)] px-5"
      style="background: var(--music-dock)"
      title="点击播放条展开黑胶唱盘与歌词"
    >
      <div
        @click.stop="handleDockProgressClick"
        class="absolute inset-x-0 top-0 h-1.5 cursor-pointer bg-black/10 dark:bg-white/10"
      >
        <div
          class="h-full bg-[#fc3d49] transition-all duration-300"
          :style="{ width: `${progressPct}%` }"
        />
      </div>

      <!-- Left: Rotating Mini Vinyl Disc + Track Title + Heart -->
      <div class="flex min-w-0 flex-1 items-center gap-3.5">
        <div class="group flex min-w-0 items-center gap-3.5 text-left">
          <div
            class="vinyl-disc vinyl-spinning flex h-12 w-12 shrink-0 items-center justify-center rounded-full p-2 transition-transform group-hover:scale-105"
            :class="{ 'vinyl-paused': !store.music.is_playing }"
          >
            <div
              class="h-full w-full overflow-hidden rounded-full"
              :style="store.music.track?.cover ? {} : { background: store.currentTrackCoverGradient }"
            >
              <img
                v-if="store.music.track?.cover"
                :src="store.music.track.cover"
                alt=""
                class="h-full w-full object-cover"
              />
            </div>
          </div>

          <div class="min-w-0">
            <div class="flex items-center gap-1.5">
              <p class="truncate text-sm font-semibold text-[var(--text-primary)]">
                {{ store.music.track?.name || "暂无播放" }}
              </p>
              <span
                class="shrink-0 rounded border border-[#fc3d49]/40 px-1 text-[9px] font-semibold text-[#fc3d49]"
              >
                SQ
              </span>
            </div>
            <p class="truncate text-xs text-[var(--text-secondary)]">
              {{ store.music.track?.artists || "点击上方卡片开始播放" }}
            </p>
          </div>
        </div>

        <button
          type="button"
          @click.stop="store.toggleLike(store.music.track?.id)"
          class="hidden h-9 w-9 shrink-0 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-white/10 sm:flex"
        >
          <Heart :size="18" :class="store.isLiked(store.music.track?.id) ? 'fill-[#fc3d49] text-[#fc3d49]' : ''" />
        </button>
      </div>

      <!-- Center: Transport Controls -->
      <div class="flex shrink-0 items-center gap-3.5" @click.stop>
        <button
          type="button"
          class="hidden h-9 w-9 items-center justify-center rounded-full text-[var(--text-muted)] sm:flex"
          title="列表循环"
        >
          <Repeat :size="16" />
        </button>

        <button
          type="button"
          @click="store.prevTrack()"
          class="flex h-10 w-10 items-center justify-center rounded-full text-[var(--text-primary)] active:scale-95"
        >
          <SkipBack :size="20" class="fill-current" />
        </button>

        <button
          type="button"
          @click="store.togglePlayPause()"
          class="flex h-12 w-12 items-center justify-center rounded-full bg-[#fc3d49] text-white shadow-md shadow-[#fc3d49]/30 transition-transform active:scale-95"
        >
          <Pause v-if="store.music.is_playing" :size="20" />
          <Play v-else :size="20" class="translate-x-0.5 fill-current" />
        </button>

        <button
          type="button"
          @click="store.nextTrack()"
          class="flex h-10 w-10 items-center justify-center rounded-full text-[var(--text-primary)] active:scale-95"
        >
          <SkipForward :size="20" class="fill-current" />
        </button>
      </div>

      <!-- Right: Lyrics ("词"), Queue Drawer, Bluetooth, Volume -->
      <div class="flex flex-1 items-center justify-end gap-2">
        <button
          type="button"
          @click.stop="store.vinylPlayerOpen = true"
          class="flex h-9 w-9 items-center justify-center rounded-xl text-sm font-semibold text-[var(--text-secondary)] hover:bg-white/10 hover:text-[#fc3d49]"
          title="黑胶与歌词"
        >
          词
        </button>

        <button
          type="button"
          @click.stop="showQueueDrawer = !showQueueDrawer"
          class="flex h-9 w-9 items-center justify-center rounded-xl text-[var(--text-secondary)] hover:bg-white/10"
          :class="showQueueDrawer ? 'text-[#fc3d49]' : ''"
          title="播放队列"
        >
          <ListMusic :size="18" />
        </button>

        <button
          type="button"
          @click.stop="store.settingsSection = 'audio'; store.activeTab = 'settings'"
          class="hidden h-9 w-9 items-center justify-center rounded-xl text-[var(--text-secondary)] hover:bg-white/10 hover:text-[var(--accent)] sm:flex"
          title="蓝牙音箱与音频输出"
        >
          <Bluetooth :size="17" />
        </button>

        <button
          type="button"
          @click.stop="store.settingsSection = 'audio'; store.activeTab = 'settings'"
          class="hidden h-9 w-9 items-center justify-center rounded-xl text-[var(--text-secondary)] hover:bg-white/10 sm:flex"
          title="音量设置"
        >
          <Volume2 :size="18" />
        </button>
      </div>
    </footer>

    <!-- Compact Floating Queue Drawer -->
    <div
      v-if="showQueueDrawer"
      class="glass-card-strong absolute right-5 bottom-[88px] z-30 w-80 rounded-3xl p-4 shadow-2xl"
    >
      <div class="mb-3 flex items-center justify-between">
        <h4 class="text-sm font-semibold text-[var(--text-primary)]">
          播放队列 ({{ store.music.queue.length }})
        </h4>
        <button type="button" @click="showQueueDrawer = false" class="text-xs text-[var(--text-muted)]">
          关闭
        </button>
      </div>
      <div class="max-h-64 space-y-1.5 overflow-y-auto">
        <button
          v-for="(song, idx) in store.music.queue"
          :key="song.id"
          type="button"
          @click="store.playTrack(song)"
          class="flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-xs transition-colors hover:bg-white/10"
          :class="idx === store.music.queue_index ? 'bg-[var(--netease-red-soft)] text-[#fc3d49]' : 'text-[var(--text-primary)]'"
        >
          <span class="truncate font-medium">{{ song.name }}</span>
          <span class="ml-2 shrink-0 text-[var(--text-muted)]">{{ song.artists }}</span>
        </button>
      </div>
    </div>
  </section>
</template>
