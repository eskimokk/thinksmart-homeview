import { defineStore, storeToRefs } from "pinia";
import { computed, ref, watch } from "vue";
import {
  apiGet,
  apiPatch,
  apiPost,
  apiPut,
  clonePlain,
  getWsUrl,
  type AppConfig,
  type DeepPartial,
  type HaEntity,
  type PhotoGalleryState,
  type SystemInfo,
  type VoiceState,
  type WeatherState,
} from "../api/client";
import { useMusicStore } from "./music";
import { usePhotoStore } from "./photos";

export type TabKey = "standby" | "music" | "settings";
export type SettingsSectionKey =
  | "appearance"
  | "standby"
  | "network"
  | "audio"
  | "netease"
  | "weather"
  | "home_assistant"
  | "voice"
  | "system";

const DEFAULT_CONFIG: AppConfig = {
  server: { host: "0.0.0.0", port: 8765, lan_pin: "" },
  ui: {
    orientation: "landscape",
    theme_mode: "ambient",
    day_start_hour: 7,
    night_start_hour: 19,
    standby_mode: "clock",
    photo_interval_seconds: 30,
    photo_order: "shuffle",
    photo_fit: "cover",
    photo_show_clock: true,
    photo_show_weather: true,
  },
  weather: { city: "上海", latitude: 31.2304, longitude: 121.4737 },
  screen: {
    brightness: 70,
    auto_sleep_seconds: 300,
    proximity_wake: true,
    proximity_threshold: 35,
    auto_brightness: false,
  },
  home_assistant: { enabled: false, url: "", token: "", entities: [] },
  music: { mpv_socket: "/tmp/thinksmart-mpv.sock", duck_volume: 20, audio_device: "pipewire" },
  voice: {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好小刘",
    wake_word_pinyin: "n ǐ h ǎo x iǎo l iú",
    kws_threshold: 0.25,
    kws_input_mode: "mono",
    aec_enabled: true,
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

export const useAppStore = defineStore("app", () => {
  const musicStore = useMusicStore();
  const photoStore = usePhotoStore();
  const musicRefs = storeToRefs(musicStore);
  const photoRefs = storeToRefs(photoStore);

  const activeTab = ref<TabKey>("standby");
  const settingsSection = ref<SettingsSectionKey>("appearance");
  const now = ref<Date>(new Date());
  const config = ref<AppConfig>(clonePlain(DEFAULT_CONFIG));
  const systemInfo = ref<SystemInfo | null>(null);
  const weather = ref<WeatherState | null>(null);
  const haEnabled = ref<boolean>(false);
  const haEntities = ref<HaEntity[]>([]);
  const haBusyIds = new Set<string>();

  const screenOn = ref<boolean>(true);
  const wsConnected = ref<boolean>(false);
  const photoChromeVisible = ref<boolean>(true);
  const voicePinned = ref<boolean>(false);
  const voice = ref<VoiceState>({ visible: false, state: "idle", text: "", reply: "", actions: [] });
  const volumeHud = ref<{ visible: boolean; volume: number; muted: boolean }>({
    visible: false,
    volume: 65,
    muted: false,
  });

  let volumeHudTimer: number | null = null;
  let photoChromeTimer: number | null = null;
  let ws: WebSocket | null = null;
  let reconnectTimer: number | null = null;
  let clockTimer: number | null = null;
  let weatherTimer: number | null = null;
  let weatherRetryTimer: number | null = null;
  let weatherRequestGeneration = 0;
  let haTimer: number | null = null;
  let lastActivitySent = 0;
  let lifecycleRunning = false;
  let lastHydrationStarted = 0;
  let voiceHideTimer: number | null = null;

  const isDaytime = computed(() => {
    const h = now.value.getHours();
    const { day_start_hour: start, night_start_hour: end } = config.value.ui;
    return start < end ? h >= start && h < end : h >= start || h < end;
  });

  const resolvedTheme = computed<"ambient" | "day" | "night">(() =>
    config.value.ui.theme_mode === "auto_day_night" ? (isDaytime.value ? "day" : "night") : "ambient",
  );

  watch(
    [resolvedTheme, musicRefs.ambientPrimary, musicRefs.ambientSecondary],
    ([theme, primary, secondary]) => {
      const root = document.documentElement;
      root.dataset.theme = theme;
      root.style.setProperty("--ambient-primary", primary);
      root.style.setProperty("--ambient-secondary", secondary);
    },
    { immediate: true },
  );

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

  function reportDeviceActivity() {
    if (!["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname)) return;
    const ts = Date.now();
    if (ts - lastActivitySent < 1000) return;
    lastActivitySent = ts;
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

  async function setStandbyMode(mode: "clock" | "photo_frame") {
    config.value.ui.standby_mode = mode;
    try {
      await patchConfig({ ui: { standby_mode: mode } });
    } catch {
      // local preview still updates even if backend is offline
    }
  }

  async function toggleStandbyMode() {
    await setStandbyMode(config.value.ui.standby_mode === "photo_frame" ? "clock" : "photo_frame");
  }

  async function refreshSystemInfo() {
    try {
      const prevIp = systemInfo.value?.ip || "";
      const info = await apiGet<SystemInfo>("/api/system/info");
      systemInfo.value = info;
      screenOn.value = info.screen_on;
      const networkRecovered =
        info.ip && info.ip !== "127.0.0.1" && (!prevIp || prevIp === "127.0.0.1" || prevIp !== info.ip);
      if (networkRecovered && (!weather.value || weather.value.error || weather.value.stale || weather.value.temp == null)) {
        void refreshWeather();
      }
    } catch {
      // ignore
    }
  }

  function clearWeatherRetryTimer() {
    if (weatherRetryTimer !== null) {
      window.clearTimeout(weatherRetryTimer);
      weatherRetryTimer = null;
    }
  }

  async function refreshWeather() {
    clearWeatherRetryTimer();
    const generation = ++weatherRequestGeneration;
    try {
      const data = await apiGet<WeatherState>("/api/weather/current");
      if (generation !== weatherRequestGeneration) return;
      weather.value = data;
      if (lifecycleRunning && (data.error || data.stale || data.temp == null)) {
        weatherRetryTimer = window.setTimeout(() => void refreshWeather(), 30000);
      }
    } catch {
      if (generation !== weatherRequestGeneration) return;
      weather.value = { city: config.value.weather.city, error: "离线预览模式" };
      if (lifecycleRunning) {
        weatherRetryTimer = window.setTimeout(() => void refreshWeather(), 30000);
      }
    }
  }

  async function refreshHa() {
    if (!config.value.home_assistant.enabled) {
      haEnabled.value = false;
      haEntities.value = [];
      return;
    }
    try {
      const res = await apiGet<{ enabled: boolean; entities: HaEntity[] }>("/api/ha/status");
      haEnabled.value = res.enabled;
      haEntities.value = res.entities;
    } catch {
      haEnabled.value = false;
      haEntities.value = [];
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
    if (haBusyIds.has(entity.entity_id)) return;
    haBusyIds.add(entity.entity_id);
    const domain = entity.entity_id.split(".")[0];
    const service = entity.state === "on" ? "turn_off" : "turn_on";
    try {
      await apiPost("/api/ha/call", { domain, service, entity_id: entity.entity_id });
      await refreshHa();
    } catch {
      // keep existing state when Home Assistant is temporarily unreachable
    } finally {
      haBusyIds.delete(entity.entity_id);
    }
  }

  function clearPhotoChromeTimer() {
    if (photoChromeTimer !== null) {
      window.clearTimeout(photoChromeTimer);
      photoChromeTimer = null;
    }
  }

  function revealPhotoChrome(autoHide = true) {
    clearPhotoChromeTimer();
    photoChromeVisible.value = true;
    if (
      autoHide &&
      activeTab.value === "standby" &&
      config.value.ui.standby_mode === "photo_frame" &&
      photoRefs.photos.value.length > 0
    ) {
      photoChromeTimer = window.setTimeout(() => {
        photoChromeVisible.value = false;
        photoChromeTimer = null;
      }, 5000);
    }
  }

  watch([activeTab, () => config.value.ui.standby_mode], ([tab, mode]) => {
    if (tab !== "standby" || mode !== "photo_frame") {
      clearPhotoChromeTimer();
      photoChromeVisible.value = true;
    }
  });

  function clearVoiceHideTimer() {
    if (voiceHideTimer !== null) {
      window.clearTimeout(voiceHideTimer);
      voiceHideTimer = null;
    }
  }

  function pauseVoiceAutoHide() {
    if (voice.value.state === "done" && voice.value.visible) {
      clearVoiceHideTimer();
      voicePinned.value = true;
    }
  }

  function setVoiceState(next: Partial<VoiceState> & { state: VoiceState["state"] }) {
    const nextText = next.text ?? "";
    const nextReply = next.reply ?? "";
    const sameDoneResult =
      next.state === "done" &&
      voice.value.visible &&
      voice.value.state === "done" &&
      nextText === voice.value.text &&
      nextReply === voice.value.reply;
    if (sameDoneResult) {
      if (next.actions?.length && !voice.value.actions.length) {
        voice.value = { ...voice.value, actions: next.actions };
      }
      return;
    }

    clearVoiceHideTimer();
    voicePinned.value = false;
    if (next.state === "idle") {
      voice.value = { visible: false, state: "idle", text: "", reply: "", actions: [] };
      return;
    }
    voice.value = {
      visible: next.visible ?? true,
      state: next.state,
      text: nextText,
      reply: nextReply,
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
      setVoiceState({
        state: "done",
        text: trimmed,
        reply: res.tts_error ? `${reply}（${res.tts_error}）` : reply,
        actions: res.actions || [],
      });
      await refreshSystemInfo();
    } catch (err) {
      setVoiceState({
        state: "done",
        text: trimmed,
        reply: err instanceof Error ? err.message : "请求失败",
      });
    }
  }

  function hydrateDeviceState() {
    const ts = Date.now();
    // Startup fetches already in flight when the local WebSocket opens.
    if (ts - lastHydrationStarted < 1000) return;
    lastHydrationStarted = ts;
    void Promise.all([
      refreshConfig(),
      refreshSystemInfo(),
      refreshWeather(),
      refreshHa(),
      musicStore.refreshMusic(),
      photoStore.refreshPhotos(),
    ]);
  }

  function connectWebSocket() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    try {
      ws = new WebSocket(getWsUrl());
      ws.onopen = () => {
        wsConnected.value = true;
        hydrateDeviceState();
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
            musicStore.applyMusicEvent(msg.payload);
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
            if (typeof p.vinyl_open === "boolean") musicStore.vinylPlayerOpen = p.vinyl_open;
          } else if (msg.type === "photos") {
            photoStore.applyPhotoGallery(msg.payload as unknown as PhotoGalleryState);
          } else if (msg.type === "photo_control") {
            photoStore.handlePhotoControl(
              msg.payload as { action?: "next" | "prev" | "select"; photo_id?: string },
              config.value.ui.photo_order,
            );
            if (["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname)) {
              activeTab.value = "standby";
              musicStore.vinylPlayerOpen = false;
            }
          }
        } catch {
          // ignore malformed event
        }
      };
    } catch {
      if (lifecycleRunning) reconnectTimer = window.setTimeout(connectWebSocket, 3000);
    }
  }

  function reconnectWebSocket() {
    lastHydrationStarted = 0;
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
    lastHydrationStarted = 0;
    hydrateDeviceState();
    connectWebSocket();

    clockTimer = window.setInterval(() => {
      now.value = new Date();
      musicStore.tickDemoPlayback();
    }, 1000);

    weatherTimer = window.setInterval(() => void refreshWeather(), 15 * 60 * 1000);
    haTimer = window.setInterval(() => {
      if (!screenOn.value) return;
      if (config.value.home_assistant.enabled) void refreshHa();
      void refreshSystemInfo();
    }, 15000);
    window.addEventListener("pointerdown", reportDeviceActivity, { passive: true });
  }

  function stopLifecycle() {
    lifecycleRunning = false;
    weatherRequestGeneration += 1;
    if (clockTimer !== null) window.clearInterval(clockTimer);
    if (weatherTimer !== null) window.clearInterval(weatherTimer);
    clearWeatherRetryTimer();
    if (haTimer !== null) window.clearInterval(haTimer);
    if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    if (volumeHudTimer !== null) window.clearTimeout(volumeHudTimer);
    clearPhotoChromeTimer();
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
    screenOn,
    wsConnected,
    photoChromeVisible,
    revealPhotoChrome,
    voicePinned,
    pauseVoiceAutoHide,
    voice,
    volumeHud,
    isDaytime,
    resolvedTheme,
    // Re-exported domain refs/actions from music & photo stores for seamless backward compatibility
    ...musicRefs,
    ...photoRefs,
    isLiked: musicStore.isLiked,
    toggleLike: musicStore.toggleLike,
    clearPlayError: musicStore.clearPlayError,
    refreshMusic: musicStore.refreshMusic,
    refreshNetEaseLibrary: musicStore.refreshNetEaseLibrary,
    playTrack: musicStore.playTrack,
    togglePlayPause: musicStore.togglePlayPause,
    cyclePlayMode: musicStore.cyclePlayMode,
    nextTrack: musicStore.nextTrack,
    prevTrack: musicStore.prevTrack,
    seekPosition: musicStore.seekPosition,
    updateAmbientFromTrack: musicStore.updateAmbientFromTrack,
    applyPhotoGallery: photoStore.applyPhotoGallery,
    refreshPhotos: photoStore.refreshPhotos,
    stepPhoto: (delta: 1 | -1) => photoStore.stepPhoto(delta, config.value.ui.photo_order),
    // System actions
    startLifecycle,
    stopLifecycle,
    reconnectWebSocket,
    refreshConfig,
    saveConfig,
    patchConfig,
    setThemeMode,
    toggleThemeMode,
    setStandbyMode,
    toggleStandbyMode,
    refreshSystemInfo,
    refreshWeather,
    refreshHa,
    sleepScreen,
    wakeScreen,
    toggleHaEntity,
    setVoiceState,
    openVoiceOverlay,
    closeVoiceOverlay,
    sendVoiceText,
  };
});
