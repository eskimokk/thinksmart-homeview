<script setup lang="ts">
import { onMounted, ref } from "vue";
import { Keyboard, RefreshCw } from "lucide-vue-next";
import { apiGet, apiPost, type AppConfig } from "../../api/client";
import TouchKeyboard from "../TouchKeyboard.vue";

defineProps<{
  draft: AppConfig;
  lanUrl: string;
}>();

const clientPin = defineModel<string>("clientPin", { required: true });
const emit = defineEmits<{ (e: "notify", msg: string): void }>();

const wifiList = ref<Array<{ ssid: string; signal: number; in_use: boolean }>>([]);
const wifiLoading = ref(false);
const selectedSsid = ref("");
const wifiPassword = ref("");
const showKeyboard = ref(false);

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
  emit("notify", `正在连接 ${selectedSsid.value}…`);
  try {
    const res = await apiPost<{ ok: boolean; stderr?: string }>("/api/system/wifi/connect", {
      ssid: selectedSsid.value,
      password: pwd,
    });
    emit("notify", res.ok ? `已连接 ${selectedSsid.value}` : `连接失败：${res.stderr || "未知错误"}`);
    await scanWifi();
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "连接失败");
  }
}

onMounted(() => {
  void scanWifi();
});
</script>

<template>
  <div class="space-y-6 text-sm">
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
          <span class="text-xs text-[var(--text-muted)]">{{ net.in_use ? "已连接 · " : "" }}{{ net.signal }}%</span>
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

    <TouchKeyboard
      v-model="wifiPassword"
      :visible="showKeyboard"
      :title="`输入 Wi-Fi 密码：${selectedSsid}`"
      @confirm="(val) => connectWifi(val)"
      @close="showKeyboard = false"
    />
  </div>
</template>
