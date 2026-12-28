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
    <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
      <div class="glass-card rounded-2xl p-4">
        <p class="text-xs text-[var(--text-muted)]">局域网访问地址</p>
        <p class="mt-1 font-mono text-base text-[var(--accent)]">{{ lanUrl }}</p>
        <p class="mt-2 text-xs text-[var(--text-muted)]">
          平台：{{ store.systemInfo?.platform || "Unknown" }} · 传感器：{{ store.systemInfo?.proximity_backend || "-" }}
        </p>
        <p class="mt-2 text-xs text-[var(--text-secondary)]">
          接近值 {{ store.systemInfo?.proximity_raw ?? "待测" }} · 环境光 {{ store.systemInfo?.illuminance_raw ?? "待测" }} lx
        </p>
        <p v-if="store.systemInfo?.sensor_error" class="mt-1 text-xs text-amber-400">
          {{ store.systemInfo.sensor_error }}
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
          v-if="!confirmReboot"
          type="button"
          :disabled="powerBusy"
          @click="confirmReboot = true; confirmHalt = false"
          class="glass-card flex h-12 items-center gap-2 rounded-2xl px-5 font-medium text-[var(--text-primary)] active:scale-95 disabled:opacity-60"
        >
          <RotateCcw :size="18" />
          <span>重启设备</span>
        </button>

        <div v-else class="flex items-center gap-2">
          <button
            type="button"
            :disabled="powerBusy"
            @click="triggerReboot"
            class="h-12 rounded-2xl bg-[var(--accent)] px-5 font-semibold text-white active:scale-95 disabled:opacity-60"
          >
            确认重启
          </button>
          <button
            type="button"
            @click="confirmReboot = false"
            class="glass-card h-12 rounded-2xl px-4 text-xs"
          >
            取消
          </button>
        </div>

        <button
          v-if="!confirmHalt"
          type="button"
          :disabled="powerBusy"
          @click="confirmHalt = true; confirmReboot = false"
          class="flex h-12 items-center gap-2 rounded-2xl bg-rose-500/20 px-5 font-medium text-rose-300 active:scale-95 disabled:opacity-60"
        >
          <Power :size="18" />
          <span>安全关机 (systemctl halt)</span>
        </button>

        <div v-else class="flex items-center gap-2">
          <button
            type="button"
            :disabled="powerBusy"
            @click="triggerHalt"
            class="h-12 rounded-2xl bg-rose-500 px-5 font-semibold text-white active:scale-95 disabled:opacity-60"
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
</template>
