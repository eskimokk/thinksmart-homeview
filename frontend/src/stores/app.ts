import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";
import {
  apiGet,
  apiPost,
  apiPut,
  getWsUrl,
  type AppConfig,
  type HaEntity,
  type MusicState,
  type NetEasePlaylist,
  type PlayMode,
  type SystemInfo,
  type Track,
  type VoiceState,
  type WeatherState,
} from "../api/client";
import { DEMO_TRACKS, findDemoTrack, parseLrc, type DemoTrack, type LyricLine } from "../data/musicPreview";

export type TabKey = "standby" | "music" | "settings";
export type SettingsSectionKey =
  | "appearance"
  | "network"
  | "audio"
  | "netease"
  | "weather"
  | "home_assistant"
  | "voice"
  | "system";

const LIKED_STORAGE_KEY = "thinksmart_liked_tracks";
const PLAY_MODES: PlayMode[] = ["list", "single", "shuffle"];

const DEFAULT_CONFIG: AppConfig = {
  server: { host: "0.0.0.0", port: 8765, lan_pin: "" },
  ui: { orientation: "landscape", theme_mode: "ambient", day_start_hour: 7, night_start_hour: 19 },
  weather: { city: "Shanghai", latitude: 31.2304, longitude: 121.4737 },
  screen: { brightness: 70, auto_sleep_seconds: 300, proximity_wake: true, proximity_threshold: 35, auto_brightness: false },
  home_assistant: { enabled: false, url: "", token: "", entities: [] },
  music: { mpv_socket: "/tmp/thinksmart-mpv.sock", duck_volume: 20, audio_device: "pipewire/thinksmart_aec_sink" },
  voice: {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好小刘",
    wake_word_pinyin: "n ǐ h ǎo x iǎo l iú",
    kws_threshold: 0.25,
    dashscope_host: "",
    dashscope_api_key: "",
    dashscope_model: "fun-asr-realtime",
    llm_base_url: "https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
    llm_api_key: "",
    llm_model: "qwen3.8-flash",
    tts_enabled: true,
    tts_model: "qwen3-tts-flash",
    tts_voice: "Cherry",
    wake_ack_text: "我在哦",
    asr_ack_text: "我看看！",
    kws_model_dir: "",
  },
};

const AMBIENT_PALETTES: Array<[string, string]> = [
  ["224, 114, 96", "164, 94, 132"],
  ["218, 148, 86", "156, 88, 94"],
  ["196, 102, 136", "134, 96, 158"],
  ["214, 122, 82", "132, 112, 92"],
  ["184, 132, 96", "126, 98, 124"],
];

function hashPalette(seed: string): [string, string] {
  let hash = 0;
  for (let i = 0; i < seed.length; i += 1) hash = (hash * 31 + seed.charCodeAt(i)) >>> 0;
  return AMBIENT_PALETTES[hash % AMBIENT_PALETTES.length];
}

function cloneConfig(cfg: AppConfig): AppConfig {
  return JSON.parse(JSON.stringify(cfg)) as AppConfig;
}

function boostAmbientRgb(r: number, g: number, b: number): string {
  const max = Math.max(r, g, b, 1);
  const scale = max < 180 ? 180 / max : 1;
  return `${Math.min(245, Math.round(r * scale))}, ${Math.min(235, Math.round(g * scale))}, ${Math.min(235, Math.round(b * scale))}`;
}

function loadInitialLikedTracks(): Track[] {
  try {
    const raw = localStorage.getItem(LIKED_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed as Track[];
    }
  } catch {
    // ignore storage parse error
  }
  return DEMO_TRACKS.filter((t) => [1001, 1002, 1004].includes(t.id));
}

export const useAppStore = defineStore("app", () => {
  const activeTab = ref<TabKey>("standby");
  const settingsSection = ref<SettingsSectionKey>("appearance");
  const now = ref<Date>(new Date());
  const config = ref<AppConfig>(cloneConfig(DEFAULT_CONFIG));
  const systemInfo = ref<SystemInfo | null>(null);
  const weather = ref<WeatherState | null>(null);
  const haEnabled = ref<boolean>(false);
  const haEntities = ref<HaEntity[]>([]);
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

  let fallbackAudio: HTMLAudioElement | null = null;
  let lastFallbackUrl = "";

  const screenOn = ref<boolean>(true);
  const wsConnected = ref<boolean>(false);
  const ambientPrimary = ref<string>(DEMO_TRACKS[0].accentPrimary);
  const ambientSecondary = ref<string>(DEMO_TRACKS[0].accentSecondary);
  const voice = ref<VoiceState>({ visible: false, state: "idle", text: "", reply: "", actions: [] });

  let ws: WebSocket | null = null;
  let reconnectTimer: number | null = null;
  let clockTimer: number | null = null;
  let weatherTimer: number | null = null;
  let sleepTimer: number | null = null;
  let voiceHideTimer: number | null = null;

  const isDaytime = computed(() => {
    const h = now.value.getHours();
    const { day_start_hour: start, night_start_hour: end } = config.value.ui;
    return start < end ? h >= start && h < end : h >= start || h < end;
  });

  const resolvedTheme = computed<"ambient" | "day" | "night">(() =>
    config.value.ui.theme_mode === "auto_day_night" ? (isDaytime.value ? "day" : "night") : "ambient",
  );

  const playMode = computed<PlayMode>(() => music.value.play_mode || "list");

  const currentTrackCoverGradient = computed(() => {
    const t = music.value.track;
    if (!t) return "linear-gradient(135deg, #334155 0%, #0f172a 100%)";
    return findDemoTrack(t.id)?.coverGradient || "linear-gradient(135deg, #38bdf8 0%, #f43f5e 100%)";
  });

  function applyThemeCssVars() {
    const root = document.documentElement;
    root.dataset.theme = resolvedTheme.value;
    root.style.setProperty("--ambient-primary", ambientPrimary.value);
    root.style.setProperty("--ambient-secondary", ambientSecondary.value);
  }

  // Only mutate :root CSS variables when theme or ambient palette actually changes (avoids 1Hz full-tree recalc)
  watch([resolvedTheme, ambientPrimary, ambientSecondary], applyThemeCssVars, { immediate: true });

  function isLiked(trackId?: number): boolean {
    return Boolean(trackId && likedTracks.value.some((t) => t.id === trackId));
  }

  function toggleLike(track?: Track | null) {
    if (!track) return;
    if (isLiked(track.id)) {
      likedTracks.value = likedTracks.value.filter((t) => t.id !== track.id);
    } else {
      likedTracks.value = [track, ...likedTracks.value];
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
    const [lyricRes, simRes] = await Promise.allSettled([
      apiGet<{ lyric: string }>(`/api/music/lyric?id=${track.id}`),
      apiGet<{ songs: Track[] }>(`/api/music/similar?id=${track.id}`),
    ]);
    currentLyrics.value =
      lyricRes.status === "fulfilled" && lyricRes.value.lyric ? parseLrc(lyricRes.value.lyric) : [];
    const sim = simRes.status === "fulfilled" ? simRes.value.songs || [] : [];
    similarTracks.value = sim.length ? sim : DEMO_TRACKS.filter((t) => t.id !== track.id);
  }

  function updateAmbientFromTrack(track: Track | null) {
    if (!track) {
      ambientPrimary.value = "224, 114, 96";
      ambientSecondary.value = "164, 94, 132";
      return;
    }
    const demo = findDemoTrack(track.id);
    if (demo) {
      ambientPrimary.value = demo.accentPrimary;
      ambientSecondary.value = demo.accentSecondary;
      return;
    }
    const [p, s] = hashPalette(`${track.id}:${track.name}`);
    ambientPrimary.value = p;
    ambientSecondary.value = s;

    if (!track.cover) return;
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => {
      try {
        const canvas = document.createElement("canvas");
        canvas.width = 16;
        canvas.height = 16;
        const ctx = canvas.getContext("2d");
        if (!ctx) return;
        ctx.drawImage(img, 0, 0, 16, 16);
        const data = ctx.getImageData(0, 0, 16, 16).data;
        let r1 = 0, g1 = 0, b1 = 0, c1 = 0, r2 = 0, g2 = 0, b2 = 0, c2 = 0;
        for (let i = 0; i < data.length; i += 4) {
          if (i < data.length / 2) {
            r1 += data[i]; g1 += data[i + 1]; b1 += data[i + 2]; c1 += 1;
          } else {
            r2 += data[i]; g2 += data[i + 1]; b2 += data[i + 2]; c2 += 1;
          }
        }
        if (c1 > 0 && c2 > 0) {
          ambientPrimary.value = boostAmbientRgb(r1 / c1, g1 / c1, b1 / c1);
          ambientSecondary.value = boostAmbientRgb(r2 / c2, g2 / c2, b2 / c2);
        }
      } catch {
        // Cross-origin cover without CORS headers: keep deterministic hash palette
      }
    };
    img.src = track.cover;
  }

  function resetAutoSleepTimer() {
    if (sleepTimer !== null) {
      window.clearTimeout(sleepTimer);
      sleepTimer = null;
    }
    const seconds = config.value.screen.auto_sleep_seconds;
    if (seconds > 0 && screenOn.value) {
      sleepTimer = window.setTimeout(() => void sleepScreen(), seconds * 1000);
    }
  }

  async function refreshConfig() {
    try {
      config.value = await apiGet<AppConfig>("/api/system/config");
      resetAutoSleepTimer();
    } catch {
      // keep defaults when backend offline
    }
  }

  async function saveConfig(updated: AppConfig) {
    config.value = await apiPut<AppConfig>("/api/system/config", updated);
    resetAutoSleepTimer();
    await Promise.all([refreshWeather(), refreshHa()]);
  }

  async function setThemeMode(mode: "ambient" | "auto_day_night") {
    const cloned = cloneConfig(config.value);
    cloned.ui.theme_mode = mode;
    config.value = cloned;
    try {
      await apiPut<AppConfig>("/api/system/config", cloned);
    } catch {
      // local preview still updates even if backend is offline
    }
  }

  async function toggleThemeMode() {
    await setThemeMode(config.value.ui.theme_mode === "ambient" ? "auto_day_night" : "ambient");
  }

  async function refreshSystemInfo() {
    try {
      const info = await apiGet<SystemInfo>("/api/system/info");
      systemInfo.value = info;
      screenOn.value = info.screen_on;
    } catch {
      // ignore
    }
  }

  async function refreshWeather() {
    try {
      weather.value = await apiGet<WeatherState>("/api/weather/current");
    } catch {
      weather.value = { city: config.value.weather.city, error: "离线预览模式" };
    }
  }

  async function refreshHa() {
    try {
      const res = await apiGet<{ enabled: boolean; entities: HaEntity[] }>("/api/ha/status");
      haEnabled.value = res.enabled;
      haEntities.value = res.entities;
    } catch {
      haEnabled.value = false;
      haEntities.value = [];
    }
  }

  function syncBrowserAudioFallback(state: MusicState) {
    if (state.mpv_available || !state.stream_url) {
      fallbackAudio?.pause();
      return;
    }
    if (!fallbackAudio) {
      fallbackAudio = new Audio();
      fallbackAudio.addEventListener("timeupdate", () => {
        if (fallbackAudio && !music.value.mpv_available) {
          music.value.position = Number(fallbackAudio.currentTime.toFixed(1));
          if (Number.isFinite(fallbackAudio.duration) && fallbackAudio.duration > 0) {
            music.value.duration = Number(fallbackAudio.duration.toFixed(1));
          }
        }
      });
      fallbackAudio.addEventListener("ended", () => {
        if (playMode.value === "single" && fallbackAudio) {
          fallbackAudio.currentTime = 0;
          void fallbackAudio.play().catch(() => {});
        } else {
          void nextTrack();
        }
      });
    }
    if (lastFallbackUrl !== state.stream_url) {
      lastFallbackUrl = state.stream_url;
      fallbackAudio.src = state.stream_url;
    }
    if (state.is_playing) void fallbackAudio.play().catch(() => {});
    else fallbackAudio.pause();
  }

  async function refreshNetEaseLibrary() {
    try {
      const rec = await apiGet<{ playlists: NetEasePlaylist[] }>("/api/music/recommend");
      recommendPlaylists.value = rec.playlists || [];
    } catch {
      // ignore
    }
    if (music.value.logged_in) {
      try {
        const [daily, pls] = await Promise.all([
          apiGet<{ songs: Track[] }>("/api/music/daily"),
          apiGet<{ playlists: NetEasePlaylist[] }>("/api/music/playlists"),
        ]);
        dailySongs.value = daily.songs || [];
        userPlaylists.value = pls.playlists || [];
      } catch {
        // ignore
      }
    } else {
      dailySongs.value = [];
      userPlaylists.value = [];
    }
  }

  async function refreshMusic() {
    try {
      const res = await apiGet<MusicState>("/api/music/status");
      if (res.netease_available) {
        isDemoMusic.value = false;
        const prevTrackId = music.value.track?.id;
        music.value = {
          ...res,
          track: res.track ?? music.value.track,
          queue: res.queue.length ? res.queue : music.value.queue,
        };
        syncBrowserAudioFallback(res);
        if (res.track && res.track.id !== prevTrackId) {
          updateAmbientFromTrack(res.track);
          await loadLyricsAndSimilar(res.track);
        }
        await refreshNetEaseLibrary();
      }
    } catch {
      // Keep local preview playlist when backend offline
    }
  }

  async function playTrack(track: Track | DemoTrack, openVinyl = false) {
    playError.value = "";
    const demo = findDemoTrack(track.id);
    if (!demo && !isDemoMusic.value) {
      try {
        const res = await apiPost<MusicState & { ok?: boolean; error?: string }>("/api/music/play", track);
        if (res.ok === false) {
          playError.value = res.error || "无法播放该歌曲";
          return;
        }
        music.value = { ...music.value, ...res };
        syncBrowserAudioFallback(music.value);
        updateAmbientFromTrack(track);
        await loadLyricsAndSimilar(track);
        if (openVinyl) vinylPlayerOpen.value = true;
        return;
      } catch (err) {
        playError.value = err instanceof Error ? err.message : "播放请求失败";
        return;
      }
    }

    isDemoMusic.value = true;
    const queue = [...music.value.queue];
    let idx = queue.findIndex((t) => t.id === track.id);
    if (idx === -1) {
      queue.push(track);
      idx = queue.length - 1;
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
    await loadLyricsAndSimilar(track);
    if (openVinyl) vinylPlayerOpen.value = true;
  }

  async function togglePlayPause() {
    if (!isDemoMusic.value) {
      try {
        const res = await apiPost<MusicState>("/api/music/toggle");
        music.value = { ...music.value, ...res };
        syncBrowserAudioFallback(music.value);
        return;
      } catch {
        // fallback to local toggle
      }
    }
    music.value.is_playing = !music.value.is_playing;
  }

  async function cyclePlayMode() {
    const next = PLAY_MODES[(PLAY_MODES.indexOf(playMode.value) + 1) % PLAY_MODES.length];
    music.value.play_mode = next;
    if (!isDemoMusic.value) {
      try {
        const res = await apiPost<MusicState>("/api/music/mode", { mode: next });
        music.value = { ...music.value, ...res };
      } catch {
        // keep optimistic local mode
      }
    }
  }

  async function stepTrack(direction: 1 | -1, autoAdvance = false) {
    if (!isDemoMusic.value) {
      try {
        const res = await apiPost<MusicState>(direction === 1 ? "/api/music/next" : "/api/music/prev");
        music.value = { ...music.value, ...res };
        syncBrowserAudioFallback(music.value);
        if (music.value.track) {
          updateAmbientFromTrack(music.value.track);
          await loadLyricsAndSimilar(music.value.track);
        }
        return;
      } catch {
        // fallback to local queue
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

  function seekPosition(seconds: number) {
    const target = Math.max(0, Math.min(music.value.duration || 1, seconds));
    music.value.position = target;
    if (!isDemoMusic.value) {
      if (fallbackAudio && !music.value.mpv_available) fallbackAudio.currentTime = target;
      void apiPost("/api/music/seek", { seconds: target }).catch(() => {});
    }
  }

  async function sleepScreen() {
    screenOn.value = false;
    try {
      await apiPost("/api/system/screen/sleep");
    } catch {
      // allow local preview of sleep shield
    }
  }

  async function wakeScreen() {
    screenOn.value = true;
    resetAutoSleepTimer();
    try {
      await apiPost("/api/system/screen/wake");
    } catch {
      // ignore
    }
  }

  async function toggleHaEntity(entity: HaEntity) {
    const domain = entity.entity_id.split(".")[0];
    const service = entity.state === "on" ? "turn_off" : "turn_on";
    await apiPost("/api/ha/call", { domain, service, entity_id: entity.entity_id });
    await refreshHa();
  }

  function openVoiceOverlay() {
    if (voiceHideTimer !== null) {
      window.clearTimeout(voiceHideTimer);
      voiceHideTimer = null;
    }
    voice.value = { visible: true, state: "listening", text: "", reply: "", actions: [] };
  }

  function closeVoiceOverlay() {
    voice.value.visible = false;
    voice.value.state = "idle";
  }

  async function sendVoiceText(text: string) {
    const trimmed = text.trim();
    if (!trimmed) return;
    voice.value = { visible: true, state: "thinking", text: trimmed, reply: "", actions: [] };
    try {
      const res = await apiPost<{
        reply: string;
        actions: Array<{ tool: string; args: Record<string, unknown>; result: Record<string, unknown> }>;
      }>("/api/voice/command", { text: trimmed });
      voice.value = { visible: true, state: "done", text: trimmed, reply: res.reply, actions: res.actions || [] };
      await refreshSystemInfo();
    } catch (err) {
      voice.value = {
        visible: true,
        state: "done",
        text: trimmed,
        reply: err instanceof Error ? err.message : "请求失败",
        actions: [],
      };
    }
  }

  function connectWebSocket() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    try {
      ws = new WebSocket(getWsUrl());
      ws.onopen = () => (wsConnected.value = true);
      ws.onclose = () => {
        wsConnected.value = false;
        reconnectTimer = window.setTimeout(connectWebSocket, 3000);
      };
      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data) as { type: string; payload: Record<string, unknown> };
          if (msg.type === "screen") {
            const on = Boolean(msg.payload.screen_on);
            screenOn.value = on;
            if (typeof msg.payload.brightness === "number") config.value.screen.brightness = msg.payload.brightness;
            if (on) resetAutoSleepTimer();
          } else if (msg.type === "music") {
            const prevId = music.value.track?.id;
            isDemoMusic.value = false;
            music.value = { ...music.value, ...(msg.payload as unknown as MusicState) };
            syncBrowserAudioFallback(music.value);
            if (music.value.track?.id !== prevId) {
              updateAmbientFromTrack(music.value.track);
              void loadLyricsAndSimilar(music.value.track);
            }
          } else if (msg.type === "voice") {
            const p = msg.payload as Partial<VoiceState>;
            if (p.state === "idle") {
              if (voiceHideTimer !== null) window.clearTimeout(voiceHideTimer);
              voice.value = { visible: false, state: "idle", text: "", reply: "", actions: [] };
              return;
            }
            voice.value = {
              visible: true,
              state: p.state || "done",
              text: p.text || "",
              reply: p.reply || "",
              actions: p.actions || [],
            };
            if (p.state === "done") {
              if (voiceHideTimer !== null) window.clearTimeout(voiceHideTimer);
              voiceHideTimer = window.setTimeout(() => (voice.value.visible = false), 7000);
            }
          } else if (msg.type === "config") {
            config.value = msg.payload as unknown as AppConfig;
            resetAutoSleepTimer();
          } else if (msg.type === "ui") {
            const p = msg.payload as { tab?: TabKey; settings_section?: SettingsSectionKey; vinyl_open?: boolean };
            if (p.tab) activeTab.value = p.tab;
            if (p.settings_section) settingsSection.value = p.settings_section;
            if (typeof p.vinyl_open === "boolean") vinylPlayerOpen.value = p.vinyl_open;
          }
        } catch {
          // ignore malformed event
        }
      };
    } catch {
      reconnectTimer = window.setTimeout(connectWebSocket, 3000);
    }
  }

  function startLifecycle() {
    void Promise.all([refreshConfig(), refreshSystemInfo(), refreshWeather(), refreshHa(), refreshMusic()]);
    connectWebSocket();

    clockTimer = window.setInterval(() => {
      now.value = new Date();
      if (isDemoMusic.value && music.value.is_playing && music.value.duration > 0) {
        if (music.value.position + 1 >= music.value.duration) {
          void nextTrack(true);
        } else {
          music.value.position = Number((music.value.position + 1).toFixed(1));
        }
      }
    }, 1000);

    weatherTimer = window.setInterval(() => void refreshWeather(), 15 * 60 * 1000);
    window.addEventListener("pointerdown", resetAutoSleepTimer, { passive: true });
    resetAutoSleepTimer();
  }

  function stopLifecycle() {
    if (clockTimer !== null) window.clearInterval(clockTimer);
    if (weatherTimer !== null) window.clearInterval(weatherTimer);
    if (sleepTimer !== null) window.clearTimeout(sleepTimer);
    if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    if (voiceHideTimer !== null) window.clearTimeout(voiceHideTimer);
    window.removeEventListener("pointerdown", resetAutoSleepTimer);
    ws?.close();
  }

  return {
    activeTab,
    settingsSection,
    now,
    config,
    systemInfo,
    weather,
    haEnabled,
    haEntities,
    music,
    playMode,
    isDemoMusic,
    vinylPlayerOpen,
    likedTracks,
    similarTracks,
    currentLyrics,
    dailySongs,
    userPlaylists,
    recommendPlaylists,
    playError,
    currentTrackCoverGradient,
    screenOn,
    wsConnected,
    voice,
    isDaytime,
    resolvedTheme,
    isLiked,
    toggleLike,
    startLifecycle,
    stopLifecycle,
    refreshConfig,
    saveConfig,
    setThemeMode,
    toggleThemeMode,
    refreshSystemInfo,
    refreshWeather,
    refreshHa,
    refreshMusic,
    refreshNetEaseLibrary,
    playTrack,
    togglePlayPause,
    cyclePlayMode,
    nextTrack,
    prevTrack,
    seekPosition,
    sleepScreen,
    wakeScreen,
    toggleHaEntity,
    openVoiceOverlay,
    closeVoiceOverlay,
    sendVoiceText,
    updateAmbientFromTrack,
  };
});
