import { defineStore, storeToRefs } from "pinia";
import { computed, ref, watch } from "vue";
import {
  apiGet,
  apiPatch,
  apiPost,
  clonePlain,
  getWsUrl,
  type AppConfig,
  type AudioSink,
  type DeepPartial,
  type HaEntity,
  type PhotoGalleryState,
  type SystemInfo,
  type VoiceCommandResult,
  type VoiceState,
  type VoiceStatus,
  type WeatherState,
} from "../api/client";
import { useMusicStore } from "./music";
import { usePhotoStore } from "./photos";

export type TabKey = "standby" | "music" | "settings";
type ConfigSnapshot = AppConfig & { _config_epoch?: string; _config_revision?: number };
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
  server: { host: "0.0.0.0", port: 8765, lan_pin: "", debug_log_to_disk: false },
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
    schedule_enabled: false,
    schedule_on_time: "07:30",
    schedule_off_time: "23:00",
  },
  home_assistant: { enabled: false, url: "", token: "", entities: [] },
  music: { mpv_socket: "/tmp/thinksmart-mpv.sock", duck_volume: 20, audio_device: "pipewire" },
  voice: {
    enabled: true,
    kws_enabled: true,
    wake_word: "小喵小喵",
    wake_word_pinyin: "x iǎo m iāo x iǎo m iāo",
    mdtc_threshold: 0.55,
    sherpa_threshold: 0.25,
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
  const audioSinks = ref<AudioSink[]>([]);
  let audioSinksInFlight: Promise<AudioSink[]> | null = null;
  const weather = ref<WeatherState | null>(null);
  const haEnabled = ref<boolean>(false);
  const haEntities = ref<HaEntity[]>([]);
  const haBusyIds = new Set<string>();

  const screenOn = ref<boolean>(true);
  const wsConnected = ref<boolean>(false);
  const photoChromeVisible = ref<boolean>(true);
  const voicePinned = ref<boolean>(false);
  const voiceManualListenSeq = ref<number>(0);
  const voice = ref<VoiceState>({ visible: false, state: "idle", text: "", reply: "", actions: [] });
  const voiceStatus = ref<VoiceStatus | null>(null);
  const voiceConfigVersion = ref<number>(0);
  const voiceStatusExternalSeq = ref<number>(0);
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
  let voiceTextGen = 0;
  let voiceClientTurnSeq = 0;
  const clientInstanceId =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().slice(0, 8)
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  let voiceDismissedSession = false;
  let activeVoiceEpoch: string | null = null;
  const retiredVoiceEpochs = new Set<string>();
  let activeVoiceTurnId: number | null = null;
  let activeVoicePhase = 0;
  let dismissedVoiceTurnId: number | null = null;
  let activeClientTurnId: string | null = null;
  let pendingManualClientTurnId: string | null = null;
  const dismissedClientTurnIds = new Set<string>();
  let pendingTextCommand: string | null = null;
  let pendingTextTurnId: number | null = null;
  let pendingTextClientTurnId: string | null = null;

  const VOICE_PHASE_RANK: Record<VoiceState["state"], number> = {
    idle: 0,
    listening: 1,
    thinking: 2,
    done: 3,
  };

  function nextClientTurnId(): string {
    voiceClientTurnSeq += 1;
    return `c-${clientInstanceId}-${voiceClientTurnSeq}`;
  }

  function consumePendingManualClientTurnId(): string {
    const cid = pendingManualClientTurnId;
    pendingManualClientTurnId = null;
    return cid || nextClientTurnId();
  }

  function rememberRetiredEpoch(epoch: string) {
    retiredVoiceEpochs.add(epoch);
    if (retiredVoiceEpochs.size > 32) {
      const oldest = retiredVoiceEpochs.values().next().value;
      if (oldest) retiredVoiceEpochs.delete(oldest);
    }
  }

  function rememberDismissedClientTurn(cid: string | null | undefined) {
    if (!cid) return;
    dismissedClientTurnIds.add(cid);
    if (dismissedClientTurnIds.size > 32) {
      const oldest = dismissedClientTurnIds.values().next().value;
      if (oldest) dismissedClientTurnIds.delete(oldest);
    }
  }

  function acceptOrSwitchEpoch(epoch: string | null | undefined): "ok" | "switched" | "retired" {
    if (!epoch) return "ok";
    if (retiredVoiceEpochs.has(epoch)) {
      return "retired";
    }
    if (activeVoiceEpoch !== null && activeVoiceEpoch !== epoch) {
      // Backend process restarted (new epoch) -> retire the old epoch permanently so late old-process responses
      // can NEVER reactivate it, and reset monotonic turn watermarks cleanly.
      rememberRetiredEpoch(activeVoiceEpoch);
      activeVoiceEpoch = epoch;
      activeVoiceTurnId = null;
      activeVoicePhase = 0;
      dismissedVoiceTurnId = null;
      voiceDismissedSession = false;
      return "switched";
    }
    if (activeVoiceEpoch === null) {
      activeVoiceEpoch = epoch;
    }
    return "ok";
  }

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

  let configEpoch: string | undefined;
  let configRevision = -1;
  const retiredConfigEpochs = new Set<string>();
  let haRequestGeneration = 0;
  let voiceStatusGeneration = 0;
  let voiceStatusAbort: AbortController | null = null;

  function applyVoiceStatus(status: VoiceStatus, source: "controller" | "ws" = "ws") {
    if (source === "ws") {
      voiceStatusGeneration += 1;
      if (voiceStatusAbort) {
        voiceStatusAbort.abort();
        voiceStatusAbort = null;
      }
      voiceStatus.value = status;
      voiceStatusExternalSeq.value += 1;
      return;
    }
    voiceStatus.value = status;
  }

  async function refreshVoiceStatus(externalSignal?: AbortSignal): Promise<VoiceStatus | null> {
    const reqGen = ++voiceStatusGeneration;
    if (voiceStatusAbort) {
      voiceStatusAbort.abort();
      voiceStatusAbort = null;
    }
    const controller = new AbortController();
    voiceStatusAbort = controller;
    const onExternalAbort = () => controller.abort();
    if (externalSignal?.aborted) {
      controller.abort();
    } else {
      externalSignal?.addEventListener("abort", onExternalAbort, { once: true });
    }
    try {
      const status = await apiGet<VoiceStatus>("/api/voice/status", { signal: controller.signal });
      if (reqGen !== voiceStatusGeneration || controller.signal.aborted) {
        return null;
      }
      if (voiceStatusAbort === controller) voiceStatusAbort = null;
      voiceStatus.value = status;
      voiceStatusExternalSeq.value += 1;
      return status;
    } catch (err) {
      if (voiceStatusAbort === controller) voiceStatusAbort = null;
      if (err instanceof DOMException && err.name === "AbortError") {
        return null;
      }
      return null;
    } finally {
      externalSignal?.removeEventListener("abort", onExternalAbort);
    }
  }

  function applyConfig(
    snapshot: ConfigSnapshot,
    refreshDependencies = true,
    options?: { skipVoiceStatusAutoRefresh?: boolean },
  ) {
    const { _config_epoch: epoch, _config_revision: revision, ...next } = snapshot;
    if (epoch && typeof revision === "number") {
      if (retiredConfigEpochs.has(epoch)) return;
      if (epoch !== configEpoch) {
        if (configEpoch) retiredConfigEpochs.add(configEpoch);
        configEpoch = epoch;
        configRevision = -1;
      }
      if (revision < configRevision) return;
      configRevision = revision;
    } else if (configEpoch) {
      return;
    }

    const weatherChanged = JSON.stringify(config.value.weather) !== JSON.stringify(next.weather);
    const haChanged = JSON.stringify(config.value.home_assistant) !== JSON.stringify(next.home_assistant);
    const voiceChanged =
      JSON.stringify(config.value.voice) !== JSON.stringify(next.voice) ||
      config.value.music.audio_device !== next.music.audio_device;
    config.value = next;
    if (voiceChanged) {
      voiceConfigVersion.value += 1;
    }
    if (refreshDependencies && weatherChanged) void refreshWeather();
    if (refreshDependencies && haChanged) void refreshHa();
    if (refreshDependencies && voiceChanged && !options?.skipVoiceStatusAutoRefresh) {
      void refreshVoiceStatus();
    }
  }

  async function refreshConfig(refreshDependencies = true) {
    try {
      applyConfig(await apiGet<ConfigSnapshot>("/api/system/config"), refreshDependencies);
    } catch {
      // keep defaults when backend offline
    }
  }

  async function refreshAudioSinks(): Promise<AudioSink[]> {
    if (audioSinksInFlight) return audioSinksInFlight;
    audioSinksInFlight = apiGet<{ sinks: AudioSink[] }>("/api/system/audio/sinks")
      .then((res) => {
        audioSinks.value = res.sinks || [];
        return audioSinks.value;
      })
      .finally(() => {
        audioSinksInFlight = null;
      });
    return audioSinksInFlight;
  }

  async function patchConfig(partial: DeepPartial<AppConfig>) {
    const touchesVoice = partial.voice !== undefined || partial.music?.audio_device !== undefined;
    const saved = await apiPatch<ConfigSnapshot>("/api/system/config", partial);
    applyConfig(saved, true, { skipVoiceStatusAutoRefresh: touchesVoice });
    if (touchesVoice) {
      await refreshVoiceStatus();
    }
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
    const generation = ++haRequestGeneration;
    if (!config.value.home_assistant.enabled) {
      haEnabled.value = false;
      haEntities.value = [];
      return;
    }
    try {
      const res = await apiGet<{ enabled: boolean; entities: HaEntity[] }>("/api/ha/status");
      if (generation !== haRequestGeneration) return;
      haEnabled.value = res.enabled;
      haEntities.value = res.entities;
    } catch {
      if (generation !== haRequestGeneration) return;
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

  function setVoiceState(
    next: Partial<VoiceState> & { state: VoiceState["state"] },
    options?: { source?: "ws" | "local" },
  ) {
    const source = options?.source ?? "local";
    const incomingEpoch = typeof next.turn_epoch === "string" && next.turn_epoch ? next.turn_epoch : null;
    const incomingTurnId = typeof next.turn_id === "number" ? next.turn_id : null;
    const incomingClientTurnId =
      typeof next.client_turn_id === "string" && next.client_turn_id ? next.client_turn_id : null;

    if (source === "local" && next.state === "done" && incomingClientTurnId !== null &&
        incomingClientTurnId !== activeClientTurnId) return;

    // 0) Reject events tagged with a client_turn_id the user already dismissed (even before its 1st server frame!)
    if (incomingClientTurnId && dismissedClientTurnIds.has(incomingClientTurnId)) {
      if (incomingEpoch && activeVoiceEpoch === incomingEpoch && incomingTurnId !== null) {
        dismissedVoiceTurnId = Math.max(dismissedVoiceTurnId ?? 0, incomingTurnId);
      }
      return;
    }

    // 1) Epoch check: retired epochs are permanently rejected; brand-new epoch resets watermarks.
    if (incomingEpoch) {
      const epochStatus = acceptOrSwitchEpoch(incomingEpoch);
      if (epochStatus === "retired") {
        return;
      }
    }

    // 2) Turn-ID monotonicity & dismissed-turn suppression
    if (incomingTurnId !== null) {
      if (dismissedVoiceTurnId !== null && incomingTurnId <= dismissedVoiceTurnId) {
        return;
      }
      if (activeVoiceTurnId !== null && incomingTurnId < activeVoiceTurnId) {
        return;
      }
    }

    // A local optimistic turn carries a brand-new client_turn_id (no server turn_id yet) when starting
    // listening or thinking — NEVER a late done/error from a superseded local request!
    const isNewOptimisticLocalTurn =
      source === "local" &&
      (next.state === "listening" || next.state === "thinking") &&
      incomingTurnId === null &&
      incomingClientTurnId !== null &&
      incomingClientTurnId !== voice.value.client_turn_id;

    const isStrictlyNewerTurn =
      (incomingTurnId !== null && (activeVoiceTurnId === null || incomingTurnId > activeVoiceTurnId)) ||
      isNewOptimisticLocalTurn;
    const isSameServerTurn = incomingTurnId !== null && incomingTurnId === activeVoiceTurnId;
    const awaitingOwnTurn = voice.value.visible && voice.value.turn_id === undefined && activeClientTurnId !== null;
    const unrelatedToOwnTurn = awaitingOwnTurn && incomingClientTurnId !== activeClientTurnId;
    if (source === "ws" && next.state !== "idle" && unrelatedToOwnTurn && !isStrictlyNewerTurn) {
      return;
    }

    // 3) Idle from an older or unrelated turn must NEVER cancel a newer or unbound optimistic local turn!
    if (next.state === "idle") {
      if (source === "ws") {
        // An optimistic local turn is displayed without a server turn_id yet:
        // ignore idle frames that do not carry its exact client_turn_id (e.g. previous turn A's late idle).
        if (unrelatedToOwnTurn) return;
        if (incomingClientTurnId !== null && activeClientTurnId !== null && incomingClientTurnId !== activeClientTurnId) {
          return;
        }
        if (incomingTurnId !== null) {
          if (typeof voice.value.turn_id === "number" && incomingTurnId < voice.value.turn_id) {
            return;
          }
          if (activeVoiceTurnId !== null && incomingTurnId < activeVoiceTurnId) {
            return;
          }
        }
      }
      clearVoiceHideTimer();
      voicePinned.value = false;
      activeVoicePhase = 0;
      activeClientTurnId = null;
      voice.value = { visible: false, state: "idle", text: "", reply: "", actions: [] };
      return;
    }

    // 4) Same-turn phase regression guard (e.g., delayed WS thinking arriving after HTTP done for the same turn!)
    const incomingRank = VOICE_PHASE_RANK[next.state];
    const sameActiveTurn =
      isSameServerTurn ||
      (incomingTurnId === null &&
        incomingClientTurnId !== null &&
        incomingClientTurnId === activeClientTurnId) ||
      (incomingTurnId === null &&
        incomingClientTurnId === null &&
        source === "ws" &&
        voice.value.visible &&
        activeVoiceTurnId !== null &&
        next.state !== "listening");
    if (!isStrictlyNewerTurn && sameActiveTurn && incomingRank < activeVoicePhase) {
      return;
    }

    let matchesPendingText = false;
    if (next.state === "listening" || next.state === "thinking") {
      matchesPendingText =
        source === "ws" &&
        next.state === "thinking" &&
        pendingTextCommand !== null &&
        ((incomingClientTurnId !== null && incomingClientTurnId === pendingTextClientTurnId) ||
          (incomingClientTurnId === null &&
            (next.text ?? "").trim() === pendingTextCommand &&
            (pendingTextTurnId === null || pendingTextTurnId === incomingTurnId)));

      if (matchesPendingText) {
        if (incomingTurnId !== null) pendingTextTurnId = incomingTurnId;
      } else if (
        source === "ws" &&
        (next.state === "listening" ||
          isStrictlyNewerTurn ||
          (pendingTextCommand !== null && (next.text ?? "").trim() !== pendingTextCommand))
      ) {
        voiceTextGen += 1;
        pendingTextCommand = null;
        pendingTextTurnId = null;
        pendingTextClientTurnId = null;
      }

      voiceDismissedSession = false;
    } else if (next.state === "done" && voiceDismissedSession && !(source === "ws" && isStrictlyNewerTurn)) {
      // Bare done without a newer listening/thinking turn cannot reopen a dismissed session.
      return;
    }

    if (source === "ws" && next.state === "done" && isStrictlyNewerTurn) {
      voiceDismissedSession = false;
    }
    if (incomingTurnId !== null) {
      if (activeVoiceTurnId === null || incomingTurnId > activeVoiceTurnId) {
        activeVoiceTurnId = incomingTurnId;
        activeVoicePhase = incomingRank;
      } else if (incomingTurnId === activeVoiceTurnId) {
        activeVoicePhase = Math.max(activeVoicePhase, incomingRank);
      }
    } else {
      activeVoicePhase = incomingRank;
    }
    if (incomingClientTurnId) {
      activeClientTurnId = incomingClientTurnId;
    } else if (isStrictlyNewerTurn && !matchesPendingText) {
      activeClientTurnId = null;
    }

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
        voice.value = {
          ...voice.value,
          actions: next.actions,
          turn_id: incomingTurnId ?? voice.value.turn_id,
          turn_epoch: incomingEpoch ?? voice.value.turn_epoch,
          client_turn_id: incomingClientTurnId ?? voice.value.client_turn_id,
        };
      }
      return;
    }

    clearVoiceHideTimer();
    // Preserve voicePinned only when enriching an already-visible done of the exact same turn (e.g. TTS failure notice)
    const isSameTurnDoneEnrichment =
      next.state === "done" &&
      voice.value.visible &&
      voice.value.state === "done" &&
      (isSameServerTurn || (incomingTurnId === null && nextText === voice.value.text));
    if (!isSameTurnDoneEnrichment) {
      voicePinned.value = false;
    }

    voice.value = {
      visible: next.visible ?? true,
      state: next.state,
      text: nextText,
      reply: nextReply,
      actions: next.actions ?? [],
      turn_id: incomingTurnId ?? (isStrictlyNewerTurn ? undefined : voice.value.turn_id),
      turn_epoch: incomingEpoch ?? (isStrictlyNewerTurn ? undefined : voice.value.turn_epoch),
      client_turn_id: incomingClientTurnId ?? (isStrictlyNewerTurn ? undefined : voice.value.client_turn_id),
    };
    if (next.state === "done" && !voicePinned.value) {
      voiceHideTimer = window.setTimeout(() => (voice.value.visible = false), 7000);
    }
  }

  function openVoiceOverlay() {
    voiceDismissedSession = false;
    voiceTextGen += 1;
    pendingTextCommand = null;
    pendingTextTurnId = null;
    pendingTextClientTurnId = null;
    activeVoicePhase = 0;
    const cid = nextClientTurnId();
    pendingManualClientTurnId = cid;
    activeClientTurnId = cid;
    setVoiceState({ state: "listening", text: "请说话…", reply: "", actions: [], client_turn_id: cid });
    voiceManualListenSeq.value += 1;
  }

  function closeVoiceOverlay() {
    voiceDismissedSession = true;
    // Only mark the CURRENT displayed turn's server turn_id as dismissed (not an old turn_id when closing an optimistic turn!)
    if (typeof voice.value.turn_id === "number") {
      dismissedVoiceTurnId = Math.max(dismissedVoiceTurnId ?? 0, voice.value.turn_id);
    } else if (activeClientTurnId === null && activeVoiceTurnId !== null) {
      dismissedVoiceTurnId = Math.max(dismissedVoiceTurnId ?? 0, activeVoiceTurnId);
    }
    rememberDismissedClientTurn(activeClientTurnId);
    rememberDismissedClientTurn(pendingManualClientTurnId);
    rememberDismissedClientTurn(pendingTextClientTurnId);
    voiceTextGen += 1;
    pendingManualClientTurnId = null;
    pendingTextCommand = null;
    pendingTextTurnId = null;
    pendingTextClientTurnId = null;
    activeClientTurnId = null;
    activeVoicePhase = 0;
    setVoiceState({ state: "idle" });
  }

  function dismissVoiceTurnIfActive(meta: {
    turn_id?: number;
    turn_epoch?: string;
    client_turn_id?: string;
  }) {
    if (meta.turn_epoch && (retiredVoiceEpochs.has(meta.turn_epoch) || (activeVoiceEpoch && meta.turn_epoch !== activeVoiceEpoch))) {
      return;
    }
    if (typeof meta.turn_id === "number" && activeVoiceTurnId !== null && meta.turn_id < activeVoiceTurnId) {
      // Stale HTTP response from an older turn -> NEVER close or dismiss the newer active turn!
      return;
    }
    if (meta.client_turn_id && meta.client_turn_id !== activeClientTurnId) {
      return;
    }
    if (typeof meta.turn_id === "number") {
      dismissedVoiceTurnId = Math.max(dismissedVoiceTurnId ?? 0, meta.turn_id);
    }
    rememberDismissedClientTurn(meta.client_turn_id);
    voiceDismissedSession = true;
    activeClientTurnId = null;
    activeVoicePhase = 0;
    setVoiceState({ state: "idle" });
  }

  function applyVoiceResult(
    result: VoiceCommandResult, clientTurnId: string,
    { fallbackText = "", keepOpenOnDismiss = false } = {},
  ): boolean {
    if (clientTurnId !== activeClientTurnId) return false;
    const identity = {
      turn_id: result.turn_id,
      turn_epoch: result.turn_epoch,
      client_turn_id: clientTurnId,
    };
    if (result.interrupted || result.silent_dismiss) {
      if (!keepOpenOnDismiss) dismissVoiceTurnIfActive(identity);
      return false;
    }
    const reply = result.reply || result.error ||
      (result.ok === false ? "语音请求失败，请重试。" : "");
    if (!reply && !result.text && !result.actions?.length && !result.tts_error) {
      if (!keepOpenOnDismiss) dismissVoiceTurnIfActive(identity);
      return false;
    }
    const displayReply = reply || result.text || (result.actions?.length ? "已完成。" : "");
    setVoiceState({
      state: "done",
      text: result.text || fallbackText,
      reply: result.tts_error && displayReply ? `${displayReply}（${result.tts_error}）` : (result.tts_error || displayReply),
      actions: result.actions || [],
      ...identity,
    });
    return result.ok !== false;
  }

  async function sendVoiceText(text: string) {
    const trimmed = text.trim();
    if (!trimmed) return;
    voiceDismissedSession = false;
    const reqGen = ++voiceTextGen;
    const cid = nextClientTurnId();
    pendingTextCommand = trimmed;
    pendingTextTurnId = null;
    pendingTextClientTurnId = cid;
    activeClientTurnId = cid;
    activeVoicePhase = 0;
    setVoiceState({ state: "thinking", text: trimmed, client_turn_id: cid });
    try {
      const res = await apiPost<VoiceCommandResult>("/api/voice/command", { text: trimmed, client_turn_id: cid });
      if (reqGen !== voiceTextGen || dismissedClientTurnIds.has(cid) || activeClientTurnId !== cid) return;
      if (res.turn_epoch && acceptOrSwitchEpoch(res.turn_epoch) === "retired") return;
      if (typeof res.turn_id === "number") {
        if (dismissedVoiceTurnId !== null && res.turn_id <= dismissedVoiceTurnId) return;
        if (activeVoiceTurnId !== null && res.turn_id < activeVoiceTurnId) return;
      }
      pendingTextCommand = null;
      pendingTextTurnId = null;
      pendingTextClientTurnId = null;
      if (applyVoiceResult(res, cid, { fallbackText: trimmed })) await refreshSystemInfo();
    } catch (err) {
      if (reqGen !== voiceTextGen || dismissedClientTurnIds.has(cid)) return;
      pendingTextCommand = null;
      pendingTextTurnId = null;
      pendingTextClientTurnId = null;
      applyVoiceRequestError(cid, err, "请求失败", trimmed);
    }
  }

  function applyVoiceRequestError(clientTurnId: string, error: unknown, fallback: string, text = "") {
    if (activeClientTurnId !== clientTurnId || voice.value.state === "done") return;
    setVoiceState({
      state: "done", text, reply: error instanceof Error ? error.message : fallback, client_turn_id: clientTurnId,
    });
  }

  function hydrateDeviceState() {
    const ts = Date.now();
    // Startup fetches already in flight when the local WebSocket opens.
    if (ts - lastHydrationStarted < 1000) return;
    lastHydrationStarted = ts;
    void Promise.all([
      refreshConfig(false).then(() => Promise.all([refreshWeather(), refreshHa(), refreshVoiceStatus()])),
      refreshSystemInfo(),
      musicStore.refreshMusic(),
      photoStore.refreshPhotos(),
    ]);
  }

  function syncVoiceSnapshot(snapshot: Partial<VoiceState> & { result_expired?: boolean }) {
    if (!snapshot.state) return;
    const turnId = snapshot.turn_id;
    const awaitingOwnTurn = voice.value.visible && voice.value.turn_id === undefined && activeClientTurnId !== null;
    if (awaitingOwnTurn && snapshot.client_turn_id !== activeClientTurnId &&
        (snapshot.state === "idle" || snapshot.state === "done")) {
      acceptOrSwitchEpoch(snapshot.turn_epoch);
      return;
    }
    if (snapshot.state !== "idle") {
      setVoiceState({ ...snapshot, state: snapshot.state }, { source: "ws" });
      return;
    }
    const epoch = acceptOrSwitchEpoch(snapshot.turn_epoch);
    if (epoch === "retired") return;
    if (snapshot.result_expired && voicePinned.value && voice.value.state === "done" &&
        turnId === voice.value.turn_id && snapshot.turn_epoch === voice.value.turn_epoch) return;
    if (typeof turnId === "number") {
      if (activeVoiceTurnId !== null && turnId < activeVoiceTurnId) return;
      activeVoiceTurnId = turnId;
      dismissedVoiceTurnId = Math.max(dismissedVoiceTurnId ?? 0, turnId);
    } else if (epoch !== "switched" && activeVoiceTurnId !== null) {
      return;
    }
    setVoiceState({ state: "idle" });
  }

  function connectWebSocket() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    try {
      const socket = new WebSocket(getWsUrl());
      ws = socket;
      socket.onopen = () => {
        if (ws !== socket) return;
        wsConnected.value = true;
        hydrateDeviceState();
      };
      socket.onclose = () => {
        if (ws !== socket) return;
        wsConnected.value = false;
        if (lifecycleRunning) reconnectTimer = window.setTimeout(connectWebSocket, 3000);
      };
      socket.onmessage = (event) => {
        if (ws !== socket) return;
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
            setVoiceState({ ...p, state: p.state || "done" }, { source: "ws" });
          } else if (msg.type === "voice_sync") {
            syncVoiceSnapshot(msg.payload as Partial<VoiceState>);
          } else if (msg.type === "voice_status") {
            applyVoiceStatus(msg.payload as unknown as VoiceStatus, "ws");
          } else if (msg.type === "config") {
            applyConfig(msg.payload as unknown as ConfigSnapshot);
          } else if (msg.type === "volume") {
            const vol = typeof msg.payload.volume === "number" ? msg.payload.volume : volumeHud.value.volume;
            const muted = Boolean(msg.payload.muted);
            showVolumeHud(vol, muted);
          } else if (msg.type === "ui") {
            const p = msg.payload as { tab?: TabKey; settings_section?: SettingsSectionKey; vinyl_open?: boolean };
            if (["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname)) {
              if (p.settings_section) {
                settingsSection.value = p.settings_section;
                if (!p.tab) activeTab.value = "settings";
              }
              if (p.tab) {
                activeTab.value = p.tab;
                if (p.vinyl_open !== true) musicStore.vinylPlayerOpen = false;
              }
              if (typeof p.vinyl_open === "boolean") musicStore.vinylPlayerOpen = p.vinyl_open;
            }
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

  watch(screenOn, (on) => {
    if (on) now.value = new Date();
  });

  function startLifecycle() {
    lifecycleRunning = true;
    lastHydrationStarted = 0;
    hydrateDeviceState();
    connectWebSocket();

    clockTimer = window.setInterval(() => {
      if (!screenOn.value) return;
      now.value = new Date();
      musicStore.tickDemoPlayback();
    }, 1000);

    weatherTimer = window.setInterval(() => void refreshWeather(), 15 * 60 * 1000);
    haTimer = window.setInterval(() => {
      if (!screenOn.value) return;
      if (config.value.home_assistant.enabled) void refreshHa();
      const missingIp = !systemInfo.value?.ip || systemInfo.value.ip === "127.0.0.1";
      const weatherBroken = !weather.value || Boolean(weather.value.error);
      if (activeTab.value === "settings" || missingIp || weatherBroken) {
        void refreshSystemInfo();
      }
    }, 15000);
    window.addEventListener("pointerdown", reportDeviceActivity, { passive: true });
  }

  function stopLifecycle() {
    lifecycleRunning = false;
    weatherRequestGeneration += 1;
    voiceStatusGeneration += 1;
    if (voiceStatusAbort) {
      voiceStatusAbort.abort();
      voiceStatusAbort = null;
    }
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
    audioSinks,
    weather,
    haEnabled,
    haEntities,
    screenOn,
    wsConnected,
    photoChromeVisible,
    revealPhotoChrome,
    voicePinned,
    voiceManualListenSeq,
    pauseVoiceAutoHide,
    voice,
    voiceStatus,
    voiceConfigVersion,
    voiceStatusExternalSeq,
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
    refreshAudioSinks,
    refreshVoiceStatus,
    applyVoiceStatus,
    patchConfig,
    setThemeMode,
    toggleThemeMode,
    setStandbyMode,
    refreshSystemInfo,
    refreshWeather,
    refreshHa,
    sleepScreen,
    wakeScreen,
    toggleHaEntity,
    setVoiceState,
    openVoiceOverlay,
    closeVoiceOverlay,
    dismissVoiceTurnIfActive,
    nextClientTurnId,
    consumePendingManualClientTurnId,
    sendVoiceText,
    applyVoiceResult,
    applyVoiceRequestError,
  };
});
