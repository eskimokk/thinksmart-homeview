<script setup lang="ts">
import { computed, nextTick, onActivated, ref, watch } from "vue";
import { CloudSun, Cpu, Disc3, Home, Image, Mic, Palette, RotateCcw, Save, Volume2, Wifi } from "lucide-vue-next";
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
  { key: "network", label: "网络与访问", icon: Wifi },
  { key: "audio", label: "声音与蓝牙", icon: Volume2 },
  { key: "netease", label: "网易云音乐", icon: Disc3 },
  { key: "weather", label: "天气", icon: CloudSun },
  { key: "home_assistant", label: "智能家居", icon: Home },
  { key: "voice", label: "语音助手", icon: Mic },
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
const savedClientPin = ref(getLanPin());
const saving = ref(false);
const notice = ref("");
let noticeTimer: number | null = null;
const panelScroll = ref<HTMLElement | null>(null);
const sectionScroll = new Map<SettingsSectionKey, number>();
let restoringScroll = false;

function showNotice(msg: string) {
  notice.value = msg;
  if (noticeTimer !== null) window.clearTimeout(noticeTimer);
  if (msg) {
    noticeTimer = window.setTimeout(() => {
      notice.value = "";
      noticeTimer = null;
    }, 4500);
  }
}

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
function getDraftFieldValue(secKey: keyof AppConfig, field: string): unknown {
  if (secKey === "home_assistant" && field === "entities") {
    return parseHaEntities(haEntitiesText.value);
  }
  return (draft.value[secKey] as unknown as Record<string, unknown>)[field];
}

function mergeServerConfig(
  nextCfg: AppConfig,
  submittedDiff?: Record<string, Record<string, unknown>>,
) {
  for (const secKey of CONFIG_KEYS) {
    const draftSec = draft.value[secKey] as unknown as Record<string, unknown>;
    const baseSec = baseline.value[secKey] as unknown as Record<string, unknown>;
    const nextSec = nextCfg[secKey] as unknown as Record<string, unknown>;
    const submittedSec = submittedDiff?.[secKey];
    for (const field of Object.keys(nextSec)) {
      const currentVal = getDraftFieldValue(secKey, field);
      const hasSubmitted = Boolean(
        submittedSec && Object.prototype.hasOwnProperty.call(submittedSec, field),
      );
      const compareTarget = hasSubmitted ? submittedSec![field] : baseSec[field];
      if (JSON.stringify(currentVal) === JSON.stringify(compareTarget)) {
        draftSec[field] = clonePlain(nextSec[field]);
        if (secKey === "home_assistant" && field === "entities") {
          haEntitiesText.value = nextCfg.home_assistant.entities.join(", ");
        }
      }
    }
  }
  baseline.value = clonePlain(nextCfg);
}

watch(
  () => store.config,
  (nextCfg) => {
    if (saving.value) return;
    mergeServerConfig(nextCfg);
  },
  { deep: true },
);

const lanUrl = computed(() => {
  const ip = store.systemInfo?.ip || "127.0.0.1";
  const port = store.systemInfo?.port || 8765;
  return `http://${ip}:${port}`;
});

function parseHaEntities(raw: string): string[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function buildFieldLevelDiff(): { diff: DeepPartial<AppConfig>; hasChanges: boolean } {
  const diff: Record<string, Record<string, unknown>> = {};
  let hasChanges = false;

  for (const secKey of CONFIG_KEYS) {
    const draftSec = draft.value[secKey] as unknown as Record<string, unknown>;
    const baseSec = baseline.value[secKey] as unknown as Record<string, unknown>;
    for (const field of Object.keys(draftSec)) {
      const nextVal = getDraftFieldValue(secKey, field);
      if (JSON.stringify(nextVal) !== JSON.stringify(baseSec[field])) {
        if (!diff[secKey]) diff[secKey] = {};
        diff[secKey][field] = clonePlain(nextVal);
        hasChanges = true;
      }
    }
  }
  return { diff: diff as DeepPartial<AppConfig>, hasChanges };
}

const scheduleInvalid = computed(() => {
  const s = draft.value.screen;
  if (!s.schedule_enabled) return false;
  const on = (s.schedule_on_time || "").trim();
  const off = (s.schedule_off_time || "").trim();
  return !on || !off || on === off;
});

const hasDirtyChanges = computed(() => {
  if (clientPin.value.trim() !== savedClientPin.value) return true;
  return buildFieldLevelDiff().hasChanges;
});

function discardChanges() {
  draft.value = clonePlain(baseline.value);
  haEntitiesText.value = baseline.value.home_assistant.entities.join(", ");
  clientPin.value = savedClientPin.value;
  showNotice("已恢复为上次保存的配置");
}

async function saveDirtySections() {
  if (scheduleInvalid.value) {
    showNotice("定时亮屏与息屏时间不能相同，请先修改");
    return;
  }
  saving.value = true;
  try {
    const nextPin = clientPin.value.trim();
    const pinChanged = nextPin !== savedClientPin.value;
    setLanPin(nextPin);
    savedClientPin.value = nextPin;

    const { diff, hasChanges } = buildFieldLevelDiff();
    const submittedSnapshot = clonePlain(diff) as Record<string, Record<string, unknown>>;

    if (pinChanged) {
      store.reconnectWebSocket();
    }

    if (hasChanges) {
      await store.patchConfig(diff);
      mergeServerConfig(store.config, submittedSnapshot);
    } else if (pinChanged) {
      await store.refreshConfig();
      mergeServerConfig(store.config);
    }
    showNotice(hasDirtyChanges.value ? "已保存上一批更改，仍有新编辑待保存" : "配置已保存并实时同步");
  } catch (err) {
    // Reconcile any live WS config updates received while PATCH was in-flight, preserving dirty drafts
    mergeServerConfig(store.config);
    showNotice(err instanceof Error ? `保存失败：${err.message}` : "保存失败");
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
  <section class="flex h-full w-full flex-col overflow-hidden px-6 py-5 md:px-8 md:py-6">
    <header class="mb-5 flex min-h-[52px] flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-2xl font-semibold tracking-tight text-[var(--text-primary)]">系统设置</h2>
        <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
          手机局域网配置：<span class="font-mono text-[var(--accent-text)]">{{ lanUrl }}</span>
        </p>
      </div>

      <div class="flex items-center gap-2.5">
        <span
          v-if="notice"
          class="surface-group max-w-[360px] truncate rounded-full px-3.5 py-1.5 text-xs font-medium text-[var(--accent-text)]"
        >
          {{ notice }}
        </span>

        <!-- Only surface Discard / Save buttons when manual-commit edits are actually pending -->
        <template v-if="hasDirtyChanges">
          <button
            type="button"
            :disabled="saving"
            @click="discardChanges"
            class="surface-group flex h-11 items-center gap-1.5 rounded-full px-4 text-xs font-medium text-[var(--text-secondary)] active:scale-95 disabled:opacity-50"
          >
            <RotateCcw :size="15" />
            <span>放弃</span>
          </button>
          <button
            type="button"
            :disabled="saving || scheduleInvalid"
            @click="saveDirtySections"
            class="flex h-11 items-center gap-2 rounded-full bg-[var(--accent-fill)] px-5 text-sm font-semibold text-white shadow-md active:scale-95 disabled:opacity-60"
          >
            <Save :size="16" />
            <span>{{ saving ? "保存中…" : "保存更改" }}</span>
          </button>
        </template>
      </div>
    </header>

    <div class="grid min-h-0 flex-1 grid-cols-1 gap-5 md:grid-cols-[232px_1fr]">
      <!-- Clean Grouped Settings Sidebar (single container, no glass-on-glass borders) -->
      <nav
        aria-label="设置分类"
        class="surface-group flex gap-1.5 overflow-x-auto rounded-[24px] p-2 md:h-fit md:max-h-full md:flex-col md:overflow-y-auto"
      >
        <button
          v-for="item in menuItems"
          :key="item.key"
          type="button"
          @click="store.settingsSection = item.key"
          class="flex h-[48px] shrink-0 items-center gap-3 rounded-[16px] px-3.5 text-sm font-medium transition-colors"
          :class="
            store.settingsSection === item.key
              ? 'bg-[var(--accent-soft)] font-semibold text-[var(--accent-text)]'
              : 'text-[var(--text-secondary)] hover:bg-white/5 hover:text-[var(--text-primary)]'
          "
        >
          <component :is="item.icon" :size="19" />
          <span class="truncate">{{ item.label }}</span>
        </button>
      </nav>

      <!-- Detail Pane: Clean Scrollable Canvas Hosting Grouped Inset Lists -->
      <div ref="panelScroll" class="min-h-0 overflow-y-auto pr-1 pb-6" @scroll.passive="rememberScroll">
        <KeepAlive :max="9">
          <SettingsAppearanceSection
            v-if="store.settingsSection === 'appearance'"
            :draft="draft"
            @notify="showNotice"
          />
          <SettingsStandbySection
            v-else-if="store.settingsSection === 'standby'"
            :draft="draft"
            @notify="showNotice"
          />
          <SettingsNetworkSection
            v-else-if="store.settingsSection === 'network'"
            v-model:client-pin="clientPin"
            :draft="draft"
            :lan-url="lanUrl"
            @notify="showNotice"
          />
          <SettingsAudioSection
            v-else-if="store.settingsSection === 'audio'"
            @notify="showNotice"
          />
          <SettingsNeteaseSection
            v-else-if="store.settingsSection === 'netease'"
            :draft="draft"
            @notify="showNotice"
          />
          <SettingsWeatherSection
            v-else-if="store.settingsSection === 'weather'"
            :draft="draft"
            @notify="showNotice"
          />
          <SettingsHaSection
            v-else-if="store.settingsSection === 'home_assistant'"
            v-model:ha-entities-text="haEntitiesText"
            :draft="draft"
          />
          <SettingsVoiceSection
            v-else-if="store.settingsSection === 'voice'"
            :draft="draft"
            @notify="showNotice"
          />
          <SettingsSystemSection
            v-else
            :lan-url="lanUrl"
            @notify="showNotice"
          />
        </KeepAlive>
      </div>
    </div>
  </section>
</template>
