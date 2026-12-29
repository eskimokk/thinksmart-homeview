const CLICKABLE_SELECTOR =
  'button:not(:disabled), a[href], [role="button"], [role="switch"], [role="tab"], summary, [data-ghost-click-guard]';
const MAX_DRIFT_PX = 24;
const MAX_DURATION_MS = 420;
const COMPAT_CLICK_SUPPRESS_MS = 650;
const COMPAT_CLICK_COORD_TOLERANCE_PX = 32;
const COMPAT_MOUSE_BURST_MS = 180;
const TOUCH_BOUNCE_GUARD_MS = 40;
const TOUCH_BOUNCE_RADIUS_PX = 12;

export interface TouchTapRecoveryOptions {
  forceEnable?: boolean;
  compatClickSuppressMs?: number;
  compatMouseBurstMs?: number;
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
  const compatMouseBurstMs = options.compatMouseBurstMs ?? COMPAT_MOUSE_BURST_MS;
  const getNow = options.now ?? (() => win.performance.now());

  let activeTap: TouchTapCandidate | null = null;
  let lastSyntheticTap: LastSyntheticTap | null = null;
  let realMousePress: { target: Node; x: number; y: number; at: number } | null = null;
  let sawRealMouseMoveSinceTouch = false;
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

  const onPointerMove = (e: PointerEvent) => {
    if (e.pointerType !== "mouse" || getTouchDerivedMouseFlag(e) === true) return;
    const nowTs = getNow();
    if (
      !lastSyntheticTap ||
      nowTs - lastSyntheticTap.at > 40 ||
      Math.hypot(e.clientX - lastSyntheticTap.x, e.clientY - lastSyntheticTap.y) > 4
    ) {
      sawRealMouseMoveSinceTouch = true;
    }
  };

  const onPointerDown = (e: PointerEvent) => {
    if (e.pointerType !== "mouse") return;
    const touchDerived = getTouchDerivedMouseFlag(e);
    // Explicitly touch-synthesized compat mouse event: keep all pending suppression records.
    if (touchDerived === true) return;

    realMousePress = null;
    const nowTs = getNow();
    pruneExpired(nowTs);
    if (!pendingCompatQueue.length) return;

    const rawTarget = e.target;
    if (!(rawTarget instanceof Node)) return;
    const guardEl =
      rawTarget instanceof Element ? rawTarget.closest("[data-ghost-click-guard]") : null;

    // Authorize the real mouse click separately; an earlier touch may still emit a late click
    // on the same control. Only use timing and movement when the input source is unknown.
    const needsMouseAllowance = pendingCompatQueue.some((rec) => {
      const withinCoords =
        Math.hypot(e.clientX - rec.x, e.clientY - rec.y) <= COMPAT_CLICK_COORD_TOLERANCE_PX;
      const sameTarget =
        rec.target.contains(rawTarget) || rec.rawTouchTarget.contains(rawTarget);
      if (!sameTarget && !(guardEl && withinCoords)) return false;
      const looksLikeTouchCompatBurst =
        !sawRealMouseMoveSinceTouch &&
        nowTs - rec.createdAt <= compatMouseBurstMs &&
        withinCoords;
      return touchDerived === false || !looksLikeTouchCompatBurst;
    });
    if (needsMouseAllowance) {
      realMousePress = { target: rawTarget, x: e.clientX, y: e.clientY, at: nowTs };
    }
  };

  const onClickCapture = (event: MouseEvent) => {
    if (isDispatchingSynthetic) return;
    // Keyboard activation (Enter/Space) produces detail === 0 — never suppress it.
    if (event.detail === 0) return;
    const touchDerived = getTouchDerivedMouseFlag(event);
    const nowTs = getNow();
    const rawTarget = event.target;
    if (!(rawTarget instanceof Node)) return;
    if (
      touchDerived !== true &&
      realMousePress &&
      nowTs - realMousePress.at <= compatClickSuppressMs &&
      (realMousePress.target.contains(rawTarget) || rawTarget.contains(realMousePress.target)) &&
      Math.hypot(event.clientX - realMousePress.x, event.clientY - realMousePress.y) <=
        COMPAT_CLICK_COORD_TOLERANCE_PX
    ) {
      realMousePress = null;
      return;
    }
    if (touchDerived === false) return;

    pruneExpired(nowTs);
    if (!pendingCompatQueue.length) return;

    const guardEl =
      rawTarget instanceof Element ? rawTarget.closest("[data-ghost-click-guard]") : null;

    const idx = pendingCompatQueue.findIndex((rec) => {
      const hasCoords = event.clientX !== 0 || event.clientY !== 0;
      const withinCoords = hasCoords
        ? Math.hypot(event.clientX - rec.x, event.clientY - rec.y) <= COMPAT_CLICK_COORD_TOLERANCE_PX
        : false;
      // Match the clickable target, any current descendant, OR the original rawTouchTarget
      // (which Vue may have synchronously unmounted/replaced during target.click(), e.g. Play->Pause SVG).
      const sameTarget =
        rawTarget === rec.target ||
        rec.target.contains(rawTarget) ||
        rawTarget === rec.rawTouchTarget ||
        rec.rawTouchTarget.contains(rawTarget);
      if (sameTarget) {
        return !hasCoords || withinCoords;
      }
      // Cross-node suppression is strictly scoped to newly mounted dismiss scrims
      // ([data-ghost-click-guard]) at the exact same touch coordinates — never adjacent buttons.
      // Genuine second taps on [data-ghost-click-guard] execute synchronously on touchend
      // (single path, detail===0), so ALL trailing detail>0 compat clicks at that spot are safely suppressed.
      return Boolean(guardEl) && withinCoords;
    });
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
    sawRealMouseMoveSinceTouch = false;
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
    sawRealMouseMoveSinceTouch = false;
    pruneExpired(nowTs);
    pendingCompatQueue.push({
      target,
      rawTouchTarget: candidate.rawTouchTarget,
      x: endX,
      y: endY,
      createdAt: nowTs,
      expiresAt: nowTs + compatClickSuppressMs,
    });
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
    }
  };

  win.addEventListener("pointermove", onPointerMove, { capture: true, passive: true });
  win.addEventListener("pointerdown", onPointerDown, { capture: true, passive: true });
  win.addEventListener("click", onClickCapture, { capture: true });
  win.addEventListener("touchstart", onTouchStart, { capture: true, passive: true });
  win.addEventListener("touchmove", onTouchMove, { capture: true, passive: true });
  win.addEventListener("touchcancel", onTouchCancel, { capture: true, passive: true });
  win.addEventListener("touchend", onTouchEnd, { capture: true, passive: false });

  return () => {
    pendingCompatQueue.length = 0;
    activeTap = null;
    lastSyntheticTap = null;
    realMousePress = null;
    sawRealMouseMoveSinceTouch = false;
    win.removeEventListener("pointermove", onPointerMove, { capture: true });
    win.removeEventListener("pointerdown", onPointerDown, { capture: true });
    win.removeEventListener("click", onClickCapture, { capture: true });
    win.removeEventListener("touchstart", onTouchStart, { capture: true });
    win.removeEventListener("touchmove", onTouchMove, { capture: true });
    win.removeEventListener("touchcancel", onTouchCancel, { capture: true });
    win.removeEventListener("touchend", onTouchEnd, { capture: true });
  };
}
