<script setup lang="ts">
import { computed, nextTick, onActivated, ref, watch } from "vue";
import {
  ArrowLeft,
  Calendar,
  Compass,
  Headphones,
  Heart,
  ListMusic,
  Play,
  QrCode,
  Radio,
  RefreshCw,
  Search,
  Sparkles,
  X,
} from "lucide-vue-next";
import { apiGet, type NetEasePlaylist, type Track } from "../api/client";
import NetEaseQrPanel from "../components/NetEaseQrPanel.vue";
import MusicDock from "../components/music/MusicDock.vue";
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
import { coverThumbnail } from "../utils/coverThumbnail";

type MusicSubView = "discover" | "daily" | "liked" | "recent" | "playlists" | "playlist" | "search" | "qr";

const appStore = useAppStore();
const musicStore = useMusicStore();
const { formatPlayCount } = usePlayerControls();

const subView = ref<MusicSubView>("discover");
const prevSubView = ref<MusicSubView>("discover");
const activePlaylistTitle = ref<string>("");
const activePlaylistKey = ref("");
const activePlaylistSongs = ref<Track[]>([]);
const playlistLoading = ref(false);
const playlistError = ref("");

const query = ref("");
const searching = ref(false);
const searchResults = ref<Track[]>([]);
const searchNote = ref("");
const lastSearchQuery = ref("");
let searchGeneration = 0;
let playlistGeneration = 0;

// Bounded cache of up to 12 track lists (5 min TTL) to keep 2 GB RAM lean.
const MAX_CACHED_LISTS = 12;
const LIST_CACHE_TTL = 5 * 60 * 1000;
const listCache = new Map<string, { tracks: Track[]; fetchedAt: number }>();

function readCache(key: string) {
  const entry = listCache.get(key);
  if (entry) {
    listCache.delete(key);
    listCache.set(key, entry);
  }
  return entry;
}

function saveCache(key: string, tracks: Track[]) {
  listCache.delete(key);
  listCache.set(key, { tracks, fetchedAt: Date.now() });
  if (listCache.size > MAX_CACHED_LISTS) {
    const oldest = listCache.keys().next().value;
    if (oldest !== undefined) listCache.delete(oldest);
  }
}

const scrollPanel = ref<HTMLElement | null>(null);
const scrollPositions = new Map<string, number>();
let restoringScroll = false;
const scrollKey = computed(() => {
  if (subView.value === "playlist") return activePlaylistKey.value;
  if (subView.value === "search") return `search:${lastSearchQuery.value}`;
  return subView.value;
});

function rememberScroll() {
  if (restoringScroll || appStore.activeTab !== "music" || !scrollPanel.value) return;
  const key = scrollKey.value;
  scrollPositions.delete(key);
  scrollPositions.set(key, scrollPanel.value.scrollTop);
  if (scrollPositions.size > MAX_CACHED_LISTS * 2) {
    const oldest = scrollPositions.keys().next().value;
    if (oldest !== undefined) scrollPositions.delete(oldest);
  }
}

async function restoreScroll() {
  const key = scrollKey.value;
  restoringScroll = true;
  await nextTick();
  try {
    if (appStore.activeTab === "music" && scrollKey.value === key && scrollPanel.value) {
      scrollPanel.value.scrollTop = scrollPositions.get(key) ?? 0;
    }
  } finally {
    restoringScroll = false;
  }
}

watch(scrollKey, restoreScroll);
watch(() => appStore.screenOn, (on) => {
  if (on && appStore.activeTab === "music") void restoreScroll();
});
onActivated(() => void restoreScroll());
watch(
  [() => musicStore.music.logged_in, () => musicStore.music.user?.user_id],
  () => {
    listCache.clear();
    searchGeneration++;
    playlistGeneration++;
    searching.value = false;
    playlistLoading.value = false;
    searchResults.value = [];
    activePlaylistSongs.value = [];
    if (subView.value === "playlist" || subView.value === "search") {
      subView.value = "discover";
    }
  },
);

const topTabs = computed<Array<{ key: MusicSubView; label: string }>>(() => {
  const tabs: Array<{ key: MusicSubView; label: string }> = [
    { key: "discover", label: "推荐" },
  ];
  if (musicStore.dailySongs.length || musicStore.isDemoMusic) {
    tabs.push({ key: "daily", label: "每日" });
  }
  tabs.push(
    { key: "liked", label: "喜欢" },
    { key: "recent", label: "最近" },
    { key: "playlists", label: "歌单" },
  );
  return tabs;
});

// Unified rich dark editorial art gradients for the 5 discovery feature cards
const FEATURE_STYLES: Record<string, { gradient: string; icon: typeof Calendar }> = {
  daily: { gradient: "linear-gradient(150deg, #3c2638 0%, #7a2944 55%, #1d151d 100%)", icon: Calendar },
  heartbeat: { gradient: "linear-gradient(150deg, #6e2d14 0%, #a14b1c 52%, #241612 100%)", icon: Heart },
  roam: { gradient: "linear-gradient(150deg, #163063 0%, #2457a8 52%, #111829 100%)", icon: Radio },
  radar: { gradient: "linear-gradient(150deg, #5e1922 0%, #9c2734 52%, #211216 100%)", icon: Compass },
  similar: { gradient: "linear-gradient(150deg, #4b3e18 0%, #7d6726 52%, #1d1a12 100%)", icon: Sparkles },
};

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
  return `搜索：${lastSearchQuery.value}`;
});

const trackListEmptyText = computed(() => {
  if (subView.value === "liked") return "还没有收藏的歌曲，点击任意歌曲旁的红心即可加入";
  if (subView.value === "recent") return "还没有播放记录，先去推荐里挑一首歌吧";
  if (subView.value === "daily") return "扫码登录网易云后即可获取每日推荐";
  if (subView.value === "playlist") return "该歌单暂时没有可展示的歌曲";
  return "输入关键词搜索歌曲";
});

function navigateTo(next: MusicSubView) {
  if (subView.value !== "playlist" && subView.value !== "search" && subView.value !== "qr") {
    prevSubView.value = subView.value;
  }
  subView.value = next;
}

function goBack() {
  subView.value = prevSubView.value === "playlist" || prevSubView.value === "search" ? "discover" : prevSubView.value;
}

async function doSearch() {
  const q = query.value.trim();
  if (!q) return;
  const generation = ++searchGeneration;
  const key = `search:${q}`;
  lastSearchQuery.value = q;
  navigateTo("search");
  const cached = readCache(key);
  searchResults.value = cached?.tracks ?? [];
  searchNote.value = "";
  if (cached && Date.now() - cached.fetchedAt < LIST_CACHE_TTL) {
    searching.value = false;
    return;
  }
  searching.value = true;
  try {
    const res = await apiGet<{ songs: Track[] }>(`/api/music/search?q=${encodeURIComponent(q)}`);
    if (generation !== searchGeneration) return;
    if (res.songs?.length) saveCache(key, res.songs);
    if (!musicStore.isDemoMusic || res.songs?.length) {
      searchResults.value = res.songs?.length ? res.songs : cached?.tracks ?? [];
      searchNote.value = res.songs?.length ? "" : cached?.tracks.length ? "显示上次搜索结果" : "没有找到匹配的歌曲";
      return;
    }
  } catch {
    if (generation !== searchGeneration) return;
    if (!musicStore.isDemoMusic) {
      searchNote.value = cached?.tracks.length ? "显示上次搜索结果" : "搜索失败，请检查网络后重试";
      return;
    }
  } finally {
    if (generation === searchGeneration) searching.value = false;
  }

  const lowered = q.toLowerCase();
  const matched = DEMO_TRACKS.filter(
    (t) =>
      t.name.toLowerCase().includes(lowered) ||
      t.artists.toLowerCase().includes(lowered) ||
      (t.album || "").toLowerCase().includes(lowered),
  );
  searchResults.value = matched.length ? matched : DEMO_TRACKS;
  searchNote.value = "离线预览匹配结果";
}

async function openFeatureCard(cardId: string, trackId: number) {
  const generation = ++playlistGeneration;
  playlistLoading.value = false;
  playlistError.value = "";
  if (!musicStore.isDemoMusic) {
    if (cardId === "daily") {
      navigateTo("daily");
    } else if (cardId === "heartbeat") {
      activePlaylistKey.value = "feature:heartbeat";
      activePlaylistTitle.value = "心动模式";
      activePlaylistSongs.value = [
        ...new Map([...musicStore.likedTracks, ...musicStore.similarTracks].map((track) => [track.id, track])).values(),
      ];
      navigateTo("playlist");
    } else if (cardId === "similar") {
      activePlaylistKey.value = "feature:similar";
      activePlaylistTitle.value = "相似歌曲";
      activePlaylistSongs.value = musicStore.similarTracks;
      navigateTo("playlist");
    } else if (cardId === "roam" || cardId === "radar") {
      activePlaylistKey.value = `feature:${cardId}`;
      activePlaylistTitle.value = cardId === "roam" ? "私人漫游" : "私人雷达";
      activePlaylistSongs.value = [];
      navigateTo("playlist");
      playlistLoading.value = true;
      try {
        const path = cardId === "roam" ? "/api/music/personal-fm" : "/api/music/radar";
        const res = await apiGet<{ songs: Track[] }>(path);
        if (generation === playlistGeneration) activePlaylistSongs.value = res.songs || [];
      } catch (err) {
        if (generation === playlistGeneration) {
          activePlaylistSongs.value = [];
          playlistError.value = err instanceof Error ? `加载失败：${err.message}` : "加载失败，请检查网络连接";
        }
      } finally {
        if (generation === playlistGeneration) playlistLoading.value = false;
      }
    }
    return;
  }
  const track = findDemoTrack(trackId);
  if (track) void musicStore.playTrack(track, false);
}

async function openRealPlaylist(pl: NetEasePlaylist) {
  const generation = ++playlistGeneration;
  const key = `playlist:${pl.id}`;
  activePlaylistKey.value = key;
  activePlaylistTitle.value = pl.name;
  playlistError.value = "";
  const cached = readCache(key);
  activePlaylistSongs.value = cached?.tracks ?? [];
  navigateTo("playlist");
  if (cached && Date.now() - cached.fetchedAt < LIST_CACHE_TTL) {
    playlistLoading.value = false;
    return;
  }
  playlistLoading.value = true;
  try {
    const res = await apiGet<{ playlist: unknown | null; songs: Track[] }>(`/api/music/playlist/${pl.id}`);
    if (generation !== playlistGeneration) return;
    if (res.playlist) {
      const songs = res.songs || [];
      saveCache(key, songs);
      activePlaylistSongs.value = songs;
    } else if (!cached?.tracks.length) {
      playlistError.value = "暂时无法获取该歌单，请稍后重试";
    }
  } catch (err) {
    if (generation === playlistGeneration && !cached?.tracks.length) {
      playlistError.value = err instanceof Error ? `歌单加载失败：${err.message}` : "歌单加载失败，请检查网络";
    }
  } finally {
    if (generation === playlistGeneration) playlistLoading.value = false;
  }
}

function openDemoPlaylist(pl: PlaylistCardItem) {
  playlistGeneration++;
  playlistLoading.value = false;
  playlistError.value = "";
  activePlaylistKey.value = `demo:${pl.id}`;
  activePlaylistTitle.value = pl.title;
  activePlaylistSongs.value = pl.trackIds
    .map((id) => findDemoTrack(id))
    .filter((t): t is NonNullable<typeof t> => Boolean(t));
  navigateTo("playlist");
}
</script>

<template>
  <section class="relative flex h-full w-full flex-col overflow-hidden" style="background: var(--music-canvas)">
    <!-- Unified Apple Music-style Top Segmented Bar + Search + Account (reclaims 252px horizontal space!) -->
    <header class="flex shrink-0 flex-wrap items-center justify-between gap-3 px-6 pt-5 pb-3.5">
      <div class="flex items-center gap-2.5 overflow-x-auto">
        <div class="segmented-track inline-flex items-center rounded-full p-1" role="tablist" aria-label="音乐分区">
          <button
            v-for="tab in topTabs"
            :key="tab.key"
            type="button"
            role="tab"
            :aria-selected="subView === tab.key"
            @click="navigateTo(tab.key)"
            class="h-9 rounded-full px-4 text-xs font-medium whitespace-nowrap transition-colors"
            :class="
              subView === tab.key
                ? 'segmented-pill-active font-semibold'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            "
          >
            {{ tab.label }}
          </button>
        </div>
      </div>

      <div class="flex flex-1 items-center justify-end gap-2.5">
        <form class="flex w-full max-w-[360px] items-center" @submit.prevent="doSearch">
          <div class="surface-field flex h-11 flex-1 items-center gap-2 rounded-full pl-3.5 pr-1.5">
            <Search :size="16" class="shrink-0 text-[var(--text-muted)]" />
            <input
              v-model="query"
              type="text"
              placeholder="搜索歌名、歌手…"
              class="w-full bg-transparent text-sm text-[var(--text-primary)] placeholder-[var(--text-muted)] outline-none"
            />
            <button
              v-if="query"
              type="button"
              aria-label="清空搜索"
              @click="query = ''"
              class="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-white/10"
            >
              <X :size="14" />
            </button>
            <button
              type="submit"
              :disabled="!query.trim() || searching"
              class="flex h-8 shrink-0 items-center justify-center rounded-full bg-[var(--accent-fill)] px-3.5 text-xs font-semibold text-white active:scale-95 disabled:opacity-45"
            >
              搜索
            </button>
          </div>
        </form>

        <button
          type="button"
          @click="navigateTo(subView === 'qr' ? 'discover' : 'qr')"
          class="surface-group flex h-11 shrink-0 items-center gap-2 rounded-full px-3.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
          :class="subView === 'qr' ? 'border-[var(--accent-text)] text-[var(--accent-text)]' : ''"
        >
          <img
            v-if="musicStore.music.logged_in && musicStore.music.user?.avatar_url"
            :src="coverThumbnail(musicStore.music.user.avatar_url, 96)"
            alt=""
            class="h-6 w-6 rounded-full object-cover"
          />
          <QrCode v-else :size="15" />
          <span class="hidden max-w-[110px] truncate sm:inline">
            {{ musicStore.music.logged_in && musicStore.music.user ? musicStore.music.user.nickname : "扫码登录" }}
          </span>
        </button>
      </div>
    </header>

    <!-- Dismissible Error Banner -->
    <div
      v-if="musicStore.playError"
      class="mx-6 mb-2 flex items-center justify-between gap-2 rounded-2xl border border-[var(--signal-warning-border)] bg-[var(--signal-warning-bg)] px-4 py-2 text-xs font-medium text-[var(--signal-warning)]"
    >
      <span class="truncate">{{ musicStore.playError }}</span>
      <button
        type="button"
        aria-label="关闭提示"
        @click="musicStore.clearPlayError()"
        class="flex h-6 w-6 shrink-0 items-center justify-center rounded-full hover:bg-white/10"
      >
        <X :size="14" />
      </button>
    </div>

    <!-- Scrollable Content Body -->
    <div ref="scrollPanel" class="min-h-0 flex-1 overflow-y-auto px-6 pb-6" @scroll.passive="rememberScroll">
      <!-- 1. Discover View -->
      <div v-show="subView === 'discover'" class="space-y-7 pt-1">
        <!-- Row 1: 5 Cohesive Editorial Feature Cards -->
        <div class="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5">
          <button
            v-for="card in featureCards"
            :key="card.id"
            type="button"
            @click="openFeatureCard(card.id, card.trackId)"
            class="group relative flex h-[212px] flex-col justify-between overflow-hidden rounded-[22px] text-left shadow-md transition-transform active:scale-[0.98]"
            :style="{ background: FEATURE_STYLES[card.id]?.gradient || card.coverGradient }"
          >
            <!-- Real daily song artwork backdrop when logged in -->
            <img
              v-if="card.id === 'daily' && musicStore.dailySongs[0]?.cover"
              :src="coverThumbnail(musicStore.dailySongs[0].cover, 320)"
              alt=""
              loading="lazy"
              decoding="async"
              class="pointer-events-none absolute inset-0 h-full w-full object-cover opacity-55"
            />
            <div class="pointer-events-none absolute inset-0 bg-gradient-to-b from-black/35 via-black/10 to-black/78" />

            <!-- Subtle editorial watermark icon -->
            <component
              :is="FEATURE_STYLES[card.id]?.icon || Sparkles"
              :size="68"
              class="pointer-events-none absolute top-7 right-3 text-white/[0.11]"
            />

            <div class="relative z-10 flex items-center gap-1.5 p-3.5 text-xs font-semibold text-white/95">
              <component :is="FEATURE_STYLES[card.id]?.icon || Sparkles" :size="14" />
              <span>{{ card.badge }}</span>
            </div>

            <div class="relative z-10 px-3.5 pb-3.5 text-white">
              <p class="truncate text-base font-bold tracking-tight">
                {{
                  card.id === "daily" && musicStore.dailySongs.length
                    ? musicStore.dailySongs[0].artists
                    : musicStore.isDemoMusic ? card.title : card.badge
                }}
              </p>
              <p class="mt-0.5 line-clamp-1 text-xs text-white/80">
                {{
                  card.id === "daily" && musicStore.dailySongs.length
                    ? `从「${musicStore.dailySongs[0].name}」听起`
                    : musicStore.isDemoMusic
                      ? card.subtitle
                      : card.id === "heartbeat"
                        ? "我喜欢的音乐"
                        : card.id === "similar"
                          ? "根据当前歌曲推荐"
                          : card.id === "roam"
                            ? "私人 FM 漫游"
                            : card.id === "radar"
                              ? "专属雷达歌单"
                              : "登录后获取每日推荐"
                }}
              </p>
            </div>
          </button>
        </div>

        <!-- Row 2: 推荐歌单 -->
        <div>
          <div class="mb-3.5 flex items-center justify-between">
            <h2 class="text-lg font-bold tracking-tight text-[var(--text-primary)]">推荐歌单</h2>
            <button
              type="button"
              @click="musicStore.refreshMusic()"
              class="flex h-9 w-9 items-center justify-center rounded-full text-[var(--text-secondary)] hover:bg-white/10 active:scale-95"
              title="刷新推荐"
            >
              <RefreshCw :size="16" />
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
              <div class="relative aspect-square w-full overflow-hidden rounded-[20px] bg-black/25 shadow-sm">
                <img :src="coverThumbnail(pl.cover, 320)" alt="" loading="lazy" decoding="async" class="h-full w-full object-cover" />
                <div class="pointer-events-none absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-black/65 to-transparent" />
                <span
                  v-if="pl.play_count"
                  class="absolute top-2.5 right-2.5 inline-flex items-center gap-1 rounded-full bg-black/55 px-2.5 py-0.5 text-[12px] font-medium text-white"
                >
                  <Headphones :size="11" />
                  {{ formatPlayCount(pl.play_count) }}
                </span>
                <span
                  class="absolute right-2.5 bottom-2.5 flex h-9 w-9 items-center justify-center rounded-full bg-white/92 text-[var(--accent-fill)] shadow-md transition-transform group-hover:scale-105"
                >
                  <Play :size="15" class="translate-x-0.5 fill-current" />
                </span>
              </div>
              <p class="mt-2.5 line-clamp-2 text-xs leading-snug font-medium text-[var(--text-primary)]">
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
                class="relative aspect-square w-full overflow-hidden rounded-[20px] shadow-sm"
                :style="{ background: pl.coverGradient }"
              >
                <div class="pointer-events-none absolute inset-x-0 bottom-0 h-20 bg-gradient-to-t from-black/68 via-black/25 to-transparent" />
                <span
                  class="absolute top-2.5 right-2.5 inline-flex items-center gap-1 rounded-full bg-black/48 px-2.5 py-0.5 text-[12px] font-medium text-white"
                >
                  <Headphones :size="11" />
                  {{ pl.playCount }}
                </span>
                <div class="absolute inset-x-3 bottom-3 flex items-end justify-between gap-2">
                  <span class="truncate text-sm font-bold tracking-wide text-white">
                    {{ pl.accentText }}
                  </span>
                  <span
                    class="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-white/92 text-[var(--accent-fill)] shadow-md transition-transform group-hover:scale-105"
                  >
                    <Play :size="15" class="translate-x-0.5 fill-current" />
                  </span>
                </div>
              </div>
              <p class="mt-2.5 line-clamp-2 text-xs leading-snug font-medium text-[var(--text-primary)]">
                {{ pl.title }}
              </p>
            </button>
          </div>
        </div>
      </div>

      <!-- 2. Playlists Hub (replaces permanent sidebar playlists) -->
      <div v-if="subView === 'playlists'" class="space-y-6 pt-1">
        <div class="flex items-center justify-between">
          <h2 class="text-xl font-bold text-[var(--text-primary)]">
            {{ musicStore.userPlaylists.length ? "我的歌单" : "精选歌单" }}
          </h2>
          <button
            v-if="!musicStore.music.logged_in"
            type="button"
            @click="navigateTo('qr')"
            class="flex h-10 items-center gap-1.5 rounded-full bg-[var(--accent-fill)] px-4 text-xs font-semibold text-white active:scale-95"
          >
            <QrCode :size="14" />
            <span>扫码同步个人歌单</span>
          </button>
        </div>

        <div v-if="musicStore.userPlaylists.length" class="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5">
          <button
            v-for="pl in musicStore.userPlaylists"
            :key="pl.id"
            type="button"
            @click="openRealPlaylist(pl)"
            class="group text-left transition-transform active:scale-[0.98]"
          >
            <div class="relative aspect-square w-full overflow-hidden rounded-[20px] bg-black/25 shadow-sm">
              <img v-if="pl.cover" :src="coverThumbnail(pl.cover, 320)" alt="" loading="lazy" decoding="async" class="h-full w-full object-cover" />
              <div v-else class="flex h-full w-full items-center justify-center bg-white/5 text-[var(--text-muted)]">
                <ListMusic :size="36" />
              </div>
              <span
                v-if="pl.track_count"
                class="absolute right-2.5 bottom-2.5 rounded-full bg-black/60 px-2.5 py-0.5 text-[12px] font-medium text-white"
              >
                {{ pl.track_count }} 首
              </span>
            </div>
            <p class="mt-2 line-clamp-2 text-xs font-medium text-[var(--text-primary)]">{{ pl.name }}</p>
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
            <div class="relative aspect-square w-full overflow-hidden rounded-[20px] shadow-sm" :style="{ background: pl.coverGradient }">
              <div class="pointer-events-none absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-black/65 to-transparent" />
              <span class="absolute bottom-3 left-3 text-sm font-bold text-white">{{ pl.accentText }}</span>
            </div>
            <p class="mt-2 line-clamp-2 text-xs font-medium text-[var(--text-primary)]">{{ pl.title }}</p>
          </button>
        </div>

        <div v-else class="surface-group flex h-44 flex-col items-center justify-center gap-3 rounded-3xl text-sm text-[var(--text-secondary)]">
          <p>暂无个人歌单</p>
        </div>
      </div>

      <!-- 3. QR Login / Account View -->
      <div v-if="subView === 'qr'" class="flex h-full items-center justify-center">
        <NetEaseQrPanel @done="subView = 'discover'" />
      </div>

      <!-- 4. Track List View (Daily / Liked / Recent / Playlist / Search) -->
      <div v-if="subView !== 'discover' && subView !== 'playlists' && subView !== 'qr'" class="space-y-3">
        <button
          v-if="subView === 'playlist' || subView === 'search'"
          type="button"
          @click="goBack"
          class="surface-group inline-flex h-9 items-center gap-1.5 rounded-full px-3.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] active:scale-95"
        >
          <ArrowLeft :size="14" />
          <span>返回</span>
        </button>

        <KeepAlive>
          <MusicTrackList
            :title="trackListTitle"
            :subtitle="subView === 'search' ? searchNote : subView === 'playlist' ? playlistError : ''"
            :empty-text="trackListEmptyText"
            :tracks="displayTrackList"
            :loading="subView === 'search' ? searching : subView === 'playlist' && playlistLoading"
          />
        </KeepAlive>
      </div>
    </div>

    <MusicDock />
  </section>
</template>
