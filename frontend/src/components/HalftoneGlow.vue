<script setup lang="ts">
import { computed } from "vue";

const props = withDefaults(
  defineProps<{
    size?: number;
    pulse?: boolean;
    tone?: "light" | "day";
  }>(),
  {
    size: 96,
    pulse: false,
    tone: "light",
  },
);

// Pre-encode the two static dot-matrix halftone patterns once into SVG data URIs
// so every HalftoneGlow mounts 1 lightweight <span> instead of ~113 live <circle> SVG DOM nodes.
function buildHalftoneDataUri(fill: string, opacityScale: number): string {
  const box = 120;
  const center = box / 2;
  const step = 8.4;
  const maxR = 52;
  const circles: string[] = [];
  for (let gx = -6; gx <= 6; gx += 1) {
    for (let gy = -6; gy <= 6; gy += 1) {
      const x = center + gx * step;
      const y = center + gy * step;
      const dist = Math.hypot(x - center, y - center);
      if (dist > maxR) continue;
      const t = 1 - dist / maxR;
      const smooth = t * t * (3 - 2 * t);
      const r = (0.48 + smooth * 1.45).toFixed(2);
      const op = ((0.1 + smooth * 0.86) * opacityScale).toFixed(2);
      circles.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r}" fill="${fill}" fill-opacity="${op}"/>`);
    }
  }
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">${circles.join("")}</svg>`;
  return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
}

const LIGHT_SPRITE = buildHalftoneDataUri("#eef4ff", 1);
const DAY_SPRITE = buildHalftoneDataUri("#4a63a8", 0.56);

const spriteStyle = computed(() => ({
  backgroundImage: props.tone === "day" ? DAY_SPRITE : LIGHT_SPRITE,
}));
</script>

<template>
  <span
    class="halftone-spot pointer-events-none"
    :class="[
      props.tone === 'day' ? 'halftone-spot-day' : 'halftone-spot-light',
      props.pulse ? 'halftone-spot-pulse' : '',
    ]"
    :style="{ '--halftone-size': `${props.size}px` }"
    aria-hidden="true"
  >
    <span class="halftone-spot-bloom" />
    <span class="halftone-spot-svg bg-contain bg-center bg-no-repeat" :style="spriteStyle" />
  </span>
</template>
