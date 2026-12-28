<script setup lang="ts">
import { coverThumbnail } from "../utils/coverThumbnail";

defineProps<{
  cover?: string;
  gradient: string;
  playing: boolean;
  sizeClass?: string;
  paddingClass?: string;
  title?: string;
  subtitle?: string;
  showSpindle?: boolean;
}>();
</script>

<template>
  <div
    class="vinyl-disc vinyl-spinning flex shrink-0 items-center justify-center rounded-full"
    :class="[sizeClass || 'h-12 w-12', paddingClass || 'p-2', { 'vinyl-paused': !playing, 'vinyl-large': showSpindle }]"
  >
    <div
      class="relative flex h-full w-full items-center justify-center overflow-hidden rounded-full"
      :class="showSpindle ? 'border-[3px] border-black/80 shadow-inner' : ''"
      :style="cover ? {} : { background: gradient }"
    >
      <img v-if="cover" :src="coverThumbnail(cover, showSpindle ? 512 : 128)" alt="" decoding="async" class="h-full w-full object-cover" />
      <div v-else-if="title" class="flex flex-col items-center justify-center gap-7 px-4 text-center text-white" style="text-shadow: 0 2px 10px rgba(0, 0, 0, 0.55)">
        <span class="text-lg font-bold tracking-wide">{{ title }}</span>
        <span class="text-xs font-medium text-white/85">{{ subtitle }}</span>
      </div>
      <div v-if="showSpindle" class="absolute h-3.5 w-3.5 rounded-full border-2 border-white/40 bg-black/75" />
    </div>
  </div>
</template>
