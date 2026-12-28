<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, ref } from "vue";
import { Keyboard, Lock, Plus, RefreshCw, Unlock } from "lucide-vue-next";
import { apiGet, apiPost, type AppConfig } from "../../api/client";
import { useAppStore } from "../../stores/app";
import TouchKeyboard from "../TouchKeyboard.vue";

defineProps<{
  draft: AppConfig;
  lanUrl: string;
}>();

interface WifiNetwork {
  ssid: string;
  signal: number;
  in_use: boolean;
  security?: string;
  open?: boolean;
  band?: string;
  freq_mhz?: number;
}

const store = useAppStore();
const clientPin = defineModel<string>("clientPin", { required: true });
const emit = defineEmits<{ (e: "notify", msg: string): void }>();

const wifiList = ref<WifiNetwork[]>([]);
const wifiLoading = ref(false);
const wifiConnecting = ref(false);
const wifiScanFailed = ref(false);
const selectedSsid = ref("");
const isHiddenMode = ref(false);
const wifiPassword = ref("");
const keyboardTarget = ref<"ssid" | "password" | null>(null);

const selectedNet = computed(() => isHiddenMode.value ? null : wifiList.value.find((n) => n.ssid === selectedSsid.value) ?? null);
const keyboardValue = computed({
  get: () => (keyboardTarget.value === "ssid" ? selectedSsid.value : wifiPassword.value),
  set: (val: string) => {
    if (keyboardTarget.value === "ssid") {
      selectedSsid.value = val;
    } else if (keyboardTarget.value === "password") {
      wifiPassword.value = val;
    }
  },
});

async function scanWifi(rescan = false) {
  wifiLoading.value = true;
  wifiScanFailed.value = false;
  try {
    const query = rescan ? "?rescan=true" : "";
    const res = await apiGet<{ networks: WifiNetwork[] }>(`/api/system/wifi${query}`);
    wifiList.value = res.networks || [];
    if (wifiList.value.some((n) => n.in_use) && (!store.weather || store.weather.error || store.weather.stale || store.weather.temp == null)) {
      void store.refreshWeather();
    }
  } catch {
    wifiScanFailed.value = true;
  } finally {
    wifiLoading.value = false;
  }
}

function selectNetwork(net: WifiNetwork) {
  isHiddenMode.value = false;
  if (selectedSsid.value !== net.ssid) {
    selectedSsid.value = net.ssid;
    wifiPassword.value = "";
  }
}

const isLocalKiosk = ["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname);

function enterHiddenMode() {
  isHiddenMode.value = true;
  selectedSsid.value = "";
  wifiPassword.value = "";
  if (isLocalKiosk) keyboardTarget.value = "ssid";
}

function openKeyboard(target: "ssid" | "password") {
  keyboardTarget.value = target;
}

function maybeOpenKioskKeyboard(target: "ssid" | "password") {
  if (isLocalKiosk) keyboardTarget.value = target;
}

function handleKeyboardConfirm(val: string) {
  if (keyboardTarget.value === "ssid") {
    selectedSsid.value = val;
    keyboardTarget.value = null;
    return;
  }
  wifiPassword.value = val;
  keyboardTarget.value = null;
  void connectWifi(val);
}

async function connectWifi(passwordOverride?: string) {
  const ssid = selectedSsid.value;
  const pwd = passwordOverride ?? wifiPassword.value;
  if (!ssid || wifiConnecting.value) return;
  keyboardTarget.value = null;
  wifiConnecting.value = true;
  emit("notify", `正在连接 ${ssid}…`);
  try {
    const res = await apiPost<{ ok: boolean; ip?: string; stderr?: string; warning?: string | null }>("/api/system/wifi/connect", {
      ssid,
      password: pwd,
      hidden: isHiddenMode.value,
    });
    if (res.ok) {
      wifiPassword.value = "";
      const ipTip = res.ip && res.ip !== "127.0.0.1" ? `（IP: ${res.ip}）` : "";
      emit("notify", `已连接 ${ssid}${ipTip}${res.warning ? ` · ${res.warning}` : ""}`);
      void Promise.all([scanWifi(false), store.refreshSystemInfo(), store.refreshWeather()]);
    } else {
      emit("notify", `连接失败：${res.stderr || "未知错误"}`);
    }
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "连接失败");
  } finally {
    wifiConnecting.value = false;
  }
}

let needsRefresh = false;
onMounted(() => void scanWifi(false));
onDeactivated(() => {
  needsRefresh = true;
  keyboardTarget.value = null;
});
onActivated(() => {
  if (needsRefresh && !wifiLoading.value) void scanWifi(false);
  needsRefresh = false;
});
</script>

<template>
  <div class="space-y-6 text-sm">
    <section class="space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-2 px-1">
        <div>
          <h3 class="text-xs font-semibold tracking-wide text-[var(--text-muted)]">Wi-Fi 网络（推荐 5 GHz）</h3>
          <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
            连接蓝牙音箱时优先选用 5 GHz Wi-Fi，可减少 2.4 GHz 干扰。
          </p>
        </div>
        <div class="flex items-center gap-2">
          <button
            type="button"
            @click="enterHiddenMode"
            class="surface-group flex h-10 items-center gap-1.5 rounded-full px-3.5 text-xs text-[var(--text-secondary)]"
          >
            <Plus :size="15" />
            <span>隐藏网络</span>
          </button>
          <button
            type="button"
            :disabled="wifiLoading || wifiConnecting"
            @click="scanWifi(true)"
            class="surface-group flex h-10 items-center gap-1.5 rounded-full px-3.5 text-xs text-[var(--text-secondary)] disabled:opacity-60"
          >
            <RefreshCw :size="15" :class="wifiLoading ? 'animate-spin' : ''" />
            <span>{{ wifiLoading ? "扫描中…" : "刷新" }}</span>
          </button>
        </div>
      </div>

      <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <button
          v-for="net in wifiList"
          :key="net.ssid"
          type="button"
          @click="selectNetwork(net)"
          class="flex min-h-[54px] w-full items-center justify-between gap-2 px-4 py-3 text-left text-sm transition-colors hover:bg-white/5"
          :class="!isHiddenMode && selectedSsid === net.ssid ? 'bg-[var(--accent-soft)]' : ''"
        >
          <div class="flex min-w-0 items-center gap-2.5">
            <Unlock v-if="net.open" :size="15" class="shrink-0 text-[var(--text-muted)]" />
            <Lock v-else :size="15" class="shrink-0 text-[var(--text-muted)]" />
            <span class="truncate font-medium text-[var(--text-primary)]">{{ net.ssid }}</span>
            <span
              v-if="net.band"
              class="shrink-0 rounded-md bg-white/10 px-1.5 py-0.5 font-mono text-[12px] text-[var(--text-secondary)]"
            >
              {{ net.band }}
            </span>
          </div>
          <span class="shrink-0 text-xs" :class="net.in_use ? 'font-semibold text-[var(--signal-positive)]' : 'text-[var(--text-muted)]'">
            {{ net.in_use ? "已连接 · " : "" }}{{ net.signal }}%
          </span>
        </button>

        <div v-if="wifiScanFailed" class="px-4 py-4 text-xs font-medium text-[var(--signal-warning)]">
          扫描失败，请点击右上角刷新重试或手动输入隐藏网络。
        </div>
        <div v-else-if="!wifiLoading && wifiList.length === 0" class="px-4 py-5 text-xs text-[var(--text-muted)]">
          未扫描到附近 Wi-Fi，可点击「刷新」重试或使用「隐藏网络」。
        </div>
      </div>

      <div v-if="isHiddenMode" class="flex flex-wrap items-center gap-2">
        <input
          v-model="selectedSsid"
          type="text"
          placeholder="输入隐藏 Wi-Fi 名称 (SSID)"
          @click="maybeOpenKioskKeyboard('ssid')"
          class="surface-field h-12 flex-1 rounded-2xl px-4 text-sm text-[var(--text-primary)] outline-none"
        />
        <button
          type="button"
          @click="openKeyboard('ssid')"
          class="surface-group flex h-12 items-center gap-1.5 rounded-2xl px-4 text-xs text-[var(--text-secondary)]"
        >
          <Keyboard :size="17" />
          <span>触控键盘</span>
        </button>
      </div>

      <div v-if="selectedSsid || isHiddenMode" class="flex flex-wrap items-center gap-2">
        <input
          v-if="!selectedNet?.open"
          v-model="wifiPassword"
          type="password"
          :placeholder="selectedSsid ? `输入 ${selectedSsid} 的密码（已保存可留空）` : '输入密码（开放网络可留空）'"
          @click="maybeOpenKioskKeyboard('password')"
          class="surface-field h-12 flex-1 rounded-2xl px-4 text-sm text-[var(--text-primary)] outline-none"
        />
        <div
          v-else
          class="surface-group flex h-12 flex-1 items-center rounded-2xl px-4 text-xs text-[var(--text-secondary)]"
        >
          {{ selectedSsid }} 为开放网络，无需密码可直接连接
        </div>
        <button
          v-if="!selectedNet?.open"
          type="button"
          @click="openKeyboard('password')"
          class="surface-group flex h-12 items-center gap-1.5 rounded-2xl px-4 text-xs text-[var(--text-secondary)]"
        >
          <Keyboard :size="17" />
          <span>触控键盘</span>
        </button>
        <button
          type="button"
          :disabled="!selectedSsid || wifiConnecting"
          @click="connectWifi()"
          class="h-12 rounded-2xl bg-[var(--accent-fill)] px-6 text-sm font-semibold text-white active:scale-95 disabled:opacity-50"
        >
          {{ wifiConnecting ? "连接中…" : "连接" }}
        </button>
      </div>
    </section>

    <section class="space-y-2.5">
      <div class="px-1">
        <h3 class="text-xs font-semibold tracking-wide text-[var(--text-muted)]">局域网访问保护（可选）</h3>
        <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
          手机访问 <span class="font-mono text-[var(--accent-text)]">{{ lanUrl }}</span> 更改设置时的 PIN 校验，留空不校验。
        </p>
      </div>
      <div class="surface-group grid grid-cols-1 gap-3 rounded-[22px] p-4 sm:grid-cols-2">
        <input
          v-model="draft.server.lan_pin"
          type="password"
          placeholder="服务端保护 PIN"
          class="surface-field h-11 rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
        />
        <input
          v-model="clientPin"
          type="password"
          placeholder="当前浏览器携带的 PIN"
          class="surface-field h-11 rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
        />
      </div>
    </section>

    <TouchKeyboard
      v-model="keyboardValue"
      :visible="keyboardTarget !== null"
      :title="keyboardTarget === 'ssid' ? '输入 Wi-Fi 名称 (SSID)' : `输入 Wi-Fi 密码：${selectedSsid}`"
      :confirm-label="keyboardTarget === 'ssid' ? '完成' : '连接'"
      @confirm="handleKeyboardConfirm"
      @close="keyboardTarget = null"
    />
  </div>
</template>
