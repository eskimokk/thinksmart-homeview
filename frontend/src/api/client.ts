export interface AppConfig {
  server: {
    host: string;
    port: number;
    lan_pin: string;
  };
  ui: {
    orientation: "landscape" | "portrait";
    theme_mode: "ambient" | "auto_day_night";
    day_start_hour: number;
    night_start_hour: number;
  };
  weather: {
    city: string;
    latitude: number;
    longitude: number;
  };
  screen: {
    brightness: number;
    auto_sleep_seconds: number;
    proximity_wake: boolean;
    proximity_threshold: number;
    auto_brightness: boolean;
  };
  home_assistant: {
    enabled: boolean;
    url: string;
    token: string;
    entities: string[];
  };
  music: {
    mpv_socket: string;
    duck_volume: number;
    audio_device: string;
  };
  voice: {
    enabled: boolean;
    kws_enabled: boolean;
    wake_word: string;
    wake_word_pinyin: string;
    kws_threshold: number;
    asr_provider: "openai_compat" | "dashscope_ws";
    asr_base_url: string;
    asr_api_key: string;
    asr_model: string;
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
  track: Track | null;
  position: number;
  duration: number;
  queue: Track[];
  queue_index: number;
}

export interface WeatherState {
  city: string;
  temp?: number;
  humidity?: number;
  condition?: string;
  temp_max?: number;
  temp_min?: number;
  error?: string;
}

export interface HaEntity {
  entity_id: string;
  state: string;
  name: string;
}

export interface VoiceState {
  visible: boolean;
  state: "idle" | "listening" | "thinking" | "done";
  text: string;
  reply: string;
  actions: Array<{ tool: string; args: Record<string, unknown>; result: Record<string, unknown> }>;
}

export interface BluetoothDevice {
  mac: string;
  name: string;
  paired: boolean;
  connected: boolean;
  trusted: boolean;
}

export interface AudioSink {
  id: string;
  name: string;
  description: string;
  is_default: boolean;
  is_bluetooth: boolean;
  mpv_device: string;
}

export interface SystemInfo {
  ip: string;
  port: number;
  platform: string;
  brightness: number;
  volume: number;
  screen_on: boolean;
  proximity_backend: string;
  proximity_raw: number | null;
  illuminance_raw: number | null;
  storage: {
    total_mb: number;
    used_mb: number;
    free_mb: number;
  };
}

const PIN_STORAGE_KEY = "thinksmart_lan_pin";

export function getLanPin(): string {
  return localStorage.getItem(PIN_STORAGE_KEY) || "";
}

export function setLanPin(pin: string): void {
  if (pin) {
    localStorage.setItem(PIN_STORAGE_KEY, pin);
  } else {
    localStorage.removeItem(PIN_STORAGE_KEY);
  }
}

function buildHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...(extra || {}) };
  const pin = getLanPin();
  if (pin) {
    headers["X-ThinkSmart-Pin"] = pin;
  }
  return headers;
}

export function getWsUrl(): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/ws`;
}

export async function apiGet<T>(path: string): Promise<T> {
  const resp = await fetch(path, { headers: buildHeaders() });
  if (!resp.ok) throw new Error(`GET ${path} failed (${resp.status})`);
  return resp.json() as Promise<T>;
}

export async function apiPost<T>(path: string, body?: unknown): Promise<T> {
  const resp = await fetch(path, {
    method: "POST",
    headers: buildHeaders({ "Content-Type": "application/json" }),
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!resp.ok) throw new Error(`POST ${path} failed (${resp.status})`);
  return resp.json() as Promise<T>;
}

export async function apiPut<T>(path: string, body: unknown): Promise<T> {
  const resp = await fetch(path, {
    method: "PUT",
    headers: buildHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw new Error(`PUT ${path} failed (${resp.status})`);
  return resp.json() as Promise<T>;
}
