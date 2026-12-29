<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { FileText, HardDrive, Power, RotateCcw, Trash2 } from "lucide-vue-next";
import { apiDelete, apiGet, apiPost, type DebugLogStatus } from "../../api/client";
import { useAppStore } from "../../stores/app";
import AppleSwitch from "../AppleSwitch.vue";

defineProps<{ lanUrl: string }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();
const confirmHalt = ref(false);
const confirmReboot = ref(false);
const powerBusy = ref(false);
const debugLogBusy = ref(false);
const debugLogStatus = ref<DebugLogStatus | null>(null);

const storagePercent = computed(() => {
  const s = store.systemInfo?.storage;
  if (!s || !s.total_mb) return 0;
  return Math.round((s.used_mb / s.total_mb) * 100);
});

const debugLogEnabled = computed(() => Boolean(store.config.server.debug_log_to_disk));

const debugLogSizeText = computed(() => {
  const bytes = debugLogStatus.value?.size_bytes ?? 0;
  if (bytes <= 0) return "暂无磁盘日志文件";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
});

async function refreshDebugLogStatus() {
  try {
    debugLogStatus.value = await apiGet<DebugLogStatus>("/api/system/debug-log");
  } catch {
    // keep previous
  }
}

async function toggleDebugLog(next: boolean) {
  if (debugLogBusy.value) return;
  debugLogBusy.value = true;
  try {
    await store.patchConfig({ server: { debug_log_to_disk: next } });
    await refreshDebugLogStatus();
    emit(
      "notify",
      next
        ? "已临时开启调试日志写盘（上限 4 MB 轮转，排查完请及时关闭）"
        : "已关闭调试日志写盘，日志仅留存内存/tmpfs",
    );
  } catch (err) {
    emit("notify", err instanceof Error ? `切换失败：${err.message}` : "切换调试日志失败");
  } finally {
    debugLogBusy.value = false;
  }
}

async function clearDebugLog() {
  if (debugLogBusy.value) return;
  debugLogBusy.value = true;
  try {
    debugLogStatus.value = await apiDelete<DebugLogStatus>("/api/system/debug-log");
    emit("notify", "已清空本地调试日志文件");
  } catch (err) {
    emit("notify", err instanceof Error ? `清理失败：${err.message}` : "清理日志失败");
  } finally {
    debugLogBusy.value = false;
  }
}

onMounted(() => {
  void store.refreshSystemInfo();
  void refreshDebugLogStatus();
});

async function triggerReboot() {
  if (powerBusy.value) return;
  powerBusy.value = true;
  confirmReboot.value = false;
  try {
    const res = await apiPost<{ ok?: boolean; error?: string }>("/api/system/reboot");
    if (res.ok === false || res.error) {
      emit("notify", `重启失败：${res.error || "未知错误"}`);
      return;
    }
    emit("notify", "正在重启设备…");
  } catch (err) {
    emit("notify", err instanceof Error ? `重启失败：${err.message}` : "重启失败");
  } finally {
    powerBusy.value = false;
  }
}

async function triggerHalt() {
  if (powerBusy.value) return;
  powerBusy.value = true;
  confirmHalt.value = false;
  try {
    const res = await apiPost<{ ok?: boolean; note?: string; error?: string }>("/api/system/halt");
    if (res.ok === false || res.error) {
      emit("notify", `关机失败：${res.error || "未知错误"}`);
      return;
    }
    emit("notify", res.note || "已执行安全关机（systemctl halt），黑屏后请等待 10 秒再断电。");
  } catch (err) {
    emit("notify", err instanceof Error ? `关机失败：${err.message}` : "关机失败");
  } finally {
    powerBusy.value = false;
  }
}
</script>

<template>
  <div class="space-y-6 text-sm">
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">设备概览</h3>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div class="surface-group rounded-[22px] p-4">
          <p class="text-xs text-[var(--text-muted)]">局域网访问地址</p>
          <p class="mt-1 font-mono text-base font-medium text-[var(--accent-text)]">{{ lanUrl }}</p>
          <p class="mt-2 text-xs text-[var(--text-secondary)]">
            平台：{{ store.systemInfo?.platform || "Unknown" }} · 传感器：{{ store.systemInfo?.proximity_backend || "-" }}
          </p>
          <p class="mt-1 text-xs text-[var(--text-muted)]">
            接近值 {{ store.systemInfo?.proximity_raw ?? "待测" }} · 环境光 {{ store.systemInfo?.illuminance_raw ?? "待测" }} lx
          </p>
          <p v-if="store.systemInfo?.sensor_error" class="mt-1 text-xs font-medium text-[var(--signal-warning)]">
            {{ store.systemInfo.sensor_error }}
          </p>
        </div>

        <div class="surface-group rounded-[22px] p-4">
          <div class="flex items-center justify-between text-xs text-[var(--text-muted)]">
            <span class="flex items-center gap-1.5"><HardDrive :size="14" /> 本机存储占用</span>
            <span class="tabular-clock font-semibold text-[var(--text-primary)]">{{ storagePercent }}%</span>
          </div>
          <div class="mt-3 h-2 w-full overflow-hidden rounded-full bg-white/10">
            <div
              class="h-full rounded-full"
              :class="storagePercent > 80 ? 'bg-[var(--signal-danger)]' : 'bg-[var(--accent-fill)]'"
              :style="{ width: `${storagePercent}%` }"
            />
          </div>
          <p v-if="store.systemInfo?.storage" class="tabular-clock mt-2.5 text-xs text-[var(--text-secondary)]">
            已用 {{ (store.systemInfo.storage.used_mb / 1024).toFixed(1) }} GB / 共
            {{ (store.systemInfo.storage.total_mb / 1024).toFixed(1) }} GB（剩余
            {{ (store.systemInfo.storage.free_mb / 1024).toFixed(1) }} GB）
          </p>
        </div>
      </div>
    </section>

    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">存储保护与调试日志</h3>
      <div class="surface-group space-y-3 rounded-[22px] p-4">
        <div class="flex items-center justify-between gap-4">
          <div class="min-w-0">
            <p class="flex items-center gap-1.5 font-medium text-[var(--text-primary)]">
              <FileText :size="16" class="text-[var(--text-secondary)]" />
              <span>调试日志写入本地存储（eMMC）</span>
            </p>
            <p class="mt-1 text-xs text-[var(--text-muted)]">
              默认关闭以保护 8 GB eMMC 寿命（系统日志与缓存均驻留内存/tmpfs）。仅排查故障时临时开启，写入上限 4 MB 自动轮转。
            </p>
          </div>
          <AppleSwitch
            :model-value="debugLogEnabled"
            :disabled="debugLogBusy"
            aria-label="调试日志写入本地存储"
            @update:model-value="toggleDebugLog"
          />
        </div>

        <div class="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--separator)] pt-3 text-xs">
          <span class="truncate text-[var(--text-secondary)]">
            状态：{{ debugLogEnabled ? "正在记录" : "未写盘（纯内存模式）" }} · {{ debugLogSizeText }}
          </span>
          <button
            v-if="debugLogStatus?.exists"
            type="button"
            :disabled="debugLogBusy"
            @click="clearDebugLog"
            class="surface-field inline-flex h-9 items-center gap-1.5 rounded-full px-3.5 text-xs font-medium text-[var(--text-secondary)] active:scale-95 disabled:opacity-50"
          >
            <Trash2 :size="13" />
            <span>清空日志</span>
          </button>
        </div>
      </div>
    </section>

    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">电源操作</h3>
      <div class="surface-group space-y-4 rounded-[22px] p-4">
        <div class="flex flex-wrap gap-3">
          <button
            v-if="!confirmReboot"
            type="button"
            :disabled="powerBusy"
            @click="confirmReboot = true; confirmHalt = false"
            class="surface-field flex h-12 items-center gap-2 rounded-full px-5 font-medium text-[var(--text-primary)] active:scale-95 disabled:opacity-60"
          >
            <RotateCcw :size="17" />
            <span>重启设备</span>
          </button>

          <div v-else class="flex items-center gap-2">
            <button
              type="button"
              :disabled="powerBusy"
              @click="triggerReboot"
              class="h-12 rounded-full bg-[var(--accent-fill)] px-5 font-semibold text-white active:scale-95 disabled:opacity-60"
            >
              确认重启
            </button>
            <button
              type="button"
              @click="confirmReboot = false"
              class="surface-field h-12 rounded-full px-4 text-xs text-[var(--text-secondary)]"
            >
              取消
            </button>
          </div>

          <button
            v-if="!confirmHalt"
            type="button"
            :disabled="powerBusy"
            @click="confirmHalt = true; confirmReboot = false"
            class="flex h-12 items-center gap-2 rounded-full border border-[var(--signal-danger-border)] bg-[var(--signal-danger-bg)] px-5 font-medium text-[var(--signal-danger)] active:scale-95 disabled:opacity-60"
          >
            <Power :size="17" />
            <span>安全关机</span>
          </button>

          <div v-else class="flex items-center gap-2">
            <button
              type="button"
              :disabled="powerBusy"
              @click="triggerHalt"
              class="h-12 rounded-full bg-[#d9263e] px-5 font-semibold text-white active:scale-95 disabled:opacity-60"
            >
              确认安全关机
            </button>
            <button
              type="button"
              @click="confirmHalt = false"
              class="surface-field h-12 rounded-full px-4 text-xs text-[var(--text-secondary)]"
            >
              取消
            </button>
          </div>
        </div>
        <p class="text-xs text-[var(--text-muted)]">
          设备无物理电源键：执行安全关机后，等待屏幕完全熄灭满 10 秒再拔掉电源适配器。
        </p>
      </div>
    </section>
  </div>
</template>
