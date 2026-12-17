<script setup lang="ts">
import { useAppStore } from "../stores/app";

const store = useAppStore();

function handleWake(event: Event) {
  event.preventDefault();
  event.stopPropagation();
  void store.wakeScreen();
}
</script>

<template>
  <!-- Full-screen anti-mistouch shield: eats the first touch when screen is asleep -->
  <div
    v-if="!store.screenOn"
    @pointerdown.stop.prevent="handleWake"
    @click.stop.prevent
    class="fixed inset-0 z-50 flex cursor-pointer items-center justify-center bg-black"
  >
    <p class="text-xs tracking-widest text-white/20">轻触屏幕唤醒</p>
  </div>
</template>
