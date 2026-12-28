<script setup lang="ts">
import { computed } from "vue";
import { Clock, Disc3, Image, Mic, Moon, Settings, Sparkles, Sun, SunMoon } from "lucide-vue-next";
import { useAppStore, type TabKey } from "../stores/app";

const props = withDefaults(
  defineProps<{
    floatingOverMedia?: boolean;
  }>(),
  {
    floatingOverMedia: false,
  },
);

const store = useAppStore();

const navItems = computed<Array<{ key: TabKey; label: string; icon: typeof Clock; title: string }>>(() => [
  {
    key: "standby",
    label: store.config.ui.standby_mode === "photo_frame" ? "相框" : "待机",
    icon: store.config.ui.standby_mode === "photo_frame" ? Image : Clock,
    title: "待机主屏",
  },
  { key: "music", label: "音乐", icon: Disc3, title: "网易云音乐" },
  { key: "settings", label: "设置", icon: Settings, title: "系统设置" },
]);

function handleNavClick(key: TabKey) {
  store.activeTab = key;
}

const themeMeta = computed(() => {
  if (store.config.ui.theme_mode === "ambient") {
    return {
      icon: Sparkles,
      label: "氛围",
      title: "当前：专辑氛围光（点击切换日夜自动）",
    };
  }
  if (store.resolvedTheme === "day") {
    return {
      icon: Sun,
      label: "日间",
      title: "当前：日间模式（点击切换氛围光）",
    };
  }
  return {
    icon: SunMoon,
    label: "夜间",
    title: "当前：夜间模式（点击切换氛围光）",
  };
});

const dimmed = computed(() => props.floatingOverMedia && !store.photoChromeVisible);
</script>

<template>
  <!-- Desktop / Kiosk: Floating Liquid-Glass-style Vertical Pill Rail
       Mobile (<768px): Compact Bottom Tab Bar -->
  <aside
    aria-label="主导航"
    class="z-30 flex shrink-0 items-center justify-between px-3 py-2 transition-opacity duration-300 md:fixed md:top-1/2 md:left-3.5 md:w-[82px] md:-translate-y-1/2 md:flex-col md:gap-4 md:rounded-[34px] md:px-2 md:py-4"
    :class="[
      floatingOverMedia ? 'surface-clear-media text-white' : 'surface-chrome text-[var(--text-primary)]',
      dimmed ? 'md:opacity-20' : 'md:opacity-100',
    ]"
  >
    <!-- Primary Navigation Tabs (pure navigation, zero hidden action overloading) -->
    <nav class="flex items-center gap-1.5 md:flex-col md:gap-2">
      <button
        v-for="item in navItems"
        :key="item.key"
        type="button"
        :title="item.title"
        :aria-current="store.activeTab === item.key ? 'page' : undefined"
        @click="handleNavClick(item.key)"
        class="flex h-14 w-[72px] flex-col items-center justify-center gap-1 rounded-[22px] transition-colors md:h-[68px] md:w-[66px]"
        :class="
          store.activeTab === item.key
            ? floatingOverMedia
              ? 'bg-white/22 text-white shadow-sm'
              : 'bg-[var(--accent-soft)] text-[var(--accent-text)]'
            : floatingOverMedia
              ? 'text-white/75 hover:bg-white/10'
              : 'text-[var(--text-secondary)] hover:bg-white/5'
        "
      >
        <component :is="item.icon" :size="24" />
        <span class="text-[13px] font-medium leading-none">{{ item.label }}</span>
      </button>
    </nav>

    <div
      class="hidden h-px w-9 md:block"
      :class="floatingOverMedia ? 'bg-white/20' : 'bg-[var(--separator)]'"
    />

    <!-- Quick Hardware / Voice / Theme Controls -->
    <div class="flex items-center gap-2 md:flex-col md:gap-2.5">
      <!-- Signature Miniature Siri Liquid Glass Orb Entry -->
      <button
        type="button"
        title="语音指令"
        aria-label="语音指令"
        @click="store.openVoiceOverlay()"
        class="nav-siri-orb flex items-center justify-center text-white transition-transform active:scale-92"
      >
        <Mic :size="20" class="relative z-10 drop-shadow" />
      </button>

      <button
        type="button"
        :title="themeMeta.title"
        @click="store.toggleThemeMode()"
        class="flex h-12 w-12 flex-col items-center justify-center gap-0.5 rounded-[18px] transition-colors active:scale-95 md:h-[54px] md:w-[62px]"
        :class="
          floatingOverMedia
            ? 'text-white/80 hover:bg-white/10'
            : 'text-[var(--text-secondary)] hover:bg-white/5'
        "
      >
        <component :is="themeMeta.icon" :size="20" />
        <span class="hidden text-[12px] font-medium leading-none md:block">{{ themeMeta.label }}</span>
      </button>

      <button
        type="button"
        title="立即息屏"
        aria-label="立即息屏"
        @click="store.sleepScreen()"
        class="flex h-12 w-12 items-center justify-center rounded-[18px] transition-colors active:scale-95 md:h-[48px] md:w-[62px]"
        :class="
          floatingOverMedia
            ? 'text-white/80 hover:bg-white/10'
            : 'text-[var(--text-secondary)] hover:bg-white/5'
        "
      >
        <Moon :size="20" />
      </button>
    </div>
  </aside>
</template>
