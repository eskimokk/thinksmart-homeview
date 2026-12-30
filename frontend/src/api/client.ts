export type PlayMode = "list" | "single" | "shuffle";

export interface AppConfig {
  server: { host: string; port: number; lan_pin: string; debug_log_to_disk?: boolean };
  ui: {
    orientation: "landscape" | "portrait";
    theme_mode: "ambient" | "auto_day_night";
    day_start_hour: number;
    night_start_hour: number;
    standby_mode: "clock" | "photo_frame";
    photo_interval_seconds: number;
    photo_order: "shuffle" | "sequential";
    photo_fit: "cover" | "contain";
    photo_show_clock: boolean;
    photo_show_weather: boolean;
  };
  weather: { city: string; latitude: number; longitude: number };
  screen: {
    brightness: number;
    auto_sleep_seconds: number;
    proximity_wake: boolean;
    proximity_threshold: number;
    auto_brightness: boolean;
    schedule_enabled: boolean;
    schedule_on_time: string;
    schedule_off_time: string;
  };
  home_assistant: { enabled: boolean; url: string; token: string; entities: string[] };
  music: { mpv_socket: string; duck_volume: number; audio_device: string };
  voice: {
    enabled: boolean;
    kws_enabled: boolean;
    wake_word: string;
    wake_word_pinyin: string;
    mdtc_threshold: number;
    sherpa_threshold: number;
    kws_input_mode: "dual_channel" | "mono" | "broadside";
    aec_enabled: boolean;
    beamforming_enabled: boolean;
    mic_distance_m: number;
    enc_enabled: boolean;
    barge_in_enabled: boolean;
    vad_threshold: number;
    dashscope_host: string;
    dashscope_api_key: string;
    dashscope_model: string;
    llm_base_url: string;
    llm_api_key: string;
    llm_model: string;
    tts_enabled: boolean;
    tts_model: string;
    tts_voice: string;
    wake_ack_text: string;
    asr_ack_text: string;
    kws_model_dir: string;
  };
}

export interface Track {
  id: number;
  name: string;
  artists: string;
  album?: string;
  cover?: string;
  duration?: number;
}

export interface NetEaseUser {
  user_id: number;
  nickname: string;
  avatar_url: string;
  vip_type?: number;
}

export interface NetEasePlaylist {
  id: number;
  name: string;
  cover: string;
  track_count?: number;
  play_count?: number;
}

export interface MusicState {
  netease_available?: boolean;
  mpv_available?: boolean;
  logged_in?: boolean;
  user?: NetEaseUser | null;
  stream_url?: string;
  is_playing: boolean;
  play_mode?: PlayMode;
  track: Track | null;
  position: number;
  duration: number;
  queue: Track[];
  queue_index: number;
  liked_tracks?: Track[];
  recent_tracks?: Track[];
}

export interface WeatherState {
  city: string;
  temp?: number;
  humidity?: number;
  wind_kmh?: number;
  condition?: string;
  temp_max?: number;
  temp_min?: number;
  tomorrow?: {
    condition?: string;
    temp_max?: number;
    temp_min?: number;
  } | null;
  stale?: boolean;
  error?: string;
}

export interface HaEntity {
  entity_id: string;
  state: string;
  name: string;
}

export interface VoiceStatus {
  listening?: boolean;
  speaking?: boolean;
  mic_available?: boolean;
  sherpa_available?: boolean;
  onnxruntime_available?: boolean;
  kws_enabled?: boolean;
  kws_running: boolean;
  kws_starting?: boolean;
  kws_state?: "running" | "starting" | "error" | "stopped";
  kws_engine?: string;
  kws_model_ready?: boolean;
  kws_error?: string;
  wake_word: string;
  configured_wake_word?: string;
  configured_kws_engine?: string;
  configured_kws_model?: string;
  configured_kws_threshold?: number;
  active_wake_word?: string;
  active_kws_engine?: string;
  active_kws_model?: string;
  active_kws_threshold?: number | null;
  mdtc_threshold?: number;
  sherpa_threshold?: number;
  audio_frontend?: {
    input_channels: number;
    beamforming_active: boolean;
    locked_doa_deg: number;
    enc_model_ready: boolean;
    enc_active: boolean;
    vad_backend: string;
    kws_input_mode: string;
    aec_enabled?: boolean;
    aec_active?: boolean;
    aec_standby?: boolean;
    barge_in_enabled: boolean;
    barge_in_active?: boolean;
    quiet_barge_in_active?: boolean;
    barge_in_suppressed_reason?: string;
  };
}

export interface VoiceState {
  visible: boolean;
  state: "idle" | "listening" | "thinking" | "done";
  text: string;
  reply: string;
  actions: Array<{ tool: string; args: Record<string, unknown>; result: Record<string, unknown> }>;
  turn_id?: number;
  turn_epoch?: string;
  client_turn_id?: string;
}

export type VoiceCommandResult = Partial<Pick<VoiceState, "text" | "reply" | "actions" | "turn_id" | "turn_epoch" | "client_turn_id">> & {
  ok?: boolean;
  error?: string;
  tts_error?: string;
  interrupted?: boolean;
  silent_dismiss?: boolean;
};

export interface BluetoothDevice {
  mac: string;
  name: string;
  paired: boolean;
  connected: boolean;
  trusted: boolean;
}

export interface PhotoItem {
  id: string;
  filename: string;
  url: string;
  size_bytes: number;
  mtime: number;
}

export interface PhotoGalleryState {
  photos: PhotoItem[];
  count: number;
  total_bytes: number;
  max_photos: number;
  max_total_bytes: number;
}

export interface AudioSink {
  id: string;
  name: string;
  description: string;
  is_default: boolean;
  is_bluetooth: boolean;
  mpv_device: string;
}

export interface DebugLogStatus {
  enabled: boolean;
  path: string;
  exists: boolean;
  size_bytes: number;
  max_bytes: number;
}

export interface SystemInfo {
  ip: string;
  port: number;
  platform: string;
  brightness: number;
  volume: number;
  muted?: boolean;
  screen_on: boolean;
  proximity_backend: string;
  proximity_raw: number | null;
  illuminance_raw: number | null;
  sensor_error?: string;
  storage: { total_mb: number; used_mb: number; free_mb: number };
}

export type DeepPartial<T> = {
  [K in keyof T]?: T[K] extends Array<infer U>
    ? Array<U>
    : T[K] extends object
      ? DeepPartial<T[K]>
      : T[K];
};

export function clonePlain<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

const PIN_STORAGE_KEY = "thinksmart_lan_pin";

export function getLanPin(): string {
  return localStorage.getItem(PIN_STORAGE_KEY) || "";
}

export function setLanPin(pin: string): void {
  if (pin) localStorage.setItem(PIN_STORAGE_KEY, pin);
  else localStorage.removeItem(PIN_STORAGE_KEY);
}

export function buildAuthHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...(extra || {}) };
  const pin = getLanPin();
  if (pin) headers["X-ThinkSmart-Pin"] = pin;
  return headers;
}

export function getWsUrl(): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const pin = getLanPin();
  const qs = pin ? `?pin=${encodeURIComponent(pin)}` : "";
  return `${protocol}//${window.location.host}/ws${qs}`;
}

const DEFAULT_TIMEOUT_MS = 15000;
const UPLOAD_TIMEOUT_MS = 60000;
const POST_TIMEOUTS: Record<string, number> = {
  "/api/system/wifi/connect": 100000,
  "/api/system/bluetooth/connect": 60000,
  "/api/system/bluetooth/disconnect": 45000,
  "/api/system/audio/output": 60000,
  "/api/music/play": 90000,
  "/api/music/next": 90000,
  "/api/music/prev": 90000,
  "/api/music/toggle": 45000,
  "/api/voice/command": 110000,
  "/api/voice/listen/start": 140000,
  "/api/voice/wake-ack/regenerate": 65000,
  "/api/voice/asr-ack/regenerate": 65000,
};

async function fetchJson<T>(
  path: string,
  init: RequestInit,
  timeoutMs: number,
  externalSignal?: AbortSignal,
): Promise<T> {
  const controller = new AbortController();
  let timedOut = false;
  const onExternalAbort = () =>
    controller.abort(externalSignal?.reason ?? new DOMException("Aborted", "AbortError"));
  if (externalSignal?.aborted) {
    onExternalAbort();
  } else {
    externalSignal?.addEventListener("abort", onExternalAbort, { once: true });
  }
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    const resp = await fetch(path, { ...init, signal: controller.signal });
    if (!resp.ok) throw await responseError(resp, init.method || "GET", path);
    return await resp.json() as T;
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      if (externalSignal?.aborted && !timedOut) throw err;
      throw new Error(init.method === "GET"
        ? "请求超时，请检查网络连接"
        : "等待设备响应超时，请确认操作结果后再重试");
    }
    throw err;
  } finally {
    window.clearTimeout(timer);
    externalSignal?.removeEventListener("abort", onExternalAbort);
  }
}

async function request<T>(
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  timeoutMs = DEFAULT_TIMEOUT_MS,
  signal?: AbortSignal,
): Promise<T> {
  return fetchJson<T>(
    path,
    {
      method,
      cache: "no-store",
      headers: buildAuthHeaders(body !== undefined ? { "Content-Type": "application/json" } : undefined),
      body: body !== undefined ? JSON.stringify(body) : undefined,
    },
    timeoutMs,
    signal,
  );
}

async function responseError(resp: Response, method: string, path: string): Promise<Error> {
  const fallback = `${method} ${path} failed (${resp.status})`;
  try {
    const data = await resp.json();
    if (typeof data.detail === "string" && data.detail.trim()) {
      return new Error(data.detail);
    }
    if (Array.isArray(data.detail) && data.detail.length > 0) {
      const msgs = data.detail
        .map((item: unknown) =>
          item && typeof item === "object" && "msg" in item ? String((item as { msg: unknown }).msg) : "",
        )
        .filter(Boolean);
      if (msgs.length) return new Error(msgs.join("；"));
    }
    return new Error(fallback);
  } catch {
    return new Error(fallback);
  }
}

export const apiGet = <T>(path: string, options?: { signal?: AbortSignal }) =>
  request<T>("GET", path, undefined, DEFAULT_TIMEOUT_MS, options?.signal);
export const apiPost = <T>(path: string, body?: unknown) => request<T>("POST", path, body, POST_TIMEOUTS[path]);
export const apiPatch = <T>(path: string, body: unknown) => request<T>("PATCH", path, body);
export const apiDelete = <T>(path: string) => request<T>("DELETE", path);

export interface OperationResult {
  superseded?: boolean;
  ok?: boolean;
  error?: string | null;
  stderr?: string;
}

export function requireOperationSuccess(result: OperationResult, fallback: string): void {
  if (result.ok === false || result.error) {
    throw new Error(result.error || result.stderr || fallback);
  }
}

export function apiUpload<T>(path: string, form: FormData, timeoutMs = UPLOAD_TIMEOUT_MS): Promise<T> {
  return fetchJson<T>(path, { method: "POST", headers: buildAuthHeaders(), body: form }, timeoutMs);
}
