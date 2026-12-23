<script setup lang="ts">
import { computed, onMounted, onUnmounted } from "vue";
import AmbientCoverBackdrop from "./components/AmbientCoverBackdrop.vue";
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

const activeView = computed(() => {
  if (store.activeTab === "music") return MusicView;
  if (store.activeTab === "settings") return SettingsView;
  return StandbyView;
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
    <AmbientCoverBackdrop
      v-if="store.resolvedTheme === 'ambient' && store.music.track?.cover"
      v-show="store.screenOn"
      :cover="store.music.track.cover"
    />

    <NavRail v-show="store.screenOn" />

    <main v-show="store.screenOn" class="relative z-10 min-h-0 min-w-0 flex-1 overflow-hidden">
      <KeepAlive :max="3">
        <component :is="activeView" />
      </KeepAlive>
    </main>

    <VinylPlayerModal />
    <VoiceOverlay />
    <VolumeHud />
    <SleepShield />
  </div>
</template>
