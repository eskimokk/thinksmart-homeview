import assert from "node:assert/strict";
import { build } from "../node_modules/esbuild/lib/main.js";

// Minimal DOM & storage shims so Pinia app store runs cleanly in Node.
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
    contents: `export { createPinia, setActivePinia } from "pinia";\nexport { useAppStore } from "./src/stores/app.ts";`,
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
const { createPinia, setActivePinia, useAppStore } = mod;

// Helper to create a fresh store instance per scenario
function freshStore() {
  setActivePinia(createPinia());
  return useAppStore();
}

function mockSockets() {
  const sockets = [];
  globalThis.WebSocket = class {
    static OPEN = 1;
    static CONNECTING = 0;
    readyState = 0;
    constructor() { sockets.push(this); }
    close() { this.readyState = 3; }
    sendEvent(type, payload) {
      this.onmessage({ data: JSON.stringify({ type, payload }) });
    }
  };
  return sockets;
}

// 1. Close Turn A (turn_id=10) -> queued A partial (listening) & A done MUST NOT reopen overlay;
//    new hands-free wake Turn B (turn_id=11) MUST open normally and show Turn B's done.
{
  const store = freshStore();
  store.setVoiceState({ state: "listening", text: "我在哦！", turn_id: 10 }, { source: "ws" });
  assert.equal(store.voice.visible, true);

  store.closeVoiceOverlay();
  assert.equal(store.voice.visible, false);

  // Late WS partial listening + thinking + done from dismissed Turn A (turn_id=10)
  store.setVoiceState({ state: "listening", text: "今天天", turn_id: 10 }, { source: "ws" });
  assert.equal(store.voice.visible, false);
  store.setVoiceState({ state: "thinking", text: "今天天气", turn_id: 10 }, { source: "ws" });
  assert.equal(store.voice.visible, false);
  store.setVoiceState({ state: "done", text: "今天天气", reply: "晴 24°", turn_id: 10 }, { source: "ws" });
  assert.equal(store.voice.visible, false);

  // New hands-free wake Turn B (turn_id=11) opens cleanly!
  store.setVoiceState({ state: "listening", text: "我在哦！", turn_id: 11 }, { source: "ws" });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.state, "listening");
  store.setVoiceState({ state: "done", text: "暂停", reply: "已暂停", turn_id: 11 }, { source: "ws" });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.reply, "已暂停");
}

// 2. Text command A HTTP response is delayed; hands-free Turn B starts via WS listening -> thinking;
//    A's late HTTP response arrives -> MUST NOT overwrite Turn B!
{
  const store = freshStore();
  let resolveCmdA;
  mockFetchImpl = async (url) => {
    if (String(url).includes("/api/voice/command")) {
      return await new Promise((resolve) => {
        resolveCmdA = () =>
          resolve({
            ok: true,
            status: 200,
            json: async () => ({ ok: true, turn_id: 20, reply: "A 的旧回复", actions: [] }),
          });
      });
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  const cmdAPromise = store.sendVoiceText("降低音量");
  assert.equal(store.voice.state, "thinking");
  assert.equal(store.voice.text, "降低音量");

  // Meanwhile, hands-free Turn B (turn_id=21) starts over WS
  store.setVoiceState({ state: "listening", text: "我在哦！", turn_id: 21 }, { source: "ws" });
  store.setVoiceState({ state: "thinking", text: "明天天气", turn_id: 21 }, { source: "ws" });
  assert.equal(store.voice.state, "thinking");
  assert.equal(store.voice.text, "明天天气");

  // Now A's delayed HTTP response resolves -> MUST be dropped!
  resolveCmdA();
  await cmdAPromise;
  assert.equal(store.voice.state, "thinking");
  assert.equal(store.voice.text, "明天天气");
  assert.equal(store.voice.reply, "");
}

// 3. Normal text command A where WS delivers thinking (turn_id=30) then drops -> HTTP done (turn_id=30) STILL applies!
{
  const store = freshStore();
  let resolveCmd;
  mockFetchImpl = async (url) => {
    if (String(url).includes("/api/voice/command")) {
      return await new Promise((resolve) => {
        resolveCmd = () =>
          resolve({
            ok: true,
            status: 200,
            json: async () => ({ ok: true, turn_id: 30, reply: "音量已调至 40%", actions: [] }),
          });
      });
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  const p = store.sendVoiceText("降低音量");
  store.setVoiceState({ state: "thinking", text: "降低音量", turn_id: 30, turn_epoch: "ep-1" }, { source: "ws" });
  resolveCmd();
  await p;
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.state, "done");
  assert.equal(store.voice.reply, "音量已调至 40%");
}

// 4. Backend restart (new turn_epoch) resets turn watermarks; same-epoch reconnect keeps watermarks!
{
  const store = freshStore();
  store.setVoiceState({ state: "listening", text: "我在哦！", turn_id: 82, turn_epoch: "ep-old" }, { source: "ws" });
  store.closeVoiceOverlay();
  assert.equal(store.voice.visible, false);

  // Same epoch reconnect with old turn_id <= 82 -> still dropped
  store.setVoiceState({ state: "listening", text: "旧进程", turn_id: 82, turn_epoch: "ep-old" }, { source: "ws" });
  assert.equal(store.voice.visible, false);

  // Backend restarts with new epoch "ep-new" and turn_id=1 -> MUST open and complete!
  store.setVoiceState({ state: "listening", text: "我在哦！", turn_id: 1, turn_epoch: "ep-new" }, { source: "ws" });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.state, "listening");
  store.setVoiceState({ state: "done", text: "开灯", reply: "已打开", turn_id: 1, turn_epoch: "ep-new" }, { source: "ws" });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.reply, "已打开");
}

// 5. Close BEFORE first server frame arrives for a local text command -> its late WS thinking/done (turn 2)
//    carrying client_turn_id MUST be dropped, while genuine new Turn 3 opens cleanly!
{
  const store = freshStore();
  store.setVoiceState({ state: "done", text: "旧", reply: "旧回复", turn_id: 1, turn_epoch: "ep-1" }, { source: "ws" });

  let capturedCid = "";
  let resolveCmd2;
  mockFetchImpl = async (url, init) => {
    if (String(url).includes("/api/voice/command")) {
      const body = JSON.parse(String(init?.body || "{}"));
      capturedCid = body.client_turn_id;
      return await new Promise((resolve) => {
        resolveCmd2 = () =>
          resolve({
            ok: true,
            status: 200,
            json: async () => ({
              ok: true,
              turn_id: 2,
              turn_epoch: "ep-1",
              client_turn_id: capturedCid,
              reply: "已打开音乐",
              actions: [],
            }),
          });
      });
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  const p2 = store.sendVoiceText("打开音乐");
  assert.ok(capturedCid);
  // User closes IMMEDIATELY before backend sends its first WS thinking frame!
  store.closeVoiceOverlay();
  assert.equal(store.voice.visible, false);

  // Late WS thinking & done for dismissed command 2 arrive -> MUST NOT reopen!
  store.setVoiceState(
    { state: "thinking", text: "打开音乐", turn_id: 2, turn_epoch: "ep-1", client_turn_id: capturedCid },
    { source: "ws" },
  );
  assert.equal(store.voice.visible, false);
  store.setVoiceState(
    { state: "done", text: "打开音乐", reply: "已打开音乐", turn_id: 2, turn_epoch: "ep-1", client_turn_id: capturedCid },
    { source: "ws" },
  );
  assert.equal(store.voice.visible, false);
  resolveCmd2();
  await p2;
  assert.equal(store.voice.visible, false);

  // Genuine new Turn 3 opens cleanly!
  store.setVoiceState({ state: "listening", text: "我在哦！", turn_id: 3, turn_epoch: "ep-1" }, { source: "ws" });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.state, "listening");
}

// 6. Old Turn 31 HTTP interrupted arriving AFTER hands-free Turn 32 started MUST NOT close or dismiss Turn 32!
{
  const store = freshStore();
  store.openVoiceOverlay();
  const oldCid = store.voice.client_turn_id;
  store.setVoiceState(
    { state: "listening", text: "请说话…", turn_id: 31, turn_epoch: "ep-1", client_turn_id: oldCid },
    { source: "ws" },
  );
  // New hands-free wake Turn 32 starts
  store.setVoiceState({ state: "listening", text: "我在哦！", turn_id: 32, turn_epoch: "ep-1" }, { source: "ws" });
  assert.equal(store.voice.turn_id, 32);

  // Late interrupted HTTP response for Turn 31 tries to dismiss -> MUST be ignored!
  store.dismissVoiceTurnIfActive({ turn_id: 31, turn_epoch: "ep-1", client_turn_id: oldCid });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.turn_id, 32);

  // Turn 32 progresses normally to thinking -> done!
  store.setVoiceState({ state: "thinking", text: "明天天气", turn_id: 32, turn_epoch: "ep-1" }, { source: "ws" });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.state, "thinking");
  store.setVoiceState({ state: "done", text: "明天天气", reply: "晴 26°", turn_id: 32, turn_epoch: "ep-1" }, { source: "ws" });
  assert.equal(store.voice.state, "done");
  assert.equal(store.voice.reply, "晴 26°");
}

// 7. Same-turn HTTP done MUST NOT be regressed by a delayed WS thinking frame, while same-turn done enrichment works!
{
  const store = freshStore();
  store.setVoiceState(
    { state: "done", text: "调低音量", reply: "音量已调至 50%", actions: [], turn_id: 40, turn_epoch: "ep-1" },
    { source: "local" },
  );
  store.pauseVoiceAutoHide();
  assert.equal(store.voicePinned, true);

  // Delayed WS thinking for the exact same turn_id=40 -> MUST be dropped!
  store.setVoiceState(
    { state: "thinking", text: "调低音量", turn_id: 40, turn_epoch: "ep-1" },
    { source: "ws" },
  );
  assert.equal(store.voice.state, "done");
  assert.equal(store.voice.reply, "音量已调至 50%");

  // Same-turn done enrichment (TTS failure suffix) updates reply while keeping voicePinned=true!
  store.setVoiceState(
    { state: "done", text: "调低音量", reply: "音量已调至 50%（语音播报失败）", actions: [{ tool: "audio_set_volume", args: {}, result: { volume: 50 } }], turn_id: 40, turn_epoch: "ep-1" },
    { source: "ws" },
  );
  assert.equal(store.voice.state, "done");
  assert.equal(store.voice.reply, "音量已调至 50%（语音播报失败）");
  assert.equal(store.voice.actions.length, 1);
  assert.equal(store.voicePinned, true);
}

// 8. Retired old epoch MUST NOT be reactivated by a late old-process HTTP response after new epoch B started!
{
  const store = freshStore();
  store.openVoiceOverlay();
  const oldCid = store.consumePendingManualClientTurnId();
  store.setVoiceState(
    { state: "listening", text: "请说话…", turn_id: 5, turn_epoch: "ep-old", client_turn_id: oldCid },
    { source: "ws" },
  );
  // Backend restarts -> new epoch "ep-new" wake word B arrives!
  store.setVoiceState(
    { state: "listening", text: "我在哦！", turn_id: 1, turn_epoch: "ep-new" },
    { source: "ws" },
  );
  assert.equal(store.voice.turn_epoch, "ep-new");
  assert.equal(store.voice.turn_id, 1);

  // Late HTTP response from old process "ep-old" arrives -> MUST be rejected (epoch stays "ep-new")!
  store.setVoiceState(
    { state: "done", text: "旧问题", reply: "旧进程回复", turn_id: 5, turn_epoch: "ep-old", client_turn_id: oldCid },
    { source: "local" },
  );
  assert.equal(store.voice.turn_epoch, "ep-new");
  assert.equal(store.voice.turn_id, 1);
  assert.equal(store.voice.state, "listening");
  assert.equal(store.voice.reply, "");

  // Also late local error without epoch for superseded oldCid MUST be dropped!
  store.setVoiceState(
    { state: "done", reply: "录音失败", client_turn_id: oldCid },
    { source: "local" },
  );
  assert.equal(store.voice.state, "listening");
  assert.equal(store.voice.turn_epoch, "ep-new");
}

// 9. Optimistic new local turn MUST NOT inherit previous done turn's server turn_id/epoch!
{
  const store = freshStore();
  store.setVoiceState(
    { state: "done", text: "旧指令", reply: "旧回复", turn_id: 10, turn_epoch: "ep-1", client_turn_id: "c-prev-1" },
    { source: "ws" },
  );
  assert.equal(store.voice.turn_id, 10);

  let resolveB;
  mockFetchImpl = async (url) => {
    if (String(url).includes("/api/voice/command")) {
      return await new Promise((resolve) => {
        resolveB = () => resolve({ ok: true, status: 200, json: async () => ({ ok: true, turn_id: 11, turn_epoch: "ep-1", reply: "B" }) });
      });
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };
  const pB = store.sendVoiceText("新指令");
  // Optimistic B MUST have turn_id=undefined (NOT 10!) and a brand-new client_turn_id != "c-prev-1"
  assert.equal(store.voice.turn_id, undefined);
  assert.equal(store.voice.turn_epoch, undefined);
  assert.ok(store.voice.client_turn_id && store.voice.client_turn_id !== "c-prev-1");
  store.closeVoiceOverlay();
  resolveB();
  await pB;
}

// 10. Two independent Pinia instances (phone vs kiosk) produce distinct client_turn_id prefixes (no collision)
//     AND consumePendingManualClientTurnId never reuses a completed turn's client_turn_id!
{
  const storeA = freshStore();
  const storeB = freshStore();
  const idA = storeA.nextClientTurnId();
  const idB = storeB.nextClientTurnId();
  assert.notEqual(idA, idB);

  storeA.openVoiceOverlay();
  const cid1 = storeA.consumePendingManualClientTurnId();
  const cid2 = storeA.consumePendingManualClientTurnId(); // second call (e.g. re-record from done) -> fresh ID!
  assert.notEqual(cid1, cid2);
}

// 11. Late idle from completed Turn A (10) arriving while optimistic local Turn B is waiting for its 1st frame
//     MUST NOT cancel Turn B or drop Turn B's subsequent HTTP done (even if WS drops)!
{
  const store = freshStore();
  store.setVoiceState(
    { state: "done", text: "旧指令", reply: "旧回复", turn_id: 10, turn_epoch: "ep-1", client_turn_id: "c-old-10" },
    { source: "ws" },
  );

  let resolveB;
  let bCid = "";
  mockFetchImpl = async (url, init) => {
    if (String(url).includes("/api/voice/command")) {
      bCid = JSON.parse(String(init?.body || "{}")).client_turn_id;
      return await new Promise((resolve) => {
        resolveB = () =>
          resolve({
            ok: true,
            status: 200,
            json: async () => ({
              ok: true,
              turn_id: 11,
              turn_epoch: "ep-1",
              client_turn_id: bCid,
              reply: "B 的结果",
              actions: [],
            }),
          });
      });
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  const pB = store.sendVoiceText("新指令 B");
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.state, "thinking");
  assert.equal(store.voice.turn_id, undefined);

  // Late WS idle from Turn A (10) arrives before B gets any server WS frame -> MUST be ignored!
  store.setVoiceState({ state: "idle", turn_id: 10, turn_epoch: "ep-1" }, { source: "ws" });
  store.setVoiceState({ state: "done", turn_id: 10, turn_epoch: "ep-1", reply: "重复旧结果" }, { source: "ws" });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.state, "thinking");

  // WS disconnects; only B's HTTP response arrives -> MUST display B's result cleanly!
  resolveB();
  await pB;
  assert.equal(store.voice.visible, true);
  assert.equal(store.voice.state, "done");
  assert.equal(store.voice.turn_id, 11);
  assert.equal(store.voice.reply, "B 的结果");
}

// 12. A reconnect snapshot recovers the latest result and retires stale sockets and epochs.
{
  const store = freshStore();
  const sockets = mockSockets();
  store.reconnectWebSocket();
  sockets[0].sendEvent("voice", { state: "listening", turn_id: 20, turn_epoch: "old" });
  store.reconnectWebSocket();
  sockets[0].sendEvent("voice", { state: "done", turn_id: 21, turn_epoch: "old", reply: "旧连接" });
  assert.equal(store.voice.state, "listening");
  sockets[1].sendEvent("voice_sync", { state: "done", turn_id: 20, turn_epoch: "old", reply: "断线期间完成" });
  assert.equal(store.voice.reply, "断线期间完成");
  store.reconnectWebSocket();
  sockets[2].sendEvent("voice_sync", { state: "idle", turn_epoch: "new" });
  assert.equal(store.voice.visible, false);
  const cid = store.nextClientTurnId();
  store.setVoiceState({ state: "thinking", client_turn_id: cid });
  sockets[2].sendEvent("voice_sync", { state: "idle", turn_id: 2, turn_epoch: "new" });
  assert.equal(store.voice.client_turn_id, cid);
  sockets[2].sendEvent("voice_sync", { state: "done", turn_id: 2, turn_epoch: "new", reply: "过去的结果" });
  assert.equal(store.voice.client_turn_id, cid);
  store.closeVoiceOverlay();
}

// 13. Uploaded and device microphone responses report backend failures consistently.
{
  const store = freshStore();
  const cid = store.nextClientTurnId();
  store.setVoiceState({ state: "thinking", client_turn_id: cid });
  assert.equal(store.applyVoiceResult({ ok: false, error: "设备正在聆听" }, cid), false);
  assert.equal(store.voice.reply, "设备正在聆听");
  store.applyVoiceRequestError(cid, new Error("网络超时"), "录音失败");
  assert.equal(store.voice.reply, "设备正在聆听");
  const next = store.nextClientTurnId();
  store.setVoiceState({ state: "thinking", client_turn_id: next });
  store.applyVoiceResult({ ok: false, interrupted: true }, next);
  assert.equal(store.voice.visible, false);
}

// 14. A completed turn missed while offline may be above the last WS watermark.
{
  const store = freshStore();
  const sockets = mockSockets();
  store.setVoiceState({ state: "done", turn_epoch: "ep", turn_id: 5, reply: "已知结果" }, { source: "ws" });
  let resolveCommand;
  mockFetchImpl = async (url, init) => {
    if (!String(url).includes("/api/voice/command")) return { ok: true, json: async () => ({}) };
    const cid = JSON.parse(init.body).client_turn_id;
    return new Promise((resolve) => {
      resolveCommand = () => resolve({
        ok: true,
        json: async () => ({ ok: true, turn_id: 7, turn_epoch: "ep", client_turn_id: cid, reply: "已打开音乐" }),
      });
    });
  };
  const pending = store.sendVoiceText("打开音乐");
  store.reconnectWebSocket();
  sockets[0].sendEvent("voice_sync", { state: "done", turn_id: 6, turn_epoch: "ep", reply: "断线期间的旧结果" });
  assert.equal(store.voice.state, "thinking");
  resolveCommand();
  await pending;
  assert.equal(store.voice.reply, "已打开音乐");
  store.closeVoiceOverlay();
}

// 15. Snapshot retention expiry preserves the pinned result. An actual stop still clears it.
{
  const store = freshStore();
  const sockets = mockSockets();
  const turn = { turn_id: 10, turn_epoch: "ep" };
  store.setVoiceState({ state: "done", ...turn, reply: "固定结果" }, { source: "ws" });
  store.voicePinned = true;
  store.reconnectWebSocket();
  sockets[0].sendEvent("voice_sync", { state: "idle", ...turn, result_expired: true });
  assert.equal(store.voice.visible, true);
  assert.equal(store.voicePinned, true);
  sockets[0].sendEvent("voice_sync", { state: "idle", ...turn });
  assert.equal(store.voice.visible, false);
  assert.equal(store.voicePinned, false);
}

console.log("voice-turn-state: 15/15 passed");

{
  const store = freshStore();
  const sockets = mockSockets();
  function snapshot(epoch, revision, brightness) {
    const config = JSON.parse(JSON.stringify(store.config));
    config.screen.brightness = brightness;
    return { ...config, _config_epoch: epoch, _config_revision: revision };
  }
  function response(data) {
    return { ok: true, status: 200, json: async () => data };
  }
  store.reconnectWebSocket();
  let resolveOldRead;
  mockFetchImpl = () => new Promise((resolve) => {
    resolveOldRead = () => resolve(response(snapshot("first", 1, 30)));
  });
  const oldRead = store.refreshConfig();
  sockets[0].sendEvent("config", snapshot("first", 3, 70));
  resolveOldRead();
  await oldRead;
  assert.equal(store.config.screen.brightness, 70);

  let resolvePatch;
  mockFetchImpl = () => new Promise((resolve) => {
    resolvePatch = () => resolve(response(snapshot("first", 4, 80)));
  });
  const oldPatch = store.patchConfig({ screen: { brightness: 80 } });
  sockets[0].sendEvent("config", snapshot("second", 0, 40));
  resolvePatch();
  await oldPatch;
  assert.equal(store.config.screen.brightness, 40);
  assert.equal("_config_revision" in store.config, false);
}

{
  const store = freshStore();
  mockSockets();
  const config = JSON.parse(JSON.stringify(store.config));
  config.home_assistant.enabled = true;
  let resolveConfig;
  let onHaRequest;
  const haRequested = new Promise((resolve) => { onHaRequest = resolve; });
  let haReads = 0;
  mockFetchImpl = (url) => {
    if (String(url).includes("/api/system/config")) {
      return new Promise((resolve) => {
        resolveConfig = () => resolve({ ok: true, json: async () => ({
          ...config, _config_epoch: "cold", _config_revision: 0,
        }) });
      });
    }
    if (String(url).includes("/api/ha/status")) {
      haReads += 1;
      onHaRequest();
      return Promise.resolve({ ok: true, json: async () => ({ enabled: true, entities: [{ entity_id: "light.living" }] }) });
    }
    return Promise.resolve({ ok: true, json: async () => ({}) });
  };
  window.addEventListener = () => {};
  window.removeEventListener = () => {};
  window.setInterval = globalThis.setInterval.bind(globalThis);
  window.clearInterval = globalThis.clearInterval.bind(globalThis);
  store.startLifecycle();
  try {
    assert.equal(haReads, 0);
    resolveConfig();
    await Promise.race([
      haRequested,
      new Promise((_, reject) => setTimeout(() => reject(new Error("HA did not refresh")), 100)),
    ]);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(store.haEnabled, true);
    assert.equal(store.haEntities[0].entity_id, "light.living");
    assert.equal(haReads, 1);
  } finally {
    store.stopLifecycle();
  }
}

{
  const store = freshStore();
  let resolvePlay;
  mockFetchImpl = (url) => {
    const path = String(url);
    if (path.includes("/api/music/play")) {
      return new Promise((resolve) => {
        resolvePlay = () => resolve({ ok: true, json: async () => ({
          is_playing: true, queue: [{ id: 20, name: "旧请求", artists: "" }], queue_index: 0,
        }) });
      });
    }
    assert.match(path, /api\/music\/stop/);
    return Promise.resolve({
      ok: true, json: async () => ({
        is_playing: false, queue: [], track: null, position: 0, duration: 0, mpv_available: true,
      }),
    });
  };
  store.music.mpv_available = true;
  const playing = store.playTrack({ id: 20, name: "旧请求", artists: "" }, true);
  assert.equal(store.canCancelPlayback, true);
  await store.togglePlayPause();
  resolvePlay();
  await playing;
  assert.equal(store.music.is_playing, false);
  assert.equal(store.vinylPlayerOpen, false);
  assert.equal(store.playbackPending, false);
}

console.log("config/music-state: 3/3 passed");
