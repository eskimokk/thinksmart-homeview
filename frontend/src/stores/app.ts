import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";
import {
  apiGet,
  apiPatch,
  apiPost,
  apiPut,
  clonePlain,
  getWsUrl,
  requireOperationSuccess,
  type AppConfig,
  type DeepPartial,
  type HaEntity,
  type MusicState,
  type OperationResult,
  type NetEasePlaylist,
  type PlayMode,
  type SystemInfo,
  type Track,
  type VoiceState,
  type WeatherState,
} from "../api/client";
import { DEMO_TRACKS, findDemoTrack, parseLrc, type DemoTrack, type LyricLine } from "../data/musicPreview";
import { resolveTrackAmbientPalette } from "../utils/ambientPalette";
import { BrowserAudioFallback } from "../utils/browserAudio";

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
  weather: { city: "上海", latitude: 31.2304, longitude: 121.4737 },
  screen: { brightness: 70, auto_sleep_seconds: 300, proximity_wake: true, proximity_threshold: 35, auto_brightness: false },
  home_assistant: { enabled: false, url: "", token: "", entities: [] },
  music: { mpv_socket: "/tmp/thinksmart-mpv.sock", duck_volume: 20, audio_device: "pipewire" },
  voice: {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好小刘",
    wake_word_pinyin: "n ǐ h ǎo x iǎo l iú",
    kws_threshold: 0.25,
    kws_input_mode: "dual_channel",
    beamforming_enabled: true,
    mic_distance_m: 0.07,
    enc_enabled: true,
    barge_in_enabled: true,
    vad_threshold: 0.45,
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
  const config = ref<AppConfig>(clonePlain(DEFAULT_CONFIG));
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

  const screenOn = ref<boolean>(true);
  const wsConnected = ref<boolean>(false);
  const ambientPrimary = ref<string>(DEMO_TRACKS[0].accentPrimary);
  const ambientSecondary = ref<string>(DEMO_TRACKS[0].accentSecondary);
  const voice = ref<VoiceState>({ visible: false, state: "idle", text: "", reply: "", actions: [] });
  const volumeHud = ref<{ visible: boolean; volume: number; muted: boolean }>({
    visible: false,
    volume: 65,
    muted: false,
  });
  let volumeHudTimer: number | null = null;

  function showVolumeHud(volume: number, muted: boolean) {
    volumeHud.value = { visible: true, volume, muted };
    if (systemInfo.value) {
      systemInfo.value = { ...systemInfo.value, volume, muted };
    }
    if (volumeHudTimer !== null) window.clearTimeout(volumeHudTimer);
    volumeHudTimer = window.setTimeout(() => {
      volumeHud.value = { ...volumeHud.value, visible: false };
      volumeHudTimer = null;
    }, 1800);
  }

  let ws: WebSocket | null = null;
  let reconnectTimer: number | null = null;
  let clockTimer: number | null = null;
  let weatherTimer: number | null = null;
  let lastActivitySent = 0;
  let haTimer: number | null = null;
  let lifecycleRunning = false;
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

  const browserAudio = new BrowserAudioFallback({
    getMpvAvailable: () => Boolean(music.value.mpv_available),
    getPlayMode: () => playMode.value,
    onProgress: (pos, dur) => {
      music.value.position = pos;
      if (dur !== undefined) music.value.duration = dur;
    },
    onAdvance: () => void nextTrack(true),
    onError: (msg) => (playError.value = msg),
  });

  const currentTrackCoverGradient = computed(() => {
    const t = music.value.track;
    if (!t) return "linear-gradient(135deg, #334155 0%, #0f172a 100%)";
    return findDemoTrack(t.id)?.coverGradient || "linear-gradient(135deg, #38bdf8 0%, #f43f5e 100%)";
  });

  watch(
    [resolvedTheme, ambientPrimary, ambientSecondary],
    ([theme, primary, secondary]) => {
      const root = document.documentElement;
      root.dataset.theme = theme;
      root.style.setProperty("--ambient-primary", primary);
      root.style.setProperty("--ambient-secondary", secondary);
    },
    { immediate: true },
  );

  function isLiked(trackId?: number): boolean {
    return Boolean(trackId && likedTracks.value.some((t) => t.id === trackId));
  }

  async function toggleLike(track?: Track | null) {
    if (!track) return;
    if (!isDemoMusic.value) {
      try {
        const res = await apiPost<MusicState>("/api/music/favorite", { track, liked: !isLiked(track.id) });
        likedTracks.value = res.liked_tracks || [];
      } catch (err) {
        playError.value = err instanceof Error ? err.message : "收藏更新失败";
      }
      return;
    }
    likedTracks.value = isLiked(track.id)
      ? likedTracks.value.filter((t) => t.id !== track.id)
      : [track, ...likedTracks.value];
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
    if (music.value.track?.id !== track.id) return;
    currentLyrics.value = lyricRes.status === "fulfilled" && lyricRes.value.lyric ? parseLrc(lyricRes.value.lyric) : [];
    const sim = simRes.status === "fulfilled" ? simRes.value.songs || [] : [];
    similarTracks.value = sim;
  }

  function updateAmbientFromTrack(track: Track | null) {
    resolveTrackAmbientPalette(track, (primary, secondary) => {
      if (music.value.track?.id !== track?.id) return;
      ambientPrimary.value = primary;
      ambientSecondary.value = secondary;
    });
  }

  function reportDeviceActivity() {
    if (!["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname)) return;
    const now = Date.now();
    if (now - lastActivitySent < 1000) return;
    lastActivitySent = now;
    void apiPost("/api/system/screen/activity").catch(() => {});
  }

  async function refreshConfig() {
    try {
      config.value = await apiGet<AppConfig>("/api/system/config");
    } catch {
      // keep defaults when backend offline
    }
  }

  async function saveConfig(updated: AppConfig) {
    config.value = await apiPut<AppConfig>("/api/system/config", updated);
    await Promise.all([refreshWeather(), refreshHa()]);
  }

  async function patchConfig(partial: DeepPartial<AppConfig>) {
    config.value = await apiPatch<AppConfig>("/api/system/config", partial);
    const tasks: Array<Promise<unknown>> = [];
    if (partial.weather) tasks.push(refreshWeather());
    if (partial.home_assistant) tasks.push(refreshHa());
    if (tasks.length) await Promise.all(tasks);
  }

  async function setThemeMode(mode: "ambient" | "auto_day_night") {
    config.value.ui.theme_mode = mode;
    try {
      await patchConfig({ ui: { theme_mode: mode } });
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

  async function refreshNetEaseLibrary() {
    const accountId = music.value.logged_in ? music.value.user?.user_id : undefined;
    if (accountId === undefined) {
      dailySongs.value = [];
      userPlaylists.value = [];
    }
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
        await loadLyricsAndSimilar(music.value.track);
      }
      await refreshNetEaseLibrary();
    } catch {
      // Keep local preview playlist when backend offline
    }
  }

  async function playTrack(track: Track | DemoTrack, openVinyl = false) {
    playError.value = "";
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

    if (!findDemoTrack(targetTrack.id)) {
      try {
        const res = await apiPost<MusicState & OperationResult>("/api/music/play", targetTrack);
        if (Array.isArray(res.queue)) {
          music.value = { ...music.value, ...res };
          browserAudio.sync(music.value);
        }
        requireOperationSuccess(res, "无法播放该歌曲");
        isDemoMusic.value = false;
        updateAmbientFromTrack(targetTrack);
        await loadLyricsAndSimilar(targetTrack);
        if (openVinyl) vinylPlayerOpen.value = true;
        return;
      } catch (err) {
        playError.value = err instanceof Error ? err.message : "播放请求失败";
        return;
      }
    }

    if (!isDemoMusic.value) {
      playError.value = "该曲目没有可用音源";
      return;
    }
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
    playError.value = "";
    if (!music.value.mpv_available) browserAudio.ensure();
    if (music.value.track && findDemoTrack(music.value.track.id) && music.value.netease_available && !music.value.is_playing) {
      await playTrack(music.value.track, false);
      return;
    }
    if (!isDemoMusic.value) {
      try {
        const res = await apiPost<MusicState & OperationResult>("/api/music/toggle");
        music.value = { ...music.value, ...res };
        browserAudio.sync(music.value);
        requireOperationSuccess(res, "播放状态更新失败");
        return;
      } catch (err) {
        playError.value = err instanceof Error ? err.message : "播放状态更新失败";
        return;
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
        await refreshMusic();
      }
    }
  }

  async function stepTrack(direction: 1 | -1, autoAdvance = false) {
    playError.value = "";
    if (!isDemoMusic.value) {
      try {
        const res = await apiPost<MusicState & OperationResult>(direction === 1 ? "/api/music/next" : "/api/music/prev");
        music.value = { ...music.value, ...res };
        browserAudio.sync(music.value);
        requireOperationSuccess(res, "切歌失败");
        if (music.value.track) {
          updateAmbientFromTrack(music.value.track);
          await loadLyricsAndSimilar(music.value.track);
        }
        return;
      } catch (err) {
        playError.value = err instanceof Error ? err.message : "切歌失败";
        return;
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
    const target = Math.max(0, Math.min(music.value.duration || 1, seconds));
    if (isDemoMusic.value) {
      music.value.position = target;
      return;
    }
    try {
      const res = await apiPost<MusicState & OperationResult>("/api/music/seek", { seconds: target });
      music.value = { ...music.value, ...res };
      requireOperationSuccess(res, "播放进度调整失败");
      browserAudio.seek(res.position);
      playError.value = "";
    } catch (err) {
      playError.value = err instanceof Error ? err.message : "播放进度调整失败";
    }
  }

  async function sleepScreen() {
    try {
      const result = await apiPost<{ screen_on: boolean }>("/api/system/screen/sleep");
      screenOn.value = result.screen_on;
    } catch {
      // Keep the last confirmed hardware state.
    }
  }

  async function wakeScreen() {
    try {
      const result = await apiPost<{ screen_on: boolean }>("/api/system/screen/wake");
      screenOn.value = result.screen_on;
    } catch {
      // Keep the last confirmed hardware state.
    }
  }

  async function toggleHaEntity(entity: HaEntity) {
    const domain = entity.entity_id.split(".")[0];
    const service = entity.state === "on" ? "turn_off" : "turn_on";
    await apiPost("/api/ha/call", { domain, service, entity_id: entity.entity_id });
    await refreshHa();
  }

  function clearVoiceHideTimer() {
    if (voiceHideTimer !== null) {
      window.clearTimeout(voiceHideTimer);
      voiceHideTimer = null;
    }
  }

  function setVoiceState(next: Partial<VoiceState> & { state: VoiceState["state"] }) {
    clearVoiceHideTimer();
    if (next.state === "idle") {
      voice.value = { visible: false, state: "idle", text: "", reply: "", actions: [] };
      return;
    }
    voice.value = {
      visible: next.visible ?? true,
      state: next.state,
      text: next.text ?? "",
      reply: next.reply ?? "",
      actions: next.actions ?? [],
    };
    if (next.state === "done") {
      voiceHideTimer = window.setTimeout(() => (voice.value.visible = false), 7000);
    }
  }

  function openVoiceOverlay() {
    setVoiceState({ state: "listening", text: "", reply: "", actions: [] });
  }

  function closeVoiceOverlay() {
    setVoiceState({ state: "idle" });
  }

  async function sendVoiceText(text: string) {
    const trimmed = text.trim();
    if (!trimmed) return;
    setVoiceState({ state: "thinking", text: trimmed });
    try {
      const res = await apiPost<{
        ok?: boolean;
        error?: string;
        tts_error?: string;
        interrupted?: boolean;
        silent_dismiss?: boolean;
        reply: string;
        actions: Array<{ tool: string; args: Record<string, unknown>; result: Record<string, unknown> }>;
      }>("/api/voice/command", { text: trimmed });
      if (res.interrupted) return;
      if (res.silent_dismiss) {
        closeVoiceOverlay();
        return;
      }
      const reply = res.reply || res.error || "";
      setVoiceState({ state: "done", text: trimmed, reply: res.tts_error ? `${reply}（${res.tts_error}）` : reply, actions: res.actions || [] });
      await refreshSystemInfo();
    } catch (err) {
      setVoiceState({
        state: "done",
        text: trimmed,
        reply: err instanceof Error ? err.message : "请求失败",
      });
    }
  }

  function connectWebSocket() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    try {
      ws = new WebSocket(getWsUrl());
      ws.onopen = () => {
        wsConnected.value = true;
        void Promise.all([refreshConfig(), refreshSystemInfo(), refreshWeather(), refreshHa(), refreshMusic()]);
      };
      ws.onclose = () => {
        wsConnected.value = false;
        if (lifecycleRunning) reconnectTimer = window.setTimeout(connectWebSocket, 3000);
      };
      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data) as { type: string; payload: Record<string, unknown> };
          if (msg.type === "screen") {
            const on = Boolean(msg.payload.screen_on);
            screenOn.value = on;
            if (systemInfo.value && typeof msg.payload.brightness === "number") {
              systemInfo.value = { ...systemInfo.value, screen_on: on, brightness: msg.payload.brightness };
            }
          } else if (msg.type === "music") {
            const prevId = music.value.track?.id;
            const previousLogin = music.value.logged_in;
            isDemoMusic.value = false;
            music.value = { ...music.value, ...(msg.payload as unknown as MusicState) };
            if (music.value.liked_tracks) likedTracks.value = music.value.liked_tracks;
            browserAudio.sync(music.value);
            if (previousLogin !== music.value.logged_in) void refreshNetEaseLibrary();
            if (typeof msg.payload.error === "string") playError.value = msg.payload.error;
            if (music.value.track?.id !== prevId) {
              updateAmbientFromTrack(music.value.track);
              void loadLyricsAndSimilar(music.value.track);
            }
          } else if (msg.type === "voice") {
            const p = msg.payload as Partial<VoiceState>;
            setVoiceState({ ...p, state: p.state || "done" });
          } else if (msg.type === "config") {
            const next = msg.payload as unknown as AppConfig;
            const weatherChanged = JSON.stringify(config.value.weather) !== JSON.stringify(next.weather);
            const haChanged = JSON.stringify(config.value.home_assistant) !== JSON.stringify(next.home_assistant);
            config.value = next;
            if (weatherChanged) void refreshWeather();
            if (haChanged) void refreshHa();
          } else if (msg.type === "volume") {
            const vol = typeof msg.payload.volume === "number" ? msg.payload.volume : volumeHud.value.volume;
            const muted = Boolean(msg.payload.muted);
            showVolumeHud(vol, muted);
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

  function reconnectWebSocket() {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (ws) {
      ws.onclose = null;
      ws.close();
      ws = null;
    }
    wsConnected.value = false;
    connectWebSocket();
  }

  function startLifecycle() {
    lifecycleRunning = true;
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
    haTimer = window.setInterval(() => { void refreshHa(); void refreshSystemInfo(); }, 15000);
    window.addEventListener("pointerdown", reportDeviceActivity, { passive: true });
  }

  function stopLifecycle() {
    lifecycleRunning = false;
    if (clockTimer !== null) window.clearInterval(clockTimer);
    if (weatherTimer !== null) window.clearInterval(weatherTimer);
    if (haTimer !== null) window.clearInterval(haTimer);
    if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    if (volumeHudTimer !== null) window.clearTimeout(volumeHudTimer);
    clearVoiceHideTimer();
    window.removeEventListener("pointerdown", reportDeviceActivity);
    if (ws) ws.onclose = null;
    ws?.close();
    ws = null;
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
    volumeHud,
    isDaytime,
    resolvedTheme,
    isLiked,
    toggleLike,
    startLifecycle,
    stopLifecycle,
    reconnectWebSocket,
    refreshConfig,
    saveConfig,
    patchConfig,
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
    setVoiceState,
    openVoiceOverlay,
    closeVoiceOverlay,
    sendVoiceText,
    updateAmbientFromTrack,
  };
});
