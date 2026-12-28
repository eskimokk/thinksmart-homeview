<script setup lang="ts">
import { ref } from "vue";
import { RefreshCw } from "lucide-vue-next";
import type { AppConfig } from "../../api/client";
import { useAppStore } from "../../stores/app";

const props = defineProps<{ draft: AppConfig }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();
const refreshing = ref(false);

const cityPresets = [
  { city: "上海", lat: 31.2304, lon: 121.4737 },
  { city: "北京", lat: 39.9042, lon: 116.4074 },
  { city: "深圳", lat: 22.5431, lon: 114.0579 },
  { city: "杭州", lat: 30.2741, lon: 120.1551 },
  { city: "成都", lat: 30.5728, lon: 104.0668 },
  { city: "台北", lat: 25.033, lon: 121.5654 },
];

async function applyCityPreset(p: { city: string; lat: number; lon: number }) {
  const prevWeather = { ...props.draft.weather };
  const nextWeather = { city: p.city, latitude: p.lat, longitude: p.lon };
  props.draft.weather = { ...nextWeather };
  emit("notify", `正在获取 ${p.city} 实时天气…`);
  try {
    await store.patchConfig({ weather: nextWeather });
    emit("notify", `天气城市已切换为：${p.city}`);
  } catch (err) {
    props.draft.weather = prevWeather;
    emit("notify", err instanceof Error ? `切换失败：${err.message}` : "切换失败");
  }
}

async function handleRefreshWeather() {
  if (refreshing.value) return;
  refreshing.value = true;
  try {
    await store.refreshWeather();
    emit("notify", store.weather?.error ? `刷新失败：${store.weather.error}` : "天气数据已更新");
  } finally {
    refreshing.value = false;
  }
}
</script>

<template>
  <div class="space-y-6 text-sm">
    <div>
      <h3 class="font-semibold text-[var(--text-primary)]">Open-Meteo 实时天气（免 API Key）</h3>
      <p class="mt-1 text-xs text-[var(--text-muted)]">选择常用城市快捷填充，或手动填写任意经纬度后保存。</p>
      <div class="mt-3 flex flex-wrap gap-2">
        <button
          v-for="p in cityPresets"
          :key="p.city"
          type="button"
          @click="applyCityPreset(p)"
          class="glass-card rounded-xl px-4 py-2.5 text-xs font-medium transition-colors"
          :class="draft.weather.city === p.city ? 'border-[var(--accent)] text-[var(--accent)]' : 'text-[var(--text-secondary)]'"
        >
          {{ p.city }}
        </button>
      </div>
    </div>

    <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
      <label class="space-y-1">
        <span class="text-xs text-[var(--text-secondary)]">城市显示名</span>
        <input v-model="draft.weather.city" class="glass-card h-12 w-full rounded-xl px-3.5 outline-none" />
      </label>
      <label class="space-y-1">
        <span class="text-xs text-[var(--text-secondary)]">纬度 (Latitude)</span>
        <input
          v-model.number="draft.weather.latitude"
          type="number"
          step="0.0001"
          class="glass-card h-12 w-full rounded-xl px-3.5 outline-none"
        />
      </label>
      <label class="space-y-1">
        <span class="text-xs text-[var(--text-secondary)]">经度 (Longitude)</span>
        <input
          v-model.number="draft.weather.longitude"
          type="number"
          step="0.0001"
          class="glass-card h-12 w-full rounded-xl px-3.5 outline-none"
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
        :disabled="refreshing"
        @click="handleRefreshWeather"
        class="glass-card flex h-11 items-center gap-1.5 rounded-xl px-3.5 text-xs text-[var(--text-secondary)] active:scale-95 disabled:opacity-60"
      >
        <RefreshCw :size="16" :class="refreshing ? 'animate-spin' : ''" />
        <span>{{ refreshing ? "刷新中…" : "立即刷新" }}</span>
      </button>
    </div>
  </div>
</template>
