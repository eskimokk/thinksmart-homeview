<script setup lang="ts">
import { ref } from "vue";
import { useAppStore } from "../stores/app";

const store = useAppStore();
const waking = ref(false);

async function handleWake(event: Event) {
  event.preventDefault();
  event.stopPropagation();
  if (waking.value) return;
  waking.value = true;
  try {
    await store.wakeScreen();
  } finally {
    waking.value = false;
  }
}
</script>

<template>
  <!-- Full-screen anti-mistouch shield: eats the full tap (down+up) when screen is asleep so lifting finger never clicks through -->
  <div
    v-if="!store.screenOn"
    role="button"
    tabindex="0"
    data-ghost-click-guard
    @pointerdown.stop.prevent
    @click.stop.prevent="handleWake"
    class="fixed inset-0 z-50 flex cursor-pointer items-center justify-center bg-black"
  >
    <p class="text-xs tracking-widest text-white/20">轻触屏幕唤醒</p>
  </div>
</template>
