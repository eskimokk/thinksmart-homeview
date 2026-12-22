<script setup lang="ts">
import { computed, onMounted, onUnmounted } from "vue";
import NavRail from "./components/NavRail.vue";
import SleepShield from "./components/SleepShield.vue";
import VinylPlayerModal from "./components/VinylPlayerModal.vue";
import VoiceOverlay from "./components/VoiceOverlay.vue";
import VolumeHud from "./components/VolumeHud.vue";
import MusicView from "./views/MusicView.vue";
import SettingsView from "./views/SettingsView.vue";
import StandbyView from "./views/StandbyView.vue";
import { useAppStore } from "./stores/app";

const store = useAppStore();

const themeBgClass = computed(() => {
  if (store.resolvedTheme === "day") return "theme-bg-day";
  if (store.resolvedTheme === "night") return "theme-bg-night";
  return "theme-bg-ambient";
});

onMounted(() => {
  store.startLifecycle();
});

onUnmounted(() => {
  store.stopLifecycle();
});
</script>

<template>
  <div
    class="relative flex h-full w-full flex-col-reverse overflow-hidden md:flex-row"
    :class="themeBgClass"
  >
    <!-- Lightweight organic cover tint in Ambient mode (low blur radius for APQ8053 smooth compositing) -->
    <div
      v-if="store.resolvedTheme === 'ambient' && store.music.track?.cover"
      class="pointer-events-none absolute inset-0 z-0 overflow-hidden opacity-22 transition-opacity duration-700"
    >
      <img
        :src="store.music.track.cover"
        alt=""
        class="h-full w-full scale-110 object-cover blur-md"
      />
      <div class="absolute inset-0 bg-[#141216]/60" />
    </div>

    <NavRail />

    <main class="relative z-10 min-h-0 min-w-0 flex-1 overflow-hidden">
      <StandbyView v-if="store.activeTab === 'standby'" />
      <MusicView v-else-if="store.activeTab === 'music'" />
      <SettingsView v-else />
    </main>

    <VinylPlayerModal />
    <VoiceOverlay />
    <VolumeHud />
    <SleepShield />
  </div>
</template>
