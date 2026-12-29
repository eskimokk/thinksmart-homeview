<script setup lang="ts">
import { computed, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { Bluetooth, Check, LoaderCircle, RefreshCw, Speaker } from "lucide-vue-next";
import { apiPost, requireOperationSuccess, type AudioSink, type OperationResult } from "../../api/client";
import { useAppStore } from "../../stores/app";

const props = withDefaults(
  defineProps<{
    tone?: "dark" | "theme";
    placement?: "bottom-right" | "top-right";
    compact?: boolean;
  }>(),
  {
    tone: "theme",
    placement: "bottom-right",
    compact: false,
  },
);

const emit = defineEmits<{
  openSettings: [];
}>();

const store = useAppStore();

const open = ref(false);
const sinks = computed<AudioSink[]>({
  get: () => store.audioSinks,
  set: (next) => {
    store.audioSinks = next;
  },
});
const loading = ref(false);
const switchingSinkId = ref("");
const errorMsg = ref("");
let refreshGen = 0;
let unmounted = false;

const activeSink = computed(() => sinks.value.find((s) => s.is_default) ?? null);

const isBluetoothOutput = computed(() => {
  if (activeSink.value) return activeSink.value.is_bluetooth;
  return store.config.music.audio_device.includes("bluez_output");
});

const activeSinkLabel = computed(() => {
  if (activeSink.value) {
    return activeSink.value.is_bluetooth ? activeSink.value.description : "本机扬声器";
  }
  return store.config.music.audio_device.includes("bluez_output") ? "蓝牙音箱" : "本机扬声器";
});

async function refreshSinks(errorPrefix = ""): Promise<"ok" | "superseded" | "error"> {
  const gen = ++refreshGen;
  loading.value = true;
  if (!errorPrefix) errorMsg.value = "";
  try {
    await store.refreshAudioSinks();
    if (unmounted || gen !== refreshGen) return "superseded";
    errorMsg.value = "";
    return "ok";
  } catch (err) {
    if (unmounted || gen !== refreshGen) return "superseded";
    const msg = err instanceof Error ? err.message : "获取音频设备失败";
    errorMsg.value = errorPrefix ? `${errorPrefix}：${msg}` : msg;
    return "error";
  } finally {
    if (!unmounted && gen === refreshGen) {
      loading.value = false;
    }
  }
}

async function toggleOpen() {
  open.value = !open.value;
  if (open.value) {
    await refreshSinks();
  }
}

async function pickSink(sink: AudioSink) {
  if (switchingSinkId.value) return;
  switchingSinkId.value = sink.id;
  errorMsg.value = "";
  try {
    const res = await apiPost<OperationResult>("/api/system/audio/output", {
      sink_id: sink.id,
      sink_name: sink.name,
      mpv_device: sink.mpv_device,
    });
    requireOperationSuccess(res, "音频输出切换失败");
    if (unmounted) return;
    // Invalidate any pre-switch GETs and immediately reflect authoritative switched device
    refreshGen += 1;
    sinks.value = sinks.value.map((item) => ({
      ...item,
      is_default: item.id === sink.id,
    }));
    const refreshStatus = await refreshSinks("已切换输出，但刷新列表失败");
    if (!unmounted && refreshStatus !== "error") {
      open.value = false;
    }
  } catch (err) {
    if (!unmounted) {
      errorMsg.value = err instanceof Error ? err.message : "音频输出切换失败";
    }
  } finally {
    if (!unmounted) {
      switchingSinkId.value = "";
    }
  }
}

function goAudioSettings() {
  open.value = false;
  emit("openSettings");
  store.settingsSection = "audio";
  store.activeTab = "settings";
  store.vinylPlayerOpen = false;
}

// Refresh active sink automatically when backend falls back after Bluetooth disconnect or WS reconnects
watch(
  () => store.config.music.audio_device,
  () => {
    void refreshSinks();
  },
);

watch(
  () => store.wsConnected,
  (connected) => {
    if (connected) void refreshSinks();
  },
);

watch(
  () => store.screenOn,
  (on) => {
    if (!on) open.value = false;
  },
);

watch(
  () => store.vinylPlayerOpen,
  (modalOpen) => {
    if (props.tone === "theme" && modalOpen) {
      open.value = false;
    } else if (props.tone === "dark" && modalOpen) {
      void refreshSinks();
    } else if (props.tone === "dark" && !modalOpen) {
      open.value = false;
    }
  },
);

onMounted(() => {
  void refreshSinks();
});

onDeactivated(() => {
  open.value = false;
});

onUnmounted(() => {
  unmounted = true;
  refreshGen += 1;
});
</script>

<template>
  <div class="relative shrink-0" @click.stop>
    <button
      type="button"
      @click="toggleOpen"
      :aria-expanded="open"
      :title="`音频输出：${activeSinkLabel}`"
      class="flex items-center justify-center transition-colors active:scale-95"
      :class="[
        compact
          ? 'h-10 w-10 rounded-xl'
          : 'h-10 gap-2 rounded-full px-3 text-xs font-medium sm:px-3.5',
        tone === 'dark'
          ? 'bg-white/12 text-white/95 hover:bg-white/20'
          : open || isBluetoothOutput
            ? 'bg-[var(--accent-soft)] text-[var(--accent-text)]'
            : 'text-[var(--text-secondary)] hover:bg-white/10 hover:text-[var(--text-primary)]',
      ]"
    >
      <Bluetooth
        v-if="isBluetoothOutput"
        :size="compact ? 18 : 15"
        :class="tone === 'dark' ? 'text-sky-300' : 'text-[var(--accent-text)]'"
      />
      <Speaker
        v-else
        :size="compact ? 18 : 15"
        :class="tone === 'dark' ? 'text-white/85' : ''"
      />
      <span v-if="!compact" class="max-w-[116px] truncate sm:max-w-[150px]">{{ activeSinkLabel }}</span>
    </button>

    <div v-if="open" data-ghost-click-guard class="fixed inset-0 z-30" @click="open = false" />

    <div
      v-if="open"
      class="absolute right-0 z-40 w-[min(272px,calc(100vw-24px))] rounded-2xl p-2 text-left"
      :class="[
        placement === 'top-right' ? 'bottom-12' : 'top-12',
        tone === 'dark'
          ? 'border border-white/18 bg-[#18181ef2] text-white shadow-[0_18px_40px_rgba(0,0,0,0.58)]'
          : 'surface-chrome text-[var(--text-primary)]',
      ]"
      @click.stop
    >
      <div class="flex items-center justify-between px-2.5 py-1.5">
        <p
          class="text-[12px] font-medium"
          :class="tone === 'dark' ? 'text-white/65' : 'text-[var(--text-muted)]'"
        >
          切换音频输出
        </p>
        <button
          type="button"
          aria-label="刷新音频设备"
          :disabled="loading"
          @click="refreshSinks()"
          class="flex h-7 w-7 items-center justify-center rounded-lg transition-colors disabled:opacity-50"
          :class="tone === 'dark' ? 'text-white/70 hover:bg-white/10 hover:text-white' : 'text-[var(--text-muted)] hover:bg-white/10 hover:text-[var(--text-primary)]'"
        >
          <RefreshCw :size="13" :class="loading ? 'animate-spin' : ''" />
        </button>
      </div>

      <div
        v-if="errorMsg"
        class="mx-1.5 mb-1.5 rounded-xl px-2.5 py-2 text-xs"
        :class="
          tone === 'dark'
            ? 'border border-amber-300/35 bg-amber-500/20 text-amber-100'
            : 'border border-[var(--signal-warning-border)] bg-[var(--signal-warning-bg)] text-[var(--signal-warning)]'
        "
      >
        {{ errorMsg }}
      </div>

      <div
        v-if="loading && !sinks.length"
        class="flex items-center justify-center gap-2 py-4 text-xs"
        :class="tone === 'dark' ? 'text-white/70' : 'text-[var(--text-secondary)]'"
      >
        <LoaderCircle :size="15" class="animate-spin" />
        <span>加载输出设备…</span>
      </div>

      <div v-else-if="sinks.length" class="space-y-1">
        <button
          v-for="sink in sinks"
          :key="sink.id"
          type="button"
          :disabled="Boolean(switchingSinkId)"
          @click="pickSink(sink)"
          class="flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2.5 text-xs transition-colors disabled:opacity-60"
          :class="
            tone === 'dark'
              ? sink.is_default
                ? 'bg-white/16 font-semibold text-white'
                : 'text-white/85 hover:bg-white/10'
              : sink.is_default
                ? 'bg-[var(--accent-soft)] font-semibold text-[var(--accent-text)]'
                : 'text-[var(--text-primary)] hover:bg-white/10'
          "
        >
          <span class="flex min-w-0 items-center gap-2">
            <Bluetooth
              v-if="sink.is_bluetooth"
              :size="14"
              class="shrink-0"
              :class="tone === 'dark' ? 'text-sky-300' : 'text-[var(--accent-text)]'"
            />
            <Speaker
              v-else
              :size="14"
              class="shrink-0"
              :class="tone === 'dark' ? 'text-white/75' : 'text-[var(--text-secondary)]'"
            />
            <span class="truncate">{{ sink.description }}</span>
          </span>
          <LoaderCircle v-if="switchingSinkId === sink.id" :size="14" class="shrink-0 animate-spin" />
          <Check
            v-else-if="sink.is_default"
            :size="14"
            class="shrink-0"
            :class="tone === 'dark' ? 'text-[#ff6b76]' : 'text-[var(--accent-text)]'"
          />
        </button>
      </div>

      <p
        v-else-if="!errorMsg"
        class="px-2.5 py-3 text-center text-xs"
        :class="tone === 'dark' ? 'text-white/60' : 'text-[var(--text-muted)]'"
      >
        暂无可切换的音频输出设备
      </p>

      <button
        type="button"
        @click="goAudioSettings"
        class="mt-1.5 flex w-full items-center justify-center rounded-xl border-t pt-2 pb-1 text-xs transition-colors"
        :class="
          tone === 'dark'
            ? 'border-white/12 text-white/75 hover:text-white'
            : 'border-[var(--separator)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
        "
      >
        更多声音与蓝牙设置…
      </button>
    </div>
  </div>
</template>
