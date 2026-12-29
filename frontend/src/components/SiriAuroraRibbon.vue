<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from "vue";

const props = withDefaults(
  defineProps<{
    phase: "listening" | "thinking" | "done";
    audioLevel?: number;
  }>(),
  {
    audioLevel: 0,
  },
);

const renderMode = ref<"webgl" | "2d">("webgl");
const glCanvasRef = ref<HTMLCanvasElement | null>(null);
const canvas2dRef = ref<HTMLCanvasElement | null>(null);

const VERT_SRC = `
attribute vec2 aPos;
varying vec2 vUv;
void main() {
  vUv = aPos * 0.5 + 0.5;
  gl_Position = vec4(aPos, 0.0, 1.0);
}
`;

// Analytic multi-ribbon aurora shader inspired by Apple Intelligence / Siri fluid light wave:
// single fullscreen quad at 440x128 (~56k px, <1.5ms on Adreno 506),
// premultiplied alpha with smooth elliptical edge fade & subtle central pill optical diffusion.
// Strictly compliant with Khronos GLSL ES 1.00 (§8.2 non-negative pow, §8.3 ordered smoothstep).
const FRAG_SRC = `
precision mediump float;
varying vec2 vUv;
uniform float uTime;
uniform float uEnergy;
uniform float uPhaseMix; // 0 = listening, 1 = thinking, 2 = done

float sq(float v) {
  return v * v;
}

float ribbonWave(float x, float freq, float phase, float amp, float bias) {
  return bias
    + sin(x * freq + phase) * amp
    + sin(x * (freq * 1.72) - phase * 0.65) * (amp * 0.36)
    + cos(x * (freq * 0.58) + phase * 0.42) * (amp * 0.24);
}

// Signed distance to a centered pill rectangle in UV space (approx capsule footprint)
float pillMask(vec2 uv) {
  vec2 p = uv - vec2(0.5, 0.5);
  vec2 b = vec2(0.24, 0.22);
  vec2 q = abs(p) - b;
  float d = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0);
  return 1.0 - smoothstep(-0.02, 0.06, d);
}

void main() {
  vec2 uv = vUv;
  float x = uv.x * 2.0 - 1.0; // -1 .. 1
  float y = uv.y * 2.0 - 1.0; // -1 .. 1

  float t = uTime;
  float waveAmp = mix(0.08, 0.16, clamp(uEnergy, 0.0, 1.4));
  float inPill = pillMask(uv);
  // Subtle optical glass diffusion where ribbons pass behind the smoked capsule
  float diff = mix(1.0, 2.05, inPill);

  // Ribbon A: Violet (upper-left) -> Luminous Electric Cyan-Mint trough (lower-left) -> Ice Teal (right)
  float yA = 0.20 * exp(-sq((x + 0.80) / 0.36))
           - 0.33 * exp(-sq((x + 0.28) / 0.38))
           + 0.05 * exp(-sq((x - 0.50) / 0.42))
           + ribbonWave(x, 2.55, t * 1.12 + 0.4, waveAmp, 0.0);
  float dA = abs(y - yA);
  float coreA = exp(-sq(dA / (0.026 * diff)));
  float haloA = 1.0 / (1.0 + sq(dA / (0.125 * diff)));
  float mistA = exp(-sq((y - yA + 0.07) / (0.25 * mix(1.0, 1.2, inPill))));

  vec3 colA_left  = vec3(0.46, 0.28, 1.00);  // Royal violet
  vec3 colA_mid   = vec3(0.08, 0.96, 0.80);  // Electric mint-cyan
  vec3 colA_right = vec3(0.22, 0.86, 0.78);  // Cool ice-teal
  vec3 colA = mix(colA_left, colA_mid, smoothstep(-0.78, -0.16, x));
  colA = mix(colA, colA_right, smoothstep(0.15, 0.84, x));

  // Ribbon B: Deep Indigo-Blue (lower-left) -> Neon Magenta-Pink arch (upper-right) -> Rose-Teal (right)
  float yB = -0.18 * exp(-sq((x + 0.44) / 0.40))
           + 0.36 * exp(-sq((x - 0.28) / 0.38))
           - 0.17 * exp(-sq((x - 0.82) / 0.34))
           + ribbonWave(x, 2.30, -t * 0.96 + 1.9, waveAmp * 0.92, 0.0);
  float dB = abs(y - yB);
  float coreB = exp(-sq(dB / (0.024 * diff)));
  float haloB = 1.0 / (1.0 + sq(dB / (0.135 * diff)));
  float mistB = exp(-sq((y - yB - 0.08) / (0.26 * mix(1.0, 1.2, inPill))));

  vec3 colB_left  = vec3(0.36, 0.36, 1.00);  // Luminous periwinkle
  vec3 colB_mid   = vec3(1.00, 0.18, 0.62);  // Vibrant neon magenta-pink
  vec3 colB_right = vec3(0.96, 0.44, 0.72);  // Soft rose-pink
  vec3 colB = mix(colB_left, colB_mid, smoothstep(-0.42, 0.20, x));
  colB = mix(colB, colB_right, smoothstep(0.52, 0.88, x));

  // Ribbon C: Secondary silky sapphire-cyan harmonic weaving softly through the center
  float yC = -0.08 * sin(x * 2.1 + 0.3) + ribbonWave(x, 2.95, t * 1.32 + 3.8, waveAmp * 0.60, 0.0);
  float dC = abs(y - yC);
  float coreC = exp(-sq(dC / (0.021 * diff)));
  float haloC = 1.0 / (1.0 + sq(dC / (0.095 * diff)));
  vec3 colC = mix(vec3(0.34, 0.64, 1.0), vec3(0.20, 0.94, 0.84), smoothstep(-0.55, 0.55, x));

  // Energy-scaled intensity (thinking brighter & brisker; done calm & subtle)
  float power = mix(0.94, 1.20, clamp(uEnergy - 0.35, 0.0, 1.0));
  if (uPhaseMix > 1.5) {
    power *= 0.62;
  }

  vec3 color = vec3(0.0);
  // Compact volumetric mist plumes
  color += colA * mistA * 0.22 * power;
  color += colB * mistB * 0.26 * power;
  // Soft inner glow halos
  color += colA * haloA * 0.48 * power;
  color += colB * haloB * 0.54 * power;
  color += colC * haloC * 0.22 * power;
  // Crisp incandescent filament cores (tinted pure white at peak)
  vec3 whiteHot = vec3(1.0, 0.98, 1.0);
  color += mix(colA, whiteHot, 0.72) * coreA * 0.90 * power;
  color += mix(colB, whiteHot, 0.76) * coreB * 0.96 * power;
  color += mix(colC, whiteHot, 0.65) * coreC * 0.42 * power;

  // Ordered smoothstep edge fade to 0 inside borders (~670px visible span inside 760px canvas)
  float edgeX = smoothstep(0.0, 0.16, uv.x) * (1.0 - smoothstep(0.84, 1.0, uv.x));
  float edgeY = smoothstep(0.0, 0.28, uv.y) * (1.0 - smoothstep(0.72, 1.0, uv.y));
  float mask = edgeX * edgeY;

  color *= mask;

  // Smooth tone-map + valid premultiplied alpha (rgb <= alpha, no crushed mist)
  color = color / (1.0 + color * 0.46);
  float lum = max(color.r, max(color.g, color.b));
  float alpha = clamp(lum * 1.12, 0.0, 0.96);
  vec3 premul = min(color, vec3(alpha));

  gl_FragColor = vec4(premul, alpha);
}
`;

let mounted = false;
let reducedMotion = false;
let rafId: number | null = null;
let gl: WebGLRenderingContext | null = null;
let ctx2d: CanvasRenderingContext2D | null = null;
let program: WebGLProgram | null = null;
let vbo: WebGLBuffer | null = null;
let uTimeLoc: WebGLUniformLocation | null = null;
let uEnergyLoc: WebGLUniformLocation | null = null;
let uPhaseMixLoc: WebGLUniformLocation | null = null;
let boundGlCanvas: HTMLCanvasElement | null = null;

let simTime = 1.4;
let lastTs = 0;
let lastDrawTs = 0;
let currentEnergy = 0.9;
let currentSpeed = 1.0;
let currentPhaseMix = 0.0;

function stopLoop() {
  if (rafId !== null) {
    window.cancelAnimationFrame(rafId);
    rafId = null;
  }
}

function startLoopIfActive() {
  if (!mounted) return;
  renderFrame(performance.now(), true);
  // Freeze GPU animation in `done` phase (zero idle/pinned GPU burn on Adreno 506).
  if (props.phase === "done") {
    stopLoop();
    return;
  }
  if (!reducedMotion && rafId === null) {
    lastTs = 0;
    rafId = window.requestAnimationFrame(loop);
  }
}

function targetParams() {
  if (props.phase === "thinking") {
    return { energy: 1.18, speed: 1.9, phaseMix: 1.0 };
  }
  if (props.phase === "done") {
    return { energy: 0.45, speed: 0.0, phaseMix: 2.0 };
  }
  const boost = Math.min(0.45, (props.audioLevel || 0) * 0.55);
  return { energy: 0.95 + boost, speed: 1.05 + boost * 0.8, phaseMix: 0.0 };
}

function compileShader(context: WebGLRenderingContext, type: number, src: string): WebGLShader | null {
  const shader = context.createShader(type);
  if (!shader) return null;
  context.shaderSource(shader, src);
  context.compileShader(shader);
  if (!context.getShaderParameter(shader, context.COMPILE_STATUS)) {
    context.deleteShader(shader);
    return null;
  }
  return shader;
}

function releaseWebGLResources(loseContext = false) {
  if (gl) {
    if (vbo) gl.deleteBuffer(vbo);
    if (program) gl.deleteProgram(program);
    if (loseContext) {
      gl.getExtension("WEBGL_lose_context")?.loseContext();
    }
  }
  program = null;
  vbo = null;
  uTimeLoc = null;
  uEnergyLoc = null;
  uPhaseMixLoc = null;
  if (loseContext) {
    gl = null;
  }
}

function detachGlCanvasListeners() {
  if (boundGlCanvas) {
    boundGlCanvas.removeEventListener("webglcontextlost", handleContextLost);
    boundGlCanvas.removeEventListener("webglcontextrestored", handleContextRestored);
    boundGlCanvas = null;
  }
}

function initWebGL(canvas: HTMLCanvasElement): boolean {
  const context =
    gl ||
    canvas.getContext("webgl", {
      alpha: true,
      premultipliedAlpha: true,
      antialias: false,
      depth: false,
      stencil: false,
      preserveDrawingBuffer: false,
      powerPreference: "default",
    });
  if (!context || context.isContextLost()) return false;

  const vs = compileShader(context, context.VERTEX_SHADER, VERT_SRC);
  const fs = compileShader(context, context.FRAGMENT_SHADER, FRAG_SRC);
  if (!vs || !fs) {
    if (vs) context.deleteShader(vs);
    if (fs) context.deleteShader(fs);
    return false;
  }

  const prog = context.createProgram();
  if (!prog) {
    context.deleteShader(vs);
    context.deleteShader(fs);
    return false;
  }
  context.attachShader(prog, vs);
  context.attachShader(prog, fs);
  context.linkProgram(prog);
  context.deleteShader(vs);
  context.deleteShader(fs);

  if (!context.getProgramParameter(prog, context.LINK_STATUS)) {
    context.deleteProgram(prog);
    return false;
  }

  const buf = context.createBuffer();
  if (!buf) {
    context.deleteProgram(prog);
    return false;
  }
  context.bindBuffer(context.ARRAY_BUFFER, buf);
  context.bufferData(
    context.ARRAY_BUFFER,
    new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]),
    context.STATIC_DRAW,
  );

  const posLoc = context.getAttribLocation(prog, "aPos");
  if (posLoc < 0) {
    context.deleteBuffer(buf);
    context.deleteProgram(prog);
    return false;
  }
  context.useProgram(prog);
  context.enableVertexAttribArray(posLoc);
  context.vertexAttribPointer(posLoc, 2, context.FLOAT, false, 0, 0);

  gl = context;
  program = prog;
  vbo = buf;
  uTimeLoc = context.getUniformLocation(prog, "uTime");
  uEnergyLoc = context.getUniformLocation(prog, "uEnergy");
  uPhaseMixLoc = context.getUniformLocation(prog, "uPhaseMix");

  canvas.width = 440;
  canvas.height = 128;
  context.viewport(0, 0, canvas.width, canvas.height);
  context.clearColor(0, 0, 0, 0);
  return true;
}

async function switchTo2DFallback() {
  stopLoop();
  detachGlCanvasListeners();
  releaseWebGLResources(true);
  if (!mounted) return;
  renderMode.value = "2d";
  await nextTick();
  if (!mounted) return;
  const canvas = canvas2dRef.value;
  if (!canvas) return;
  canvas.width = 360;
  canvas.height = 120;
  ctx2d = canvas.getContext("2d");
  if (ctx2d) {
    startLoopIfActive();
  }
}

function draw2DFallback(canvas: HTMLCanvasElement, t: number, energy: number) {
  if (!ctx2d) return;
  const w = canvas.width;
  const h = canvas.height;
  ctx2d.clearRect(0, 0, w, h);

  const drawRibbon = (
    colors: [string, string, string],
    freq: number,
    phase: number,
    ampRatio: number,
    yShift: number,
    skewSign: number,
  ) => {
    if (!ctx2d) return;
    const grad = ctx2d.createLinearGradient(0, 0, w, 0);
    grad.addColorStop(0.0, "rgba(0,0,0,0)");
    grad.addColorStop(0.18, colors[0]);
    grad.addColorStop(0.54, colors[1]);
    grad.addColorStop(0.84, colors[2]);
    grad.addColorStop(1.0, "rgba(0,0,0,0)");

    const pts: Array<[number, number]> = [];
    const steps = 40;
    const amp = h * ampRatio * (0.65 + energy * 0.35);
    for (let i = 0; i <= steps; i += 1) {
      const u = i / steps;
      const x = u * 2 - 1;
      const yNorm =
        yShift +
        Math.sin(x * freq + phase) * 0.65 +
        Math.sin(x * freq * 1.6 - phase * 0.6) * 0.25 +
        skewSign * Math.sin(x * 1.8) * 0.35;
      pts.push([u * w, h * 0.5 + yNorm * amp]);
    }

    const trace = () => {
      if (!ctx2d) return;
      ctx2d.beginPath();
      ctx2d.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i += 1) {
        ctx2d.lineTo(pts[i][0], pts[i][1]);
      }
    };

    ctx2d.save();
    ctx2d.globalCompositeOperation = "lighter";
    ctx2d.lineCap = "round";
    ctx2d.lineJoin = "round";

    // Layered soft glow strokes (bilinear upscaling softens further without filters)
    const layers: Array<[number, number, string | CanvasGradient]> = [
      [30, 0.14, grad],
      [16, 0.26, grad],
      [7, 0.48, grad],
      [2.4, 0.78, "rgba(255,250,255,0.9)"],
    ];
    for (const [lw, alpha, stroke] of layers) {
      ctx2d.globalAlpha = alpha * (props.phase === "done" ? 0.58 : 0.95);
      ctx2d.lineWidth = lw;
      ctx2d.strokeStyle = stroke;
      trace();
      ctx2d.stroke();
    }
    ctx2d.restore();
  };

  drawRibbon(["rgba(124,77,255,0.95)", "rgba(30,242,200,0.95)", "rgba(56,216,204,0.85)"], 2.4, t * 1.05 + 0.5, 0.20, -0.04, -0.55);
  drawRibbon(["rgba(104,88,250,0.9)", "rgba(255,46,147,0.98)", "rgba(250,115,180,0.88)"], 2.2, -t * 0.9 + 2.3, 0.22, 0.03, 0.62);
}

function renderFrame(ts: number, force = false) {
  const canvas = renderMode.value === "webgl" ? glCanvasRef.value : canvas2dRef.value;
  if (!canvas) return;

  if (!lastTs) lastTs = ts;
  const dt = Math.min(0.05, Math.max(0, (ts - lastTs) / 1000));
  lastTs = ts;

  const target = targetParams();
  const lerp = Math.min(1, dt * 5.5);
  currentEnergy += (target.energy - currentEnergy) * lerp;
  currentSpeed += (target.speed - currentSpeed) * lerp;
  currentPhaseMix += (target.phaseMix - currentPhaseMix) * lerp;
  simTime += dt * currentSpeed;

  // ~30 fps cap keeps Adreno 506 smooth & cool while leaving headroom for touch/UI & audio DSP
  if (!force && ts - lastDrawTs < 32) return;
  lastDrawTs = ts;

  if (renderMode.value === "webgl" && gl && program && !gl.isContextLost()) {
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.useProgram(program);
    gl.uniform1f(uTimeLoc, simTime);
    gl.uniform1f(uEnergyLoc, currentEnergy);
    gl.uniform1f(uPhaseMixLoc, currentPhaseMix);
    gl.drawArrays(gl.TRIANGLES, 0, 6);
  } else if (renderMode.value === "2d" && ctx2d) {
    draw2DFallback(canvas, simTime, currentEnergy);
  }
}

function loop(ts: number) {
  renderFrame(ts);
  if (mounted && rafId !== null) {
    rafId = window.requestAnimationFrame(loop);
  }
}

function handleContextLost(ev: Event) {
  ev.preventDefault();
  stopLoop();
  // Drop stale handles; keep gl reference so the browser can restore it on webglcontextrestored.
  program = null;
  vbo = null;
  uTimeLoc = null;
  uEnergyLoc = null;
  uPhaseMixLoc = null;
}

function handleContextRestored() {
  if (!mounted || renderMode.value !== "webgl") return;
  const canvas = glCanvasRef.value;
  if (canvas && initWebGL(canvas)) {
    startLoopIfActive();
  } else {
    void switchTo2DFallback();
  }
}

onMounted(() => {
  mounted = true;
  reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
  simTime = 1.4;
  lastTs = 0;
  lastDrawTs = 0;
  const target = targetParams();
  currentEnergy = target.energy;
  currentSpeed = target.speed;
  currentPhaseMix = target.phaseMix;

  const canvas = glCanvasRef.value;
  if (!canvas) {
    void switchTo2DFallback();
    return;
  }

  boundGlCanvas = canvas;
  canvas.addEventListener("webglcontextlost", handleContextLost, false);
  canvas.addEventListener("webglcontextrestored", handleContextRestored, false);

  if (initWebGL(canvas)) {
    startLoopIfActive();
  } else {
    // WebGL unavailable or shader compile/link failed: mount a fresh pristine <canvas> for 2D fallback
    // (a canvas that already acquired a WebGL context can never return a 2D context).
    void switchTo2DFallback();
  }
});

watch(
  () => props.phase,
  (phase) => {
    if (phase === "done") {
      // Snap cleanly to calm resting glow and stop RAF so Adreno 506 rests at 0% GPU.
      const target = targetParams();
      currentEnergy = target.energy;
      currentSpeed = target.speed;
      currentPhaseMix = target.phaseMix;
      stopLoop();
      renderFrame(performance.now(), true);
    } else {
      startLoopIfActive();
    }
  },
);

onUnmounted(() => {
  mounted = false;
  stopLoop();
  detachGlCanvasListeners();
  releaseWebGLResources(true);
  ctx2d = null;
});
</script>

<template>
  <canvas
    v-if="renderMode === 'webgl'"
    ref="glCanvasRef"
    class="siri-aurora-canvas pointer-events-none"
    data-renderer="webgl"
    aria-hidden="true"
  />
  <canvas
    v-else
    ref="canvas2dRef"
    class="siri-aurora-canvas pointer-events-none"
    data-renderer="2d"
    aria-hidden="true"
  />
</template>
