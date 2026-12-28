<script setup lang="ts">
import { computed, onDeactivated, ref } from "vue";
import { HardDrive, Power, RotateCcw } from "lucide-vue-next";
import { apiPost } from "../../api/client";
import { useAppStore } from "../../stores/app";

defineProps<{ lanUrl: string }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();
const confirmHalt = ref(false);
const confirmReboot = ref(false);
const powerBusy = ref(false);
onDeactivated(() => {
  confirmHalt.value = false;
  confirmReboot.value = false;
});

const storagePercent = computed(() => {
  const s = store.systemInfo?.storage;
  if (!s || !s.total_mb) return 0;
  return Math.round((s.used_mb / s.total_mb) * 100);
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
