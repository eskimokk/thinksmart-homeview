<script setup lang="ts">
import { computed } from "vue";
import { Clock, Disc3, Image, Mic, Moon, Settings, Sparkles, Sun, SunMoon } from "lucide-vue-next";
import { useAppStore, type TabKey } from "../stores/app";

const store = useAppStore();

const navItems = computed<Array<{ key: TabKey; label: string; icon: typeof Clock; title?: string }>>(() => [
  {
    key: "standby",
    label: store.config.ui.standby_mode === "photo_frame" ? "相框" : "待机",
    icon: store.config.ui.standby_mode === "photo_frame" ? Image : Clock,
    title:
      store.activeTab === "standby"
        ? "再次点击可快速切换 时钟 ↔ 电子相框"
        : "回到待机主屏",
  },
  { key: "music", label: "音乐", icon: Disc3 },
  { key: "settings", label: "设置", icon: Settings },
]);

function handleNavClick(key: TabKey) {
  if (key === "standby" && store.activeTab === "standby") {
    void store.toggleStandbyMode();
    return;
  }
  store.activeTab = key;
}

const themeMeta = computed(() => {
  if (store.config.ui.theme_mode === "ambient") {
    return {
      icon: Sparkles,
      label: "氛围",
      iconClass: "text-[var(--accent)]",
      title: "当前：专辑氛围光（点击切换为日夜自动）",
    };
  }
  if (store.resolvedTheme === "day") {
    return {
      icon: Sun,
      label: "日间",
      iconClass: "text-amber-500",
      title: "当前：日夜自动 · 日间（点击切换为专辑氛围光）",
    };
  }
  return {
    icon: SunMoon,
    label: "夜间",
    iconClass: "text-sky-400",
    title: "当前：日夜自动 · 夜间（点击切换为专辑氛围光）",
  };
});
</script>

<template>
  <aside
    class="glass-card z-20 flex shrink-0 items-center justify-between px-3 py-2.5 md:h-full md:w-[112px] md:flex-col md:px-0 md:py-6"
  >
    <!-- Primary Navigation -->
    <nav class="flex items-center gap-2.5 md:flex-col md:gap-4">
      <button
        v-for="item in navItems"
        :key="item.key"
        type="button"
        :title="item.title"
        @click="handleNavClick(item.key)"
        class="flex h-16 w-[80px] flex-col items-center justify-center gap-1.5 rounded-2xl transition-colors md:h-[82px] md:w-[84px]"
        :class="
          store.activeTab === item.key
            ? 'glass-card-strong text-[var(--accent)]'
            : 'text-[var(--text-secondary)] hover:bg-white/5'
        "
      >
        <component :is="item.icon" :size="28" />
        <span class="text-xs font-medium leading-none">{{ item.label }}</span>
      </button>
    </nav>

    <!-- Quick Hardware / Theme Actions -->
    <div class="flex items-center gap-2.5 md:flex-col md:gap-3.5">
      <button
        type="button"
        title="语音指令"
        @click="store.openVoiceOverlay()"
        class="flex h-[60px] w-[60px] items-center justify-center rounded-2xl bg-[var(--accent)]/15 text-[var(--accent)] transition-transform active:scale-95"
      >
        <Mic :size="26" />
      </button>

      <button
        type="button"
        :title="themeMeta.title"
        @click="store.toggleThemeMode()"
        class="flex h-[66px] w-[76px] flex-col items-center justify-center gap-1 rounded-2xl text-[var(--text-secondary)] transition-colors hover:bg-white/5 active:scale-95"
      >
        <component :is="themeMeta.icon" :size="24" :class="themeMeta.iconClass" />
        <span class="text-[13px] font-medium leading-none">{{ themeMeta.label }}</span>
      </button>

      <button
        type="button"
        title="立即息屏"
        @click="store.sleepScreen()"
        class="flex h-[60px] w-[60px] items-center justify-center rounded-2xl text-[var(--text-secondary)] transition-colors hover:bg-white/5 active:scale-95"
      >
        <Moon :size="24" />
      </button>
    </div>
  </aside>
</template>
