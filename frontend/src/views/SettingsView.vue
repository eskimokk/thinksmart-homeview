<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import {
  Bluetooth,
  Check,
  CloudSun,
  Cpu,
  Disc3,
  HardDrive,
  Home,
  Keyboard,
  LogOut,
  Mic,
  Palette,
  Power,
  QrCode,
  RefreshCw,
  RotateCcw,
  Save,
  Speaker,
  Sparkles,
  SunMoon,
  Volume2,
  Wifi,
} from "lucide-vue-next";
import {
  apiGet,
  apiPost,
  getLanPin,
  setLanPin,
  type AppConfig,
  type AudioSink,
  type BluetoothDevice,
} from "../api/client";
import TouchKeyboard from "../components/TouchKeyboard.vue";
import { useAppStore, type SettingsSectionKey } from "../stores/app";

const store = useAppStore();

const menuItems: Array<{ key: SettingsSectionKey; label: string; icon: typeof Palette }> = [
  { key: "appearance", label: "外观与显示", icon: Palette },
  { key: "network", label: "网络", icon: Wifi },
  { key: "audio", label: "声音与蓝牙", icon: Volume2 },
  { key: "netease", label: "网易云音乐", icon: Disc3 },
  { key: "weather", label: "天气", icon: CloudSun },
  { key: "home_assistant", label: "Home Assistant", icon: Home },
  { key: "voice", label: "语音与大模型", icon: Mic },
  { key: "system", label: "系统与电源", icon: Cpu },
];

const cityPresets = [
  { city: "Shanghai", label: "上海", lat: 31.2304, lon: 121.4737 },
  { city: "Beijing", label: "北京", lat: 39.9042, lon: 116.4074 },
  { city: "Shenzhen", label: "深圳", lat: 22.5431, lon: 114.0579 },
  { city: "Hangzhou", label: "杭州", lat: 30.2741, lon: 120.1551 },
  { city: "Chengdu", label: "成都", lat: 30.5728, lon: 104.0668 },
  { city: "Taipei", label: "台北", lat: 25.033, lon: 121.5654 },
];

function cloneConfig(cfg: AppConfig): AppConfig {
  return JSON.parse(JSON.stringify(cfg)) as AppConfig;
}

const draft = ref<AppConfig>(cloneConfig(store.config));
const haEntitiesText = ref(store.config.home_assistant.entities.join(", "));
const clientPin = ref(getLanPin());
const volume = ref(store.systemInfo?.volume ?? 60);
const saving = ref(false);
const notice = ref("");

const wifiList = ref<Array<{ ssid: string; signal: number; in_use: boolean }>>([]);
const wifiLoading = ref(false);
const selectedSsid = ref("");
const wifiPassword = ref("");
const showKeyboard = ref(false);
const confirmHalt = ref(false);

const ttsVoicePresets = [
  { id: "Cherry", label: "Cherry · 芊悦", desc: "阳光自然、亲切甜美（推荐）" },
  { id: "Serena", label: "Serena · 苏瑶", desc: "温柔知性、柔和优雅" },
  { id: "Chelsie", label: "Chelsie · 千雪", desc: "清甜灵动、元气少女" },
  { id: "Ethan", label: "Ethan · 晨煦", desc: "清澈稳重、阳光暖男" },
];

const regeneratingAck = ref(false);
const regeneratingAsrAck = ref(false);

async function regenerateWakeAck() {
  regeneratingAck.value = true;
  notice.value = "正在通过百炼 qwen3-tts-flash 生成并试听唤醒应答…";
  try {
    await store.saveConfig(draft.value);
    const res = await apiPost<{ ok: boolean; voice?: string; error?: string }>("/api/voice/wake-ack/regenerate", {
      text: draft.value.voice.wake_ack_text,
      voice: draft.value.voice.tts_voice,
    });
    notice.value = res.ok
      ? `已用 ${res.voice} 音色更新「${draft.value.voice.wake_ack_text}」`
      : `生成失败：${res.error || "请先填写阿里云百炼 API Key"}`;
  } catch (err) {
    notice.value = err instanceof Error ? err.message : "生成失败";
  } finally {
    regeneratingAck.value = false;
  }
}

async function regenerateAsrAck() {
  regeneratingAsrAck.value = true;
  notice.value = "正在通过百炼 qwen3-tts-flash 生成并试听识别后应答…";
  try {
    await store.saveConfig(draft.value);
    const res = await apiPost<{ ok: boolean; voice?: string; error?: string }>("/api/voice/asr-ack/regenerate", {
      text: draft.value.voice.asr_ack_text,
      voice: draft.value.voice.tts_voice,
    });
    notice.value = res.ok
      ? `已用 ${res.voice} 音色更新识别后应答「${draft.value.voice.asr_ack_text}」`
      : `生成失败：${res.error || "请先填写阿里云百炼 API Key"}`;
  } catch (err) {
    notice.value = err instanceof Error ? err.message : "生成失败";
  } finally {
    regeneratingAsrAck.value = false;
  }
}

const btDevices = ref<BluetoothDevice[]>([]);
const btScanning = ref(false);
const btBusyMac = ref("");
const audioSinks = ref<AudioSink[]>([]);

const voiceStatus = ref<{
  kws_running: boolean;
  kws_model_ready: boolean;
  kws_error: string;
  wake_word: string;
} | null>(null);

const voiceCapabilities = ref<
  Array<{
    id: string;
    module: string;
    title: string;
    ui_sync: string;
    examples: string[];
    enabled: boolean;
  }>
>([]);

async function refreshVoiceStatus() {
  try {
    const [st, caps] = await Promise.all([
      apiGet<{ kws_running: boolean; kws_model_ready: boolean; kws_error: string; wake_word: string }>("/api/voice/status"),
      apiGet<{ capabilities: typeof voiceCapabilities.value }>("/api/voice/capabilities"),
    ]);
    voiceStatus.value = st;
    voiceCapabilities.value = caps.capabilities || [];
  } catch {
    voiceStatus.value = null;
  }
}

watch(
  () => store.config,
  (val) => {
    draft.value = cloneConfig(val);
    haEntitiesText.value = val.home_assistant.entities.join(", ");
  },
  { deep: true },
);

const storagePercent = computed(() => {
  const s = store.systemInfo?.storage;
  if (!s || !s.total_mb) return 0;
  return Math.round((s.used_mb / s.total_mb) * 100);
});

const lanUrl = computed(() => {
  const ip = store.systemInfo?.ip || "127.0.0.1";
  const port = store.systemInfo?.port || 8765;
  return `http://${ip}:${port}`;
});

async function saveAll() {
  saving.value = true;
  notice.value = "";
  try {
    setLanPin(clientPin.value.trim());
    draft.value.home_assistant.entities = haEntitiesText.value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    await store.saveConfig(draft.value);
    notice.value = "配置已保存并实时同步";
  } catch (err) {
    notice.value = err instanceof Error ? `保存失败：${err.message}` : "保存失败";
  } finally {
    saving.value = false;
  }
}

async function selectThemeMode(mode: "ambient" | "auto_day_night") {
  draft.value.ui.theme_mode = mode;
  await store.setThemeMode(mode);
  notice.value = mode === "ambient" ? "已切换为：专辑封面氛围光" : "已切换为：日夜自动切换";
}

async function applyBrightness() {
  await apiPost("/api/system/brightness", { percent: draft.value.screen.brightness });
}

async function applyVolume() {
  await apiPost("/api/system/volume", { percent: volume.value });
}

async function applyCityPreset(p: { city: string; label: string; lat: number; lon: number }) {
  draft.value.weather.city = p.city;
  draft.value.weather.latitude = p.lat;
  draft.value.weather.longitude = p.lon;
  notice.value = `正在获取 ${p.label} 实时天气…`;
  try {
    await store.saveConfig(draft.value);
    notice.value = `天气城市已切换为：${p.label}`;
  } catch (err) {
    notice.value = err instanceof Error ? `切换失败：${err.message}` : "切换失败";
  }
}

async function scanWifi() {
  wifiLoading.value = true;
  try {
    const res = await apiGet<{ networks: Array<{ ssid: string; signal: number; in_use: boolean }> }>(
      "/api/system/wifi",
    );
    wifiList.value = res.networks || [];
  } catch {
    wifiList.value = [];
  } finally {
    wifiLoading.value = false;
  }
}

async function connectWifi(passwordOverride?: string) {
  const pwd = passwordOverride ?? wifiPassword.value;
  if (!selectedSsid.value) return;
  showKeyboard.value = false;
  notice.value = `正在连接 ${selectedSsid.value}…`;
  try {
    const res = await apiPost<{ ok: boolean; stderr?: string; note?: string }>("/api/system/wifi/connect", {
      ssid: selectedSsid.value,
      password: pwd,
    });
    notice.value = res.ok ? `已连接 ${selectedSsid.value}` : `连接失败：${res.stderr || "未知错误"}`;
    await scanWifi();
  } catch (err) {
    notice.value = err instanceof Error ? err.message : "连接失败";
  }
}

async function refreshBluetoothAndAudio() {
  try {
    const [btRes, sinkRes] = await Promise.all([
      apiGet<{ devices: BluetoothDevice[] }>("/api/system/bluetooth/devices"),
      apiGet<{ sinks: AudioSink[] }>("/api/system/audio/sinks"),
    ]);
    btDevices.value = btRes.devices || [];
    audioSinks.value = sinkRes.sinks || [];
  } catch {
    btDevices.value = [];
    audioSinks.value = [];
  }
}

async function scanBluetooth() {
  btScanning.value = true;
  notice.value = "正在扫描附近蓝牙音箱（约 5 秒）…";
  try {
    const res = await apiPost<{ devices: BluetoothDevice[] }>("/api/system/bluetooth/scan");
    btDevices.value = res.devices || [];
    notice.value = `扫描完成，发现 ${btDevices.value.length} 个设备`;
  } catch {
    notice.value = "蓝牙扫描失败";
  } finally {
    btScanning.value = false;
  }
}

async function toggleBluetoothDevice(dev: BluetoothDevice) {
  btBusyMac.value = dev.mac;
  try {
    if (dev.connected) {
      await apiPost("/api/system/bluetooth/disconnect", { mac: dev.mac });
      notice.value = `已断开 ${dev.name}，音频回落至本机扬声器`;
    } else {
      const res = await apiPost<{ ok?: boolean; stderr?: string }>("/api/system/bluetooth/connect", { mac: dev.mac });
      notice.value = res.ok !== false ? `已连接 ${dev.name} 并切换音频输出` : `连接失败：${res.stderr || "请重试"}`;
    }
    await refreshBluetoothAndAudio();
  } catch {
    notice.value = "蓝牙操作失败";
  } finally {
    btBusyMac.value = "";
  }
}

async function selectAudioSink(sink: AudioSink) {
  try {
    await apiPost("/api/system/audio/output", {
      sink_id: sink.id,
      sink_name: sink.name,
      mpv_device: sink.mpv_device,
    });
    notice.value = `音频输出已切换至：${sink.description}`;
    await refreshBluetoothAndAudio();
  } catch {
    notice.value = "音频输出切换失败";
  }
}

async function logoutNetEase() {
  await apiPost("/api/music/logout");
  await store.refreshMusic();
  notice.value = "已退出网易云音乐登录";
}

async function triggerReboot() {
  await apiPost("/api/system/reboot");
  notice.value = "正在重启设备…";
}

async function triggerHalt() {
  confirmHalt.value = false;
  const res = await apiPost<{ note?: string }>("/api/system/halt");
  notice.value = res.note || "已执行安全关机（systemctl halt），黑屏后请等待 10 秒再断电。";
}

onMounted(() => {
  void store.refreshSystemInfo();
  void scanWifi();
  void refreshBluetoothAndAudio();
  void refreshVoiceStatus();
});
</script>

<template>
  <section class="flex h-full w-full flex-col overflow-hidden p-6 md:p-8">
    <!-- Header -->
    <header class="mb-5 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-2xl font-semibold text-[var(--text-primary)]">系统设置</h2>
        <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
          手机局域网配置地址：<span class="font-mono text-[var(--accent)]">{{ lanUrl }}</span>
        </p>
      </div>

      <div class="flex items-center gap-3">
        <span v-if="notice" class="text-xs text-[var(--accent)]">{{ notice }}</span>
        <button
          type="button"
          :disabled="saving"
          @click="saveAll"
          class="flex h-11 items-center gap-2 rounded-2xl bg-[var(--accent)] px-5 text-sm font-semibold text-white active:scale-95 disabled:opacity-60"
        >
          <Save :size="16" />
          <span>{{ saving ? "保存中…" : "保存配置" }}</span>
        </button>
      </div>
    </header>

    <!-- Section Tabs + Content -->
    <div class="grid min-h-0 flex-1 grid-cols-1 gap-5 md:grid-cols-12">
      <!-- Left Settings Menu (8 Focused Categories) -->
      <nav class="flex gap-2 overflow-x-auto md:col-span-3 md:flex-col md:overflow-y-auto md:pr-1">
        <button
          v-for="item in menuItems"
          :key="item.key"
          type="button"
          @click="store.settingsSection = item.key"
          class="flex h-12 shrink-0 items-center gap-3 rounded-2xl px-4 text-sm font-medium transition-colors"
          :class="
            store.settingsSection === item.key
              ? 'glass-card-strong text-[var(--accent)]'
              : 'glass-card text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          "
        >
          <component :is="item.icon" :size="18" />
          <span>{{ item.label }}</span>
        </button>
      </nav>

      <!-- Right Content Area -->
      <div class="glass-card min-h-0 overflow-y-auto rounded-3xl p-6 md:col-span-9">
        <!-- 1. 外观与显示 -->
        <div v-if="store.settingsSection === 'appearance'" class="space-y-6">
          <div>
            <h3 class="text-sm font-semibold text-[var(--text-primary)]">视觉风格（横屏 1280×800，点击即刻生效）</h3>
            <div class="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <button
                type="button"
                @click="selectThemeMode('ambient')"
                class="glass-card relative flex cursor-pointer items-start gap-3 rounded-2xl p-4 text-left transition-all active:scale-[0.99]"
                :class="
                  draft.ui.theme_mode === 'ambient'
                    ? 'glass-card-strong border-[var(--accent)] ring-2 ring-[var(--accent)]/60'
                    : 'hover:border-white/25'
                "
              >
                <Sparkles :size="22" class="mt-0.5 shrink-0 text-[var(--accent)]" />
                <div class="min-w-0 flex-1 pr-6">
                  <p class="text-sm font-semibold text-[var(--text-primary)]">专辑封面氛围光</p>
                  <p class="mt-1 text-xs text-[var(--text-secondary)]">
                    自动提取当前播放歌曲的专辑封面主色调，渲染成整屏柔和渐变氛围光（切歌时会跟着换色）。
                  </p>
                  <div class="mt-2.5 flex items-center gap-2 text-[11px] text-[var(--text-muted)]">
                    <span
                      class="h-3.5 w-10 rounded-full border border-white/20"
                      style="
                        background: linear-gradient(
                          90deg,
                          rgb(var(--ambient-primary)) 0%,
                          rgb(var(--ambient-secondary)) 100%
                        );
                      "
                    />
                    <span>当前取色：{{ store.music.track?.name || "默认星夜" }}</span>
                  </div>
                </div>
                <span
                  v-if="draft.ui.theme_mode === 'ambient'"
                  class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent)] text-white"
                >
                  <Check :size="14" />
                </span>
              </button>

              <button
                type="button"
                @click="selectThemeMode('auto_day_night')"
                class="glass-card relative flex cursor-pointer items-start gap-3 rounded-2xl p-4 text-left transition-all active:scale-[0.99]"
                :class="
                  draft.ui.theme_mode === 'auto_day_night'
                    ? 'glass-card-strong border-[var(--accent)] ring-2 ring-[var(--accent)]/60'
                    : 'hover:border-white/25'
                "
              >
                <SunMoon :size="22" class="mt-0.5 shrink-0 text-[var(--accent)]" />
                <div class="min-w-0 flex-1 pr-6">
                  <p class="text-sm font-semibold text-[var(--text-primary)]">日夜自动切换</p>
                  <p class="mt-1 text-xs text-[var(--text-secondary)]">
                    白天高对比暖白护眼，夜间自动切入低眩光暗夜主题。
                  </p>
                </div>
                <span
                  v-if="draft.ui.theme_mode === 'auto_day_night'"
                  class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent)] text-white"
                >
                  <Check :size="14" />
                </span>
              </button>
            </div>

            <div v-if="draft.ui.theme_mode === 'auto_day_night'" class="mt-3 grid grid-cols-2 gap-3">
              <label class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-sm">
                <span class="text-[var(--text-secondary)]">日间开始（点）</span>
                <input
                  v-model.number="draft.ui.day_start_hour"
                  type="number"
                  min="0"
                  max="23"
                  class="w-16 rounded-lg bg-black/20 px-2 py-1 text-right text-[var(--text-primary)] outline-none"
                />
              </label>
              <label class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-sm">
                <span class="text-[var(--text-secondary)]">夜间开始（点）</span>
                <input
                  v-model.number="draft.ui.night_start_hour"
                  type="number"
                  min="0"
                  max="23"
                  class="w-16 rounded-lg bg-black/20 px-2 py-1 text-right text-[var(--text-primary)] outline-none"
                />
              </label>
            </div>
          </div>

          <div class="space-y-4 border-t border-[var(--border-subtle)] pt-5">
            <div>
              <div class="flex justify-between text-sm">
                <span class="text-[var(--text-secondary)]">屏幕亮度</span>
                <span class="tabular-clock font-medium text-[var(--text-primary)]">
                  {{ draft.screen.brightness }}%
                </span>
              </div>
              <input
                v-model.number="draft.screen.brightness"
                type="range"
                min="5"
                max="100"
                @change="applyBrightness"
                class="mt-2 w-full accent-[var(--accent)]"
              />
            </div>

            <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-sm">
                <span class="text-[var(--text-secondary)]">自动息屏（秒，0 为常亮）</span>
                <input
                  v-model.number="draft.screen.auto_sleep_seconds"
                  type="number"
                  min="0"
                  step="30"
                  class="w-20 rounded-lg bg-black/20 px-2 py-1 text-right text-[var(--text-primary)] outline-none"
                />
              </label>

              <label class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-sm">
                <span class="text-[var(--text-secondary)]">VCNL4200 接近阈值</span>
                <input
                  v-model.number="draft.screen.proximity_threshold"
                  type="number"
                  min="5"
                  max="5000"
                  class="w-20 rounded-lg bg-black/20 px-2 py-1 text-right text-[var(--text-primary)] outline-none"
                />
              </label>
            </div>

            <div class="flex flex-wrap gap-6 pt-1 text-sm">
              <label class="flex cursor-pointer items-center gap-2.5">
                <input v-model="draft.screen.proximity_wake" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
                <span>走近桌面自动亮屏</span>
              </label>
              <label class="flex cursor-pointer items-center gap-2.5">
                <input v-model="draft.screen.auto_brightness" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
                <span>环境光辅助亮度（实验）</span>
              </label>
            </div>
          </div>
        </div>

        <!-- 2. 网络 -->
        <div v-else-if="store.settingsSection === 'network'" class="space-y-6 text-sm">
          <div>
            <div class="mb-3 flex items-center justify-between">
              <div>
                <h3 class="font-semibold text-[var(--text-primary)]">Wi-Fi 网络（支持 5 GHz / 屏幕软键盘离线配网）</h3>
                <p class="mt-0.5 text-xs text-[var(--text-muted)]">
                  若使用蓝牙音箱，推荐优先连接 5 GHz Wi-Fi 避免 2.4 GHz 射频共存干扰。
                </p>
              </div>
              <button
                type="button"
                @click="scanWifi"
                class="glass-card flex h-9 items-center gap-1.5 rounded-xl px-3 text-xs text-[var(--text-secondary)]"
              >
                <RefreshCw :size="14" :class="wifiLoading ? 'animate-spin' : ''" />
                <span>刷新</span>
              </button>
            </div>

            <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button
                v-for="net in wifiList"
                :key="net.ssid"
                type="button"
                @click="selectedSsid = net.ssid"
                class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-left text-sm"
                :class="selectedSsid === net.ssid ? 'border-[var(--accent)] glass-card-strong' : ''"
              >
                <span class="truncate font-medium">{{ net.ssid }}</span>
                <span class="text-xs text-[var(--text-muted)]">
                  {{ net.in_use ? "已连接 · " : "" }}{{ net.signal }}%
                </span>
              </button>
            </div>

            <div v-if="selectedSsid" class="mt-4 flex flex-wrap items-center gap-2">
              <input
                v-model="wifiPassword"
                type="password"
                :placeholder="`输入 ${selectedSsid} 的密码`"
                class="glass-card h-11 flex-1 rounded-xl px-3.5 text-sm outline-none"
              />
              <button
                type="button"
                @click="showKeyboard = true"
                class="glass-card flex h-11 items-center gap-1.5 rounded-xl px-4 text-xs"
              >
                <Keyboard :size="16" />
                <span>触控键盘</span>
              </button>
              <button
                type="button"
                @click="connectWifi()"
                class="h-11 rounded-xl bg-[var(--accent)] px-5 text-sm font-semibold text-white"
              >
                连接
              </button>
            </div>
          </div>

          <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
            <div>
              <h3 class="font-semibold text-[var(--text-primary)]">局域网远程访问保护（可选）</h3>
              <p class="mt-0.5 text-xs text-[var(--text-muted)]">
                手机浏览器访问 <span class="font-mono text-[var(--accent)]">{{ lanUrl }}</span> 修改配置或关机时的简单 PIN 校验，留空表示不校验。
              </p>
            </div>
            <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <input
                v-model="draft.server.lan_pin"
                type="password"
                placeholder="服务端局域网写保护 PIN"
                class="glass-card h-11 rounded-xl px-3 outline-none"
              />
              <input
                v-model="clientPin"
                type="password"
                placeholder="当前浏览器携带的 PIN"
                class="glass-card h-11 rounded-xl px-3 outline-none"
              />
            </div>
          </div>
        </div>

        <!-- 3. 声音与蓝牙 -->
        <div v-else-if="store.settingsSection === 'audio'" class="space-y-6">
          <div>
            <div class="flex items-center justify-between text-sm">
              <span class="flex items-center gap-2 font-semibold text-[var(--text-primary)]">
                <Volume2 :size="16" class="text-[var(--accent)]" /> 扬声器主音量（wpctl）
              </span>
              <span class="tabular-clock font-medium">{{ volume }}%</span>
            </div>
            <input
              v-model.number="volume"
              type="range"
              min="0"
              max="100"
              @change="applyVolume"
              class="mt-3 w-full accent-[var(--accent)]"
            />
          </div>

          <div class="border-t border-[var(--border-subtle)] pt-5">
            <div class="mb-3">
              <h3 class="flex items-center gap-2 text-sm font-semibold">
                <Speaker :size="16" class="text-[var(--accent)]" /> 音频输出设备（本机扬声器 / 蓝牙音箱）
              </h3>
              <p class="mt-0.5 text-xs text-[var(--text-muted)]">
                本机扬声器自动走 WebRTC AEC 回声消除；蓝牙音箱直连 A2DP 避免无线延迟干扰。
              </p>
            </div>

            <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button
                v-for="sink in audioSinks"
                :key="sink.id"
                type="button"
                @click="selectAudioSink(sink)"
                class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-left text-sm transition-colors"
                :class="sink.is_default ? 'border-[var(--accent)] glass-card-strong' : ''"
              >
                <div class="min-w-0 pr-2">
                  <p class="truncate font-medium text-[var(--text-primary)]">{{ sink.description }}</p>
                  <p class="truncate text-[11px] text-[var(--text-muted)]">
                    {{ sink.is_bluetooth ? "蓝牙 A2DP 直连" : "本机 AEC 闭环" }}
                  </p>
                </div>
                <span v-if="sink.is_default" class="shrink-0 text-xs font-semibold text-[var(--accent)]">当前</span>
              </button>
            </div>
          </div>

          <div class="border-t border-[var(--border-subtle)] pt-5">
            <div class="mb-3 flex items-center justify-between">
              <div>
                <h3 class="flex items-center gap-2 text-sm font-semibold">
                  <Bluetooth :size="16" class="text-[var(--accent)]" /> 蓝牙音箱配对与连接
                </h3>
                <p class="mt-0.5 text-xs text-[var(--text-muted)]">
                  连接蓝牙音箱后将自动切换播放输出；断开后自动回落本机扬声器。
                </p>
              </div>
              <button
                type="button"
                :disabled="btScanning"
                @click="scanBluetooth"
                class="glass-card flex h-9 items-center gap-1.5 rounded-xl px-3 text-xs text-[var(--text-secondary)]"
              >
                <RefreshCw :size="14" :class="btScanning ? 'animate-spin' : ''" />
                <span>{{ btScanning ? "扫描中…" : "扫描蓝牙" }}</span>
              </button>
            </div>

            <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div
                v-for="dev in btDevices"
                :key="dev.mac"
                class="glass-card flex items-center justify-between gap-2 rounded-2xl px-4 py-3 text-sm"
                :class="dev.connected ? 'border-[var(--accent)] glass-card-strong' : ''"
              >
                <div class="min-w-0">
                  <p class="truncate font-medium text-[var(--text-primary)]">{{ dev.name }}</p>
                  <p class="truncate font-mono text-[11px] text-[var(--text-muted)]">
                    {{ dev.mac }} · {{ dev.connected ? "已连接" : dev.paired ? "已配对" : "未配对" }}
                  </p>
                </div>
                <button
                  type="button"
                  :disabled="btBusyMac === dev.mac"
                  @click="toggleBluetoothDevice(dev)"
                  class="shrink-0 rounded-xl px-3.5 py-1.5 text-xs font-semibold transition-colors"
                  :class="
                    dev.connected
                      ? 'bg-white/10 text-[var(--text-secondary)]'
                      : 'bg-[var(--accent)] text-white'
                  "
                >
                  {{ btBusyMac === dev.mac ? "处理中…" : dev.connected ? "断开" : "连接" }}
                </button>
              </div>
            </div>
          </div>
        </div>

        <!-- 4. 网易云音乐 -->
        <div v-else-if="store.settingsSection === 'netease'" class="space-y-6 text-sm">
          <div class="glass-card-strong flex flex-wrap items-center justify-between gap-4 rounded-2xl p-4">
            <div class="flex items-center gap-3.5">
              <img
                v-if="store.music.logged_in && store.music.user?.avatar_url"
                :src="store.music.user.avatar_url"
                alt=""
                class="h-12 w-12 rounded-full object-cover"
              />
              <div
                v-else
                class="flex h-12 w-12 items-center justify-center rounded-full bg-[#fc3d49]/20 text-[#fc3d49]"
              >
                <Disc3 :size="24" />
              </div>
              <div>
                <p class="font-semibold text-[var(--text-primary)]">
                  {{
                    store.music.logged_in && store.music.user
                      ? store.music.user.nickname
                      : "未登录网易云音乐账号"
                  }}
                </p>
                <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
                  {{
                    store.music.logged_in
                      ? "已持久化登录会话（重启自动保持）"
                      : "扫码登录后可同步每日推荐、个人歌单与 VIP 高音质音源"
                  }}
                </p>
              </div>
            </div>

            <div class="flex items-center gap-2">
              <button
                type="button"
                @click="store.activeTab = 'music'"
                class="flex h-10 items-center gap-1.5 rounded-xl bg-[#fc3d49] px-4 text-xs font-semibold text-white active:scale-95"
              >
                <QrCode :size="14" />
                <span>{{ store.music.logged_in ? "前往音乐页" : "前往扫码登录" }}</span>
              </button>
              <button
                v-if="store.music.logged_in"
                type="button"
                @click="logoutNetEase"
                class="glass-card flex h-10 items-center gap-1.5 rounded-xl px-4 text-xs text-[var(--text-secondary)]"
              >
                <LogOut :size="14" />
                <span>退出登录</span>
              </button>
            </div>
          </div>

          <div class="space-y-4 border-t border-[var(--border-subtle)] pt-5">
            <div>
              <div class="flex justify-between">
                <span class="text-[var(--text-secondary)]">语音唤醒时自动压低音乐音量（Audio Ducking）</span>
                <span class="tabular-clock font-medium text-[var(--text-primary)]">
                  {{ draft.music.duck_volume }}%
                </span>
              </div>
              <input
                v-model.number="draft.music.duck_volume"
                type="range"
                min="0"
                max="60"
                class="mt-2 w-full accent-[#fc3d49]"
              />
            </div>

            <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label class="space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">mpv 默认音频输出设备（Linux）</span>
                <input
                  v-model="draft.music.audio_device"
                  placeholder="pipewire/thinksmart_aec_sink"
                  class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
                />
              </label>
              <label class="space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">mpv IPC Socket 路径</span>
                <input
                  v-model="draft.music.mpv_socket"
                  placeholder="/tmp/thinksmart-mpv.sock"
                  class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
                />
              </label>
            </div>

            <div class="glass-card rounded-2xl px-4 py-3 text-xs text-[var(--text-secondary)]">
              当前播放引擎状态：
              <span class="font-medium text-[var(--text-primary)]">
                {{ store.music.mpv_available ? "本机 mpv IPC 就绪" : "本机未检测到 mpv（已启用浏览器音频回退）" }}
              </span>
              · pyncm 接口：
              <span class="font-medium text-[var(--text-primary)]">
                {{ store.music.netease_available ? "已加载" : "未安装" }}
              </span>
            </div>
          </div>
        </div>

        <!-- 5. 天气 -->
        <div v-else-if="store.settingsSection === 'weather'" class="space-y-6 text-sm">
          <div>
            <h3 class="font-semibold text-[var(--text-primary)]">Open-Meteo 实时天气（免 API Key）</h3>
            <p class="mt-1 text-xs text-[var(--text-muted)]">选择常用城市快捷填充，或手动填写任意经纬度后保存。</p>
            <div class="mt-3 flex flex-wrap gap-2">
              <button
                v-for="p in cityPresets"
                :key="p.city"
                type="button"
                @click="applyCityPreset(p)"
                class="glass-card rounded-xl px-3.5 py-2 text-xs font-medium transition-colors"
                :class="draft.weather.city === p.city ? 'border-[var(--accent)] text-[var(--accent)]' : 'text-[var(--text-secondary)]'"
              >
                {{ p.label }}
              </button>
            </div>
          </div>

          <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label class="space-y-1">
              <span class="text-xs text-[var(--text-secondary)]">城市显示名</span>
              <input v-model="draft.weather.city" class="glass-card h-11 w-full rounded-xl px-3 outline-none" />
            </label>
            <label class="space-y-1">
              <span class="text-xs text-[var(--text-secondary)]">纬度 (Latitude)</span>
              <input
                v-model.number="draft.weather.latitude"
                type="number"
                step="0.0001"
                class="glass-card h-11 w-full rounded-xl px-3 outline-none"
              />
            </label>
            <label class="space-y-1">
              <span class="text-xs text-[var(--text-secondary)]">经度 (Longitude)</span>
              <input
                v-model.number="draft.weather.longitude"
                type="number"
                step="0.0001"
                class="glass-card h-11 w-full rounded-xl px-3 outline-none"
              />
            </label>
          </div>

          <div class="glass-card flex items-center justify-between rounded-2xl px-4 py-3.5">
            <div>
              <p class="text-xs text-[var(--text-muted)]">当前天气实况预览</p>
              <p class="mt-0.5 text-sm font-medium text-[var(--text-primary)]">
                {{ store.weather?.city || draft.weather.city }} ·
                {{ store.weather?.condition || "暂未获取" }} ·
                {{ store.weather?.temp != null ? `${store.weather.temp}°C` : "--" }}
                <span v-if="store.weather?.humidity != null" class="text-xs text-[var(--text-secondary)]">
                  （湿度 {{ store.weather.humidity }}%）
                </span>
              </p>
            </div>
            <button
              type="button"
              @click="store.refreshWeather()"
              class="glass-card flex h-9 items-center gap-1.5 rounded-xl px-3 text-xs text-[var(--text-secondary)]"
            >
              <RefreshCw :size="14" />
              <span>立即刷新</span>
            </button>
          </div>
        </div>

        <!-- 6. Home Assistant -->
        <div v-else-if="store.settingsSection === 'home_assistant'" class="space-y-5 text-sm">
          <label class="flex cursor-pointer items-center gap-2.5 font-semibold text-[var(--text-primary)]">
            <input v-model="draft.home_assistant.enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
            <span>启用 Home Assistant 卡片（关闭或未配置时，待机页自动隐藏右侧区）</span>
          </label>

          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label class="space-y-1">
              <span class="text-xs text-[var(--text-secondary)]">Home Assistant 地址 (URL)</span>
              <input
                v-model="draft.home_assistant.url"
                placeholder="http://homeassistant.local:8123"
                class="glass-card h-11 w-full rounded-xl px-3 outline-none"
              />
            </label>
            <label class="space-y-1">
              <span class="text-xs text-[var(--text-secondary)]">长期访问令牌 (Long-Lived Token)</span>
              <input
                v-model="draft.home_assistant.token"
                type="password"
                placeholder="粘贴 HA 个人资料页生成的 Token"
                class="glass-card h-11 w-full rounded-xl px-3 outline-none"
              />
            </label>
            <label class="space-y-1 sm:col-span-2">
              <span class="text-xs text-[var(--text-secondary)]">待机页快捷控制实体 ID（逗号分隔）</span>
              <input
                v-model="haEntitiesText"
                placeholder="例如：light.living_room, switch.desk_lamp, fan.bedroom"
                class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
              />
            </label>
          </div>

          <div class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-xs text-[var(--text-secondary)]">
            <span>
              当前状态：{{ store.haEnabled ? `已连通，已加载 ${store.haEntities.length} 个实体` : "未启用或未连通" }}
            </span>
            <button
              type="button"
              @click="store.refreshHa()"
              class="glass-card flex h-8 items-center gap-1.5 rounded-xl px-3 text-xs"
            >
              <RefreshCw :size="13" />
              <span>测试刷新</span>
            </button>
          </div>
        </div>

        <!-- 7. 语音与大模型 -->
        <div v-else-if="store.settingsSection === 'voice'" class="space-y-6 text-sm">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div class="flex flex-wrap items-center gap-5">
              <label class="flex cursor-pointer items-center gap-2.5 font-semibold text-[var(--text-primary)]">
                <input v-model="draft.voice.enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
                <span>启用语音控制</span>
              </label>
              <label class="flex cursor-pointer items-center gap-2 text-xs text-[var(--text-secondary)]">
                <input v-model="draft.voice.kws_enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
                <span>常驻免动手唤醒（sherpa-onnx）</span>
              </label>
              <label class="flex cursor-pointer items-center gap-2 text-xs text-[var(--text-secondary)]">
                <input v-model="draft.voice.tts_enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
                <span>简短语音播报（TTS）</span>
              </label>
            </div>

            <span
              v-if="voiceStatus"
              class="inline-flex items-center gap-1.5 rounded-full glass-card px-3 py-1 text-xs"
            >
              <span
                class="h-2 w-2 rounded-full"
                :class="voiceStatus.kws_running ? 'bg-emerald-400' : 'bg-amber-400'"
              />
              <span>
                {{
                  voiceStatus.kws_running
                    ? `唤醒监听中：${voiceStatus.wake_word}`
                    : voiceStatus.kws_error || "唤醒未运行"
                }}
              </span>
            </span>
          </div>

          <!-- ASR Provider Selector -->
          <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
            <h3 class="font-semibold text-[var(--text-primary)]">1. 语音识别（ASR）引擎</h3>
            <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <button
                type="button"
                @click="draft.voice.asr_provider = 'openai_compat'"
                class="glass-card relative rounded-2xl p-4 text-left transition-all"
                :class="
                  draft.voice.asr_provider === 'openai_compat'
                    ? 'glass-card-strong border-[var(--accent)] ring-2 ring-[var(--accent)]/60'
                    : ''
                "
              >
                <p class="font-semibold text-[var(--text-primary)]">硅基流动免费 ASR（推荐）</p>
                <p class="mt-1 text-xs text-[var(--text-secondary)]">
                  FunAudioLLM/SenseVoiceSmall 长期免费，~300ms 极速出字，兼容 OpenAI Whisper 接口。
                </p>
                <span
                  v-if="draft.voice.asr_provider === 'openai_compat'"
                  class="absolute top-3.5 right-3.5 flex h-5 w-5 items-center justify-center rounded-full bg-[var(--accent)] text-white"
                >
                  <Check :size="12" />
                </span>
              </button>

              <button
                type="button"
                @click="draft.voice.asr_provider = 'dashscope_ws'"
                class="glass-card relative rounded-2xl p-4 text-left transition-all"
                :class="
                  draft.voice.asr_provider === 'dashscope_ws'
                    ? 'glass-card-strong border-[var(--accent)] ring-2 ring-[var(--accent)]/60'
                    : ''
                "
              >
                <p class="font-semibold text-[var(--text-primary)]">阿里云百炼真流式 ASR</p>
                <p class="mt-1 text-xs text-[var(--text-secondary)]">
                  可选 Fun-ASR（抗噪强）或 Qwen3-ASR（中英混说纠错强），边说边实时出字。
                </p>
                <span
                  v-if="draft.voice.asr_provider === 'dashscope_ws'"
                  class="absolute top-3.5 right-3.5 flex h-5 w-5 items-center justify-center rounded-full bg-[var(--accent)] text-white"
                >
                  <Check :size="12" />
                </span>
              </button>
            </div>

            <!-- OpenAI-compatible / SiliconFlow ASR Fields -->
            <div v-if="draft.voice.asr_provider === 'openai_compat'" class="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label class="space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">ASR API Key（硅基流动免费 Key）</span>
                <input
                  v-model="draft.voice.asr_api_key"
                  type="password"
                  placeholder="sk-..."
                  class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                />
              </label>
              <label class="space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">ASR 模型</span>
                <input
                  v-model="draft.voice.asr_model"
                  placeholder="FunAudioLLM/SenseVoiceSmall"
                  class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                />
              </label>
              <label class="space-y-1 sm:col-span-2">
                <span class="text-xs text-[var(--text-secondary)]">ASR Base URL</span>
                <input
                  v-model="draft.voice.asr_base_url"
                  placeholder="https://api.siliconflow.cn/v1"
                  class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                />
              </label>
            </div>

            <!-- Aliyun DashScope WebSocket Fields -->
            <div v-else class="space-y-3">
              <label class="block space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">阿里云百炼 DashScope API Key</span>
                <input
                  v-model="draft.voice.dashscope_api_key"
                  type="password"
                  placeholder="sk-..."
                  class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                />
              </label>

              <div class="space-y-1.5">
                <span class="text-xs text-[var(--text-secondary)]">选择百炼流式模型</span>
                <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <button
                    type="button"
                    @click="draft.voice.dashscope_model = 'fun-asr-realtime'"
                    class="glass-card relative rounded-xl p-3 text-left transition-all"
                    :class="
                      draft.voice.dashscope_model === 'fun-asr-realtime'
                        ? 'glass-card-strong border-[var(--accent)] ring-1 ring-[var(--accent)]'
                        : ''
                    "
                  >
                    <p class="text-xs font-semibold text-[var(--text-primary)]">fun-asr-realtime（推荐）</p>
                    <p class="mt-0.5 text-[11px] text-[var(--text-secondary)]">
                      放歌远场抗噪 & 方言口音鲁棒性最强
                    </p>
                  </button>

                  <button
                    type="button"
                    @click="draft.voice.dashscope_model = 'qwen3-asr-flash-realtime'"
                    class="glass-card relative rounded-xl p-3 text-left transition-all"
                    :class="
                      draft.voice.dashscope_model === 'qwen3-asr-flash-realtime'
                        ? 'glass-card-strong border-[var(--accent)] ring-1 ring-[var(--accent)]'
                        : ''
                    "
                  >
                    <p class="text-xs font-semibold text-[var(--text-primary)]">qwen3-asr-flash-realtime</p>
                    <p class="mt-0.5 text-[11px] text-[var(--text-secondary)]">
                      千问 3 大模型底座，中英混说与点歌纠错最强
                    </p>
                  </button>
                </div>
              </div>
            </div>
          </div>

          <!-- LLM & Wake Word -->
          <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
            <h3 class="font-semibold text-[var(--text-primary)]">2. 语义大模型与本地唤醒</h3>
            <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label class="space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">大模型 Base URL</span>
                <input
                  v-model="draft.voice.llm_base_url"
                  placeholder="https://api.siliconflow.cn/v1"
                  class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                />
              </label>
              <label class="space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">大模型 API Key（同为硅基流动时可留空自动复用）</span>
                <input
                  v-model="draft.voice.llm_api_key"
                  type="password"
                  placeholder="留空则复用上方硅基流动 Key"
                  class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                />
              </label>
              <label class="space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">模型名称 (Model)</span>
                <input
                  v-model="draft.voice.llm_model"
                  placeholder="Qwen/Qwen2.5-7B-Instruct"
                  class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                />
              </label>
              <label class="space-y-1">
                <span class="text-xs text-[var(--text-secondary)]">本地唤醒词（显示名）</span>
                <input
                  v-model="draft.voice.wake_word"
                  placeholder="你好小刘"
                  class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                />
              </label>
              <label class="space-y-1 sm:col-span-2">
                <span class="text-xs text-[var(--text-secondary)]">唤醒词声调拼音（sherpa-onnx 声韵母格式）</span>
                <input
                  v-model="draft.voice.wake_word_pinyin"
                  placeholder="n ǐ h ǎo x iǎo l iú"
                  class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
                />
              </label>
            </div>
          </div>

          <!-- 3. Bailian Neural TTS & Fixed Wake Ack -->
          <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 class="font-semibold text-[var(--text-primary)]">3. 语音合成（阿里云百炼 qwen3-tts-flash）与固定唤醒应答</h3>
                <p class="mt-0.5 text-xs text-[var(--text-muted)]">
                  共用上方百炼 API Key，24 kHz 高保真低延迟音色；唤醒应答会固化为本地 WAV 文件零延迟播放。
                </p>
              </div>
            </div>

            <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <button
                v-for="v in ttsVoicePresets"
                :key="v.id"
                type="button"
                @click="draft.voice.tts_voice = v.id"
                class="glass-card relative rounded-xl p-3 text-left transition-all"
                :class="
                  draft.voice.tts_voice === v.id
                    ? 'glass-card-strong border-[var(--accent)] ring-1 ring-[var(--accent)]'
                    : ''
                "
              >
                <p class="text-xs font-semibold text-[var(--text-primary)]">{{ v.label }}</p>
                <p class="mt-0.5 text-[11px] text-[var(--text-secondary)]">{{ v.desc }}</p>
              </button>
            </div>

            <div class="space-y-3">
              <div class="flex flex-wrap items-end gap-3">
                <label class="min-w-[180px] flex-1 space-y-1">
                  <span class="text-xs text-[var(--text-secondary)]">唤醒后固定应答词</span>
                  <input
                    v-model="draft.voice.wake_ack_text"
                    placeholder="我在哦"
                    class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                  />
                </label>

                <button
                  type="button"
                  :disabled="regeneratingAck"
                  @click="regenerateWakeAck"
                  class="h-11 shrink-0 rounded-xl bg-[var(--accent)] px-5 text-xs font-semibold text-white active:scale-95 disabled:opacity-60"
                >
                  {{ regeneratingAck ? "合成中…" : `用 ${draft.voice.tts_voice} 生成并试听「${draft.voice.wake_ack_text || '我在哦'}」` }}
                </button>
              </div>

              <div class="flex flex-wrap items-end gap-3">
                <label class="min-w-[180px] flex-1 space-y-1">
                  <span class="text-xs text-[var(--text-secondary)]">识别后固定应答词（ASR 识别到有效内容后立刻播放）</span>
                  <input
                    v-model="draft.voice.asr_ack_text"
                    placeholder="我看看！"
                    class="glass-card h-11 w-full rounded-xl px-3 outline-none"
                  />
                </label>

                <button
                  type="button"
                  :disabled="regeneratingAsrAck"
                  @click="regenerateAsrAck"
                  class="h-11 shrink-0 rounded-xl bg-[var(--accent)] px-5 text-xs font-semibold text-white active:scale-95 disabled:opacity-60"
                >
                  {{ regeneratingAsrAck ? "合成中…" : `用 ${draft.voice.tts_voice} 生成并试听「${draft.voice.asr_ack_text || '我看看！'}」` }}
                </button>
              </div>
            </div>
          </div>

          <!-- 4. Live Voice Capability Metadata List (Synced from voice_capabilities.yaml) -->
          <div class="space-y-3 border-t border-[var(--border-subtle)] pt-5">
            <div class="flex items-center justify-between">
              <div>
                <h3 class="font-semibold text-[var(--text-primary)]">
                  4. 语音交互能力清单（共 {{ voiceCapabilities.length }} 项 · 读取自 voice_capabilities.yaml）
                </h3>
                <p class="mt-0.5 text-xs text-[var(--text-muted)]">
                  所有界面操作与新增功能均统一维护在元数据文档中，语音交互实时自动同步。
                </p>
              </div>
            </div>

            <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div
                v-for="cap in voiceCapabilities"
                :key="cap.id"
                class="glass-card rounded-2xl px-3.5 py-2.5 text-xs"
                :class="cap.enabled ? '' : 'opacity-50'"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="font-semibold text-[var(--text-primary)]">{{ cap.title }}</span>
                  <span class="font-mono text-[10px] text-[var(--text-muted)]">{{ cap.id }}</span>
                </div>
                <p v-if="cap.ui_sync" class="mt-0.5 text-[11px] text-[var(--text-muted)]">
                  对应界面：{{ cap.ui_sync }}
                </p>
                <p v-if="cap.examples.length" class="mt-1 text-[11px] text-[var(--text-secondary)]">
                  示例：“{{ cap.examples.slice(0, 2).join("” / “") }}”
                </p>
              </div>
            </div>
          </div>

          <div class="glass-card flex items-center justify-between gap-3 rounded-2xl px-4 py-3 text-xs text-[var(--text-secondary)]">
            <span>高频短指令（暂停/切歌/调音量/调亮度/息屏）走本地零延迟短路，复杂指令自动转发大模型。</span>
            <button
              type="button"
              @click="store.openVoiceOverlay()"
              class="shrink-0 rounded-xl bg-[var(--accent)] px-4 py-2 font-semibold text-white active:scale-95"
            >
              打开语音测试
            </button>
          </div>
        </div>

        <!-- 8. 系统与电源 -->
        <div v-else class="space-y-6 text-sm">
          <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div class="glass-card rounded-2xl p-4">
              <p class="text-xs text-[var(--text-muted)]">局域网访问地址</p>
              <p class="mt-1 font-mono text-base text-[var(--accent)]">{{ lanUrl }}</p>
              <p class="mt-2 text-xs text-[var(--text-muted)]">
                平台：{{ store.systemInfo?.platform || "Unknown" }} · 传感器：{{ store.systemInfo?.proximity_backend || "-" }}
              </p>
            </div>

            <div class="glass-card rounded-2xl p-4">
              <div class="flex items-center justify-between text-xs text-[var(--text-muted)]">
                <span class="flex items-center gap-1.5"><HardDrive :size="14" /> 根分区 / eMMC 占用</span>
                <span class="tabular-clock">{{ storagePercent }}%</span>
              </div>
              <div class="mt-2.5 h-2 w-full overflow-hidden rounded-full bg-white/10">
                <div
                  class="h-full rounded-full"
                  :class="storagePercent > 80 ? 'bg-rose-400' : 'bg-[var(--accent)]'"
                  :style="{ width: `${storagePercent}%` }"
                />
              </div>
              <p v-if="store.systemInfo?.storage" class="tabular-clock mt-2 text-xs text-[var(--text-secondary)]">
                已用 {{ (store.systemInfo.storage.used_mb / 1024).toFixed(1) }} GB / 共
                {{ (store.systemInfo.storage.total_mb / 1024).toFixed(1) }} GB（剩余
                {{ (store.systemInfo.storage.free_mb / 1024).toFixed(1) }} GB）
              </p>
            </div>
          </div>

          <div class="border-t border-[var(--border-subtle)] pt-5">
            <h3 class="mb-3 font-semibold">电源操作（ThinkSmart View 无物理电源键）</h3>
            <div class="flex flex-wrap gap-3">
              <button
                type="button"
                @click="triggerReboot"
                class="glass-card flex h-12 items-center gap-2 rounded-2xl px-5 font-medium text-[var(--text-primary)] active:scale-95"
              >
                <RotateCcw :size="18" />
                <span>重启设备</span>
              </button>

              <button
                v-if="!confirmHalt"
                type="button"
                @click="confirmHalt = true"
                class="flex h-12 items-center gap-2 rounded-2xl bg-rose-500/20 px-5 font-medium text-rose-300 active:scale-95"
              >
                <Power :size="18" />
                <span>安全关机 (systemctl halt)</span>
              </button>

              <div v-else class="flex items-center gap-2">
                <button
                  type="button"
                  @click="triggerHalt"
                  class="h-12 rounded-2xl bg-rose-500 px-5 font-semibold text-white"
                >
                  确认安全关机
                </button>
                <button
                  type="button"
                  @click="confirmHalt = false"
                  class="glass-card h-12 rounded-2xl px-4 text-xs"
                >
                  取消
                </button>
              </div>
            </div>
            <p class="mt-3 text-xs text-[var(--text-muted)]">
              提示：执行安全关机后，等待屏幕完全熄灭满 10 秒再拔掉电源适配器；请勿使用 poweroff。
            </p>
          </div>
        </div>
      </div>
    </div>

    <TouchKeyboard
      v-model="wifiPassword"
      :visible="showKeyboard"
      :title="`输入 Wi-Fi 密码：${selectedSsid}`"
      @confirm="(val) => connectWifi(val)"
      @close="showKeyboard = false"
    />
  </section>
</template>
