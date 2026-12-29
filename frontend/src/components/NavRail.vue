<script setup lang="ts">
import { computed } from "vue";
import { Clock, Disc3, Image, Mic, Moon, Settings, Sparkles, Sun, SunMoon } from "lucide-vue-next";
import { useAppStore } from "../stores/app";
import HalftoneGlow from "./HalftoneGlow.vue";

const props = withDefaults(
  defineProps<{
    floatingOverMedia?: boolean;
  }>(),
  {
    floatingOverMedia: false,
  },
);

const store = useAppStore();

type NavEntryKey = "clock" | "photo_frame" | "music" | "settings";

const navItems: Array<{ key: NavEntryKey; label: string; icon: typeof Clock; title: string }> = [
  { key: "clock", label: "时钟", icon: Clock, title: "时钟待机" },
  { key: "photo_frame", label: "相框", icon: Image, title: "电子相框" },
  { key: "music", label: "音乐", icon: Disc3, title: "网易云音乐" },
  { key: "settings", label: "设置", icon: Settings, title: "系统设置" },
];

function isNavActive(key: NavEntryKey): boolean {
  if (key === "clock") {
    return store.activeTab === "standby" && store.config.ui.standby_mode === "clock";
  }
  if (key === "photo_frame") {
    return store.activeTab === "standby" && store.config.ui.standby_mode === "photo_frame";
  }
  return store.activeTab === key;
}

function handleNavClick(key: NavEntryKey) {
  if (key === "clock") {
    store.activeTab = "standby";
    if (store.config.ui.standby_mode !== "clock") {
      void store.setStandbyMode("clock");
    }
    return;
  }
  if (key === "photo_frame") {
    store.activeTab = "standby";
    if (store.config.ui.standby_mode !== "photo_frame") {
      void store.setStandbyMode("photo_frame");
    }
    store.revealPhotoChrome();
    return;
  }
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

const dimmed = computed(
  () => props.floatingOverMedia && store.photos.length > 0 && !store.photoChromeVisible,
);

const halftoneTone = computed<"light" | "day">(() =>
  props.floatingOverMedia || store.resolvedTheme !== "day" ? "light" : "day",
);
</script>

<template>
  <!-- Desktop / Kiosk: Floating Smoked Optical Liquid Glass Vertical Pill Rail
       Mobile (<768px): Floating Optical Liquid Glass Bottom Pill Bar -->
  <aside
    aria-label="主导航"
    :inert="dimmed || undefined"
    :aria-hidden="dimmed ? 'true' : undefined"
    @pointerdown.passive="floatingOverMedia && store.revealPhotoChrome()"
    class="liquid-capsule no-scrollbar z-30 flex shrink-0 items-center justify-between gap-1 px-1.5 py-1.5 transition-opacity duration-300 md:fixed md:top-[46%] md:right-auto md:bottom-auto md:left-3.5 md:mx-0 md:mb-0 md:max-h-[calc(100vh-20px)] md:w-[82px] md:-translate-y-1/2 md:flex-col md:gap-2.5 md:overflow-x-hidden md:overflow-y-auto md:rounded-[38px] md:px-1.5 md:py-3.5"
    :class="[
      floatingOverMedia
        ? 'liquid-capsule-media fixed inset-x-2 bottom-2 rounded-[28px]'
        : 'relative mx-2 mb-2 rounded-[28px]',
      dimmed ? 'pointer-events-none opacity-0' : 'opacity-100',
    ]"
  >
    <div class="liquid-capsule-chrome" aria-hidden="true">
      <span class="liquid-capsule-specular" />
      <span class="liquid-capsule-bottom-rim" />
      <span class="liquid-capsule-left-rim hidden md:block" />
    </div>

    <!-- Primary Navigation Tabs: Clock / Photo Frame / Music / Settings -->
    <nav class="relative z-10 flex min-w-0 flex-1 items-center gap-0.5 min-[390px]:gap-1 md:flex-none md:flex-col md:gap-1.5">
      <button
        v-for="item in navItems"
        :key="item.key"
        type="button"
        :title="item.title"
        :aria-current="isNavActive(item.key) ? 'page' : undefined"
        @click="handleNavClick(item.key)"
        class="relative flex h-12 min-w-0 flex-1 flex-col items-center justify-center gap-0.5 overflow-hidden rounded-[20px] px-1 transition-colors md:h-[58px] md:w-[66px] md:flex-none md:gap-1 md:rounded-[22px]"
        :class="
          isNavActive(item.key)
            ? 'liquid-nav-active'
            : floatingOverMedia
              ? 'text-white/75 hover:bg-white/10'
              : 'text-[var(--text-secondary)] hover:bg-white/6'
        "
      >
        <HalftoneGlow v-if="isNavActive(item.key)" :size="82" :tone="halftoneTone" />
        <component :is="item.icon" :size="20" class="relative z-10 shrink-0 md:h-[22px] md:w-[22px]" />
        <span class="relative z-10 truncate text-[11px] font-medium leading-none min-[390px]:text-[12px] md:text-[13px]">{{ item.label }}</span>
      </button>
    </nav>

    <div
      class="relative z-10 hidden h-px w-9 md:block"
      :class="floatingOverMedia ? 'bg-white/22' : 'bg-[var(--separator)]'"
    />

    <!-- Quick Hardware / Voice / Theme Controls -->
    <div class="relative z-10 flex shrink-0 items-center gap-1 min-[390px]:gap-1.5 md:flex-col md:gap-2">
      <!-- Signature Miniature Optical Liquid Glass Voice Entry -->
      <button
        type="button"
        title="语音指令"
        aria-label="语音指令"
        @click="store.openVoiceOverlay()"
        class="nav-siri-orb flex h-10 w-10 shrink-0 items-center justify-center text-white transition-transform active:scale-92 md:h-[46px] md:w-[46px]"
      >
        <Mic :size="18" class="relative z-10 md:h-[20px] md:w-[20px]" />
      </button>

      <button
        type="button"
        :title="themeMeta.title"
        :aria-label="themeMeta.title"
        @click="store.toggleThemeMode()"
        class="flex h-11 w-9 shrink-0 flex-col items-center justify-center gap-0.5 rounded-[16px] transition-colors active:scale-95 min-[390px]:w-11 md:h-[50px] md:w-[62px] md:rounded-[18px]"
        :class="
          floatingOverMedia
            ? 'text-white/80 hover:bg-white/10'
            : 'text-[var(--text-secondary)] hover:bg-white/6'
        "
      >
        <component :is="themeMeta.icon" :size="19" />
        <span class="hidden text-[12px] font-medium leading-none md:block">{{ themeMeta.label }}</span>
      </button>

      <button
        type="button"
        title="立即息屏"
        aria-label="立即息屏"
        @click="store.sleepScreen()"
        class="flex h-11 w-9 shrink-0 items-center justify-center rounded-[16px] transition-colors active:scale-95 min-[390px]:w-11 md:h-[44px] md:w-[62px] md:rounded-[18px]"
        :class="
          floatingOverMedia
            ? 'text-white/80 hover:bg-white/10'
            : 'text-[var(--text-secondary)] hover:bg-white/6'
        "
      >
        <Moon :size="19" />
      </button>
    </div>
  </aside>
</template>
