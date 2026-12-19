// The TV's remote control: D-pad focus, OK, Back and text entry for the TV layout. Nothing here runs unless the
// TV layout is on (initSpatialNav is only called then).
//
// How it is built (docs/TV.md, "Remote control"):
//  * Focus moves by geometry: the best focusable element in the arrow's direction (one getBoundingClientRect pass).
//  * Layers: an open <dialog> or a popover menu (.menu-pop) is the top layer. Focus cannot leave it, it gets focus
//    when it opens, Back closes it, and focus goes back to the control that opened it.
//  * Back: Android gives the Back key to the app, never to the page, so MainActivity asks `window.wtBack()` first.
//    It closes the top layer and answers true; false lets the app go back in history (or offer to exit).
//  * Text: on the TV the app types for the page (WTNative.editText): the page's fields are read-only, so the WebView
//    never opens the keyboard by itself (it used to on any focus), and the app reports every change and the end of
//    typing (`window.wtEntry`). Without the app (a desktop browser with ?tv=1) a field becomes editable on OK.
//  * Focus is put back whenever it is lost (a route change, a list reload, a layer closing, the app resuming), and
//    Back/Forward restores the control that had focus on that history entry.

import { entryTag, libraryChanged } from "../hooks";

type Dir = "left" | "right" | "up" | "down";
type Box = { left: number; right: number; top: number; bottom: number; cx: number; cy: number; w: number; h: number };

const FOCUSABLE = 'a[href], button, input, select, textarea, summary, [tabindex]';
// Containers a left/right move prefers to stay inside (a rail, a grid, a button row, the nav bar...).
const GROUPS = "[data-nav-group], .rail, .episodes, .stills, .grid-posters, .grid-anime, .grid-cards, .grid-wide, .segmented, .toolbar, .hero-actions, "
  + ".row-actions, .dialog-actions, .pill, .top-side, .filters, .chips, .cast-grid, .char-grid, .staff-grid, .order-strip, .rating-grid, .card-actions, .roots, "
  + ".review-grid, .search-results, .hits, .stage-dots";
const LAYERS = "dialog[open], .menu-pop";
const PRIMARY = ".play-disc, .still-art";        // what OK does on a card or an episode: play
const TEXT_INPUT = new Set(["text", "search", "url", "tel", "password", "email", "number"]);

const DIRS: Record<string, Dir> = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };
const BY_CODE: Record<number, Dir> = { 37: "left", 39: "right", 38: "up", 40: "down" };
const BACK_KEYS = new Set(["Escape", "BrowserBack", "GoBack", "XF86Back"]);
const PLAY_KEYS = new Set(["MediaPlayPause", "MediaPlay", "MediaPause", "MediaTrackNext"]);

interface Native { editText?: (json: string) => void; endText?: () => void }
const native = (): Native | null => {
  const n = (window as unknown as { WTNative?: Native }).WTNative;
  return n?.editText ? n : null;
};

const mainEl = () => document.querySelector<HTMLElement>("main.content");

// ------------------------------------------------------------------ layers

/** The top layer (an open dialog, else an open popover menu), or null. */
function layerEl(): HTMLElement | null {
  const all = [...document.querySelectorAll<HTMLElement>(LAYERS)].filter((el) => el.isConnected && el.checkVisibility());
  if (!all.length) return null;
  const dialogs = all.filter((el) => el instanceof HTMLDialogElement);
  const pool = dialogs.length ? dialogs : all;
  // A popover inside the top dialog is above it.
  const top = pool[pool.length - 1];
  const inner = all.filter((el) => !(el instanceof HTMLDialogElement) && top.contains(el));
  return inner.length ? inner[inner.length - 1] : top;
}

/** The button that opened a popover menu. */
const openerOf = (layer: HTMLElement) =>
  layer.parentElement?.querySelector<HTMLElement>(':scope > [aria-expanded="true"], :scope > [aria-haspopup]') ?? null;

/** Close the top layer the way its own component does: a dialog by its cancel event, a menu by Escape. */
function closeLayer(layer: HTMLElement) {
  if (layer instanceof HTMLDialogElement) {
    const ev = new Event("cancel", { cancelable: true });
    if (layer.dispatchEvent(ev)) layer.close();
  } else {
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
  }
}

let layer: HTMLElement | null = null;          // the layer focus was last trapped in
let layerOpener: HTMLElement | null = null;     // what had focus when it opened
let outside: HTMLElement | null = null;         // the last control focused outside every layer (a dialog focuses itself
                                                // before the page sees it open, so "what has focus now" is too late)

/** Keep track of layers opening and closing: focus goes in when one opens, back to its opener when it closes. */
function syncLayer() {
  const now = layerEl();
  if (now === layer) return;
  const was = layer, opener = layerOpener;
  layer = now;
  if (now) {
    const a = document.activeElement as HTMLElement | null;
    if (!was || !now.contains(was)) layerOpener = a && !now.contains(a) ? a : (outside ?? openerOf(now));
    if (!a || !now.contains(a)) {
      const list = candidates(now);
      const chosen = list.find((e) => e.getAttribute("aria-checked") === "true" || e.getAttribute("aria-current")) ?? list[0];
      if (chosen) focusEl(chosen);
    }
    return;
  }
  layerOpener = null;
  // Closed: back to the control that opened it, if it is still there.
  if (opener && opener.isConnected && isCandidate(opener)) focusEl(opener);
  else if (lost()) refocus();
}

// ------------------------------------------------------------------ candidates and geometry

/** A card is one stop for the remote: its play button when it can play (else its link). Its small extras (the title
 *  link, Mark as watched, + My List) are for a pointer; on the TV, holding OK on the card opens its page instead. */
function secondary(el: HTMLElement): boolean {
  if (el.matches(".quick, .stage-link")) return true;    // the stage's title: "More info" is beside Play
  const card = el.closest(".card, .still");
  if (!card || el.matches(PRIMARY)) return false;
  return !!card.querySelector(`:is(${PRIMARY}):not(:disabled)`);
}

function isCandidate(el: HTMLElement): boolean {
  if (el.tabIndex < 0 || (el as HTMLInputElement).disabled) return false;
  if (secondary(el)) return false;
  if (el instanceof HTMLInputElement && el.type === "hidden") return false;
  if (el instanceof HTMLAnchorElement && el.target === "_blank") return false; // the WebView cannot open a second window
  if (el.closest('[inert], .toasts, .skip-link, [data-nav-skip]')) return false;
  return el.checkVisibility({ checkVisibilityCSS: true });
}

function box(el: Element): Box {
  const r = el.getBoundingClientRect();
  return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, cx: r.left + r.width / 2, cy: r.top + r.height / 2, w: r.width, h: r.height };
}

/** Everything D-pad focus can land on in the current scope (the top layer traps focus). */
function candidates(root: ParentNode = layerEl() ?? document.body): HTMLElement[] {
  const out: HTMLElement[] = [];
  for (const el of root.querySelectorAll<HTMLElement>(FOCUSABLE)) {
    if (!isCandidate(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) out.push(el);
  }
  return out;
}

const groupOf = (el: Element) => el.closest(GROUPS);
const inNav = (el: Element) => !!el.closest("header.top");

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
  const found = (horiz && same) || best || loose;
  // Up into the menu bar lands on the page you are on (as on every TV app), not on whichever tab is above.
  if (found && dir === "up" && inNav(found) && !inNav(cur)) {
    const here = document.querySelector<HTMLElement>('header.top .pill a[aria-current="page"]');
    if (here && isCandidate(here)) return here;
  }
  return found;
}

// ------------------------------------------------------------------ scrolling

// A held arrow key arrives every ~50 ms, faster than the TV draws a page and far faster than a smooth scroll (300-500
// ms). Smooth scrolls restarted on every press fell ever further behind: focus ran screens away from what was shown
// (found on the BRAVIA, 2026-12-18). The remote's presses cannot be told apart by `repeat`, so the rules go by state:
// an arrow waits until the previous move has been drawn (`drawing`), and the page glides only when it is not already
// on its way somewhere - a scroll still under way means the keys are faster than it, and the page jumps instead.
let drawing = false;
let goal: number | null = null;                   // where the page's last scroll is going
window.addEventListener("scrollend", () => { goal = null; });

/** Scroll the page to `top`: smoothly for a single step, at once while an earlier scroll has not arrived. */
function scrollPageTo(top: number) {
  const max = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
  top = Math.max(0, Math.min(max, top));
  const busy = goal !== null && Math.abs(window.scrollY - goal) > 1;
  if (Math.abs(top - window.scrollY) <= 1 && !busy) return;
  goal = top;
  window.scrollTo({ top, behavior: busy ? "instant" : "smooth" });
}

/** The next arrow may move once this move is on the screen (two frames: laid out, then painted). */
function afterDraw() {
  drawing = true;
  requestAnimationFrame(() => requestAnimationFrame(() => { drawing = false; }));
}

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
  if (layerEl()?.contains(el)) { el.scrollIntoView({ block: "nearest" }); return; } // a dialog or a menu scrolls itself
  // The menu bar sits at the top of the page: going there shows the top of the page.
  if (inNav(el)) { scrollPageTo(0); return; }
  const er = el.getBoundingClientRect();
  // Near the top of the page: show the page from its top (the bar and the start of the stage stay in view).
  if (window.scrollY + er.top < window.innerHeight * 0.62) { scrollPageTo(0); return; }
  const top = 20, bottom = window.innerHeight - 30;
  if (er.top >= top && er.bottom <= bottom) return;
  const delta = er.height > bottom - top ? er.top - top : er.top + er.height / 2 - (top + bottom) / 2;
  scrollPageTo(window.scrollY + delta);
}

/** Nothing focusable that way: scroll to read on, but never so far that the focused element leaves the screen. */
function scrollPage(dir: "up" | "down", keep?: HTMLElement | null): boolean {
  const max = document.documentElement.scrollHeight - window.innerHeight;
  if (dir === "down" ? window.scrollY >= max - 1 : window.scrollY <= 0) return false;
  let step = window.innerHeight * 0.6;
  if (keep) {
    const er = keep.getBoundingClientRect();
    step = Math.min(step, dir === "down" ? er.top - 20 : window.innerHeight - 30 - er.bottom);
  }
  if (step < 4) return false;
  scrollPageTo(window.scrollY + (dir === "down" ? 1 : -1) * step);
  return true;
}

// ------------------------------------------------------------------ focus memory and recovery

interface Desc { sig: string; idx: number }
const memory = new Map<number, Desc | null>(); // history entry -> what had focus when it was left
let lastBox: Box | null = null;
let lastFocused: HTMLElement | null = null; // the last real D-pad target that had focus (never a container)
let leaving: Desc | null = null; // what had focus when OK was pressed (React may already have swapped the page when hashchange fires)
let pending: { desc: Desc | null; since: number } | null = null;

const sigOf = (el: HTMLElement) => `${el.tagName}#${el.id}|${el.getAttribute("href") ?? ""}|${el.getAttribute("aria-label") ?? ""}|${(el.textContent ?? "").trim().slice(0, 60)}`;

/** The page's own controls (not the nav bar), in document order: what a remembered focus is an index into. */
const pageControls = () => candidates(document.body).filter((e) => !inNav(e));

function describe(el: Element | null): Desc | null {
  if (!(el instanceof HTMLElement) || el === document.body || !el.isConnected || inNav(el)) return null;
  const idx = pageControls().indexOf(el);
  return idx < 0 ? null : { sig: sigOf(el), idx };
}

function focusEl(el: HTMLElement) {
  guardField(el);
  el.focus({ preventScroll: true });
  lastBox = box(el);
  lastFocused = el;
  reveal(el);
}

function lost(): boolean {
  const a = document.activeElement;
  if (!a || a === document.body || a === document.documentElement || !a.isConnected) return true;
  if (!(a instanceof HTMLElement) || !a.checkVisibility?.()) return true;
  // Android's WebView, on gaining window focus, can leave a plain container (seen: <div id="root">) as the
  // active element; anything that is not a real D-pad target counts as "no focus" (found on the BRAVIA, 2026-11-08).
  if (!a.matches(FOCUSABLE) || !isCandidate(a)) return true;
  const l = layerEl();
  return !!l && !l.contains(a);                    // behind an open layer
}

/** Somewhere sensible to put focus: the candidate nearest to where it was, else the page's first control. */
function refocus(): boolean {
  const list = candidates();
  if (!list.length) return false;
  const main = mainEl();
  const inMain = list.filter((e) => main?.contains(e));
  const pool = layerEl() ? list : inMain.length ? inMain : list;
  // The control that just lost focus to a container (the WebView does that on its own) is still the right one, or,
  // when a re-render replaced it, its twin with the same signature.
  if (lastFocused) {
    const was = lastFocused;
    const back = was.isConnected && pool.includes(was) ? was : pool.find((e) => sigOf(e) === sigOf(was));
    if (back) { focusEl(back); return true; }
  }
  let target = layerEl() ? pool[0] : startOf(pool);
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

/** Where a freshly opened page starts: its main action (Play, Resume) when it has one, else its first control. */
function startOf(list: HTMLElement[]): HTMLElement {
  const main = list.find((e) => e.matches(".stage .hero-actions .btn.primary, .hero-actions .btn.primary, [data-tv-start]"));
  if (main) return main;
  // The head's main button is there but off ("Choose a version below"): the choice it points to comes first.
  const off = mainEl()?.querySelector<HTMLElement>(".hero-actions .btn.primary:disabled");
  const stage = off?.closest(".stage");
  const below = stage && list.find((e) => !stage.contains(e) && !!(stage.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING));
  // Filters ahead of the content (My List's All / Movies / Series) refine it: the content comes first.
  return below || list.find((e) => !e.closest(".segmented, .filters, .chips")) || list[0];
}

/** A page still loading what comes before (or holds) where focus would start: its head (Play is not there yet) or its
 *  first list (a skeleton, `Loading`), so focus does not settle on whatever control sits below it meanwhile. */
function loading(start: HTMLElement | null): boolean {
  const busy = mainEl()?.querySelector<HTMLElement>('[aria-busy="true"], .stage.empty');
  if (!busy) return false;
  return !start || busy.contains(start) || !!(busy.compareDocumentPosition(start) & Node.DOCUMENT_POSITION_FOLLOWING);
}

function resolvePending() {
  if (!pending) return;
  const p = pending;
  const list = pageControls();
  const waited = performance.now() - p.since;
  if (!p.desc) { // a page opened fresh: its main action, once its head (the stage) has loaded
    const start = list.length ? startOf(list) : null;
    if (start?.matches(".hero-actions .btn.primary")) { focusEl(start); pending = null; return; }
    if (loading(start) && waited < 8000) {
      // Meanwhile focus waits on the page's own tab, never on whichever control happens to be there first.
      const tab = document.querySelector<HTMLElement>('header.top .pill a[aria-current="page"]');
      if (lost() && tab && isCandidate(tab)) focusEl(tab);
      return;
    }
    if (!list.length) { if (waited > 8000) pending = null; return; }
    const a = document.activeElement;
    if (lost() || (a instanceof HTMLElement && inNav(a))) focusEl(start!);
    pending = null;
    return;
  }
  const same = list.map((e, i) => ({ e, i })).filter((x) => sigOf(x.e) === p.desc!.sig);
  if (same.length) {
    const hit = same.reduce((a, b) => (Math.abs(b.i - p.desc!.idx) < Math.abs(a.i - p.desc!.idx) ? b : a));
    focusEl(hit.e);
    pending = null;
    return;
  }
  if (waited > 4000) { pending = null; if (lost()) refocus(); return; }
  if (lost() && list.length) focusEl(list[Math.min(p.desc.idx, list.length - 1)]); // never sit without focus while data loads
}

let scheduled = 0;
function schedule() {
  if (scheduled) return;
  scheduled = requestAnimationFrame(() => {
    scheduled = 0;
    syncLayer();
    if (pending) return resolvePending();
    if (lost()) refocus();
  });
}

// ------------------------------------------------------------------ text fields

const isField = (el: Element | null): el is HTMLInputElement | HTMLTextAreaElement =>
  (el instanceof HTMLInputElement && TEXT_INPUT.has(el.type)) || el instanceof HTMLTextAreaElement;

/** On the TV a page field is never editable by itself: only the app types into it (or OK, without the app). */
function guardField(el: Element | null) {
  if (!isField(el) || el.dataset.tvTyping === "1") return;
  if (!el.readOnly) { el.readOnly = true; el.dataset.tvRo = "1"; }
  el.setAttribute("inputmode", "none");
}

let typing: HTMLInputElement | HTMLTextAreaElement | null = null;

/** Set a field's value the way typing does, so React (or any listener) sees it. */
function setValue(el: HTMLInputElement | HTMLTextAreaElement, v: string) {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(el, v);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

/** Enter in a field: the page's own key handler first, then the form's submit (what a browser does). */
function submit(el: HTMLInputElement | HTMLTextAreaElement) {
  const ev = new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true, cancelable: true });
  if (el.dispatchEvent(ev) && el.form) el.form.requestSubmit();
}

function startTyping(el: HTMLInputElement | HTMLTextAreaElement) {
  const n = native();
  typing = el;
  el.classList.add("tv-typing");
  if (n) {
    // The keyboard takes the lower ~45% of the screen and the page does not shrink under it: a field lower down goes up.
    const at = el.getBoundingClientRect();
    if (at.bottom > window.innerHeight * 0.5) window.scrollBy({ top: at.top - 100, behavior: "instant" });
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    n.editText!(JSON.stringify({
      value: el.value, hint: el.placeholder ?? "", kind: el instanceof HTMLInputElement ? el.type : "text",
      action: el.enterKeyHint || (el instanceof HTMLInputElement && el.type === "search" ? "search" : "done"),
      x: r.left, y: r.top, w: r.width, h: r.height, vw: window.innerWidth,
      font: parseFloat(cs.fontSize) || 18, pad: parseFloat(cs.paddingLeft) || 0, weight: parseInt(cs.fontWeight, 10) || 400,
    }));
    return;
  }
  // No app (a desktop browser with ?tv=1): the field itself becomes editable until Enter, Escape or an arrow out.
  el.dataset.tvTyping = "1";
  el.readOnly = false;
  el.removeAttribute("inputmode");
  el.focus({ preventScroll: true });
}

function stopTyping(how: "submit" | "cancel") {
  const el = typing;
  typing = null;
  if (!el) return;
  el.classList.remove("tv-typing");
  delete el.dataset.tvTyping;
  guardField(el);
  if (how === "submit") submit(el);
  if (el.isConnected && isCandidate(el) && document.activeElement !== el) focusEl(el);
}

/** Called by the app while it types for the page (MainActivity). */
const entryApi = {
  input(v: string) { if (typing) setValue(typing, v); },
  done(v: string, submitted: boolean) {
    if (typing && typing.value !== v) setValue(typing, v);
    stopTyping(submitted ? "submit" : "cancel");
  },
};

// ------------------------------------------------------------------ keys

function atEdge(el: HTMLInputElement | HTMLTextAreaElement, dir: Dir): boolean {
  let s: number | null = null, e: number | null = null;
  try { s = el.selectionStart; e = el.selectionEnd; } catch { /* type without a caret (number) */ }
  if (s === null || e === null) return true;
  if (s !== e) return false;
  const len = el.value.length;
  if (dir === "left") return s === 0;
  if (dir === "right") return s === len;
  if (el instanceof HTMLTextAreaElement) return dir === "up" ? !el.value.slice(0, s).includes("\n") : !el.value.slice(s).includes("\n");
  return true;
}

function playPrimary() {
  const a = document.activeElement as HTMLElement | null;
  const disc = a?.closest(".card, .anime-card, .still")?.querySelector<HTMLButtonElement>(".play-disc:not(:disabled)");
  const btn = disc ?? mainEl()?.querySelector<HTMLButtonElement>(".hero-actions .btn.primary:not(:disabled)");
  btn?.click();
}

/** Back, asked by the app before it goes back in history: true when the page used it (closed a layer, ended typing). */
/** The island's pages (Home, Movies, ... My List, Search): Back there steps out towards Home, not through history. */
const TAB_PAGE = /^#\/(home|movies|series|anime|youtube|watchlist|search)?(\?|$)/;

/** Back, in order: typing ends; an open layer closes; on a tab page focus goes up to the island, then to Home, and
 *  on Home the app asks before it closes ("exit"); anywhere else (a title page) the page before it (false). */
function back(): boolean | "exit" {
  if (typing) { native()?.endText?.(); stopTyping("cancel"); return true; }
  const l = layerEl();
  if (l) { closeLayer(l); schedule(); return true; }
  if (!TAB_PAGE.test(location.hash || "#/")) return false;
  const a = document.activeElement;
  const tab = document.querySelector<HTMLElement>('header.top .pill a[aria-current="page"]');
  if (tab && isCandidate(tab) && !(a instanceof HTMLElement && inNav(a))) { focusEl(tab); return true; }
  if (!/^#\/(home)?(\?|$)/.test(location.hash || "#/")) { location.hash = "#/home"; return true; }
  return "exit";
}

function onKey(e: KeyboardEvent) {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const key = e.key;
  const dir = DIRS[key] ?? (key === "Unidentified" ? BY_CODE[e.keyCode] : undefined);
  const enter = key === "Enter" || key === "Accept" || key === "Select" || (key === "Unidentified" && (e.keyCode === 13 || e.keyCode === 23));
  const isBack = BACK_KEYS.has(key) || (key === "Unidentified" && e.keyCode === 4);
  const media = PLAY_KEYS.has(key);
  if (!dir && !enter && !isBack && !media && key !== "PageDown" && key !== "PageUp") return;
  if (!e.isTrusted) return;                          // our own Escape / Enter, sent to a component
  pending = null; // the viewer took over

  const cur = document.activeElement as HTMLElement;
  const editingHere = typing && cur === typing && typing.dataset.tvTyping === "1";   // the browser fallback only

  if (isBack) {
    if (editingHere && key === "Escape") { e.preventDefault(); stopTyping("cancel"); return; }
    e.preventDefault(); e.stopPropagation();
    if (!e.repeat && back() === false && history.length > 1) history.back();   // a browser: the app does this itself
    return;
  }
  if (media) { e.preventDefault(); if (!e.repeat) playPrimary(); return; }
  if (key === "PageDown" || key === "PageUp") { e.preventDefault(); scrollPage(key === "PageDown" ? "down" : "up", cur); return; }

  if (lost()) { // focus was lost: this press puts it back (and is otherwise consumed)
    e.preventDefault();
    if (dir || enter) refocus();
    return;
  }

  if (enter) {
    e.preventDefault();
    e.stopPropagation();
    if (editingHere) { stopTyping("submit"); return; }
    if (cardPlay(cur)) { // a short press plays (on key up), holding OK opens the title's page
      if (!e.repeat) held = { el: cur, long: false };
      else if (held?.el === cur && !held.long) { held.long = true; openDetails(cur); }
      return;
    }
    if (e.repeat) return;
    if (isField(cur)) { startTyping(cur); return; }
    leaving = describe(cur);
    activated = describe(cur);
    if (cur instanceof HTMLSelectElement) {
      try { cur.showPicker(); } catch { cur.click(); }
    } else cur.click();
    return;
  }

  // arrows
  if (editingHere && !atEdge(cur as HTMLInputElement, dir!)) return;
  e.preventDefault();
  e.stopPropagation();
  if (drawing) return;                             // the last move is not on the screen yet (a held key)
  if (editingHere) stopTyping("cancel");
  const next = pick(cur, dir!, candidates());
  afterDraw();
  if (next) { focusEl(next); return; }
  // Nothing focusable that way: read on - but never from the island: it is at the top, and its reveal (scroll to the
  // top) must not be cut short by "a bit further up" on the next press (that left the page 3000 px down, 2026-12-18).
  if ((dir === "up" || dir === "down") && !layerEl() && !inNav(cur) && scrollPage(dir, cur)) return;
  reveal(cur); // the page may have grown since it was focused
}

// ------------------------------------------------------------------ cards: short press plays, hold opens

let held: { el: HTMLElement; long: boolean } | null = null;
const cardPlay = (el: HTMLElement) => el.matches(PRIMARY) && !!el.closest(".card, .still");

/** Holding OK: a card's page (its title link), an episode's details (its words: they pick it without playing). */
function openDetails(el: HTMLElement) {
  const more = el.closest(".card, .still")?.querySelector<HTMLElement>(`a[href]:not(${PRIMARY}), .still-text`);
  if (more) { leaving = describe(el); more.click(); }
}

function onKeyUp(e: KeyboardEvent) {
  const enter = e.key === "Enter" || e.key === "Accept" || e.key === "Select" || (e.key === "Unidentified" && (e.keyCode === 13 || e.keyCode === 23));
  if (!enter || !held) return;
  const h = held;
  held = null;
  e.preventDefault();
  if (h.long || document.activeElement !== h.el || !h.el.isConnected) return;
  leaving = describe(h.el);
  activated = describe(h.el);
  h.el.click();
}

let started = false;
// The control last pressed with OK. Play disables itself while the job opens, and the native player screen then
// covers the WebView; when the app comes back (MainActivity.onResume dispatches "wt-resume" - window focus is no
// signal), focus returns to that control as soon as it is enabled again, and the library data is fetched again,
// since the player has just written progress (found on the BRAVIA, 2026-11-08).
let activated: Desc | null = null;

function onAppResume() {
  libraryChanged();
  if (typing) stopTyping("cancel");                 // the app closed its keyboard when it left
  if (activated) pending = { desc: activated, since: performance.now() };
  schedule();
}

/** Install the key handling and the focus recovery. Call once, when the TV layout is on. */
export function initSpatialNav() {
  if (started) return;
  started = true;
  (window as unknown as { wtBack: () => boolean | "exit"; wtEntry: typeof entryApi }).wtBack = back;
  (window as unknown as { wtEntry: typeof entryApi }).wtEntry = entryApi;
  window.addEventListener("keydown", onKey, true);
  window.addEventListener("keyup", onKeyUp, true);
  document.addEventListener("focusin", (e) => {
    const t = e.target;
    // Only real D-pad targets count: the WebView can focus a plain container (seen: <div id="root">), and taking
    // its box as "where focus was" sent recovery to whatever sat nearest that container's centre.
    if (t instanceof HTMLElement && t.matches(FOCUSABLE) && isCandidate(t)) {
      lastBox = box(t);
      lastFocused = t;
      guardField(t);
      if (!t.closest(LAYERS)) outside = t;
    }
  }, true);
  // Pages re-render, lists reload, layers open and close, buttons get disabled while something starts: each can take
  // the focused element away, so focus is checked after every such change.
  new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled", "hidden", "open", "aria-expanded", "aria-busy"] });
  document.addEventListener("close", schedule, true); // <dialog> closing
  document.addEventListener("focusout", () => setTimeout(schedule, 0));
  // Android's WebView can move focus to a plain container on its own when its window regains focus.
  window.addEventListener("focus", schedule);
  document.addEventListener("visibilitychange", schedule);
  window.addEventListener("wt-resume", onAppResume);

  // History entries: remember what had focus when an entry is left, restore it when it comes back.
  let cur = entryTag();
  window.addEventListener("hashchange", () => {
    if (typing) { native()?.endText?.(); stopTyping("cancel"); }
    memory.set(cur, leaving ?? describe(document.activeElement));
    leaving = null;
    activated = null;
    cur = entryTag();
    pending = { desc: memory.get(cur) ?? null, since: performance.now() };
    lastBox = null;
    lastFocused = null;
    schedule();
  });
  pending = { desc: null, since: performance.now() };
  schedule();
}

/** For tests and the page: put focus on the page's main action. */
export function focusFirst() { pending = { desc: null, since: performance.now() }; resolvePending(); }
