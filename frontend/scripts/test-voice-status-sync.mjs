import assert from "node:assert/strict";
import { build } from "../node_modules/esbuild/lib/main.js";

const storage = new Map();
globalThis.localStorage = {
  getItem: (k) => storage.get(k) ?? null,
  setItem: (k, v) => storage.set(k, String(v)),
  removeItem: (k) => storage.delete(k),
};
globalThis.document = {
  documentElement: { dataset: {}, style: { setProperty() {} } },
};
let mockFetchImpl = async () => ({
  ok: true,
  status: 200,
  json: async () => ({}),
});
globalThis.fetch = (...args) => mockFetchImpl(...args);
globalThis.window = {
  location: { protocol: "http:", host: "127.0.0.1:8765", hostname: "127.0.0.1" },
  setTimeout: globalThis.setTimeout.bind(globalThis),
  clearTimeout: globalThis.clearTimeout.bind(globalThis),
};

const res = await build({
  stdin: {
    contents: `
      export { createPinia, setActivePinia } from "pinia";
      export { useAppStore } from "./src/stores/app.ts";
      export {
        createVoiceStatusController,
        deriveVoiceStatusPresentation,
        deriveStandbyVoiceHint,
        isVoiceStatusTransitioning,
      } from "./src/utils/voiceStatusSync.ts";
    `,
    resolveDir: "frontend",
    loader: "ts",
  },
  bundle: true,
  format: "esm",
  write: false,
});
const mod = await import(
  "data:text/javascript;base64," + Buffer.from(res.outputFiles[0].text).toString("base64")
);
const {
  createPinia,
  setActivePinia,
  useAppStore,
  createVoiceStatusController,
  deriveVoiceStatusPresentation,
  deriveStandbyVoiceHint,
  isVoiceStatusTransitioning,
} = mod;

function freshStore() {
  setActivePinia(createPinia());
  return useAppStore();
}

function mockSockets() {
  const sockets = [];
  globalThis.WebSocket = class {
    static OPEN = 1;
    static CONNECTING = 0;
    readyState = 1;
    constructor() { sockets.push(this); }
    close() { this.readyState = 3; }
    sendEvent(type, payload) {
      this.onmessage({ data: JSON.stringify({ type, payload }) });
    }
  };
  return sockets;
}

let passed = 0;
async function test(name, fn) {
  await fn();
  passed += 1;
}

// 1. Local save immediately refreshes voiceStatus (no tab switch needed)
await test("local save refreshes voiceStatus immediately", async () => {
  const store = freshStore();
  let statusCalls = 0;
  let currentWord = "小喵小喵";
  mockFetchImpl = async (url, init) => {
    const u = String(url);
    if (u.includes("/api/system/config") && init?.method === "PATCH") {
      const patch = JSON.parse(init.body);
      currentWord = patch.voice.wake_word;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ...store.config,
          voice: { ...store.config.voice, wake_word: currentWord },
          _config_epoch: "e1",
          _config_revision: 1,
        }),
      };
    }
    if (u.includes("/api/voice/status")) {
      statusCalls += 1;
      const engine = currentWord === "小喵小喵" ? "mdtc-onnx" : "sherpa-onnx";
      return {
        ok: true,
        status: 200,
        json: async () => ({
          kws_running: true,
          kws_state: "running",
          wake_word: currentWord,
          configured_wake_word: currentWord,
          configured_kws_engine: engine,
          active_wake_word: currentWord,
          active_kws_engine: engine,
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  await store.refreshVoiceStatus();
  assert.equal(store.voiceStatus.active_wake_word, "小喵小喵");
  await store.patchConfig({ voice: { wake_word: "你好管家" } });
  assert.equal(statusCalls, 2);
  assert.equal(store.voiceStatus.active_wake_word, "你好管家");
  assert.equal(store.voiceStatus.active_kws_engine, "sherpa-onnx");
  const pres = deriveVoiceStatusPresentation(store.voiceStatus, store.config.voice);
  assert.equal(pres.phase, "running");
  assert.match(pres.pillText, /唤醒监听中 · 你好管家 \(sherpa-onnx\)/);
});

// 2. Remote WS config broadcast refreshes voiceStatus & WS voice_status overrides stale HTTP
await test("remote WS config and voice_status preempt stale HTTP response", async () => {
  const sockets = mockSockets();
  const store = freshStore();
  let resolveSlowHttp;
  mockFetchImpl = async (url, init) => {
    if (String(url).includes("/api/voice/status")) {
      return await new Promise((resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
        resolveSlowHttp = () =>
          resolve({
            ok: true,
            status: 200,
            json: async () => ({
              kws_running: true,
              kws_state: "running",
              wake_word: "小喵小喵",
              active_wake_word: "小喵小喵",
              active_kws_engine: "mdtc-onnx",
            }),
          });
      });
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  store.reconnectWebSocket();
  const sock = sockets.at(-1);
  // Remote client updates wake word over WS config -> starts slow HTTP /api/voice/status
  sock.sendEvent("config", {
    ...store.config,
    voice: { ...store.config.voice, wake_word: "你好管家" },
    _config_epoch: "e2",
    _config_revision: 5,
  });
  // Before slow HTTP resolves, backend pushes fresher WS voice_status (running new word)
  sock.sendEvent("voice_status", {
    kws_running: true,
    kws_state: "running",
    wake_word: "你好管家",
    configured_wake_word: "你好管家",
    configured_kws_engine: "sherpa-onnx",
    active_wake_word: "你好管家",
    active_kws_engine: "sherpa-onnx",
  });
  assert.equal(store.voiceStatus.active_wake_word, "你好管家");
  // Now resolve the stale HTTP response -> MUST NOT overwrite newer WS status
  resolveSlowHttp?.();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(store.voiceStatus.active_wake_word, "你好管家");
  assert.equal(store.voiceStatus.active_kws_engine, "sherpa-onnx");
});

// 3. Delayed startup: starting -> starting -> running converges and stops polling
await test("delayed startup distinguishes switching vs ready and stops polling", async () => {
  const voiceCfg = {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好管家",
    mdtc_threshold: 0.55,
    sherpa_threshold: 0.25,
  };
  const sequence = [
    {
      kws_running: false,
      kws_starting: true,
      kws_state: "starting",
      kws_model_ready: true,
      kws_error: "",
      wake_word: "你好管家",
      configured_wake_word: "你好管家",
      configured_kws_engine: "sherpa-onnx",
      active_wake_word: "",
      active_kws_engine: "",
    },
    {
      kws_running: false,
      kws_starting: true,
      kws_state: "starting",
      kws_model_ready: true,
      kws_error: "",
      wake_word: "你好管家",
      configured_wake_word: "你好管家",
      configured_kws_engine: "sherpa-onnx",
      active_wake_word: "",
      active_kws_engine: "",
    },
    {
      kws_running: true,
      kws_starting: false,
      kws_state: "running",
      kws_model_ready: true,
      kws_error: "",
      wake_word: "你好管家",
      configured_wake_word: "你好管家",
      configured_kws_engine: "sherpa-onnx",
      active_wake_word: "你好管家",
      active_kws_engine: "sherpa-onnx",
    },
  ];
  let idx = 0;
  const seen = [];
  const timers = [];
  const controller = createVoiceStatusController({
    fetchStatus: async () => sequence[Math.min(idx++, sequence.length - 1)],
    getVoiceConfig: () => voiceCfg,
    onStatus: (st) => seen.push(st),
    pollDelaysMs: [10, 10, 10, 10],
    setTimer: (fn) => {
      const id = { fn, cleared: false };
      timers.push(id);
      return id;
    },
    clearTimer: (id) => { id.cleared = true; },
  });

  await controller.activate();
  assert.equal(seen.length, 1);
  assert.equal(deriveVoiceStatusPresentation(seen[0], voiceCfg).phase, "starting");
  assert.match(deriveVoiceStatusPresentation(seen[0], voiceCfg).pillText, /唤醒切换中 · 你好管家/);
  assert.equal(deriveVoiceStatusPresentation(seen[0], voiceCfg).activeWakeWord, "");
  assert.equal(controller.getState().polling, true);

  // Tick 1 -> still starting
  timers[0].fn();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(seen.length, 2);
  assert.equal(controller.getState().polling, true);

  // Tick 2 -> converges to running and stops scheduling timers
  timers[1].fn();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(seen.length, 3);
  const finalPres = deriveVoiceStatusPresentation(seen[2], voiceCfg);
  assert.equal(finalPres.phase, "running");
  assert.match(finalPres.pillText, /唤醒监听中 · 你好管家 \(sherpa-onnx\)/);
  assert.equal(controller.getState().polling, false);
  assert.equal(timers.length, 2);
});

// 4. Delayed failure: starting -> error stops polling and keeps configured vs active distinct
await test("delayed failure converges to error without conflating configured and active engine", async () => {
  const voiceCfg = {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好管家",
    mdtc_threshold: 0.55,
    sherpa_threshold: 0.25,
  };
  const sequence = [
    {
      kws_running: false,
      kws_starting: true,
      kws_state: "starting",
      kws_model_ready: true,
      kws_error: "",
      wake_word: "你好管家",
      configured_wake_word: "你好管家",
      configured_kws_engine: "sherpa-onnx",
      active_wake_word: "",
      active_kws_engine: "",
    },
    {
      kws_running: false,
      kws_starting: false,
      kws_state: "error",
      kws_model_ready: false,
      kws_error: "自定义唤醒词「你好管家」需要 sherpa-onnx 引擎",
      wake_word: "你好管家",
      configured_wake_word: "你好管家",
      configured_kws_engine: "",
      active_wake_word: "",
      active_kws_engine: "",
    },
  ];
  let idx = 0;
  const seen = [];
  const timers = [];
  const controller = createVoiceStatusController({
    fetchStatus: async () => sequence[Math.min(idx++, sequence.length - 1)],
    getVoiceConfig: () => voiceCfg,
    onStatus: (st) => seen.push(st),
    pollDelaysMs: [10, 10],
    setTimer: (fn) => {
      const id = { fn, cleared: false };
      timers.push(id);
      return id;
    },
    clearTimer: (id) => { id.cleared = true; },
  });

  await controller.activate();
  assert.equal(deriveVoiceStatusPresentation(seen[0], voiceCfg).phase, "starting");
  timers[0].fn();
  await Promise.resolve();
  await Promise.resolve();
  const errPres = deriveVoiceStatusPresentation(seen[1], voiceCfg);
  assert.equal(errPres.phase, "error");
  assert.match(errPres.pillText, /sherpa-onnx/);
  assert.equal(errPres.activeWakeWord, "");
  assert.equal(errPres.engineBadge, "未就绪");
  assert.equal(controller.getState().polling, false);
  assert.equal(timers.length, 1);
});

// 5. Out-of-order response & deactivate abort/cleanup (no stale overwrite, no off-page leak)
await test("stale responses ignored and deactivate aborts in-flight + clears timers", async () => {
  const voiceCfg = {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好管家",
    mdtc_threshold: 0.55,
    sherpa_threshold: 0.25,
  };
  const pending = [];
  const timers = [];
  const seen = [];
  const controller = createVoiceStatusController({
    fetchStatus: (signal) =>
      new Promise((resolve, reject) => {
        const entry = { signal, resolve, reject, aborted: false };
        signal.addEventListener("abort", () => {
          entry.aborted = true;
          reject(new DOMException("Aborted", "AbortError"));
        });
        pending.push(entry);
      }),
    getVoiceConfig: () => voiceCfg,
    onStatus: (st) => seen.push(st),
    pollDelaysMs: [10, 10],
    setTimer: (fn) => {
      const id = { fn, cleared: false };
      timers.push(id);
      return id;
    },
    clearTimer: (id) => { id.cleared = true; },
  });

  const p1 = controller.activate();
  assert.equal(pending.length, 1);
  // Second refresh supersedes first -> first must be aborted
  const p2 = controller.refreshNow();
  assert.equal(pending.length, 2);
  assert.equal(pending[0].aborted, true);
  // Resolve #2 as starting -> arms timer
  pending[1].resolve({
    kws_running: false,
    kws_starting: true,
    kws_state: "starting",
    wake_word: "你好管家",
    configured_wake_word: "你好管家",
    configured_kws_engine: "sherpa-onnx",
  });
  await Promise.all([p1, p2]);
  assert.equal(seen.length, 1);
  assert.equal(timers.length, 1);
  assert.equal(timers[0].cleared, false);

  // Leave page -> clears timer, and firing stale timer does nothing
  controller.deactivate();
  assert.equal(timers[0].cleared, true);
  assert.equal(controller.getState().polling, false);
  timers[0].fn();
  assert.equal(pending.length, 2);

  // Re-activate, then deactivate while request #3 is in-flight -> aborted & ignored
  const p3 = controller.activate();
  assert.equal(pending.length, 3);
  controller.deactivate();
  assert.equal(pending[2].aborted, true);
  await p3;
  assert.equal(seen.length, 1);
});

// 6. Bounded polling cap prevents unbounded polling when stuck starting
await test("bounded polling stops after max attempts", async () => {
  const voiceCfg = {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好管家",
    mdtc_threshold: 0.55,
    sherpa_threshold: 0.25,
  };
  let fetches = 0;
  const timers = [];
  const controller = createVoiceStatusController({
    fetchStatus: async () => {
      fetches += 1;
      return {
        kws_running: false,
        kws_starting: true,
        kws_state: "starting",
        wake_word: "你好管家",
        configured_wake_word: "你好管家",
        configured_kws_engine: "sherpa-onnx",
      };
    },
    getVoiceConfig: () => voiceCfg,
    onStatus: () => {},
    pollDelaysMs: [10, 10, 10],
    setTimer: (fn) => {
      const id = { fn, cleared: false };
      timers.push(id);
      return id;
    },
    clearTimer: (id) => { id.cleared = true; },
  });

  await controller.activate();
  for (let i = 0; i < 3; i++) {
    assert.equal(timers.length, i + 1);
    timers[i].fn();
    await Promise.resolve();
    await Promise.resolve();
  }
  assert.equal(fetches, 4); // 1 initial + 3 bounded retries
  assert.equal(timers.length, 3); // NO 4th timer scheduled!
  assert.equal(controller.getState().polling, false);
  assert.equal(controller.getState().pollExhausted, true);
});

// 7. Standby hint never misleads about inactive/failed/switching wake word
await test("standby hint reflects active running wake word only", async () => {
  const baseCfg = {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好管家",
    mdtc_threshold: 0.55,
    sherpa_threshold: 0.25,
  };
  // Running with active word -> shows active word (NOT mismatched configured word)
  assert.equal(
    deriveStandbyVoiceHint(
      { kws_running: true, kws_state: "running", wake_word: "小喵小喵", active_wake_word: "小喵小喵" },
      baseCfg,
    ),
    "说 “小喵小喵” 或点击语音球发起控制",
  );
  // Failed custom word -> does NOT tell user to say "你好管家"
  const failedHint = deriveStandbyVoiceHint(
    { kws_running: false, kws_state: "error", kws_error: "缺少 sherpa", wake_word: "你好管家", active_wake_word: "" },
    baseCfg,
  );
  assert.ok(!failedHint.includes("你好管家"));
  assert.match(failedHint, /未就绪/);

  // Starting / switching -> shows switching hint
  const switchingHint = deriveStandbyVoiceHint(
    { kws_running: false, kws_starting: true, kws_state: "starting", wake_word: "你好管家", active_wake_word: "" },
    baseCfg,
  );
  assert.ok(!switchingHint.includes("你好管家"));
  assert.match(switchingHint, /切换中/);

  // Disabled KWS / disabled voice
  assert.match(
    deriveStandbyVoiceHint({ kws_running: false, kws_state: "stopped", wake_word: "小喵小喵" }, { ...baseCfg, kws_enabled: false }),
    /已关闭/,
  );
  assert.match(
    deriveStandbyVoiceHint({ kws_running: false, kws_state: "stopped", wake_word: "小喵小喵" }, { ...baseCfg, enabled: false }),
    /已停用/,
  );

  // Transition detection catches WS-config-before-listener race (old active word != new configured word)
  assert.equal(
    isVoiceStatusTransitioning(
      { kws_running: true, kws_state: "running", wake_word: "小喵小喵", active_wake_word: "小喵小喵" },
      baseCfg,
    ),
    true,
  );
});

// 8. Transient GET failure during switching continues bounded retries and recovers on next poll;
//    repeated GET failures exhaust retry budget and surface explicit failure hint.
await test("transient GET failure during switching retries boundedly and recovers or surfaces exhaustion", async () => {
  const voiceCfg = {
    enabled: true,
    kws_enabled: true,
    wake_word: "你好管家",
    mdtc_threshold: 0.55,
    sherpa_threshold: 0.25,
  };
  const startingStatus = {
    kws_running: false,
    kws_starting: true,
    kws_state: "starting",
    kws_model_ready: true,
    kws_error: "",
    wake_word: "你好管家",
    configured_wake_word: "你好管家",
    configured_kws_engine: "sherpa-onnx",
    active_wake_word: "",
    active_kws_engine: "",
  };
  const runningStatus = {
    kws_running: true,
    kws_starting: false,
    kws_state: "running",
    kws_model_ready: true,
    kws_error: "",
    wake_word: "你好管家",
    configured_wake_word: "你好管家",
    configured_kws_engine: "sherpa-onnx",
    active_wake_word: "你好管家",
    active_kws_engine: "sherpa-onnx",
  };

  // Part A: starting -> transient network error -> next poll recovers to running
  let stepA = 0;
  const seenA = [];
  const timersA = [];
  let errorsA = 0;
  const ctrlA = createVoiceStatusController({
    fetchStatus: async () => {
      stepA += 1;
      if (stepA === 1) return startingStatus;
      if (stepA === 2) throw new Error("transient network glitch");
      return runningStatus;
    },
    getVoiceConfig: () => voiceCfg,
    onStatus: (st) => seenA.push(st),
    onError: () => { errorsA += 1; },
    pollDelaysMs: [10, 10, 10],
    setTimer: (fn) => {
      const id = { fn, cleared: false };
      timersA.push(id);
      return id;
    },
    clearTimer: (id) => { id.cleared = true; },
  });

  await ctrlA.activate();
  assert.equal(seenA.length, 1);
  assert.equal(ctrlA.getState().polling, true);
  assert.equal(timersA.length, 1);

  // Poll #1 hits transient network failure -> MUST keep consuming bounded retries (NOT stop with pollExhausted=false!)
  timersA[0].fn();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(errorsA, 1);
  assert.equal(ctrlA.getState().polling, true);
  assert.equal(ctrlA.getState().pollExhausted, false);
  assert.equal(ctrlA.getState().lastPollFailed, true);
  assert.equal(timersA.length, 2);

  // Poll #2 succeeds -> converges cleanly to running and clears failure/polling state
  timersA[1].fn();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(seenA.length, 2);
  assert.equal(seenA[1].active_wake_word, "你好管家");
  assert.equal(ctrlA.getState().polling, false);
  assert.equal(ctrlA.getState().pollExhausted, false);
  assert.equal(ctrlA.getState().lastPollFailed, false);
  assert.equal(timersA.length, 2);

  // Part B: starting -> repeated network errors hit cap -> pollExhausted=true + explicit failure prompt
  let stepB = 0;
  const timersB = [];
  let lastStatusB = null;
  const ctrlB = createVoiceStatusController({
    fetchStatus: async () => {
      stepB += 1;
      if (stepB === 1) return startingStatus;
      throw new Error("network down");
    },
    getVoiceConfig: () => voiceCfg,
    onStatus: (st) => { lastStatusB = st; },
    pollDelaysMs: [10, 10],
    setTimer: (fn) => {
      const id = { fn, cleared: false };
      timersB.push(id);
      return id;
    },
    clearTimer: (id) => { id.cleared = true; },
  });

  await ctrlB.activate();
  assert.equal(timersB.length, 1);
  timersB[0].fn();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(timersB.length, 2);
  assert.equal(ctrlB.getState().polling, true);
  timersB[1].fn();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(timersB.length, 2); // bounded cap reached, no 3rd timer!
  assert.equal(ctrlB.getState().polling, false);
  assert.equal(ctrlB.getState().pollExhausted, true);
  assert.equal(ctrlB.getState().lastPollFailed, true);
  const exhaustedPres = deriveVoiceStatusPresentation(lastStatusB, voiceCfg, {
    pollExhausted: ctrlB.getState().pollExhausted,
    lastPollFailed: ctrlB.getState().lastPollFailed,
  });
  assert.equal(exhaustedPres.switching, false);
  assert.match(exhaustedPres.pillText, /同步失败.*请稍后刷新/);
});

console.log(`voice-status-sync: ${passed}/${passed} passed`);
