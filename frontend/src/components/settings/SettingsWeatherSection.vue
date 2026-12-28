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
    <section class="space-y-2.5">
      <div class="px-1">
        <h3 class="text-xs font-semibold tracking-wide text-[var(--text-muted)]">常用城市（点击即刻切换）</h3>
      </div>
      <div class="surface-group flex flex-wrap gap-2 rounded-[22px] p-4">
        <button
          v-for="p in cityPresets"
          :key="p.city"
          type="button"
          @click="applyCityPreset(p)"
          class="h-10 rounded-full px-4 text-xs font-medium transition-colors active:scale-95"
          :class="
            draft.weather.city === p.city
              ? 'bg-[var(--accent-fill)] font-semibold text-white'
              : 'surface-field text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          "
        >
          {{ p.city }}
        </button>
      </div>
    </section>

    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">自定义城市与坐标</h3>
      <div class="surface-group grid grid-cols-1 gap-3 rounded-[22px] p-4 sm:grid-cols-3">
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">城市显示名</span>
          <input v-model="draft.weather.city" class="surface-field h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none" />
        </label>
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">纬度</span>
          <input
            v-model.number="draft.weather.latitude"
            type="number"
            step="0.0001"
            class="surface-field h-11 w-full rounded-xl px-3.5 font-mono text-sm text-[var(--text-primary)] outline-none"
          />
        </label>
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">经度</span>
          <input
            v-model.number="draft.weather.longitude"
            type="number"
            step="0.0001"
            class="surface-field h-11 w-full rounded-xl px-3.5 font-mono text-sm text-[var(--text-primary)] outline-none"
          />
        </label>
      </div>
    </section>

    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">当前实况</h3>
      <div class="surface-group flex items-center justify-between gap-3 rounded-[22px] px-4 py-3.5">
        <div>
          <p class="text-sm font-medium text-[var(--text-primary)]">
            {{ store.weather?.city || draft.weather.city }} ·
            {{ store.weather?.condition || "暂未获取" }} ·
            {{ store.weather?.temp != null ? `${store.weather.temp}°C` : "--" }}
            <span v-if="store.weather?.humidity != null" class="text-xs font-normal text-[var(--text-secondary)]">
              （湿度 {{ store.weather.humidity }}%）
            </span>
          </p>
          <p v-if="store.weather?.tomorrow" class="mt-0.5 text-xs text-[var(--text-muted)]">
            明日：{{ store.weather.tomorrow.condition }}
            {{ store.weather.tomorrow.temp_min }}° / {{ store.weather.tomorrow.temp_max }}°
          </p>
        </div>
        <button
          type="button"
          :disabled="refreshing"
          @click="handleRefreshWeather"
          class="surface-field flex h-10 shrink-0 items-center gap-1.5 rounded-full px-4 text-xs text-[var(--text-secondary)] active:scale-95 disabled:opacity-60"
        >
          <RefreshCw :size="15" :class="refreshing ? 'animate-spin' : ''" />
          <span>{{ refreshing ? "刷新中…" : "立即刷新" }}</span>
        </button>
      </div>
    </section>
  </div>
</template>
