<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import { coverThumbnail } from "../utils/coverThumbnail";

const props = defineProps<{
  cover?: string;
}>();

const canvasRef = ref<HTMLCanvasElement | null>(null);
const ready = ref(false);
let renderToken = 0;

function makeBuffer(w: number, h: number): [HTMLCanvasElement, CanvasRenderingContext2D | null] {
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  const ctx = c.getContext("2d");
  if (ctx) {
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
  }
  return [c, ctx];
}

// Multi-step bilinear pyramid (CPU 2D canvas, runs once per track change) to
// produce a silky Gaussian-like cover wash without CSS filter:blur(), which
// triggers blocky tile artifacts on Adreno 506 / Freedreno sysmem.
function drawSoftCover(img: HTMLImageElement) {
  const target = canvasRef.value;
  if (!target) return;
  const outCtx = target.getContext("2d");
  if (!outCtx) return;

  const iw = img.naturalWidth || img.width;
  const ih = img.naturalHeight || img.height;
  if (!iw || !ih) return;

  const [c32, ctx32] = makeBuffer(32, 20);
  const [c14, ctx14] = makeBuffer(14, 9);
  const [c64, ctx64] = makeBuffer(64, 40);
  if (!ctx32 || !ctx14 || !ctx64) return;

  // Center-crop to 16:10 with slight 1.12x zoom to hide album borders.
  const targetAspect = 16 / 10;
  const srcAspect = iw / ih;
  let sw = iw;
  let sh = ih;
  if (srcAspect > targetAspect) {
    sw = ih * targetAspect;
  } else {
    sh = iw / targetAspect;
  }
  sw /= 1.12;
  sh /= 1.12;
  const sx = (iw - sw) / 2;
  const sy = (ih - sh) / 2;

  // Downsample pyramid -> smooth color cloud
  ctx32.drawImage(img, sx, sy, sw, sh, 0, 0, 32, 20);
  ctx14.drawImage(c32, 0, 0, 32, 20, 0, 0, 14, 9);

  // Upsample pyramid with gentle multi-tap diffusion (true smooth kernel)
  ctx32.clearRect(0, 0, 32, 20);
  ctx32.globalAlpha = 1;
  ctx32.drawImage(c14, 0, 0, 14, 9, 0, 0, 32, 20);
  ctx32.globalAlpha = 0.25;
  ctx32.drawImage(c14, 0, 0, 14, 9, -1, 0, 32, 20);
  ctx32.drawImage(c14, 0, 0, 14, 9, 1, 0, 32, 20);
  ctx32.drawImage(c14, 0, 0, 14, 9, 0, -1, 32, 20);
  ctx32.drawImage(c14, 0, 0, 14, 9, 0, 1, 32, 20);
  ctx32.globalAlpha = 1;

  ctx64.drawImage(c32, 0, 0, 32, 20, 0, 0, 64, 40);

  outCtx.imageSmoothingEnabled = true;
  outCtx.imageSmoothingQuality = "high";
  outCtx.clearRect(0, 0, target.width, target.height);
  outCtx.drawImage(c64, 0, 0, 64, 40, 0, 0, target.width, target.height);
  ready.value = true;
}

function loadCover(src?: string) {
  const token = ++renderToken;
  if (!src) {
    ready.value = false;
    return;
  }
  const img = new Image();
  img.decoding = "async";
  img.onload = () => {
    if (token !== renderToken) return;
    drawSoftCover(img);
  };
  img.onerror = () => {
    if (token === renderToken) ready.value = false;
  };
  img.src = coverThumbnail(src, 128);
}

watch(() => props.cover, (src) => loadCover(src));
onMounted(() => loadCover(props.cover));
onUnmounted(() => {
  renderToken += 1;
});
</script>

<template>
  <div class="ambient-cover" :class="ready ? 'opacity-100' : 'opacity-0'" aria-hidden="true">
    <canvas ref="canvasRef" width="128" height="80" class="h-full w-full" />
  </div>
</template>
