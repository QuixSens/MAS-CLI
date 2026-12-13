// Spatial navigation for the TV layout: D-pad arrows move focus to the best focusable element in
// that direction (geometry only, one getBoundingClientRect pass over the candidates per key press),
// OK activates, Back goes back, media keys press the page's Play. Focus is never left on <body>:
// after a route change, a list reload or a dialog closing it is put back somewhere sensible, and
// Back/Forward restores the element that had focus on that history entry.
//
// Nothing here runs unless the TV layout is on (initSpatialNav is only called then).

import { entryTag, libraryChanged } from "../hooks";

type Dir = "left" | "right" | "up" | "down";
type Box = { left: number; right: number; top: number; bottom: number; cx: number; cy: number; w: number; h: number };

const FOCUSABLE = 'a[href], button, input, select, textarea, summary, [tabindex]';
// Containers a left/right move prefers to stay inside (a rail, a grid, a button row, the nav bar...).
const GROUPS = "[data-nav-group], .rail, .episodes, .grid-posters, .grid-anime, .grid-cards, .segmented, .toolbar, .hero-actions, "
  + ".row-actions, .dialog-actions, .tv-nav, .cast-grid, .char-grid, .staff-grid, .order-strip, .rating-grid, .card-actions, .roots, "
  + ".review-grid, .search-results";
const TEXT_INPUT = new Set(["text", "search", "url", "tel", "password", "email", "number"]);

const DIRS: Record<string, Dir> = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };
const BY_CODE: Record<number, Dir> = { 37: "left", 39: "right", 38: "up", 40: "down" };
const BACK_KEYS = new Set(["Escape", "BrowserBack", "GoBack", "XF86Back"]);
const PLAY_KEYS = new Set(["MediaPlayPause", "MediaPlay", "MediaPause", "MediaTrackNext"]);

const mainEl = () => document.querySelector<HTMLElement>("main.content");
const dialogEl = () => {
  const all = document.querySelectorAll<HTMLElement>("dialog[open]");
  return all.length ? all[all.length - 1] : null;
};

function isCandidate(el: HTMLElement): boolean {
  if (el.tabIndex < 0 || (el as HTMLInputElement).disabled) return false;
  if (el instanceof HTMLInputElement && el.type === "hidden") return false;
  if (el instanceof HTMLAnchorElement && el.target === "_blank") return false; // the WebView cannot open a second window
  if (el.closest('[inert], .toasts, .skip-link, [data-nav-skip]')) return false;
  return el.checkVisibility({ checkVisibilityCSS: true });
}

function box(el: Element): Box {
  const r = el.getBoundingClientRect();
  return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, cx: r.left + r.width / 2, cy: r.top + r.height / 2, w: r.width, h: r.height };
}

/** Everything D-pad focus can land on in the current scope (an open dialog traps focus). */
function candidates(root: ParentNode = dialogEl() ?? document.body): HTMLElement[] {
  const out: HTMLElement[] = [];
  for (const el of root.querySelectorAll<HTMLElement>(FOCUSABLE)) {
    if (!isCandidate(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) out.push(el);
  }
  return out;
}

const groupOf = (el: Element) => el.closest(GROUPS);

/** The best element in direction `dir` from `cur`, or null at an edge. */
function pick(cur: HTMLElement, dir: Dir, list: HTMLElement[]): HTMLElement | null {
  const c = box(cur);
  const horiz = dir === "left" || dir === "right";
  const group = groupOf(cur);
  let best: HTMLElement | null = null, bestScore = Infinity;
  let same: HTMLElement | null = null, sameScore = Infinity;
  let loose: HTMLElement | null = null, looseScore = Infinity; // vertical fallback: partly overlapping rows
  for (const el of list) {
    if (el === cur || cur.contains(el) || el.contains(cur)) continue;
    const r = box(el);
    let score: number;
    let strict = true;
    if (horiz) {
      const ahead = dir === "right" ? r.left >= c.right - 3 || (r.cx > c.cx + 2 && r.right > c.right + 2)
        : r.right <= c.left + 3 || (r.cx < c.cx - 2 && r.left < c.left - 2);
      const vOverlap = Math.min(c.bottom, r.bottom) - Math.max(c.top, r.top);
      if (!ahead || vOverlap <= Math.min(c.h, r.h) * 0.2) continue;
      const along = dir === "right" ? Math.max(0, r.left - c.right) : Math.max(0, c.left - r.right);
      score = along + Math.abs(r.cy - c.cy) * 0.4 + (along === 0 ? Math.abs(r.cx - c.cx) * 0.5 : 0);
    } else {
      strict = dir === "down" ? r.top >= c.bottom - 3 : r.bottom <= c.top + 3;
      if (!strict && !(dir === "down" ? r.cy > c.cy + 4 && r.bottom > c.bottom : r.cy < c.cy - 4 && r.top < c.top)) continue;
      const along = strict ? (dir === "down" ? r.top - c.bottom : c.top - r.bottom) : 40;
      const hOverlap = Math.min(c.right, r.right) - Math.max(c.left, r.left);
      score = Math.max(0, along) + (hOverlap > 0 ? 0 : -hOverlap * 3) + Math.abs(r.cx - c.cx) * 0.25;
    }
    if (!strict) {
      if (score < looseScore) { loose = el; looseScore = score; }
      continue;
    }
    if (score < bestScore) { best = el; bestScore = score; }
    if (horiz && group && score < sameScore && groupOf(el) === group) { same = el; sameScore = score; }
  }
  return (horiz && same) || best || loose;
}

// ------------------------------------------------------------------ scrolling

/** Keep `el` fully visible: scroll its horizontal scroller (a rail), then the page (centered when it was off). */
function reveal(el: HTMLElement) {
  for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
    if (p.scrollWidth <= p.clientWidth + 2) continue;
    const ox = getComputedStyle(p).overflowX;
    if (ox !== "auto" && ox !== "scroll") continue;
    const pr = p.getBoundingClientRect(), er = el.getBoundingClientRect();
    const pad = 24;
    if (er.left < pr.left + pad) p.scrollLeft -= pr.left + pad - er.left;
    else if (er.right > pr.right - pad) p.scrollLeft += er.right - (pr.right - pad);
  }
  if (el.closest(".tv-top")) return; // the bar is always on screen
  const er = el.getBoundingClientRect();
  const head = document.querySelector(".tv-top")?.getBoundingClientRect().bottom ?? 0;
  const top = head + 20, bottom = window.innerHeight - 40;
  if (er.top >= top && er.bottom <= bottom) return;
  const delta = er.height > bottom - top ? er.top - top : er.top + er.height / 2 - (top + bottom) / 2;
  const max = document.documentElement.scrollHeight - window.innerHeight;
  const to = Math.max(0, Math.min(max, window.scrollY + delta));
  if (Math.abs(to - window.scrollY) > 1) window.scrollTo({ top: to, behavior: "smooth" });
}

/** Nothing focusable that way: scroll to read on, but never so far that the focused element leaves the screen. */
function scrollPage(dir: "up" | "down", keep?: HTMLElement | null): boolean {
  const max = document.documentElement.scrollHeight - window.innerHeight;
  if (dir === "down" ? window.scrollY >= max - 1 : window.scrollY <= 0) return false;
  let step = window.innerHeight * 0.6;
  if (keep) {
    const er = keep.getBoundingClientRect();
    const head = document.querySelector(".tv-top")?.getBoundingClientRect().bottom ?? 0;
    step = Math.min(step, dir === "down" ? er.top - (head + 20) : window.innerHeight - 40 - er.bottom);
  }
  if (step < 4) return false;
  window.scrollBy({ top: (dir === "down" ? 1 : -1) * step, behavior: "smooth" });
  return true;
}

// ------------------------------------------------------------------ focus memory and recovery

interface Desc { sig: string; idx: number }
const memory = new Map<number, Desc | null>(); // history entry -> what had focus when it was left
let lastBox: Box | null = null;
let leaving: Desc | null = null; // what had focus when OK was pressed (React may already have swapped the page when hashchange fires)
let pending: { desc: Desc | null; since: number; provisional: boolean } | null = null;

const sigOf = (el: HTMLElement) => `${el.tagName}#${el.id}|${el.getAttribute("href") ?? ""}|${el.getAttribute("aria-label") ?? ""}|${(el.textContent ?? "").trim().slice(0, 60)}`;

/** The page's own controls (not the nav bar), in document order: what a remembered focus is an index into. */
const pageControls = () => candidates(document.body).filter((e) => !e.closest(".tv-top"));

function describe(el: Element | null): Desc | null {
  if (!(el instanceof HTMLElement) || el === document.body || !el.isConnected || el.closest(".tv-top")) return null;
  const idx = pageControls().indexOf(el);
  return idx < 0 ? null : { sig: sigOf(el), idx };
}

// Text fields and the on-screen keyboard: Android's WebView opens the keyboard whenever a text field gets
// focus, so landing on a search box (page open, or just passing it with the D-pad) covered half the
// screen (found on the BRAVIA, 2026-11-08). A field is read-only until OK is pressed on it ("editing");
// leaving it makes it read-only again.
const isField = (el: Element | null): el is HTMLInputElement | HTMLTextAreaElement =>
  (el instanceof HTMLInputElement && TEXT_INPUT.has(el.type)) || el instanceof HTMLTextAreaElement;
const editing = (el: Element | null) => isField(el) && el.dataset.tvEditing === "1";

function guardField(el: Element | null) {
  if (isField(el) && !editing(el) && !el.readOnly) { el.readOnly = true; el.dataset.tvRo = "1"; }
}

/** Editing ends only by the viewer's own action (submit, or arrowing out of the field) - never on focusout:
 *  the keyboard opening and closing makes Android blur and refocus the page's window, which used to drop
 *  editing mid-typing so the keyboard's Enter was taken for "OK on a field" (seen on the BRAVIA). */
function endEditing(el: Element | null) {
  if (!isField(el)) return;
  delete el.dataset.tvEditing;
  guardField(el);
  hideKeyboard();
}

const hideKeyboard = () => (window as unknown as { WTNative?: { hideKeyboard?: () => void } }).WTNative?.hideKeyboard?.();

function startEditing(el: HTMLInputElement | HTMLTextAreaElement) {
  el.blur();
  if (el.dataset.tvRo === "1") { el.readOnly = false; delete el.dataset.tvRo; }
  el.dataset.tvEditing = "1";
  el.focus({ preventScroll: true }); // focus while editable, from a key press: Android opens the keyboard
  el.click();
}

function focusEl(el: HTMLElement) {
  guardField(el);
  el.focus({ preventScroll: true });
  lastBox = box(el);
  reveal(el);
}

function lost(): boolean {
  const a = document.activeElement;
  if (!a || a === document.body || a === document.documentElement || !a.isConnected) return true;
  if (!(a instanceof HTMLElement) || !a.checkVisibility?.()) return true;
  // Android's WebView, on gaining window focus, can leave a plain container (seen: <div id="root">) as the
  // active element. Searching for a neighbour from a box that holds the whole page finds nothing, so
  // anything that is not a real D-pad target counts as "no focus" (found on the BRAVIA, 2026-11-08).
  return !a.matches(FOCUSABLE) || !isCandidate(a);
}

/** Somewhere sensible to put focus: the candidate nearest to where it was, else the first one in the page body. */
function refocus(): boolean {
  const list = candidates();
  if (!list.length) return false;
  const main = mainEl();
  const inMain = list.filter((e) => main?.contains(e));
  const pool = dialogEl() ? list : inMain.length ? inMain : list;
  let target = pool[0];
  if (lastBox) {
    let bestD = Infinity;
    for (const el of pool) {
      const b = box(el);
      const d = Math.hypot(b.cx - lastBox.cx, b.cy - lastBox.cy);
      if (d < bestD) { bestD = d; target = el; }
    }
  }
  focusEl(target);
  return true;
}

function resolvePending() {
  if (!pending) return;
  const p = pending;
  const list = pageControls();
  if (!p.desc) { // a page opened fresh: its first control, as soon as it has one
    if (list.length && lost()) focusEl(list[0]);
    if (list.length) pending = null;
    return;
  }
  const same = list.map((e, i) => ({ e, i })).filter((x) => sigOf(x.e) === p.desc!.sig);
  if (same.length) {
    const hit = same.reduce((a, b) => (Math.abs(b.i - p.desc!.idx) < Math.abs(a.i - p.desc!.idx) ? b : a));
    focusEl(hit.e);
    pending = null;
    return;
  }
  const waited = performance.now() - p.since;
  if (waited > 3000) { pending = null; if (lost()) refocus(); return; }
  if (waited > 700 && lost() && list.length) { focusEl(list[0]); p.provisional = true; } // do not sit without focus while data loads
}

let scheduled = 0;
function schedule() {
  if (scheduled) return;
  scheduled = requestAnimationFrame(() => {
    scheduled = 0;
    if (pending) return resolvePending();
    if (lost()) refocus();
  });
}

// ------------------------------------------------------------------ keys

function atEdge(el: HTMLInputElement | HTMLTextAreaElement, dir: Dir): boolean {
  let s: number | null = null, e: number | null = null;
  try { s = el.selectionStart; e = el.selectionEnd; } catch { /* type without a caret (number) */ }
  if (s === null || e === null) return true;
  if (s !== e) return false;
  const len = el.value.length;
  if (dir === "left") return s === 0;
  if (dir === "right") return s === len;
  if (el instanceof HTMLTextAreaElement) {
    return dir === "up" ? !el.value.slice(0, s).includes("\n") : !el.value.slice(s).includes("\n");
  }
  return true;
}

function playPrimary() {
  const a = document.activeElement as HTMLElement | null;
  const disc = a?.closest(".card, .anime-card")?.querySelector<HTMLButtonElement>(".play-disc:not(:disabled)");
  const btn = disc ?? mainEl()?.querySelector<HTMLButtonElement>(".hero-actions .btn.primary:not(:disabled)");
  btn?.click();
}

function goBack() {
  const dlg = dialogEl();
  if (dlg) { dlg.querySelector<HTMLButtonElement>(".dialog-actions button")?.click(); return; } // Cancel
  if (history.length > 1) history.back();
}

function onKey(e: KeyboardEvent) {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const key = e.key;
  const dir = DIRS[key] ?? (key === "Unidentified" ? BY_CODE[e.keyCode] : undefined);
  const enter = key === "Enter" || key === "Accept" || key === "Select" || (key === "Unidentified" && (e.keyCode === 13 || e.keyCode === 23));
  const back = BACK_KEYS.has(key) || (key === "Unidentified" && e.keyCode === 4);
  const media = PLAY_KEYS.has(key);
  if (!dir && !enter && !back && !media && key !== "PageDown" && key !== "PageUp") return;
  pending = null; // the viewer took over

  if (back) { e.preventDefault(); e.stopPropagation(); if (!e.repeat) goBack(); return; }
  if (media) { e.preventDefault(); if (!e.repeat) playPrimary(); return; }
  if (key === "PageDown" || key === "PageUp") { e.preventDefault(); scrollPage(key === "PageDown" ? "down" : "up", document.activeElement as HTMLElement); return; }

  if (lost()) { // focus was lost: this press puts it back (and is otherwise consumed)
    e.preventDefault();
    if (dir || enter) refocus();
    return;
  }
  const cur = document.activeElement as HTMLElement;
  const typing = editing(cur);

  if (enter) {
    if (typing) { // Enter from the keyboard while editing submits; then close the keyboard, keep focus here
      // The keyboard stays up on its own; the TV app exposes one native call to close it. Call it again shortly
      // after: the keyboard handles its own Enter after the page saw it and would stay open otherwise.
      endEditing(cur);
      for (const ms of [250, 800]) setTimeout(hideKeyboard, ms);
      return;
    }
    if (isField(cur)) { // OK on a field: make it editable and open the keyboard
      e.preventDefault();
      e.stopPropagation();
      if (!e.repeat) startEditing(cur);
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    if (e.repeat) return;
    leaving = describe(cur);
    activated = cur;
    if (cur instanceof HTMLSelectElement) {
      try { cur.showPicker(); } catch { cur.click(); }
    } else cur.click();
    return;
  }

  // arrows
  if (typing && (dir === "left" || dir === "right" || dir === "up" || dir === "down") && !atEdge(cur as HTMLInputElement, dir!)) return;
  e.preventDefault();
  e.stopPropagation();
  if (typing) endEditing(cur);
  const next = pick(cur, dir!, candidates());
  if (next) { focusEl(next); return; }
  if ((dir === "up" || dir === "down") && !dialogEl() && scrollPage(dir, cur)) return; // nothing focusable that way: read on
  reveal(cur); // the page may have grown since it was focused
}

let started = false;
// The control last pressed with OK. Play disables itself while the job opens, and the native player
// screen then covers the WebView; when the app comes back to the page (MainActivity.onResume dispatches
// "wt-resume" - window focus is no signal, the on-screen keyboard toggles it), focus returns to that
// control and the library data is fetched again, since the player has just written progress
// (found on the BRAVIA, 2026-11-08).
let activated: HTMLElement | null = null;

function onAppResume() {
  libraryChanged();
  const el = activated;
  if (!el) return;
  let tries = 0;
  const attempt = () => {
    if (!el.isConnected) return;
    if (isCandidate(el)) { focusEl(el); return; }
    if (++tries < 20) setTimeout(attempt, 150); // still disabled while the job finishes
  };
  attempt();
}

/** Install the key handling and the focus recovery. Call once, when the TV layout is on. */
export function initSpatialNav() {
  if (started) return;
  started = true;
  window.addEventListener("keydown", onKey, true);
  document.addEventListener("focusin", (e) => {
    const t = e.target;
    if (t instanceof HTMLElement && t !== document.body) lastBox = box(t);
  });
  new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled", "hidden", "open"] });
  document.addEventListener("close", schedule, true); // <dialog> closing
  document.addEventListener("focusout", () => setTimeout(schedule, 0));
  // A component focusing a field by itself (autofocus, a search page) must not open the keyboard either.
  document.addEventListener("focusin", (e) => guardField(e.target as Element), true);
  window.addEventListener("wt-resume", onAppResume);

  // History entries: remember what had focus when an entry is left, restore it when it comes back.
  let cur = entryTag();
  window.addEventListener("hashchange", () => {
    memory.set(cur, leaving ?? describe(document.activeElement));
    leaving = null;
    cur = entryTag();
    pending = { desc: memory.get(cur) ?? null, since: performance.now(), provisional: false };
    lastBox = null;
    schedule();
  });
  pending = { desc: null, since: performance.now(), provisional: false };
  schedule();
  // Also a safety net: Android's WebView can move focus to a plain container on its own (after a route
  // change, or when its window regains focus) without any event the page sees; never leave it there.
  window.setInterval(() => { if (pending) resolvePending(); else if (lost()) refocus(); }, 200);
}

/** For tests and the page: put focus on the first control of the page body. */
export function focusFirst() { pending = { desc: null, since: performance.now(), provisional: false }; resolvePending(); }
