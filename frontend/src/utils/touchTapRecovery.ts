const CLICKABLE_SELECTOR =
  'button:not(:disabled), a[href], [role="button"], [role="switch"], [role="tab"], summary, [data-ghost-click-guard]';
const MAX_DRIFT_PX = 24;
const MAX_DURATION_MS = 420;
const COMPAT_CLICK_SUPPRESS_MS = 2500;
const COMPAT_BURST_EXTEND_MS = 1000;
const COMPAT_CLICK_COORD_TOLERANCE_PX = 32;
const TOUCH_BOUNCE_GUARD_MS = 40;
const TOUCH_BOUNCE_RADIUS_PX = 12;

export interface TouchTapRecoveryOptions {
  forceEnable?: boolean;
  compatClickSuppressMs?: number;
  now?: () => number;
}

interface TouchTapCandidate {
  id: number;
  startX: number;
  startY: number;
  startTime: number;
  target: HTMLElement;
  rawTouchTarget: Element;
  scrollSnapshots: Array<{ el: HTMLElement; top: number; left: number }>;
  aborted: boolean;
  bounceSuppressed: boolean;
}

interface PendingCompatSuppress {
  target: HTMLElement;
  rawTouchTarget: Element;
  startX: number;
  startY: number;
  x: number;
  y: number;
  createdAt: number;
  expiresAt: number;
}

interface LastSyntheticTap {
  target: HTMLElement;
  x: number;
  y: number;
  at: number;
}

export function isKioskTouchEnvironment(win: Window = window): boolean {
  const host = win.location?.hostname || "";
  const isLoopback = host === "127.0.0.1" || host === "localhost" || host === "[::1]";
  const ua = win.navigator?.userAgent || "";
  const isLinuxWebKit =
    /Linux/i.test(ua) &&
    /AppleWebKit/i.test(ua) &&
    !/Android|Chrome|Chromium|Edg|OPR/i.test(ua);
  return isLoopback && isLinuxWebKit;
}

function snapshotScrollAncestors(
  el: HTMLElement,
  rootDocEl: Element | null,
): Array<{ el: HTMLElement; top: number; left: number }> {
  const out: Array<{ el: HTMLElement; top: number; left: number }> = [];
  let cur: HTMLElement | null = el.parentElement;
  while (cur && cur !== rootDocEl) {
    if (cur.scrollHeight > cur.clientHeight + 1 || cur.scrollWidth > cur.clientWidth + 1) {
      out.push({ el: cur, top: cur.scrollTop, left: cur.scrollLeft });
    }
    cur = cur.parentElement;
  }
  return out;
}

function didScroll(snapshots: Array<{ el: HTMLElement; top: number; left: number }>): boolean {
  for (const snap of snapshots) {
    if (Math.abs(snap.el.scrollTop - snap.top) > 2 || Math.abs(snap.el.scrollLeft - snap.left) > 2) {
      return true;
    }
  }
  return false;
}

function isDisabledOrInert(el: HTMLElement): boolean {
  return (
    el.hasAttribute("disabled") ||
    el.getAttribute("aria-disabled") === "true" ||
    Boolean(el.closest("[inert]"))
  );
}

/**
 * Single-path touch activation for the controlled local Linux WebKitGTK 6.0 kiosk.
 *
 * Keeps `touchstart` / `touchmove` passive so compositor scrolling is untouched.
 * When a clean single-finger short tap (<= 24px drift, <= 420ms, zero scroll,
 * cancelable `touchend`) finishes on a safe programmatically clickable control,
 * cancels the browser's delayed compatibility `click` via `e.preventDefault()` and
 * immediately executes `target.click()` once (0ms latency, zero timer race across
 * rapid consecutive taps).
 *
 * A bounded per-gesture compatibility-click guard (`event.detail > 0` only, never
 * blocking keyboard `detail === 0` clicks) protects against any WebKit edge case
 * that still emits a delayed compatibility click despite `touchend.preventDefault()`.
 */
export function installTouchTapRecovery(
  win: Window = window,
  options: TouchTapRecoveryOptions = {},
): () => void {
  if (!options.forceEnable && !isKioskTouchEnvironment(win)) {
    return () => {};
  }

  const compatClickSuppressMs = options.compatClickSuppressMs ?? COMPAT_CLICK_SUPPRESS_MS;
  const getNow = options.now ?? (() => win.performance.now());

  let activeTap: TouchTapCandidate | null = null;
  let lastSyntheticTap: LastSyntheticTap | null = null;
  let isDispatchingSynthetic = false;
  const pendingCompatQueue: PendingCompatSuppress[] = [];

  function getTouchDerivedMouseFlag(e: Event): boolean | null {
    const caps = (e as { sourceCapabilities?: { firesTouchEvents?: boolean } }).sourceCapabilities;
    if (typeof caps?.firesTouchEvents === "boolean") {
      return caps.firesTouchEvents;
    }
    return null;
  }

  function pruneExpired(nowTs: number) {
    while (pendingCompatQueue.length && pendingCompatQueue[0].expiresAt < nowTs) {
      pendingCompatQueue.shift();
    }
  }

  function matchesSuppressCoords(rec: PendingCompatSuppress, clientX: number, clientY: number): boolean {
    const hasCoords = clientX !== 0 || clientY !== 0;
    if (!hasCoords) return false;
    return (
      Math.hypot(clientX - rec.x, clientY - rec.y) <= COMPAT_CLICK_COORD_TOLERANCE_PX ||
      Math.hypot(clientX - rec.startX, clientY - rec.startY) <= COMPAT_CLICK_COORD_TOLERANCE_PX
    );
  }

  function matchesSuppressRecord(
    rec: PendingCompatSuppress,
    rawTarget: Node,
    clientX: number,
    clientY: number,
  ): boolean {
    const hasCoords = clientX !== 0 || clientY !== 0;
    const withinCoords = matchesSuppressCoords(rec, clientX, clientY);
    // Match the clickable target, any current descendant, OR the original rawTouchTarget
    // (which Vue may have synchronously unmounted/replaced during target.click(), e.g. Sparkles->Sun SVG).
    const sameTarget =
      rawTarget === rec.target ||
      rec.target.contains(rawTarget) ||
      rawTarget === rec.rawTouchTarget ||
      rec.rawTouchTarget.contains(rawTarget);
    if (sameTarget) {
      return !hasCoords || withinCoords;
    }
    const guardEl =
      rawTarget instanceof Element ? rawTarget.closest("[data-ghost-click-guard]") : null;
    // Cross-node suppression is scoped to newly mounted dismiss scrims ([data-ghost-click-guard])
    // or controls revealed underneath a target that unmounted during target.click() at the same spot.
    return (Boolean(guardEl) || !rec.target.isConnected) && withinCoords;
  }

  // On WebKitGTK 2.52.6 + GTK4, a heavy repaint can stall the UIProcess compat mouse sequence
  // (pointerdown("mouse") -> pointerup("mouse") -> click) by 600–1200ms+. When that compat
  // mouse press/release arrives, extend the matching record so it never expires right before `click`.
  const onCompatMousePointer = (event: PointerEvent) => {
    if (event.pointerType !== "mouse") return;
    if (getTouchDerivedMouseFlag(event) === false) return;
    const rawTarget = event.target;
    if (!(rawTarget instanceof Node)) return;
    const nowTs = getNow();
    pruneExpired(nowTs);
    if (!pendingCompatQueue.length) return;
    const rec = pendingCompatQueue.find((item) =>
      matchesSuppressRecord(item, rawTarget, event.clientX, event.clientY),
    );
    if (rec) {
      rec.expiresAt = Math.max(rec.expiresAt, nowTs + COMPAT_BURST_EXTEND_MS);
    }
  };

  const onClickCapture = (event: MouseEvent) => {
    if (isDispatchingSynthetic) return;
    // Keyboard activation (Enter/Space) produces detail === 0 — never suppress it.
    if (event.detail === 0) return;
    const touchDerived = getTouchDerivedMouseFlag(event);
    // Respect explicit hardware-mouse provenance when supported by the engine;
    // on Linux WebKitGTK (pure touchscreen kiosk), sourceCapabilities is undefined,
    // so never guess "real mouse" from pointermove/pointerdown timing after a heavy repaint.
    if (touchDerived === false) return;

    const nowTs = getNow();
    const rawTarget = event.target;
    if (!(rawTarget instanceof Node)) return;

    pruneExpired(nowTs);
    if (!pendingCompatQueue.length) return;

    const idx = pendingCompatQueue.findIndex((rec) =>
      matchesSuppressRecord(rec, rawTarget, event.clientX, event.clientY),
    );
    if (idx >= 0) {
      pendingCompatQueue.splice(idx, 1);
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  };

  const onTouchStart = (e: TouchEvent) => {
    if (e.touches.length !== 1) {
      if (activeTap) activeTap.aborted = true;
      return;
    }
    const raw = e.target;
    if (!(raw instanceof Element)) {
      activeTap = null;
      return;
    }
    if (raw.closest("input, textarea, select, option, [inert], [data-native-touch]")) {
      activeTap = null;
      return;
    }
    const clickable = raw.closest<HTMLElement>(CLICKABLE_SELECTOR);
    if (!clickable || isDisabledOrInert(clickable)) {
      activeTap = null;
      return;
    }
    const touch = e.touches[0];
    const nowTs = getNow();
    // Guard against capacitive touchscreen contact bounce (micro lift & re-touch within <40ms at same spot).
    const isBounce = Boolean(
      lastSyntheticTap &&
        lastSyntheticTap.target === clickable &&
        nowTs - lastSyntheticTap.at < TOUCH_BOUNCE_GUARD_MS &&
        Math.hypot(touch.clientX - lastSyntheticTap.x, touch.clientY - lastSyntheticTap.y) <=
          TOUCH_BOUNCE_RADIUS_PX,
    );
    activeTap = {
      id: touch.identifier,
      startX: touch.clientX,
      startY: touch.clientY,
      startTime: nowTs,
      target: clickable,
      rawTouchTarget: raw,
      scrollSnapshots: snapshotScrollAncestors(clickable, win.document.documentElement),
      aborted: false,
      bounceSuppressed: isBounce,
    };
  };

  const onTouchMove = (e: TouchEvent) => {
    if (!activeTap || activeTap.aborted) return;
    if (e.touches.length !== 1) {
      activeTap.aborted = true;
      return;
    }
    const touch = Array.from(e.touches).find((t) => t.identifier === activeTap?.id);
    if (!touch) return;
    const dist = Math.hypot(touch.clientX - activeTap.startX, touch.clientY - activeTap.startY);
    if (dist > MAX_DRIFT_PX) {
      activeTap.aborted = true;
    }
  };

  const onTouchCancel = () => {
    activeTap = null;
  };

  const onTouchEnd = (e: TouchEvent) => {
    const candidate = activeTap;
    activeTap = null;
    if (!candidate || candidate.aborted || !e.cancelable) return;
    const touch = Array.from(e.changedTouches).find((t) => t.identifier === candidate.id);
    if (!touch) return;
    const nowTs = getNow();
    const dt = nowTs - candidate.startTime;
    const endX = touch.clientX;
    const endY = touch.clientY;
    const dist = Math.hypot(endX - candidate.startX, endY - candidate.startY);
    if (dt > MAX_DURATION_MS || dist > MAX_DRIFT_PX || didScroll(candidate.scrollSnapshots)) {
      return;
    }
    const target = candidate.target;
    if (!target.isConnected || isDisabledOrInert(target)) return;

    // Single execution path: cancel native compatibility click and invoke once immediately.
    e.preventDefault();
    pruneExpired(nowTs);
    const pendingRec: PendingCompatSuppress = {
      target,
      rawTouchTarget: candidate.rawTouchTarget,
      startX: candidate.startX,
      startY: candidate.startY,
      x: endX,
      y: endY,
      createdAt: nowTs,
      expiresAt: nowTs + compatClickSuppressMs,
    };
    pendingCompatQueue.push(pendingRec);
    if (pendingCompatQueue.length > 8) {
      pendingCompatQueue.shift();
    }
    if (candidate.bounceSuppressed) return;
    lastSyntheticTap = { target, x: endX, y: endY, at: nowTs };
    isDispatchingSynthetic = true;
    try {
      target.click();
    } finally {
      isDispatchingSynthetic = false;
      // Preserve the full suppression window even if target.click() caused a heavy synchronous repaint.
      pendingRec.expiresAt = Math.max(pendingRec.expiresAt, getNow() + compatClickSuppressMs);
    }
  };

  win.addEventListener("pointerdown", onCompatMousePointer, { capture: true, passive: true });
  win.addEventListener("pointerup", onCompatMousePointer, { capture: true, passive: true });
  win.addEventListener("click", onClickCapture, { capture: true });
  win.addEventListener("touchstart", onTouchStart, { capture: true, passive: true });
  win.addEventListener("touchmove", onTouchMove, { capture: true, passive: true });
  win.addEventListener("touchcancel", onTouchCancel, { capture: true, passive: true });
  win.addEventListener("touchend", onTouchEnd, { capture: true, passive: false });

  return () => {
    pendingCompatQueue.length = 0;
    activeTap = null;
    lastSyntheticTap = null;
    win.removeEventListener("pointerdown", onCompatMousePointer, { capture: true });
    win.removeEventListener("pointerup", onCompatMousePointer, { capture: true });
    win.removeEventListener("click", onClickCapture, { capture: true });
    win.removeEventListener("touchstart", onTouchStart, { capture: true });
    win.removeEventListener("touchmove", onTouchMove, { capture: true });
    win.removeEventListener("touchcancel", onTouchCancel, { capture: true });
    win.removeEventListener("touchend", onTouchEnd, { capture: true });
  };
}
