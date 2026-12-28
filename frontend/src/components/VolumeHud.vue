<script setup lang="ts">
import { computed } from "vue";
import { useAppStore } from "../stores/app";

const store = useAppStore();

const isLight = computed(() => store.resolvedTheme === "day");
const displayPercent = computed(() => (store.volumeHud.muted ? 0 : Math.max(0, Math.min(100, store.volumeHud.volume))));
</script>

<template>
  <Transition
    enter-active-class="transition duration-200 ease-out"
    enter-from-class="-translate-y-4 opacity-0 scale-95"
    enter-to-class="translate-y-0 opacity-100 scale-100"
    leave-active-class="transition duration-200 ease-in"
    leave-from-class="translate-y-0 opacity-100 scale-100"
    leave-to-class="-translate-y-3 opacity-0 scale-95"
  >
    <div
      v-if="store.volumeHud.visible && store.screenOn"
      class="pointer-events-none fixed left-1/2 top-5 z-50 -translate-x-1/2"
    >
      <div
        class="flex w-72 items-center gap-3.5 rounded-full border px-5 py-3 shadow-2xl"
        :class="
          isLight
            ? 'border-black/10 bg-white/92 text-neutral-900'
            : 'border-white/15 bg-neutral-900/92 text-white'
        "
      >
        <!-- Speaker / Muted Icon -->
        <svg
          v-if="store.volumeHud.muted || displayPercent === 0"
          class="h-5 w-5 shrink-0 opacity-75"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M11 5L6 9H2v6h4l5 4V5z" />
          <line x1="23" y1="9" x2="17" y2="15" />
          <line x1="17" y1="9" x2="23" y2="15" />
        </svg>
        <svg
          v-else
          class="h-5 w-5 shrink-0 opacity-90"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M11 5L6 9H2v6h4l5 4V5z" />
          <path v-if="displayPercent >= 1" d="M15.54 8.46a5 5 0 0 1 0 7.07" />
          <path v-if="displayPercent >= 50" d="M19.07 4.93a10 10 0 0 1 0 14.14" />
        </svg>

        <!-- Progress Bar -->
        <div
          class="h-2 flex-1 overflow-hidden rounded-full"
          :class="isLight ? 'bg-black/10' : 'bg-white/15'"
        >
          <div
            class="h-full w-full origin-left rounded-full transition-transform duration-150 ease-out"
            :class="isLight ? 'bg-neutral-900' : 'bg-white'"
            :style="{ transform: `scaleX(${displayPercent / 100})` }"
          />
        </div>

        <!-- Percentage -->
        <span class="w-10 text-right text-sm font-medium tabular-nums opacity-85">
          {{ store.volumeHud.muted ? "静音" : `${displayPercent}%` }}
        </span>
      </div>
    </div>
  </Transition>
</template>
