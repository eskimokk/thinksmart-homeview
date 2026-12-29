<script setup lang="ts">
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

// Precomputed radial halftone dot-matrix spotlight (Apple Intelligence / liquid glass focus glow).
// Zero CSS filters; smooth cubic taper in both radius & opacity from center to edge.
const HALFTONE_DOTS: Array<{ cx: number; cy: number; r: number; opacity: number }> = (() => {
  const dots: Array<{ cx: number; cy: number; r: number; opacity: number }> = [];
  const box = 120;
  const center = box / 2;
  const step = 8.4;
  const maxR = 52;
  for (let gx = -6; gx <= 6; gx += 1) {
    for (let gy = -6; gy <= 6; gy += 1) {
      const x = center + gx * step;
      const y = center + gy * step;
      const dist = Math.hypot(x - center, y - center);
      if (dist > maxR) continue;
      const t = 1 - dist / maxR;
      const smooth = t * t * (3 - 2 * t);
      dots.push({
        cx: Number(x.toFixed(1)),
        cy: Number(y.toFixed(1)),
        r: Number((0.48 + smooth * 1.45).toFixed(2)),
        opacity: Number((0.1 + smooth * 0.86).toFixed(2)),
      });
    }
  }
  return dots;
})();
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
    <svg class="halftone-spot-svg" viewBox="0 0 120 120">
      <circle
        v-for="(dot, idx) in HALFTONE_DOTS"
        :key="idx"
        :cx="dot.cx"
        :cy="dot.cy"
        :r="dot.r"
        :fill="props.tone === 'day' ? '#4a63a8' : '#eef4ff'"
        :fill-opacity="props.tone === 'day' ? Number((dot.opacity * 0.56).toFixed(2)) : dot.opacity"
      />
    </svg>
  </span>
</template>
