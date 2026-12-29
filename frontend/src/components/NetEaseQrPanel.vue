<script setup lang="ts">
import { onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { LogOut } from "lucide-vue-next";
import { apiGet, apiPost, requireOperationSuccess, type OperationResult } from "../api/client";
import { useAppStore } from "../stores/app";
import { coverThumbnail } from "../utils/coverThumbnail";

const props = withDefaults(
  defineProps<{
    autoFetch?: boolean;
    returnLabel?: string;
  }>(),
  {
    autoFetch: true,
    returnLabel: "同步歌单并返回",
  },
);

const emit = defineEmits<{
  (e: "done"): void;
  (e: "logged-out"): void;
}>();

const store = useAppStore();
const qrImage = ref("");
const qrStatus = ref("");
const qrUnikey = ref("");
const qrExpired = ref(false);
const syncing = ref(false);
let qrPollTimer: number | null = null;
let qrGeneration = 0;
let pollingKey = "";
let panelActive = false;

function stopQrPolling() {
  if (qrPollTimer !== null) {
    window.clearInterval(qrPollTimer);
    qrPollTimer = null;
  }
}

async function fetchQrCode() {
  if (!panelActive || !store.screenOn) return;
  stopQrPolling();
  const generation = ++qrGeneration;
  qrUnikey.value = "";
  qrExpired.value = false;
  qrStatus.value = "正在生成网易云登录二维码…";
  qrImage.value = "";
  try {
    const res = await apiGet<{
      available: boolean;
      unikey?: string;
      qr_image?: string;
      error?: string;
    }>("/api/music/qr/new");
    if (generation !== qrGeneration) return;
    if (!res.available || res.error) {
      qrStatus.value = res.error || "后端未安装 pyncm";
      return;
    }
    qrUnikey.value = res.unikey || "";
    qrImage.value = res.qr_image || "";
    qrStatus.value = "请打开手机网易云音乐 App 扫码登录";
    qrPollTimer = window.setInterval(() => void checkQrStatus(), 2000);
  } catch {
    if (generation === qrGeneration) qrStatus.value = "当前后端未运行，启动 FastAPI 后端后即可获取真实网易云二维码";
  }
}

async function checkQrStatus() {
  const key = qrUnikey.value;
  const generation = qrGeneration;
  if (!key || pollingKey === key) return;
  pollingKey = key;
  try {
    const res = await apiGet<{ code?: number; message?: string; logged_in?: boolean }>(
      `/api/music/qr/check?unikey=${encodeURIComponent(key)}`,
    );
    if (generation !== qrGeneration) return;
    qrStatus.value = res.message || `状态码：${res.code ?? "未知"}`;
    if (res.code === 803 || res.logged_in) {
      stopQrPolling();
      await store.refreshMusic();
      emit("done");
    } else if (res.code === 800) {
      qrExpired.value = true;
      stopQrPolling();
    }
  } catch {
    // ignore transient poll error
  } finally {
    if (pollingKey === key) pollingKey = "";
  }
}

async function syncAndReturn() {
  if (syncing.value) return;
  syncing.value = true;
  try {
    await store.refreshMusic();
    emit("done");
  } finally {
    syncing.value = false;
  }
}

async function handleLogout() {
  try {
    requireOperationSuccess(await apiPost<OperationResult>("/api/music/logout"), "退出登录失败");
  } catch (err) {
    qrStatus.value = err instanceof Error ? err.message : "退出登录失败";
    return;
  }
  qrImage.value = "";
  qrUnikey.value = "";
  await store.refreshMusic();
  emit("logged-out");
  await fetchQrCode();
}

function activatePanel() {
  if (panelActive) return;
  panelActive = true;
  if (!store.music.logged_in && (props.autoFetch || qrImage.value)) {
    void fetchQrCode();
  }
}

function deactivatePanel() {
  panelActive = false;
  pauseQrPolling();
}

function pauseQrPolling() {
  qrGeneration += 1;
  stopQrPolling();
}

watch(() => store.screenOn, (on) => {
  if (!panelActive) return;
  if (!on) {
    pauseQrPolling();
  } else if (!store.music.logged_in && (props.autoFetch || qrImage.value)) {
    void fetchQrCode();
  }
});

onMounted(activatePanel);
onActivated(activatePanel);
onDeactivated(deactivatePanel);
onUnmounted(deactivatePanel);
</script>

<template>
  <div class="flex flex-col items-center justify-center gap-4 text-center">
    <div v-if="store.music.logged_in && store.music.user" class="glass-card max-w-md rounded-3xl p-8">
      <img
        v-if="store.music.user.avatar_url"
        :src="coverThumbnail(store.music.user.avatar_url, 160)"
        alt=""
        decoding="async"
        class="mx-auto h-20 w-20 rounded-full object-cover shadow-lg"
      />
      <h3 class="mt-4 text-xl font-semibold text-[var(--text-primary)]">
        {{ store.music.user.nickname }}
      </h3>
      <p class="mt-1 text-xs text-[var(--text-secondary)]">
        已登录网易云音乐 · 会话已持久化（重启自动保持登录）
      </p>
      <p v-if="qrStatus" class="mt-2 text-xs text-[var(--text-secondary)]">{{ qrStatus }}</p>
      <div class="mt-6 flex justify-center gap-3">
        <button
          type="button"
          :disabled="syncing"
          @click="syncAndReturn"
          class="h-10 rounded-full bg-[var(--accent-fill)] px-5 text-xs font-semibold text-white disabled:opacity-60"
        >
          {{ syncing ? "同步中…" : returnLabel }}
        </button>
        <button
          type="button"
          @click="handleLogout"
          class="glass-card flex h-10 items-center gap-1.5 rounded-full px-5 text-xs text-[var(--text-secondary)]"
        >
          <LogOut :size="14" />
          <span>退出登录</span>
        </button>
      </div>
    </div>

    <div v-else class="glass-card max-w-md rounded-3xl p-8">
      <h3 class="text-lg font-semibold text-[var(--text-primary)]">网易云音乐扫码登录</h3>
      <p class="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
        {{ qrStatus || "请使用手机网易云音乐 App 扫描下方二维码" }}
      </p>

      <div v-if="qrImage" class="relative mx-auto mt-5 flex h-52 w-52 items-center justify-center overflow-hidden rounded-2xl bg-white p-3 shadow-lg">
        <img :src="qrImage" alt="网易云登录二维码" class="h-full w-full transition-opacity" :class="qrExpired ? 'opacity-25' : 'opacity-100'" />
        <button
          v-if="qrExpired"
          type="button"
          @click="fetchQrCode"
          class="absolute inset-0 flex items-center justify-center bg-black/55 text-xs font-semibold text-white"
        >
          二维码已过期 · 点击刷新
        </button>
      </div>

      <div class="mt-5 flex justify-center gap-3">
        <button
          type="button"
          @click="fetchQrCode"
          class="h-11 rounded-full bg-[var(--accent-fill)] px-6 text-sm font-semibold text-white active:scale-95"
        >
          {{ qrImage ? "刷新二维码" : "获取二维码" }}
        </button>
      </div>
    </div>
  </div>
</template>
