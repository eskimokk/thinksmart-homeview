import { defineStore } from "pinia";
import { computed, ref } from "vue";
import {
  apiGet,
  apiPost,
  requireOperationSuccess,
  type MusicState,
  type NetEasePlaylist,
  type OperationResult,
  type PlayMode,
  type Track,
} from "../api/client";
import { DEMO_TRACKS, findDemoTrack, parseLrc, type DemoTrack, type LyricLine } from "../data/musicPreview";
import { resolveTrackAmbientPalette } from "../utils/ambientPalette";
import { BrowserAudioFallback } from "../utils/browserAudio";

const LIKED_STORAGE_KEY = "thinksmart_liked_tracks";
const PLAY_MODES: PlayMode[] = ["list", "single", "shuffle"];

function loadInitialLikedTracks(): Track[] {
  try {
    const raw = localStorage.getItem(LIKED_STORAGE_KEY);
    if (raw) return JSON.parse(raw) as Track[];
  } catch {
    // ignore corrupted localStorage
  }
  return DEMO_TRACKS.filter((t) => [1001, 1002, 1004].includes(t.id));
}

export const useMusicStore = defineStore("music", () => {
  const music = ref<MusicState>({
    netease_available: false,
    is_playing: false,
    play_mode: "list",
    track: DEMO_TRACKS[0],
    position: 21,
    duration: DEMO_TRACKS[0].duration,
    queue: [...DEMO_TRACKS],
    queue_index: 0,
  });
  const isDemoMusic = ref<boolean>(true);
  const vinylPlayerOpen = ref<boolean>(false);
  const likedTracks = ref<Track[]>(loadInitialLikedTracks());
  const similarTracks = ref<Track[]>(DEMO_TRACKS.filter((t) => t.id !== DEMO_TRACKS[0].id));
  const currentLyrics = ref<LyricLine[]>(parseLrc(DEMO_TRACKS[0].lyric));
  const dailySongs = ref<Track[]>([]);
  const userPlaylists = ref<NetEasePlaylist[]>([]);
  const recommendPlaylists = ref<NetEasePlaylist[]>([]);
  const playError = ref<string>("");
  let playErrorTimer: number | null = null;
  const playbackPending = ref(false);
  const steppingDirection = ref<"next" | "prev" | null>(null);
  const pendingTrackId = ref<number | null>(null);
  const pendingPlaying = ref<boolean | null>(null);
  const cancellingPlayback = ref(false);
  const canCancelPlayback = computed(() =>
    playbackPending.value && !cancellingPlayback.value && pendingPlaying.value !== false,
  );
  let playbackGeneration = 0;
  const displayPlaying = computed(() => pendingPlaying.value ?? music.value.is_playing);
  const pendingPosition = ref<number | null>(null);
  const displayPosition = computed(() => pendingPosition.value ?? music.value.position);
  const likingIds = new Set<number>();
  const ambientPrimary = ref<string>(DEMO_TRACKS[0].accentPrimary);
  const ambientSecondary = ref<string>(DEMO_TRACKS[0].accentSecondary);

  function clearPlayError() {
    if (playErrorTimer !== null) {
      window.clearTimeout(playErrorTimer);
      playErrorTimer = null;
    }
    playError.value = "";
  }

  function setPlayError(msg: string) {
    if (playErrorTimer !== null) {
      window.clearTimeout(playErrorTimer);
      playErrorTimer = null;
    }
    playError.value = msg;
    if (msg) {
      playErrorTimer = window.setTimeout(() => {
        playError.value = "";
        playErrorTimer = null;
      }, 4500);
    }
  }

  const playMode = computed<PlayMode>(() => music.value.play_mode || "list");

  const currentTrackCoverGradient = computed(() => {
    const t = music.value.track;
    if (!t) return "linear-gradient(135deg, #334155 0%, #0f172a 100%)";
    return findDemoTrack(t.id)?.coverGradient || "linear-gradient(135deg, #38bdf8 0%, #f43f5e 100%)";
  });

  const browserAudio = new BrowserAudioFallback({
    getMpvAvailable: () => Boolean(music.value.mpv_available),
    getPlayMode: () => playMode.value,
    onProgress: (pos, dur) => {
      music.value.position = pos;
      if (dur !== undefined) music.value.duration = dur;
    },
    onAdvance: () => void nextTrack(true),
    onError: (msg) => setPlayError(msg),
  });

  function isLiked(trackId?: number): boolean {
    return Boolean(trackId && likedTracks.value.some((t) => t.id === trackId));
  }

  async function toggleLike(track?: Track | null) {
    if (!track) return;
    if (likingIds.has(track.id)) return;
    const prevLiked = isLiked(track.id);
    const snapshot = [...likedTracks.value];
    likedTracks.value = prevLiked
      ? likedTracks.value.filter((t) => t.id !== track.id)
      : [track, ...likedTracks.value];

    if (!isDemoMusic.value) {
      likingIds.add(track.id);
      try {
        const res = await apiPost<MusicState>("/api/music/favorite", { track, liked: !prevLiked });
        if (res.liked_tracks) likedTracks.value = res.liked_tracks;
      } catch (err) {
        likedTracks.value = snapshot;
        setPlayError(err instanceof Error ? err.message : "收藏更新失败");
      } finally {
        likingIds.delete(track.id);
      }
      return;
    }
    try {
      localStorage.setItem(LIKED_STORAGE_KEY, JSON.stringify(likedTracks.value));
    } catch {
      // ignore quota error
    }
  }

  async function loadLyricsAndSimilar(track: Track | null) {
    if (!track) {
      currentLyrics.value = [];
      similarTracks.value = [];
      return;
    }
    const demo = findDemoTrack(track.id);
    if (demo) {
      currentLyrics.value = parseLrc(demo.lyric);
      similarTracks.value = DEMO_TRACKS.filter((t) => t.id !== track.id);
      return;
    }
    currentLyrics.value = [];
    similarTracks.value = [];
    await Promise.allSettled([
      apiGet<{ lyric: string }>(`/api/music/lyric?id=${track.id}`).then((res) => {
        if (music.value.track?.id === track.id) currentLyrics.value = parseLrc(res.lyric || "");
      }),
      apiGet<{ songs: Track[] }>(`/api/music/similar?id=${track.id}`).then((res) => {
        if (music.value.track?.id === track.id) similarTracks.value = res.songs || [];
      }),
    ]);
  }

  function updateAmbientFromTrack(track: Track | null) {
    resolveTrackAmbientPalette(track, (primary, secondary) => {
      if (music.value.track?.id !== track?.id) return;
      ambientPrimary.value = primary;
      ambientSecondary.value = secondary;
    });
  }

  let libraryRefreshInFlight: Promise<void> | null = null;
  let lastLibraryRefreshKey = "";
  let lastLibraryRefreshAt = 0;

  async function refreshNetEaseLibrary() {
    const accountId = music.value.logged_in ? music.value.user?.user_id : undefined;
    const key = String(accountId ?? "anon");
    const now = Date.now();
    if (libraryRefreshInFlight && key === lastLibraryRefreshKey) {
      return libraryRefreshInFlight;
    }
    if (key === lastLibraryRefreshKey && now - lastLibraryRefreshAt < 2500 && recommendPlaylists.value.length > 0) {
      return;
    }
    lastLibraryRefreshKey = key;
    if (accountId === undefined) {
      dailySongs.value = [];
      userPlaylists.value = [];
    }
    libraryRefreshInFlight = (async () => {
      try {
        const rec = await apiGet<{ playlists: NetEasePlaylist[] }>("/api/music/recommend");
        recommendPlaylists.value = rec.playlists || [];
      } catch {
        // ignore
      }
      if (accountId !== undefined && music.value.logged_in && music.value.user?.user_id === accountId) {
        try {
          const [daily, pls] = await Promise.all([
            apiGet<{ songs: Track[] }>("/api/music/daily"),
            apiGet<{ playlists: NetEasePlaylist[] }>("/api/music/playlists"),
          ]);
          if (music.value.logged_in && music.value.user?.user_id === accountId) {
            dailySongs.value = daily.songs || [];
            userPlaylists.value = pls.playlists || [];
          }
        } catch {
          // ignore
        }
      }
      lastLibraryRefreshAt = Date.now();
    })().finally(() => {
      libraryRefreshInFlight = null;
    });
    return libraryRefreshInFlight;
  }

  async function refreshMusic() {
    try {
      const res = await apiGet<MusicState>("/api/music/status");
      isDemoMusic.value = false;
      const prevTrackId = music.value.track?.id;
      music.value = res;
      browserAudio.sync(music.value);
      if (res.liked_tracks) {
        likedTracks.value = res.liked_tracks;
        const raw = localStorage.getItem(LIKED_STORAGE_KEY);
        if (raw) {
          try {
            const previous = (JSON.parse(raw) as Track[]).filter((t) => !findDemoTrack(t.id));
            if (previous.length) {
              const imported = await apiPost<MusicState>("/api/music/favorites/import", previous);
              likedTracks.value = imported.liked_tracks || [];
              music.value.liked_tracks = likedTracks.value;
            }
            localStorage.removeItem(LIKED_STORAGE_KEY);
          } catch {
            // Preserve the original local data for retry.
          }
        }
      }
      if (music.value.track?.id !== prevTrackId) {
        updateAmbientFromTrack(music.value.track);
        void loadLyricsAndSimilar(music.value.track);
      }
      void refreshNetEaseLibrary();
    } catch {
      // Keep local preview playlist when backend offline
    }
  }

  function applyMusicEvent(payload: Record<string, unknown>) {
    if (Object.keys(payload).length === 1 && typeof payload.position === "number") {
      music.value.position = payload.position;
      return;
    }
    const prevId = music.value.track?.id;
    const previousLogin = music.value.logged_in;
    isDemoMusic.value = false;
    music.value = { ...music.value, ...(payload as unknown as MusicState) };
    if (music.value.liked_tracks) likedTracks.value = music.value.liked_tracks;
    browserAudio.sync(music.value);
    if (previousLogin !== music.value.logged_in) void refreshNetEaseLibrary();
    if (typeof payload.error === "string") setPlayError(payload.error);
    if (music.value.track?.id !== prevId) {
      updateAmbientFromTrack(music.value.track);
      void loadLyricsAndSimilar(music.value.track);
    }
  }

  function tickDemoPlayback() {
    if (isDemoMusic.value && music.value.is_playing && music.value.duration > 0) {
      if (music.value.position + 1 >= music.value.duration) {
        void nextTrack(true);
      } else {
        music.value.position = Number((music.value.position + 1).toFixed(1));
      }
    }
  }

  async function playTrack(
    track: Track | DemoTrack,
    openVinyl = false,
    options?: { queue?: Track[]; skipUnavailable?: boolean },
  ) {
    if (playbackPending.value) return;
    const generation = ++playbackGeneration;
    playbackPending.value = true;
    pendingTrackId.value = track.id;
    try {
      await performPlayTrack(track, openVinyl, generation, options);
    } finally {
      if (generation === playbackGeneration) {
        pendingTrackId.value = null;
        playbackPending.value = false;
      }
    }
  }

  async function performPlayTrack(
    track: Track | DemoTrack,
    openVinyl: boolean,
    generation: number,
    options?: { queue?: Track[]; skipUnavailable?: boolean },
  ) {
    clearPlayError();
    if (!music.value.mpv_available) browserAudio.ensure();

    let targetTrack: Track = track;
    const demo = findDemoTrack(track.id);
    if (demo && music.value.netease_available) {
      try {
        const q = `${track.name} ${track.artists}`.trim();
        const searchRes = await apiGet<{ songs: Track[] }>(`/api/music/search?q=${encodeURIComponent(q)}`);
        if (searchRes.songs?.length) targetTrack = searchRes.songs[0];
      } catch {
        // fallback to demo preview below
      }
    }
    if (generation !== playbackGeneration) return;

    if (!findDemoTrack(targetTrack.id)) {
      try {
        const payload: Record<string, unknown> = { ...targetTrack };
        if (options?.queue?.length) {
          payload.queue = options.queue.filter((t) => !findDemoTrack(t.id));
          if (options.skipUnavailable) payload.skip_unavailable = true;
        }
        const res = await apiPost<MusicState & OperationResult>("/api/music/play", payload);
        if (generation !== playbackGeneration || res.superseded) return;
        if (Array.isArray(res.queue)) {
          applyMusicEvent(res as unknown as Record<string, unknown>);
        }
        requireOperationSuccess(res, "无法播放该歌曲");
        isDemoMusic.value = false;
        if (openVinyl) vinylPlayerOpen.value = true;
        return;
      } catch (err) {
        if (generation === playbackGeneration) {
          setPlayError(err instanceof Error ? err.message : "播放请求失败");
        }
        return;
      }
    }

    if (!isDemoMusic.value) {
      setPlayError("该曲目没有可用音源");
      return;
    }
    const queue = options?.queue?.length ? [...options.queue] : [...music.value.queue];
    let idx = queue.findIndex((t) => t.id === track.id);
    if (idx === -1) {
      const insertAt = music.value.queue_index >= 0 && music.value.queue_index < queue.length
        ? music.value.queue_index + 1
        : queue.length;
      queue.splice(insertAt, 0, track);
      idx = insertAt;
    }
    music.value = {
      ...music.value,
      is_playing: true,
      track,
      position: demo && track.id === 1001 ? 21 : 0,
      duration: demo?.duration ?? 210,
      queue,
      queue_index: idx,
    };
    updateAmbientFromTrack(track);
    void loadLyricsAndSimilar(track);
    if (openVinyl) vinylPlayerOpen.value = true;
  }

  async function togglePlayPause() {
    if (playbackPending.value) {
      if (canCancelPlayback.value) await cancelPendingPlayback();
      return;
    }
    clearPlayError();
    if (!music.value.mpv_available) browserAudio.ensure();
    if (
      music.value.track &&
      findDemoTrack(music.value.track.id) &&
      music.value.netease_available &&
      !music.value.is_playing
    ) {
      await playTrack(music.value.track, false);
      return;
    }
    if (!isDemoMusic.value) {
      const generation = ++playbackGeneration;
      playbackPending.value = true;
      pendingPlaying.value = !music.value.is_playing;
      try {
        const res = await apiPost<MusicState & OperationResult>("/api/music/toggle");
        if (generation !== playbackGeneration || res.superseded) return;
        applyMusicEvent(res as unknown as Record<string, unknown>);
        requireOperationSuccess(res, "播放状态更新失败");
        return;
      } catch (err) {
        if (generation === playbackGeneration) {
          setPlayError(err instanceof Error ? err.message : "播放状态更新失败");
        }
        return;
      } finally {
        if (generation === playbackGeneration) {
          pendingPlaying.value = null;
          playbackPending.value = false;
        }
      }
    }
    music.value.is_playing = !music.value.is_playing;
  }

  async function cancelPendingPlayback() {
    ++playbackGeneration;
    cancellingPlayback.value = true;
    try {
      const res = await apiPost<MusicState & OperationResult>("/api/music/stop");
      requireOperationSuccess(res, "停止播放失败");
      applyMusicEvent(res as unknown as Record<string, unknown>);
    } catch (err) {
      setPlayError(err instanceof Error ? err.message : "停止播放失败");
    } finally {
      pendingTrackId.value = null;
      pendingPlaying.value = null;
      steppingDirection.value = null;
      cancellingPlayback.value = false;
      playbackPending.value = false;
    }
  }

  async function cyclePlayMode() {
    const next = PLAY_MODES[(PLAY_MODES.indexOf(playMode.value) + 1) % PLAY_MODES.length];
    music.value.play_mode = next;
    if (!isDemoMusic.value) {
      try {
        const res = await apiPost<MusicState>("/api/music/mode", { mode: next });
        music.value = { ...music.value, ...res };
      } catch {
        await refreshMusic();
      }
    }
  }

  async function stepTrack(direction: 1 | -1, autoAdvance = false) {
    if (playbackPending.value) return;
    clearPlayError();
    if (!isDemoMusic.value) {
      const generation = ++playbackGeneration;
      playbackPending.value = true;
      steppingDirection.value = direction === 1 ? "next" : "prev";
      try {
        const res = await apiPost<MusicState & OperationResult>(
          direction === 1 ? "/api/music/next" : "/api/music/prev",
        );
        if (generation !== playbackGeneration || res.superseded) return;
        applyMusicEvent(res as unknown as Record<string, unknown>);
        requireOperationSuccess(res, "切歌失败");
        return;
      } catch (err) {
        if (generation === playbackGeneration) {
          setPlayError(err instanceof Error ? err.message : "切歌失败");
        }
        return;
      } finally {
        if (generation === playbackGeneration) {
          steppingDirection.value = null;
          playbackPending.value = false;
        }
      }
    }
    const len = music.value.queue.length;
    if (!len) return;
    let nextIdx: number;
    if (autoAdvance && playMode.value === "single") {
      nextIdx = Math.max(0, music.value.queue_index);
    } else if (playMode.value === "shuffle" && len > 1) {
      const candidates = music.value.queue.map((_, i) => i).filter((i) => i !== music.value.queue_index);
      nextIdx = candidates[Math.floor(Math.random() * candidates.length)];
    } else {
      nextIdx = (music.value.queue_index + direction + len) % len;
    }
    await playTrack(music.value.queue[nextIdx]);
  }

  const nextTrack = (autoAdvance = false) => stepTrack(1, autoAdvance);
  const prevTrack = () => stepTrack(-1, false);

  async function seekPosition(seconds: number) {
    if (playbackPending.value) return;
    const target = Math.max(0, Math.min(music.value.duration || 1, seconds));
    if (isDemoMusic.value) {
      music.value.position = target;
      return;
    }
    const inFlight = pendingPosition.value !== null;
    const trackId = music.value.track?.id;
    pendingPosition.value = target;
    if (inFlight) return;
    // Coalesce repeated taps into the latest target and keep the local slider
    // responsive while mpv acknowledges each command.
    while (pendingPosition.value !== null && music.value.track?.id === trackId) {
      const requested: number = pendingPosition.value;
      try {
        const res = await apiPost<MusicState & OperationResult>("/api/music/seek", { seconds: requested });
        music.value = { ...music.value, ...res };
        requireOperationSuccess(res, "播放进度调整失败");
        browserAudio.seek(res.position);
        clearPlayError();
      } catch (err) {
        setPlayError(err instanceof Error ? err.message : "播放进度调整失败");
      }
      if (pendingPosition.value === requested) pendingPosition.value = null;
    }
    pendingPosition.value = null;
  }

  return {
    music,
    isDemoMusic,
    vinylPlayerOpen,
    likedTracks,
    similarTracks,
    currentLyrics,
    dailySongs,
    userPlaylists,
    recommendPlaylists,
    playError,
    clearPlayError,
    playbackPending,
    canCancelPlayback,
    steppingDirection,
    pendingTrackId,
    displayPlaying,
    displayPosition,
    ambientPrimary,
    ambientSecondary,
    playMode,
    currentTrackCoverGradient,
    isLiked,
    toggleLike,
    refreshMusic,
    refreshNetEaseLibrary,
    applyMusicEvent,
    tickDemoPlayback,
    playTrack,
    togglePlayPause,
    cyclePlayMode,
    nextTrack,
    prevTrack,
    seekPosition,
    updateAmbientFromTrack,
  };
});
