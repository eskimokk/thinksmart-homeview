<script setup lang="ts">
import { computed, nextTick, onActivated, ref, watch } from "vue";
import { CloudSun, Cpu, Disc3, Home, Image, Mic, Palette, Save, Volume2, Wifi } from "lucide-vue-next";
import { clonePlain, getLanPin, setLanPin, type AppConfig, type DeepPartial } from "../api/client";
import SettingsAppearanceSection from "../components/settings/SettingsAppearanceSection.vue";
import SettingsAudioSection from "../components/settings/SettingsAudioSection.vue";
import SettingsHaSection from "../components/settings/SettingsHaSection.vue";
import SettingsNeteaseSection from "../components/settings/SettingsNeteaseSection.vue";
import SettingsNetworkSection from "../components/settings/SettingsNetworkSection.vue";
import SettingsStandbySection from "../components/settings/SettingsStandbySection.vue";
import SettingsSystemSection from "../components/settings/SettingsSystemSection.vue";
import SettingsVoiceSection from "../components/settings/SettingsVoiceSection.vue";
import SettingsWeatherSection from "../components/settings/SettingsWeatherSection.vue";
import { useAppStore, type SettingsSectionKey } from "../stores/app";

const store = useAppStore();

const menuItems: Array<{ key: SettingsSectionKey; label: string; icon: typeof Palette }> = [
  { key: "appearance", label: "外观与显示", icon: Palette },
  { key: "standby", label: "待机与相框", icon: Image },
  { key: "network", label: "网络", icon: Wifi },
  { key: "audio", label: "声音与蓝牙", icon: Volume2 },
  { key: "netease", label: "网易云音乐", icon: Disc3 },
  { key: "weather", label: "天气", icon: CloudSun },
  { key: "home_assistant", label: "Home Assistant", icon: Home },
  { key: "voice", label: "语音与大模型", icon: Mic },
  { key: "system", label: "系统与电源", icon: Cpu },
];

const CONFIG_KEYS: Array<keyof AppConfig> = [
  "server",
  "ui",
  "weather",
  "screen",
  "home_assistant",
  "music",
  "voice",
];

const draft = ref<AppConfig>(clonePlain(store.config));
const baseline = ref<AppConfig>(clonePlain(store.config));
const haEntitiesText = ref(store.config.home_assistant.entities.join(", "));
const clientPin = ref(getLanPin());
const saving = ref(false);
const notice = ref("");
const panelScroll = ref<HTMLElement | null>(null);
const sectionScroll = new Map<SettingsSectionKey, number>();
let restoringScroll = false;

function rememberScroll() {
  if (!restoringScroll && store.activeTab === "settings" && panelScroll.value) {
    sectionScroll.set(store.settingsSection, panelScroll.value.scrollTop);
  }
}

async function restoreScroll() {
  const section = store.settingsSection;
  restoringScroll = true;
  await nextTick();
  try {
    if (store.activeTab === "settings" && store.settingsSection === section && panelScroll.value) {
      panelScroll.value.scrollTop = sectionScroll.get(section) ?? 0;
    }
  } finally {
    restoringScroll = false;
  }
}

watch(() => store.settingsSection, restoreScroll);
watch(() => store.screenOn, (on) => {
  if (on && store.activeTab === "settings") void restoreScroll();
});

// Sync live backend/WebSocket config changes field-by-field without clobbering dirty user edits
watch(
  () => store.config,
  (nextCfg) => {
    for (const secKey of CONFIG_KEYS) {
      const draftSec = draft.value[secKey] as unknown as Record<string, unknown>;
      const baseSec = baseline.value[secKey] as unknown as Record<string, unknown>;
      const nextSec = nextCfg[secKey] as unknown as Record<string, unknown>;
      for (const field of Object.keys(nextSec)) {
        if (JSON.stringify(draftSec[field]) === JSON.stringify(baseSec[field])) {
          draftSec[field] = clonePlain(nextSec[field]);
          if (secKey === "home_assistant" && field === "entities") {
            haEntitiesText.value = nextCfg.home_assistant.entities.join(", ");
          }
        }
      }
    }
    baseline.value = clonePlain(nextCfg);
  },
  { deep: true },
);

const lanUrl = computed(() => {
  const ip = store.systemInfo?.ip || "127.0.0.1";
  const port = store.systemInfo?.port || 8765;
  return `http://${ip}:${port}`;
});

function buildFieldLevelDiff(): { diff: DeepPartial<AppConfig>; hasChanges: boolean } {
  const diff: Record<string, Record<string, unknown>> = {};
  let hasChanges = false;
  for (const secKey of CONFIG_KEYS) {
    const draftSec = draft.value[secKey] as unknown as Record<string, unknown>;
    const baseSec = baseline.value[secKey] as unknown as Record<string, unknown>;
    for (const field of Object.keys(draftSec)) {
      if (JSON.stringify(draftSec[field]) !== JSON.stringify(baseSec[field])) {
        if (!diff[secKey]) diff[secKey] = {};
        diff[secKey][field] = clonePlain(draftSec[field]);
        hasChanges = true;
      }
    }
  }
  return { diff: diff as DeepPartial<AppConfig>, hasChanges };
}

async function saveDirtySections() {
  saving.value = true;
  notice.value = "";
  try {
    const prevPin = getLanPin();
    const nextPin = clientPin.value.trim();
    const pinChanged = nextPin !== prevPin;
    setLanPin(nextPin);

    const parsedEntities = haEntitiesText.value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (JSON.stringify(parsedEntities) !== JSON.stringify(baseline.value.home_assistant.entities)) {
      draft.value.home_assistant.entities = parsedEntities;
    }

    // Compute field-level diff against baseline BEFORE refreshing so untouched masked "" secrets are never patched
    const { diff, hasChanges } = buildFieldLevelDiff();

    if (pinChanged) {
      store.reconnectWebSocket();
    }

    if (hasChanges) {
      await store.patchConfig(diff);
      baseline.value = clonePlain(store.config);
    } else if (pinChanged) {
      // Hydrate unmasked server secrets immediately after unlocking LAN PIN
      await store.refreshConfig();
    }
    notice.value = "配置已保存并实时同步";
  } catch (err) {
    notice.value = err instanceof Error ? `保存失败：${err.message}` : "保存失败";
  } finally {
    saving.value = false;
  }
}

onActivated(() => {
  void restoreScroll();
  void store.refreshSystemInfo();
});
</script>

<template>
  <section class="flex h-full w-full flex-col overflow-hidden p-6 md:p-8">
    <header class="mb-5 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-2xl font-semibold text-[var(--text-primary)]">系统设置</h2>
        <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
          手机局域网配置地址：<span class="font-mono text-[var(--accent)]">{{ lanUrl }}</span>
        </p>
      </div>

      <div class="flex items-center gap-3">
        <span v-if="notice" class="text-xs text-[var(--accent)]">{{ notice }}</span>
        <button
          type="button"
          :disabled="saving"
          @click="saveDirtySections"
          class="flex h-12 items-center gap-2 rounded-2xl bg-[var(--accent)] px-6 text-sm font-semibold text-white active:scale-95 disabled:opacity-60"
        >
          <Save :size="18" />
          <span>{{ saving ? "保存中…" : "保存配置" }}</span>
        </button>
      </div>
    </header>

    <div class="grid min-h-0 flex-1 grid-cols-1 gap-5 md:grid-cols-[260px_1fr]">
      <nav class="flex gap-2.5 overflow-x-auto md:flex-col md:overflow-y-auto md:pr-1">
        <button
          v-for="item in menuItems"
          :key="item.key"
          type="button"
          @click="store.settingsSection = item.key"
          class="flex h-[60px] shrink-0 items-center gap-3.5 rounded-2xl px-4 text-sm font-medium transition-colors"
          :class="
            store.settingsSection === item.key
              ? 'glass-card-strong text-[var(--accent)]'
              : 'glass-card text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          "
        >
          <component :is="item.icon" :size="20" />
          <span class="truncate">{{ item.label }}</span>
        </button>
      </nav>

      <div ref="panelScroll" class="glass-card min-h-0 overflow-y-auto rounded-3xl p-6" @scroll.passive="rememberScroll">
        <KeepAlive :max="9">
          <SettingsAppearanceSection
            v-if="store.settingsSection === 'appearance'"
            :draft="draft"
            @notify="notice = $event"
          />
          <SettingsStandbySection
            v-else-if="store.settingsSection === 'standby'"
            :draft="draft"
            @notify="notice = $event"
          />
          <SettingsNetworkSection
            v-else-if="store.settingsSection === 'network'"
            v-model:client-pin="clientPin"
            :draft="draft"
            :lan-url="lanUrl"
            @notify="notice = $event"
          />
          <SettingsAudioSection
            v-else-if="store.settingsSection === 'audio'"
            @notify="notice = $event"
          />
          <SettingsNeteaseSection
            v-else-if="store.settingsSection === 'netease'"
            :draft="draft"
            @notify="notice = $event"
          />
          <SettingsWeatherSection
            v-else-if="store.settingsSection === 'weather'"
            :draft="draft"
            @notify="notice = $event"
          />
          <SettingsHaSection
            v-else-if="store.settingsSection === 'home_assistant'"
            v-model:ha-entities-text="haEntitiesText"
            :draft="draft"
          />
          <SettingsVoiceSection
            v-else-if="store.settingsSection === 'voice'"
            :draft="draft"
            @notify="notice = $event"
          />
          <SettingsSystemSection
            v-else
            :lan-url="lanUrl"
            @notify="notice = $event"
          />
        </KeepAlive>
      </div>
    </div>
  </section>
</template>
