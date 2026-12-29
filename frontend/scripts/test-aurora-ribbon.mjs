import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { parse, compileScript, compileTemplate } from "../node_modules/@vue/compiler-sfc/dist/compiler-sfc.cjs.js";
import { build } from "../node_modules/esbuild/lib/main.js";

const sfcPath = path.resolve("frontend/src/components/SiriAuroraRibbon.vue");
const sfcSrc = fs.readFileSync(sfcPath, "utf8");

// 1. Static Khronos GLSL ES 1.00 compliance checks (§8.2 & §8.3)
{
  const fragMatch = sfcSrc.match(/const FRAG_SRC = `([\s\S]*?)`;/);
  assert.ok(fragMatch, "FRAG_SRC must be present in SiriAuroraRibbon.vue");
  const frag = fragMatch[1];

  // §8.2: no pow(expr, 2.0) where expr can be negative; all fractional pow() must guard base >= positive epsilon
  const powCalls = [...frag.matchAll(/pow\s*\(([^;]+?)\)/g)].map((m) => m[0]);
  for (const call of powCalls) {
    assert.ok(
      call.includes("max("),
      `GLSL ES 1.00 §8.2 violation: unguarded pow() call found: ${call}`,
    );
  }

  // §8.3: every smoothstep(edge0, edge1, x) with numeric literals MUST satisfy edge0 < edge1
  const smoothsteps = [...frag.matchAll(/smoothstep\s*\(\s*([-+]?\d*\.?\d+)\s*,\s*([-+]?\d*\.?\d+)\s*,/g)];
  assert.ok(smoothsteps.length >= 6, "Expected smoothstep calls in FRAG_SRC");
  for (const [, e0Str, e1Str] of smoothsteps) {
    const e0 = Number(e0Str);
    const e1 = Number(e1Str);
    assert.ok(
      e0 < e1,
      `GLSL ES 1.00 §8.3 violation: reversed smoothstep(${e0Str}, ${e1Str}, ...)`,
    );
  }
}

// 2. Runtime SFC lifecycle checks: WebGL shader compile failure -> separate pristine 2D canvas fallback,
//    plus webglcontextlost / webglcontextrestored RAF restart & clean unmount!
const { descriptor } = parse(sfcSrc, { filename: "SiriAuroraRibbon.vue" });
const compiledScript = compileScript(descriptor, { id: "siri-aurora-test" });
const compiledTemplate = compileTemplate({
  source: descriptor.template.content,
  filename: "SiriAuroraRibbon.vue",
  id: "siri-aurora-test",
  compilerOptions: { bindingMetadata: compiledScript.bindings },
});

const bundle = await build({
  stdin: {
    contents: `
      import * as Vue from "vue";
      ${compiledScript.content.replace("export default", "const __sfc__ =")}
      ${compiledTemplate.code.replace("export function render", "function __render")}
      __sfc__.render = __render;
      export { Vue, __sfc__ as SiriAuroraRibbon };
    `,
    resolveDir: "frontend",
    loader: "ts",
  },
  bundle: true,
  format: "esm",
  write: false,
});

const { Vue, SiriAuroraRibbon } = await import(
  "data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64")
);

function createFakeDOM({ failShaderCompile = false } = {}) {
  const rafCallbacks = new Map();
  let nextRafId = 1;
  let nowMs = 100;
  let draw2dCount = 0;
  let drawGlCount = 0;
  let loseContextCount = 0;
  let compileAttempts = 0;
  const createdCanvases = [];

  class FakeElement {
    constructor(tag) {
      this.tagName = tag.toUpperCase();
      this.children = [];
      this.parentNode = null;
      this.attrs = {};
      this.listeners = new Map();
      this._contextMode = null; // HTML5 single-context lock per <canvas> element
      this._glLost = false;
      this.width = 0;
      this.height = 0;
      if (this.tagName === "CANVAS") createdCanvases.push(this);
    }
    setAttribute(k, v) {
      this.attrs[k] = String(v);
    }
    removeAttribute(k) {
      delete this.attrs[k];
    }
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    insertBefore(child, anchor) {
      child.parentNode = this;
      const idx = anchor ? this.children.indexOf(anchor) : -1;
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      child.parentNode = null;
      return child;
    }
    get nextSibling() {
      if (!this.parentNode) return null;
      const idx = this.parentNode.children.indexOf(this);
      return idx >= 0 && idx + 1 < this.parentNode.children.length ? this.parentNode.children[idx + 1] : null;
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }
    removeEventListener(type, fn) {
      this.listeners.set(type, (this.listeners.get(type) || []).filter((f) => f !== fn));
    }
    dispatch(type, ev = {}) {
      ev.preventDefault = ev.preventDefault || (() => {});
      for (const fn of [...(this.listeners.get(type) || [])]) fn(ev);
    }
    getContext(kind) {
      // Faithfully enforce HTML5 canvas single-context lock: once "webgl" is created on a canvas,
      // requesting "2d" on the SAME canvas element MUST return null!
      if (this._contextMode && this._contextMode !== kind) {
        return null;
      }
      this._contextMode = kind;
      if (kind === "webgl") {
        const self = this;
        return {
          VERTEX_SHADER: 1,
          FRAGMENT_SHADER: 2,
          COMPILE_STATUS: 3,
          LINK_STATUS: 4,
          ARRAY_BUFFER: 5,
          STATIC_DRAW: 6,
          FLOAT: 7,
          COLOR_BUFFER_BIT: 8,
          TRIANGLES: 9,
          isContextLost: () => self._glLost,
          createShader: () => ({}),
          shaderSource() {},
          compileShader() {
            compileAttempts += 1;
          },
          getShaderParameter: (_s, p) => (p === 3 ? !failShaderCompile : true),
          deleteShader() {},
          createProgram: () => ({}),
          attachShader() {},
          linkProgram() {},
          getProgramParameter: () => true,
          deleteProgram() {},
          createBuffer: () => ({}),
          bindBuffer() {},
          bufferData() {},
          deleteBuffer() {},
          getAttribLocation: () => 0,
          useProgram() {},
          enableVertexAttribArray() {},
          vertexAttribPointer() {},
          getUniformLocation: () => ({}),
          viewport() {},
          clearColor() {},
          clear() {},
          uniform1f() {},
          drawArrays() {
            drawGlCount += 1;
          },
          getExtension: (name) =>
            name === "WEBGL_lose_context"
              ? {
                  loseContext() {
                    loseContextCount += 1;
                  },
                }
              : null,
        };
      }
      if (kind === "2d") {
        return {
          clearRect() {},
          createLinearGradient: () => ({ addColorStop() {} }),
          beginPath() {},
          moveTo() {},
          lineTo() {},
          save() {},
          restore() {},
          stroke() {
            draw2dCount += 1;
          },
        };
      }
      return null;
    }
  }

  class FakeComment {
    constructor(text) {
      this.text = text;
      this.parentNode = null;
    }
    get nextSibling() {
      if (!this.parentNode) return null;
      const idx = this.parentNode.children.indexOf(this);
      return idx >= 0 && idx + 1 < this.parentNode.children.length ? this.parentNode.children[idx + 1] : null;
    }
  }

  const fakeWin = {
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame(fn) {
      const id = nextRafId++;
      rafCallbacks.set(id, fn);
      return id;
    },
    cancelAnimationFrame(id) {
      rafCallbacks.delete(id);
    },
  };
  globalThis.window = fakeWin;
  globalThis.performance = { now: () => nowMs };

  const renderer = Vue.createRenderer({
    patchProp(el, key, _prev, next) {
      if (next == null) el.removeAttribute(key);
      else el.setAttribute(key, next);
    },
    insert(child, parent, anchor) {
      parent.insertBefore(child, anchor || null);
    },
    remove(child) {
      child.parentNode?.removeChild(child);
    },
    createElement(tag) {
      return new FakeElement(tag);
    },
    createText(text) {
      return new FakeComment(text);
    },
    createComment(text) {
      return new FakeComment(text);
    },
    setText() {},
    setElementText() {},
    parentNode(node) {
      return node.parentNode;
    },
    nextSibling(node) {
      return node.nextSibling;
    },
  });

  function stepRaf(dtMs = 32) {
    nowMs += dtMs;
    const batch = [...rafCallbacks.entries()];
    rafCallbacks.clear();
    for (const [, fn] of batch) fn(nowMs);
  }

  return {
    root: new FakeElement("div"),
    renderer,
    createdCanvases,
    rafCallbacks,
    stepRaf,
    stats: () => ({ draw2dCount, drawGlCount, loseContextCount, compileAttempts }),
  };
}

// Case A: WebGL context acquired, but shader compile fails -> MUST mount a brand-new 2D canvas and draw!
{
  const env = createFakeDOM({ failShaderCompile: true });
  const app = env.renderer.createApp({
    render: () => Vue.h(SiriAuroraRibbon, { phase: "listening", audioLevel: 0.3 }),
  });
  app.mount(env.root);
  await Vue.nextTick();
  await Vue.nextTick();

  assert.equal(env.createdCanvases.length, 2, "Must create a separate pristine <canvas> for 2D fallback");
  assert.equal(env.createdCanvases[0]._contextMode, "webgl");
  assert.equal(env.createdCanvases[1]._contextMode, "2d");
  assert.equal(env.createdCanvases[1].attrs["data-renderer"], "2d");
  assert.ok(env.stats().draw2dCount > 0, "2D fallback must draw initial frame");
  assert.ok(env.rafCallbacks.size > 0, "2D fallback must run animation loop");

  const before = env.stats().draw2dCount;
  env.stepRaf(32);
  assert.ok(env.stats().draw2dCount > before, "2D fallback must continue drawing on RAF");

  app.unmount();
  assert.equal(env.rafCallbacks.size, 0, "Unmount must cancel RAF");
}

// Case B: WebGL succeeds -> webglcontextlost stops RAF -> webglcontextrestored recompiles & restarts RAF!
{
  const env = createFakeDOM({ failShaderCompile: false });
  const app = env.renderer.createApp({
    render: () => Vue.h(SiriAuroraRibbon, { phase: "thinking", audioLevel: 0 }),
  });
  app.mount(env.root);
  await Vue.nextTick();

  assert.equal(env.createdCanvases.length, 1);
  const glCanvas = env.createdCanvases[0];
  assert.equal(glCanvas._contextMode, "webgl");
  assert.ok(env.stats().drawGlCount > 0);
  assert.ok(env.rafCallbacks.size > 0);

  // Dispatch webglcontextlost -> RAF stops cleanly
  glCanvas._glLost = true;
  glCanvas.dispatch("webglcontextlost");
  assert.equal(env.rafCallbacks.size, 0, "webglcontextlost must stop RAF");

  // Dispatch webglcontextrestored -> recompiles shaders & restarts RAF!
  const drawsBeforeRestore = env.stats().drawGlCount;
  const compilesBeforeRestore = env.stats().compileAttempts;
  glCanvas._glLost = false;
  glCanvas.dispatch("webglcontextrestored");
  assert.ok(env.stats().compileAttempts > compilesBeforeRestore, "webglcontextrestored must recompile shaders");
  assert.ok(env.stats().drawGlCount > drawsBeforeRestore, "webglcontextrestored must redraw immediately");
  assert.ok(env.rafCallbacks.size > 0, "webglcontextrestored must restart RAF");

  env.stepRaf(32);
  assert.ok(env.stats().drawGlCount > drawsBeforeRestore + 1, "Restored WebGL must continue animating");

  app.unmount();
  assert.equal(env.rafCallbacks.size, 0, "Unmount must stop RAF");
  assert.ok(env.stats().loseContextCount > 0, "Unmount must release WebGL context");
}

console.log("aurora-ribbon: 3/3 passed");
