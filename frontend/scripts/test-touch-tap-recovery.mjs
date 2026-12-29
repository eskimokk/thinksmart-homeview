import assert from "node:assert/strict";
import { build } from "../node_modules/esbuild/lib/main.js";

const res = await build({
  entryPoints: ["frontend/src/utils/touchTapRecovery.ts"],
  bundle: true,
  format: "esm",
  write: false,
});
const mod = await import(
  "data:text/javascript;base64," + Buffer.from(res.outputFiles[0].text).toString("base64")
);
const { installTouchTapRecovery, isKioskTouchEnvironment } = mod;

class FakeNode {
  constructor(tag, parent = null) {
    this.tagName = tag;
    this.parentElement = parent;
    this.isConnected = true;
    this.scrollHeight = 100;
    this.clientHeight = 100;
    this.scrollWidth = 100;
    this.clientWidth = 100;
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.attrs = {};
    this._clicks = 0;
  }
  contains(node) {
    let cur = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  hasAttribute(k) {
    return k in this.attrs;
  }
  getAttribute(k) {
    return this.attrs[k] ?? null;
  }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (sel.includes("input") && ["INPUT", "SELECT", "TEXTAREA"].includes(cur.tagName)) return cur;
      if (sel.includes("[inert]") && cur.hasAttribute("inert")) return cur;
      if (sel.includes("[data-native-touch]") && cur.hasAttribute("data-native-touch")) return cur;
      if (sel.includes("[data-ghost-click-guard]") && cur.hasAttribute("data-ghost-click-guard")) return cur;
      if (sel.includes("button") && cur.tagName === "BUTTON") return cur;
      cur = cur.parentElement;
    }
    return null;
  }
}
globalThis.Node = FakeNode;
globalThis.Element = FakeNode;

function makeEnv(
  host = "127.0.0.1",
  ua = "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/605.1.15",
) {
  let now = 1000;
  const listeners = new Map();
  const docEl = new FakeNode("HTML", null);
  const scroller = new FakeNode("DIV", docEl);
  scroller.scrollHeight = 800;
  scroller.clientHeight = 400;
  const btn = new FakeNode("BUTTON", scroller);

  const win = {
    location: { hostname: host },
    navigator: { userAgent: ua },
    document: { documentElement: docEl },
    performance: { now: () => now },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      listeners.set(
        type,
        (listeners.get(type) || []).filter((f) => f !== fn),
      );
    },
  };

  function dispatch(type, ev) {
    let stopped = false;
    ev.defaultPrevented = false;
    ev.preventDefault = () => {
      if (ev.cancelable !== false) ev.defaultPrevented = true;
    };
    ev.stopImmediatePropagation = () => {
      stopped = true;
    };
    for (const fn of [...(listeners.get(type) || [])]) {
      fn(ev);
      if (stopped) return false;
    }
    return true;
  }

  function makeClickable(node) {
    node.click = () => {
      const ok = dispatch("click", { target: node, detail: 0, clientX: 0, clientY: 0 });
      if (ok) node._clicks += 1;
    };
    return node;
  }
  makeClickable(btn);
  function compatClick(x, y, target = btn, extra = {}) {
    const ok = dispatch("click", { target, detail: 1, clientX: x, clientY: y, ...extra });
    if (ok) target._clicks += 1;
  }
  function keyboardClick() {
    const ok = dispatch("click", { target: btn, detail: 0, clientX: 0, clientY: 0 });
    if (ok) btn._clicks += 1;
  }
  function advance(ms) {
    now += ms;
  }
  function tapStart(id, x, y, target = btn) {
    dispatch("touchstart", { target, touches: [{ identifier: id, clientX: x, clientY: y }] });
  }
  function tapMove(id, x, y, target = btn) {
    dispatch("touchmove", { target, touches: [{ identifier: id, clientX: x, clientY: y }] });
  }
  function tapEnd(id, x, y, cancelable = true, target = btn) {
    const ev = {
      target,
      cancelable,
      changedTouches: [{ identifier: id, clientX: x, clientY: y }],
    };
    dispatch("touchend", ev);
    return ev;
  }
  function tapCancel() {
    dispatch("touchcancel", { target: btn });
  }
  function pointerDown(pointerType, x, y, target = btn, extra = {}) {
    dispatch("pointerdown", { target, pointerType, clientX: x, clientY: y, ...extra });
  }
  function pointerMove(pointerType, x, y, target = btn, extra = {}) {
    dispatch("pointermove", { target, pointerType, clientX: x, clientY: y, ...extra });
  }
  return {
    win,
    btn,
    scroller,
    advance,
    tapStart,
    tapMove,
    tapEnd,
    tapCancel,
    compatClick,
    keyboardClick,
    pointerDown,
    pointerMove,
    makeClickable,
  };
}

// 0. Controlled kiosk environment gating
assert.equal(
  isKioskTouchEnvironment({
    location: { hostname: "127.0.0.1" },
    navigator: { userAgent: "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/605.1.15" },
  }),
  true,
);
assert.equal(
  isKioskTouchEnvironment({
    location: { hostname: "10.176.24.144" },
    navigator: { userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15" },
  }),
  false,
);
assert.equal(
  isKioskTouchEnvironment({
    location: { hostname: "127.0.0.1" },
    navigator: { userAgent: "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36" },
  }),
  false,
);
assert.equal(
  isKioskTouchEnvironment({
    location: { hostname: "127.0.0.1" },
    navigator: {
      userAgent:
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    },
  }),
  false,
);
assert.equal(
  isKioskTouchEnvironment({
    location: { hostname: "localhost" },
    navigator: {
      userAgent:
        "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chromium/130.0.0.0 Safari/537.36",
    },
  }),
  false,
);
assert.equal(
  isKioskTouchEnvironment({
    location: { hostname: "127.0.0.1" },
    navigator: {
      userAgent:
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
    },
  }),
  false,
);

// 1. Single tap -> cancels default on touchend & fires immediately once
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  e.tapStart(1, 50, 50);
  e.advance(20);
  const ev = e.tapEnd(1, 54, 52);
  assert.equal(ev.defaultPrevented, true);
  assert.equal(e.btn._clicks, 1);
}

// 2. Late compatibility click (detail=1) after prevented touchend -> still 1
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  e.tapStart(1, 50, 50);
  e.advance(20);
  e.tapEnd(1, 55, 52);
  assert.equal(e.btn._clicks, 1);
  e.advance(90);
  e.compatClick(56, 53);
  assert.equal(e.btn._clicks, 1);
}

// 3. Rapid two-gesture A (0-60ms, no native) + B (110-170ms, with native) -> exact 2
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  e.tapStart(1, 50, 50);
  e.advance(60);
  e.tapEnd(1, 52, 50);
  assert.equal(e.btn._clicks, 1);
  e.advance(50); // t=110ms
  e.tapStart(2, 51, 51);
  e.advance(60); // t=170ms
  e.tapEnd(2, 51, 51);
  e.compatClick(51, 51);
  assert.equal(e.btn._clicks, 2);
}

// 4. Rapid two-gesture A (0-60ms) + B (140-195ms) + BOTH late compat clicks (200ms, 230ms) -> exact 2
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  e.tapStart(1, 50, 50);
  e.advance(60);
  e.tapEnd(1, 52, 50);
  e.advance(80); // t=140ms
  e.tapStart(2, 52, 51);
  e.advance(55); // t=195ms
  e.tapEnd(2, 52, 51);
  assert.equal(e.btn._clicks, 2);
  e.advance(5); // t=200ms (A late compat click)
  e.compatClick(52, 50);
  e.advance(30); // t=230ms (B late compat click)
  e.compatClick(52, 51);
  assert.equal(e.btn._clicks, 2);
}

// 5. Independent keyboard click (detail=0) on same control immediately after touch -> NOT swallowed
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  e.tapStart(1, 50, 50);
  e.advance(20);
  e.tapEnd(1, 50, 50);
  assert.equal(e.btn._clicks, 1);
  e.advance(30);
  e.keyboardClick();
  assert.equal(e.btn._clicks, 2);
}

// 6. Scroll, drag > 24px, touchcancel, non-cancelable touchend -> 0
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  e.tapStart(1, 50, 50);
  e.advance(20);
  e.scroller.scrollTop = 12;
  e.tapEnd(1, 52, 52);
  assert.equal(e.btn._clicks, 0);

  e.scroller.scrollTop = 0;
  e.tapStart(2, 50, 50);
  e.advance(20);
  e.tapMove(2, 90, 50);
  e.tapEnd(2, 90, 50);
  assert.equal(e.btn._clicks, 0);

  e.tapStart(3, 50, 50);
  e.advance(20);
  e.tapCancel();
  assert.equal(e.btn._clicks, 0);

  e.tapStart(4, 50, 50);
  e.advance(20);
  const nonCancelEv = e.tapEnd(4, 50, 50, false);
  assert.equal(nonCancelEv.defaultPrevented, false);
  assert.equal(e.btn._clicks, 0);
}

// 7. Synthetic click mounts a guarded scrim ([data-ghost-click-guard]) under the finger ->
//    delayed compat click on scrim at same coordinates MUST be suppressed, while far click dismisses normally.
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  const scrim = new FakeNode("DIV", e.scroller);
  scrim.attrs["data-ghost-click-guard"] = "";
  e.tapStart(1, 50, 540);
  e.advance(25);
  e.tapEnd(1, 50, 540);
  assert.equal(e.btn._clicks, 1);

  // 35ms later: WebKit delayed compat click hits newly mounted scrim at same tap spot -> suppressed!
  e.advance(35);
  e.compatClick(52, 538, scrim);
  assert.equal(scrim._clicks, 0);

  // 80ms later: user taps far away on scrim to dismiss -> passes through!
  e.advance(80);
  e.compatClick(600, 400, scrim);
  assert.equal(scrim._clicks, 1);
}

// 8. Adjacent button click (even within 32px, with or without mouse pointerdown) MUST NEVER be swallowed.
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  const adjacentBtn = new FakeNode("BUTTON", e.scroller);
  e.tapStart(1, 50, 540);
  e.advance(25);
  e.tapEnd(1, 50, 540);
  assert.equal(e.btn._clicks, 1);

  // 40ms later: mouse clicks adjacent button only 12px away -> MUST NOT be swallowed!
  e.advance(40);
  e.pointerDown("mouse", 62, 540, adjacentBtn);
  e.compatClick(62, 540, adjacentBtn);
  assert.equal(adjacentBtn._clicks, 1);

  // Even without mouse pointerdown, another non-guarded button within 32px is NOT swallowed.
  e.tapStart(2, 50, 540);
  e.advance(25);
  e.tapEnd(2, 50, 540);
  e.advance(30);
  e.compatClick(60, 540, adjacentBtn);
  assert.equal(adjacentBtn._clicks, 2);
}

// 9. Single-path [data-ghost-click-guard] scrim touchend handles ALL arrival orders deterministically:
//    (a) Ghost A arrives FIRST, then B's native click arrives -> exact 1 dismiss click
//    (b) Ghost A arrives and B's native click is absent -> exact 1 dismiss click
//    (c) No Tap 2 at all, only Ghost A arrives -> 0 dismiss clicks
{
  // (a) Tap 1 + Tap 2 at exact same (50, 540), then Ghost A arrives BEFORE B's native click -> exact 1!
  const e1 = makeEnv();
  installTouchTapRecovery(e1.win);
  const scrim1 = e1.makeClickable(new FakeNode("DIV", e1.scroller));
  scrim1.attrs["data-ghost-click-guard"] = "";

  e1.tapStart(1, 50, 540);
  e1.advance(25);
  e1.tapEnd(1, 50, 540);
  assert.equal(e1.btn._clicks, 1);

  e1.advance(80);
  e1.pointerDown("touch", 50, 540, scrim1);
  e1.tapStart(2, 50, 540, scrim1);
  e1.advance(25);
  const ev2 = e1.tapEnd(2, 50, 540, true, scrim1);
  assert.equal(ev2.defaultPrevented, true);
  assert.equal(scrim1._clicks, 1);

  // Reversed arrival order: Ghost A arrives FIRST, then B's native click arrives -> BOTH suppressed!
  e1.advance(10);
  e1.compatClick(50, 540, scrim1);
  e1.advance(15);
  e1.compatClick(50, 540, scrim1);
  assert.equal(scrim1._clicks, 1);

  // (b) Tap 1 + Tap 2 at same (50, 540), B never emits native click, only Ghost A arrives -> exact 1!
  const e2 = makeEnv();
  installTouchTapRecovery(e2.win);
  const scrim2 = e2.makeClickable(new FakeNode("DIV", e2.scroller));
  scrim2.attrs["data-ghost-click-guard"] = "";

  e2.tapStart(1, 50, 540);
  e2.advance(25);
  e2.tapEnd(1, 50, 540);
  e2.advance(90);
  e2.tapStart(2, 50, 540, scrim2);
  e2.advance(20);
  e2.tapEnd(2, 50, 540, true, scrim2);
  assert.equal(scrim2._clicks, 1);
  e2.advance(15);
  e2.compatClick(50, 540, scrim2); // Ghost A only
  assert.equal(scrim2._clicks, 1);

  // (c) Tap 1 only (NO Tap 2), Ghost A arrives at same (50, 540) -> 0 clicks on scrim!
  const e3 = makeEnv();
  installTouchTapRecovery(e3.win);
  const scrim3 = e3.makeClickable(new FakeNode("DIV", e3.scroller));
  scrim3.attrs["data-ghost-click-guard"] = "";
  e3.tapStart(1, 50, 540);
  e3.advance(25);
  e3.tapEnd(1, 50, 540);
  e3.advance(40);
  e3.compatClick(50, 540, scrim3);
  assert.equal(scrim3._clicks, 0);
}

// 10. WebKitGTK synthetic pointerdown("mouse") + compat click on SAME button right after touchend -> exact 1 click!
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  e.tapStart(1, 50, 50);
  e.advance(25);
  e.tapEnd(1, 50, 50);
  assert.equal(e.btn._clicks, 1);

  // WebKitGTK synthesizes a compat mouse pointerdown at the exact same spot, then compat click -> MUST stay 1!
  e.advance(18);
  e.pointerDown("mouse", 50, 50, e.btn);
  e.advance(2);
  e.compatClick(50, 50, e.btn);
  assert.equal(e.btn._clicks, 1);
}

// 11. Detached inner SVG icon (e.g. Play->Pause swap during target.click()) followed by late compat click -> exact 1 click!
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  const svgIcon = new FakeNode("SVG", e.btn);
  const svgPath = new FakeNode("PATH", svgIcon);
  e.tapStart(1, 60, 60, svgPath);
  e.advance(22);
  e.tapEnd(1, 60, 60, true, svgPath);
  assert.equal(e.btn._clicks, 1);

  // Simulate Vue synchronously unmounting old Play SVG during click handler
  svgIcon.parentElement = null;
  svgIcon.isConnected = false;
  svgPath.isConnected = false;

  // Late compat click targeting the detached svgPath -> MUST still be suppressed!
  e.advance(35);
  e.compatClick(60, 60, svgPath);
  assert.equal(e.btn._clicks, 1);
}

// 12. Capacitive touchscreen contact bounce (<40ms at same spot) -> exact 1 click; intentional rapid tap (>=80ms) -> 2 clicks!
{
  const e = makeEnv();
  installTouchTapRecovery(e.win);
  e.tapStart(1, 70, 70);
  e.advance(25);
  e.tapEnd(1, 70, 70);
  assert.equal(e.btn._clicks, 1);

  // 18ms later: hardware bounce micro-touch at exact same spot (even if compat clicks arrive for both) -> ignored!
  e.advance(18);
  e.compatClick(70, 70);
  e.tapStart(2, 71, 70);
  e.advance(15);
  const bounceEnd = e.tapEnd(2, 71, 70);
  assert.equal(bounceEnd.defaultPrevented, true);
  e.advance(10);
  e.compatClick(71, 70);
  assert.equal(e.btn._clicks, 1);

  // 80ms later: intentional human second tap -> fires cleanly!
  e.advance(80);
  e.tapStart(3, 70, 70);
  e.advance(30);
  e.tapEnd(3, 70, 70);
  assert.equal(e.btn._clicks, 2);
}

// 13. Mixed touch + real mouse on SAME button:
//     (a) Touch succeeds with no compat click; 480ms later real mouse pointerdown + click on SAME button -> 2 clicks!
//     (b) Touch succeeds; 60ms later real mouse pointermove + pointerdown + click on SAME button -> 2 clicks!
//     (c) Touch succeeds; 300ms later pointerdown with sourceCapabilities.firesTouchEvents=true + click -> 1 click!
{
  // (a) 480ms later real mouse on SAME button
  const e1 = makeEnv();
  installTouchTapRecovery(e1.win);
  e1.tapStart(1, 50, 50);
  e1.advance(25);
  e1.tapEnd(1, 50, 50);
  assert.equal(e1.btn._clicks, 1);

  e1.advance(480);
  e1.pointerDown("mouse", 50, 50, e1.btn);
  e1.advance(4);
  e1.compatClick(50, 50, e1.btn);
  assert.equal(e1.btn._clicks, 2);

  // (b) 60ms later after genuine mouse pointermove on SAME button
  const e2 = makeEnv();
  installTouchTapRecovery(e2.win);
  e2.tapStart(1, 50, 50);
  e2.advance(25);
  e2.tapEnd(1, 50, 50);
  assert.equal(e2.btn._clicks, 1);

  e2.advance(55);
  e2.pointerMove("mouse", 38, 50, e2.btn);
  e2.advance(5);
  e2.pointerDown("mouse", 50, 50, e2.btn);
  e2.advance(3);
  e2.compatClick(50, 50, e2.btn);
  assert.equal(e2.btn._clicks, 2);

  // (c) Explicit touch-derived mouse event (firesTouchEvents=true) even at 300ms -> suppressed!
  const e3 = makeEnv();
  installTouchTapRecovery(e3.win);
  e3.tapStart(1, 50, 50);
  e3.advance(25);
  e3.tapEnd(1, 50, 50);
  assert.equal(e3.btn._clicks, 1);

  e3.advance(300);
  e3.pointerDown("mouse", 50, 50, e3.btn, { sourceCapabilities: { firesTouchEvents: true } });
  e3.advance(2);
  e3.compatClick(50, 50, e3.btn);
  assert.equal(e3.btn._clicks, 1);

  // (d) Explicit real mouse (firesTouchEvents=false) stationary at SAME spot at 100ms -> MUST NOT be swallowed!
  const e4 = makeEnv();
  installTouchTapRecovery(e4.win);
  e4.tapStart(1, 50, 50);
  e4.advance(25);
  e4.tapEnd(1, 50, 50);
  assert.equal(e4.btn._clicks, 1);

  e4.advance(100);
  e4.pointerDown("mouse", 50, 50, e4.btn, { sourceCapabilities: { firesTouchEvents: false } });
  e4.advance(2);
  e4.compatClick(50, 50, e4.btn);
  assert.equal(e4.btn._clicks, 2);

  // (e) Touch A -> real mouse clicks adjacent B -> A's late compat pointerdown(firesTouchEvents=true) + click arrives:
  //     A MUST stay 1 click (B's mouse click MUST NOT erase A's pending compat guard!) and B = 1 click!
  const e5 = makeEnv();
  installTouchTapRecovery(e5.win);
  const btnB = e5.makeClickable(new FakeNode("BUTTON", e5.scroller));
  e5.tapStart(1, 50, 50, e5.btn);
  e5.advance(25);
  e5.tapEnd(1, 50, 50, true, e5.btn);
  assert.equal(e5.btn._clicks, 1);

  e5.advance(60);
  e5.pointerDown("mouse", 140, 50, btnB, { sourceCapabilities: { firesTouchEvents: false } });
  e5.advance(2);
  e5.compatClick(140, 50, btnB);
  assert.equal(btnB._clicks, 1);

  e5.advance(40);
  e5.pointerDown("mouse", 50, 50, e5.btn, { sourceCapabilities: { firesTouchEvents: true } });
  e5.advance(2);
  e5.compatClick(50, 50, e5.btn);
  assert.equal(e5.btn._clicks, 1);
}

// 16. A real mouse click on the same button cannot consume the pending touch suppression.
for (const ghostArrivesFirst of [false, true]) {
  const e = makeEnv();
  const touchSource = { sourceCapabilities: { firesTouchEvents: true } };
  installTouchTapRecovery(e.win);
  e.tapStart(1, 50, 50);
  e.advance(25);
  e.tapEnd(1, 50, 50);
  e.advance(100);
  e.pointerDown("mouse", 50, 50, e.btn, { sourceCapabilities: { firesTouchEvents: false } });

  if (ghostArrivesFirst) {
    e.compatClick(50, 50, e.btn, touchSource);
    assert.equal(e.btn._clicks, 1);
  }
  // The click can lack provenance even though the preceding pointerdown had it.
  e.compatClick(50, 50);
  assert.equal(e.btn._clicks, 2);
  if (!ghostArrivesFirst) {
    e.pointerDown("mouse", 50, 50, e.btn, touchSource);
    e.compatClick(50, 50, e.btn, touchSource);
    assert.equal(e.btn._clicks, 2);
  }
}

console.log("touch-tap-recovery: 17/17 passed");
