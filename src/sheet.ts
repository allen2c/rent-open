// Phone bottom sheet with native-style dragging (≤ 600 px wide).
//
// The sheet is always full height and slides with translateY, so a drag moves a
// composited layer instead of re-laying out the list every frame. It follows the
// finger 1:1, rubber-bands past the ends, and on release settles on peek / half /
// full using the release velocity (a flick moves one step), like iOS sheets.
//
// Gestures:
//   - handle and tab bar: always drag the sheet; a tap on the handle toggles half/full
//   - list content: drags the sheet unless it is full; when full it scrolls, and a
//     pull down from the very top drags the sheet down again
//   - horizontal swipes (control bar, bookmark chips) are left to the browser

import { t } from "./i18n";

export type SheetState = "peek" | "half" | "full";

const ORDER: SheetState[] = ["peek", "half", "full"];
const START_SLOP = 12; // px a tap may wobble before it counts as a drag, scroll or swipe
const FLICK = 0.6; // px/ms: a release faster than this is a flick
const FLICK_MIN_PX = 24; // and it must have travelled at least this far
const PROJECTION_MS = 200; // a very fast flick lands where this much more momentum would carry it
const SKIP_FLICK = 1.5; // px/ms: faster than this a flick may skip a step (full straight to peek)
const PEEK_PX = 62; // handle + tab bar + a little room above the screen edge (plus safe-area inset)

export function createSheet(el: HTMLElement, isActive: () => boolean, onSettle: (state: SheetState) => void) {
  let state: SheetState = "half";
  let safeInset = safeBottom();
  window.addEventListener("resize", () => (safeInset = safeBottom()));

  const visibleHeight = (s: SheetState) => {
    const full = el.offsetHeight;
    if (s === "full") return full;
    if (s === "half") return Math.round(window.innerHeight * 0.5);
    return PEEK_PX + safeInset;
  };
  const offsetOf = (s: SheetState) => Math.max(0, el.offsetHeight - visibleHeight(s));

  let lastSettleAt = 0;
  function apply(next: SheetState, animate = true) {
    if (next !== state) lastSettleAt = performance.now();
    state = next;
    // half and peek cannot scroll: show the top of the list (tabs, controls)
    if (next !== "full") el.scrollTop = 0;
    el.classList.toggle("sheet-animating", animate);
    el.style.transform = ""; // the body class carries the resting position
    document.body.classList.remove("sheet-peek", "sheet-half", "sheet-full");
    document.body.classList.add(`sheet-${next}`);
    el.querySelector(".sheet-handle")?.setAttribute("aria-label", next === "full" ? t.sheetShrink : t.sheetExpand);
  }

  function set(next: SheetState) {
    if (next !== state) apply(next);
    onSettle(next);
  }

  // --- gesture tracking ------------------------------------------------------------
  type Mode = "undecided" | "sheet" | "native";
  let mode: Mode = "native";
  let startX = 0;
  let startY = 0;
  let startOffset = 0;
  let current = 0;
  let lastY = 0;
  let samples: { y: number; t: number }[] = [];
  let suppressClick = false;
  let headerTouch = false;
  let lastScrollAt = 0;
  let listScrolling = false; // this gesture is scrolling the full sheet's list

  const inHeader = (target: EventTarget | null) =>
    target instanceof Element && Boolean(target.closest(".sheet-handle, .listings-tabs"));

  // From here the sheet follows the finger 1:1 from where it first touched (the
  // browser may have swallowed the first few px of movement, which would otherwise
  // leave the sheet trailing the finger). While dragging, the list cannot scroll.
  function beginSheetDrag() {
    mode = "sheet";
    el.classList.remove("sheet-animating");
    el.classList.add("sheet-dragging");
  }

  el.addEventListener(
    "touchstart",
    (e) => {
      if (!isActive() || e.touches.length !== 1) return;
      const touch = e.touches[0];
      startX = touch.clientX;
      startY = lastY = touch.clientY;
      startOffset = offsetOf(state);
      current = startOffset;
      samples = [{ y: touch.clientY, t: performance.now() }];
      mode = "undecided";
      suppressClick = false;
      listScrolling = false;
      headerTouch = inHeader(e.target);
    },
    { passive: true },
  );

  el.addEventListener(
    "touchmove",
    (e) => {
      if (!isActive()) return;
      const touch = e.touches[0];
      const stepDown = touch.clientY > lastY;
      lastY = touch.clientY;
      if (mode === "native") {
        // full sheet: the list was scrolled back to its top and the finger keeps pulling
        // down: hand the same gesture over to the sheet, as iOS does
        // (touchmove is no longer cancelable once the browser scrolls; sheet-dragging
        // makes the list unscrollable instead, so the move goes to the sheet)
        if (listScrolling && stepDown && el.scrollTop <= 0) {
          beginSheetDrag();
          startY = touch.clientY;
          startOffset = 0;
          samples = [{ y: touch.clientY, t: performance.now() }];
        } else return;
      }
      const dx = touch.clientX - startX;
      const dy = touch.clientY - startY;
      if (mode === "undecided") {
        if (Math.abs(dx) < START_SLOP && Math.abs(dy) < START_SLOP) return;
        if (Math.abs(dx) > Math.abs(dy)) {
          mode = "native"; // a horizontal swipe on a chip row
          return;
        }
        if (!(headerTouch || state !== "full" || (dy > 0 && el.scrollTop <= 0))) {
          mode = "native"; // full sheet: the list scrolls
          listScrolling = true;
          return;
        }
        beginSheetDrag();
      }
      if (e.cancelable) e.preventDefault();
      const raw = startOffset + (touch.clientY - startY);
      const max = offsetOf("peek");
      // rubber band beyond full (raw < 0) and below peek (raw > max)
      current = raw < 0 ? -rubber(-raw) : raw > max ? max + rubber(raw - max) : raw;
      el.style.transform = `translateY(${current}px)`;
      samples.push({ y: touch.clientY, t: performance.now() });
      if (samples.length > 20) samples.shift();
    },
    { passive: false },
  );

  const finish = () => {
    if (mode !== "sheet") {
      mode = "native";
      return;
    }
    mode = "native";
    // the click that may follow this drag is not a tap (cleared by the next touchstart,
    // or shortly after, so a later click without a touch, e.g. VoiceOver, still works)
    suppressClick = true;
    window.setTimeout(() => (suppressClick = false), 400);
    el.classList.remove("sheet-dragging");
    // velocity over the last ~100 ms only; a pause before lifting the finger means no flick
    const now = performance.now();
    const last = samples[samples.length - 1];
    const recent = samples.filter((p) => last.t - p.t <= 100);
    const first = recent[0];
    const velocity = now - last.t > 80 || recent.length < 2 ? 0 : (last.y - first.y) / Math.max(1, last.t - first.t); // + = downward
    const travelled = Math.abs(last.y - samples[0].y);
    let next: SheetState;
    if (Math.abs(velocity) > FLICK && travelled >= FLICK_MIN_PX) {
      // a flick: one step in its direction; only a very fast flick may skip a step
      // (it lands where the momentum would carry it, so full can go straight to peek)
      const projected = current + velocity * PROJECTION_MS;
      const ahead = ORDER.filter((s) => (velocity > 0 ? offsetOf(s) > current + 1 : offsetOf(s) < current - 1)).sort(
        (a, b) => Math.abs(offsetOf(a) - current) - Math.abs(offsetOf(b) - current),
      );
      next = !ahead.length
        ? nearest(current)
        : Math.abs(velocity) > SKIP_FLICK
          ? ahead.reduce((best, s) => (Math.abs(offsetOf(s) - projected) < Math.abs(offsetOf(best) - projected) ? s : best))
          : ahead[0];
    } else {
      next = nearest(current);
    }
    // continue from where the finger left the sheet
    el.style.transform = `translateY(${current}px)`;
    void el.offsetHeight;
    apply(next);
    onSettle(next);
  };
  el.addEventListener("touchend", finish);
  el.addEventListener("touchcancel", finish);

  // a tap that stops a momentum scroll only stops it (as on iOS), it does not select a row
  // half and peek never scroll, not even when focus or scrollIntoView moves to a hidden row
  el.addEventListener(
    "scroll",
    () => {
      lastScrollAt = performance.now();
      if (isActive() && state !== "full" && el.scrollTop !== 0) el.scrollTop = 0;
    },
    { passive: true },
  );

  // a drag that ends over a row must not also select it
  el.addEventListener(
    "click",
    (e) => {
      const now = performance.now();
      const justScrolled = now - lastScrollAt < 120;
      // a second tap of a double tap would land on whatever the sheet just moved under the finger
      const justMoved = now - lastSettleAt < 300 && !(e.target instanceof Element && e.target.closest(".sheet-handle"));
      if (!suppressClick && !justScrolled && !justMoved) return;
      suppressClick = false;
      e.stopPropagation();
      e.preventDefault();
    },
    true,
  );

  // tap on the handle: half <-> full (peek opens to half)
  el.addEventListener("click", (e) => {
    if (!isActive() || !(e.target instanceof Element) || !e.target.closest(".sheet-handle")) return;
    set(state === "half" ? "full" : "half");
  });

  function nearest(offset: number): SheetState {
    return ORDER.reduce((best, s) => (Math.abs(offsetOf(s) - offset) < Math.abs(offsetOf(best) - offset) ? s : best), "half" as SheetState);
  }

  apply("half", false);
  return {
    get state() {
      return state;
    },
    set,
  };
}

// iOS-like resistance past the ends
const rubber = (distance: number) => 24 * Math.log1p(distance / 24);

function safeBottom() {
  const probe = document.createElement("div");
  probe.style.cssText = "position:fixed;bottom:0;height:env(safe-area-inset-bottom);visibility:hidden";
  document.body.appendChild(probe);
  const h = probe.offsetHeight;
  probe.remove();
  return h;
}
