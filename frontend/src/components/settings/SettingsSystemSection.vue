<script setup lang="ts">
import { computed, onDeactivated, ref } from "vue";
import { HardDrive, Power, RotateCcw } from "lucide-vue-next";
import { apiPost } from "../../api/client";
import { useAppStore } from "../../stores/app";

defineProps<{ lanUrl: string }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();
const confirmHalt = ref(false);
onDeactivated(() => { confirmHalt.value = false; });

const storagePercent = computed(() => {
  const s = store.systemInfo?.storage;
  if (!s || !s.total_mb) return 0;
  return Math.round((s.used_mb / s.total_mb) * 100);
});

async function triggerReboot() {
  await apiPost("/api/system/reboot");
  emit("notify", "正在重启设备…");
}

async function triggerHalt() {
  confirmHalt.value = false;
  const res = await apiPost<{ note?: string }>("/api/system/halt");
  emit("notify", res.note || "已执行安全关机（systemctl halt），黑屏后请等待 10 秒再断电。");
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
</template>
