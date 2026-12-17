<script setup lang="ts">
import { Clock, Disc3, Mic, Moon, Settings, Sparkles, SunMoon } from "lucide-vue-next";
import { useAppStore, type TabKey } from "../stores/app";

const store = useAppStore();

const navItems: Array<{ key: TabKey; label: string; icon: typeof Clock }> = [
  { key: "standby", label: "待机", icon: Clock },
  { key: "music", label: "音乐", icon: Disc3 },
  { key: "settings", label: "设置", icon: Settings },
];
</script>

<template>
  <aside
    class="glass-card z-20 flex shrink-0 items-center justify-between px-3 py-2 md:h-full md:w-[88px] md:flex-col md:px-0 md:py-5"
  >
    <!-- Primary Navigation -->
    <nav class="flex items-center gap-2 md:flex-col md:gap-3">
      <button
        v-for="item in navItems"
        :key="item.key"
        type="button"
        @click="store.activeTab = item.key"
        class="flex h-14 w-16 flex-col items-center justify-center gap-1 rounded-2xl transition-colors md:h-16 md:w-16"
        :class="
          store.activeTab === item.key
            ? 'glass-card-strong text-[var(--accent)]'
            : 'text-[var(--text-secondary)] hover:bg-white/5'
        "
      >
        <component :is="item.icon" :size="24" />
        <span class="text-[11px] font-medium">{{ item.label }}</span>
      </button>
    </nav>

    <!-- Quick Hardware / Theme Actions -->
    <div class="flex items-center gap-2 md:flex-col md:gap-3">
      <button
        type="button"
        title="语音指令"
        @click="store.openVoiceOverlay()"
        class="flex h-13 w-13 items-center justify-center rounded-2xl bg-[var(--accent)]/15 text-[var(--accent)] transition-transform active:scale-95"
      >
        <Mic :size="22" />
      </button>

      <button
        type="button"
        :title="
          store.config.ui.theme_mode === 'ambient'
            ? '当前：专辑氛围光（点击切换为日夜自动）'
            : '当前：日夜自动切换（点击切换为专辑氛围光）'
        "
        @click="store.toggleThemeMode()"
        class="flex h-13 w-13 items-center justify-center rounded-2xl text-[var(--text-secondary)] transition-colors hover:bg-white/5 active:scale-95"
      >
        <Sparkles v-if="store.config.ui.theme_mode === 'ambient'" :size="20" />
        <SunMoon v-else :size="20" />
      </button>

      <button
        type="button"
        title="立即息屏"
        @click="store.sleepScreen()"
        class="flex h-13 w-13 items-center justify-center rounded-2xl text-[var(--text-secondary)] transition-colors hover:bg-white/5 active:scale-95"
      >
        <Moon :size="20" />
      </button>
    </div>
  </aside>
</template>
