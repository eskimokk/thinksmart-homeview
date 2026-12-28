<script setup lang="ts">
import { onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { Bluetooth, RefreshCw, Speaker, Volume2 } from "lucide-vue-next";
import { apiGet, apiPost, requireOperationSuccess, type OperationResult, type AudioSink, type BluetoothDevice } from "../../api/client";
import { useAppStore } from "../../stores/app";

const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();

const volume = ref(store.systemInfo?.volume ?? 60);
const draggingVolume = ref(false);
let volumeThrottleTimer: number | null = null;
const btDevices = ref<BluetoothDevice[]>([]);
const btScanning = ref(false);
const btBusyMac = ref("");
const sinkBusyId = ref("");
const audioSinks = ref<AudioSink[]>([]);

async function applyVolume(target = volume.value) {
  if (volumeThrottleTimer !== null) {
    window.clearTimeout(volumeThrottleTimer);
    volumeThrottleTimer = null;
  }
  try {
    const res = await apiPost<OperationResult & { volume: number }>("/api/system/volume", { percent: target });
    if (!draggingVolume.value) volume.value = res.volume;
    requireOperationSuccess(res, "音量调整失败");
  } catch (err) {
    await store.refreshSystemInfo();
    if (!draggingVolume.value) volume.value = store.systemInfo?.volume ?? volume.value;
    emit("notify", err instanceof Error ? err.message : "音量调整失败");
  }
}

function previewVolume() {
  draggingVolume.value = true;
  if (volumeThrottleTimer !== null) return;
  volumeThrottleTimer = window.setTimeout(() => {
    volumeThrottleTimer = null;
    void applyVolume(volume.value);
  }, 120);
}

function commitVolume() {
  draggingVolume.value = false;
  void applyVolume(volume.value);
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
  emit("notify", "正在扫描附近蓝牙音箱（约 5 秒）…");
  try {
    const res = await apiPost<{ devices: BluetoothDevice[] }>("/api/system/bluetooth/scan");
    btDevices.value = res.devices || [];
    emit("notify", `扫描完成，发现 ${btDevices.value.length} 个设备`);
  } catch {
    emit("notify", "蓝牙扫描失败");
  } finally {
    btScanning.value = false;
  }
}

async function toggleBluetoothDevice(dev: BluetoothDevice) {
  if (btBusyMac.value) return;
  btBusyMac.value = dev.mac;
  try {
    if (dev.connected) {
      const res = await apiPost<OperationResult>("/api/system/bluetooth/disconnect", { mac: dev.mac });
      requireOperationSuccess(res, "蓝牙断开失败");
      emit("notify", `已断开 ${dev.name}`);
    } else {
      const res = await apiPost<OperationResult>("/api/system/bluetooth/connect", { mac: dev.mac });
      requireOperationSuccess(res, "蓝牙连接失败");
      emit("notify", `已连接 ${dev.name} 并切换音频输出`);
    }
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "蓝牙操作失败");
  } finally {
    await refreshBluetoothAndAudio();
    btBusyMac.value = "";
  }
}

async function selectAudioSink(sink: AudioSink) {
  if (sinkBusyId.value) return;
  sinkBusyId.value = sink.id;
  try {
    const res = await apiPost<OperationResult>("/api/system/audio/output", {
      sink_id: sink.id,
      sink_name: sink.name,
      mpv_device: sink.mpv_device,
    });
    requireOperationSuccess(res, "音频输出切换失败");
    emit("notify", `音频输出已切换至：${sink.description}`);
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "音频输出切换失败");
  } finally {
    await refreshBluetoothAndAudio();
    sinkBusyId.value = "";
  }
}

function refreshAudioPanel() {
  if (!draggingVolume.value && store.systemInfo?.volume != null) volume.value = store.systemInfo.volume;
  void refreshBluetoothAndAudio();
}
let needsRefresh = false;
onMounted(refreshAudioPanel);
onDeactivated(() => {
  needsRefresh = true;
  draggingVolume.value = false;
});
onUnmounted(() => {
  if (volumeThrottleTimer !== null) {
    window.clearTimeout(volumeThrottleTimer);
    volumeThrottleTimer = null;
  }
});
onActivated(() => {
  if (needsRefresh) refreshAudioPanel();
  needsRefresh = false;
});
watch(() => store.systemInfo?.volume, (value) => {
  if (!draggingVolume.value && value != null) volume.value = value;
});
</script>

<template>
  <div class="space-y-6">
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">主音量</h3>
      <div class="surface-group rounded-[22px] px-4 py-3.5">
        <div class="flex items-center justify-between text-sm">
          <span class="flex items-center gap-2 font-medium text-[var(--text-primary)]">
            <Volume2 :size="17" class="text-[var(--accent-text)]" /> 扬声器音量
          </span>
          <span class="tabular-clock font-semibold text-[var(--text-primary)]">{{ volume }}%</span>
        </div>
        <input
          v-model.number="volume"
          type="range"
          min="0"
          max="100"
          @pointerdown="draggingVolume = true"
          @input="previewVolume"
          @change="commitVolume"
          @pointercancel="draggingVolume = false"
          class="mt-2 h-8 w-full cursor-pointer accent-[var(--accent-fill)]"
        />
      </div>
    </section>

    <section class="space-y-2.5">
      <div class="px-1">
        <h3 class="flex items-center gap-1.5 text-xs font-semibold tracking-wide text-[var(--text-muted)]">
          <Speaker :size="14" class="text-[var(--accent-text)]" /> 音频输出设备
        </h3>
        <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
          切换本机扬声器或已连接的蓝牙音箱，音乐会自动切流。
        </p>
      </div>

      <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <button
          v-for="sink in audioSinks"
          :key="sink.id"
          type="button"
          :disabled="Boolean(sinkBusyId)"
          @click="selectAudioSink(sink)"
          class="flex min-h-[58px] w-full items-center justify-between px-4 py-3 text-left text-sm transition-colors hover:bg-white/5 disabled:opacity-60"
          :class="sink.is_default ? 'bg-[var(--accent-soft)]' : ''"
        >
          <div class="min-w-0 pr-2">
            <p class="truncate font-medium text-[var(--text-primary)]">{{ sink.description }}</p>
            <p class="truncate text-xs text-[var(--text-muted)]">
              {{ sink.is_bluetooth ? "蓝牙 A2DP 无线输出" : "本机内置扬声器" }}
            </p>
          </div>
          <span v-if="sinkBusyId === sink.id" class="shrink-0 text-xs text-[var(--text-muted)]">切换中…</span>
          <span v-else-if="sink.is_default" class="shrink-0 text-xs font-semibold text-[var(--accent-text)]">当前使用</span>
        </button>
      </div>
    </section>

    <section class="space-y-2.5">
      <div class="flex items-center justify-between px-1">
        <div>
          <h3 class="flex items-center gap-1.5 text-xs font-semibold tracking-wide text-[var(--text-muted)]">
            <Bluetooth :size="14" class="text-[var(--accent-text)]" /> 蓝牙音箱配对与连接
          </h3>
          <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
            连接后自动切换输出；断开后自动回落本机扬声器。
          </p>
        </div>
        <button
          type="button"
          :disabled="btScanning"
          @click="scanBluetooth"
          class="surface-group flex h-10 items-center gap-1.5 rounded-full px-3.5 text-xs text-[var(--text-secondary)] disabled:opacity-60"
        >
          <RefreshCw :size="14" :class="btScanning ? 'animate-spin' : ''" />
          <span>{{ btScanning ? "扫描中…" : "扫描蓝牙" }}</span>
        </button>
      </div>

      <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <div
          v-for="dev in btDevices"
          :key="dev.mac"
          class="flex min-h-[58px] items-center justify-between gap-3 px-4 py-3 text-sm"
          :class="dev.connected ? 'bg-[var(--accent-soft)]' : ''"
        >
          <div class="min-w-0">
            <p class="truncate font-medium text-[var(--text-primary)]">{{ dev.name }}</p>
            <p class="truncate font-mono text-xs text-[var(--text-muted)]">
              {{ dev.mac }} · {{ dev.connected ? "已连接" : dev.paired ? "已配对" : "未配对" }}
            </p>
          </div>
          <button
            type="button"
            :disabled="Boolean(btBusyMac)"
            @click="toggleBluetoothDevice(dev)"
            class="h-10 shrink-0 rounded-full px-4 text-xs font-semibold transition-colors active:scale-95 disabled:opacity-55"
            :class="dev.connected ? 'surface-field text-[var(--text-secondary)]' : 'bg-[var(--accent-fill)] text-white'"
          >
            {{ btBusyMac === dev.mac ? "处理中…" : dev.connected ? "断开" : "连接" }}
          </button>
        </div>
        <div v-if="!btDevices.length" class="px-4 py-5 text-xs text-[var(--text-muted)]">
          暂无蓝牙设备，点击右上角「扫描蓝牙」发现附近音箱。
        </div>
      </div>
    </section>
  </div>
</template>
