import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, get, post, type FailureDetail, type Job } from "./api";
import { clock } from "./format";
import { isApp, isPhone } from "./tv/tv";
import { setPlaying, setYouTubeScreen } from "./player";
import { friendly, said } from "./wording";

// What the play toasts call the player: the desktop opens mpv, the Android app its own player screen.
const PLAYER = () => isApp()
  ? { opening: "Opening…", closed: "Player closed", playing: "Playing", launching: "Opening the player" }
  : { opening: "Opening…", closed: "Player closed", playing: "Playing", launching: "Opening the player" };

// ------------------------------------------------------------------ data

export interface Loaded<T> {
  data: T | null;
  error: ApiError | Error | null;
  loading: boolean;
  reload: () => void;
}

// App-wide "the library changed" signal: anything that writes (completion marks, notes, splits,
// history removal) emits it, and every live useApi quietly re-fetches, keeping its data on screen.
const changes = new EventTarget();
export function libraryChanged() {
  changes.dispatchEvent(new Event("changed"));
}

export function onLibraryChanged(fn: () => void): () => void {
  changes.addEventListener("changed", fn);
  return () => changes.removeEventListener("changed", fn);
}

// `cache: true` hooks keep the last good response per path for a while, so Back to a page shows it at once.
const CACHE_MS = 10 * 60 * 1000;
const cache = new Map<string, { at: number; data: unknown }>();
const fresh = (path: string) => {
  const c = cache.get(path);
  return c !== undefined && Date.now() - c.at < CACHE_MS;
};

// The app's Discover pages come from the network (seconds on a phone): the last answer is kept between runs and shown
// at once, while a new one is fetched. Search results are not kept.
const KEPT = /^\/(anime\/discover|catalog(\?source=\w+|\/(rows|spotlight)(\?k=\w+)?)?|video\/home\?page=1)$/;
const keptKey = (path: string) => `wt.kept:${path}`;
function kept<T>(path: string | null): T | null {
  if (!path || !isPhone() || !KEPT.test(path)) return null;
  try { return JSON.parse(localStorage.getItem(keptKey(path)) ?? "null") as T | null; } catch { return null; }
}
function keep(path: string, data: unknown) {
  if (!isPhone() || !KEPT.test(path)) return;
  try { localStorage.setItem(keptKey(path), JSON.stringify(data)); } catch { /* full: the page loads as before */ }
}

/** `exact: true`: `data` is only ever the answer for the current `path` (null while a new path loads), never the
 * previous path's - for lists whose items act on what they were asked for (one episode's releases). */
export function useApi<T>(path: string | null, opts: { live?: boolean; cache?: boolean; exact?: boolean } = {}): Loaded<T> {
  const live = opts.live !== false;
  const cached = !!opts.cache;
  const hit = cached && path !== null && fresh(path);
  const [data, setData] = useState<T | null>(() => hit ? (cache.get(path)!.data as T) : cached ? kept<T>(path) : null);
  const [dataPath, setDataPath] = useState<string | null>(hit ? path : null);
  const [errorPath, setErrorPath] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | Error | null>(null);
  const [loading, setLoading] = useState(path !== null && !hit);
  const [tick, setTick] = useState(0);
  const silent = useRef(false);
  const refetch = useRef(false); // reload()/live change: fetch even though the path is cached
  useEffect(() => {
    if (path === null) return;
    const force = refetch.current;
    refetch.current = false;
    if (cached && fresh(path) && !force) return;
    const quiet = silent.current;
    silent.current = false;
    const ctl = new AbortController();
    const before = cached && !force ? kept<T>(path) : null;      // also when the path is known only after the first render
    if (before) { setData(before); setDataPath(path); }
    if (!quiet && !(cached && fresh(path))) setLoading(!before);
    get<T>(path, ctl.signal)
      .then((d) => {
        if (cached) {
          keep(path, d);
          cache.delete(path);
          cache.set(path, { at: Date.now(), data: d });
          if (cache.size > 30) cache.delete(cache.keys().next().value as string);
        }
        setData(d);
        setDataPath(path);
        setError(null);
      })
      .catch((e) => {
        if (e?.name !== "AbortError" && !quiet && !before) {
          setError(e);
          setErrorPath(path);
        }
      })
      .finally(() => {
        if (!ctl.signal.aborted && !quiet) setLoading(false);
      });
    return () => ctl.abort();
  }, [path, tick]);
  useEffect(() => {
    if (!live || path === null) return;
    const on = () => {
      silent.current = true;
      refetch.current = true;
      setTick((t) => t + 1);
    };
    changes.addEventListener("changed", on);
    return () => changes.removeEventListener("changed", on);
  }, [live, path]);
  const reload = useCallback(() => { refetch.current = true; setTick((t) => t + 1); }, []);
  // Path changed to a cached one: show it now (state still holds the previous path's data).
  if (hit) return { data: cache.get(path)!.data as T, error, loading: false, reload };
  if (!opts.exact) return { data, error, loading, reload };
  const err = errorPath === path ? error : null;
  return { data: dataPath === path ? data : null, error: err, loading: dataPath === path ? loading : path !== null && !err, reload };
}

/** Calls fn every `ms` while the page is visible (and once immediately). */
export function usePoll(fn: () => void, ms: number) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    let timer: number | undefined;
    const run = () => {
      if (document.visibilityState === "visible") ref.current();
    };
    run();
    timer = window.setInterval(run, ms);
    const onVis = () => document.visibilityState === "visible" && run();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [ms]);
}

// ------------------------------------------------------------------ routing

export interface Route {
  page: string;
  param: string | null;
  query: URLSearchParams;
}

function parse(): Route {
  const raw = window.location.hash.replace(/^#\/?/, "");
  const [path, qs] = raw.split("?");
  const [page, param] = (path || "home").split("/");
  return { page: page || "home", param: param ?? null, query: new URLSearchParams(qs ?? "") };
}

// Scroll position per history entry (id kept in history.state), restored on Back/Forward once the content is tall enough.
try { history.scrollRestoration = "manual"; } catch { /* old browser */ }
const scrolls = new Map<number, number>();
let entrySeq = 0;
let lastY = 0;
let restoring = 0;
let commits = 0; // routes rendered: restore() measures the new page, never the one being left
const entryId = (): number | undefined => history.state?.wtEntry;
function tag(): number {
  let id = entryId();
  if (id === undefined) {
    id = Date.now() * 1000 + (entrySeq++ % 1000);
    history.replaceState({ ...(history.state ?? {}), wtEntry: id }, "");
  }
  return id;
}

/** The id of the current history entry (tagging it first if needed); the TV focus memory is keyed by it. */
export const entryTag = tag;

function restore(y: number) {
  const token = ++restoring;
  const at = commits;
  const end = performance.now() + 4000;
  const stop = () => { if (restoring === token) restoring++; };
  const evs = ["wheel", "touchstart", "keydown", "mousedown"] as const;
  const cleanup = () => evs.forEach((e) => window.removeEventListener(e, stop));
  evs.forEach((e) => window.addEventListener(e, stop, { passive: true }));
  const step = () => {
    if (restoring !== token) return cleanup();
    if (commits === at && performance.now() <= end) return void requestAnimationFrame(step);
    const room = document.documentElement.scrollHeight - window.innerHeight;
    if (room >= y || performance.now() > end) {
      window.scrollTo({ top: Math.min(y, Math.max(0, room)) });
      lastY = window.scrollY;
      return cleanup();
    }
    requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

export function useRoute(): Route {
  const [route, setRoute] = useState(parse);
  useLayoutEffect(() => { commits++; }, [route]);
  useEffect(() => {
    let cur = tag();
    lastY = window.scrollY;
    const onScroll = () => { lastY = window.scrollY; };
    const on = () => {
      scrolls.set(cur, lastY);
      setRoute(parse());
      const id = entryId();
      const y = id === undefined ? undefined : scrolls.get(id);
      if (y !== undefined && y > 0) restore(y);
      else { restoring++; window.scrollTo({ top: 0 }); lastY = 0; }
      cur = tag();
    };
    // "wt:route" = go(..., { replace }): the same page refined in place, so no scroll reset.
    const quiet = () => setRoute(parse());
    window.addEventListener("hashchange", on);
    window.addEventListener("wt:route", quiet);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("hashchange", on);
      window.removeEventListener("wt:route", quiet);
    };
  }, []);
  return route;
}

/** Navigate. `replace` rewrites the current history entry (for choices that refine a page, not move to a new one). */
export function go(path: string, opts?: { replace?: boolean }) {
  const hash = "#/" + path.replace(/^\//, "");
  if (opts?.replace) {
    history.replaceState(history.state, "", hash);
    window.dispatchEvent(new Event("wt:route")); // replaceState fires no hashchange
  } else window.location.hash = hash;
}

// ------------------------------------------------------------------ toasts

export interface Toast {
  id: number;
  kind: "info" | "success" | "error";
  title: string;
  body?: string;
}

interface ToastApi {
  toasts: Toast[];
  push: (t: Omit<Toast, "id">, ms?: number) => number;
  update: (id: number, t: Omit<Toast, "id">, ms?: number) => void;
  dismiss: (id: number) => void;
}

const ToastCtx = createContext<ToastApi | null>(null);
let toastSeq = 0;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const timers = useRef(new Map<number, number>());
  const dismiss = useCallback((id: number) => {
    setToasts((ts) => ts.filter((t) => t.id !== id));
    const tm = timers.current.get(id);
    if (tm) window.clearTimeout(tm);
    timers.current.delete(id);
  }, []);
  const arm = useCallback((id: number, ms?: number) => {
    const old = timers.current.get(id);
    if (old) window.clearTimeout(old);
    if (ms) timers.current.set(id, window.setTimeout(() => dismiss(id), ms));
  }, [dismiss]);
  const push = useCallback((t: Omit<Toast, "id">, ms = 5000) => {
    const id = ++toastSeq;
    setToasts((ts) => [...ts.slice(-3), { ...t, id }]);
    arm(id, ms);
    return id;
  }, [arm]);
  const update = useCallback((id: number, t: Omit<Toast, "id">, ms = 5000) => {
    setToasts((ts) => (ts.some((x) => x.id === id) ? ts.map((x) => (x.id === id ? { ...t, id } : x)) : [...ts, { ...t, id }]));
    arm(id, ms);
  }, [arm]);
  return <ToastCtx.Provider value={{ toasts, push, update, dismiss }}>{children}</ToastCtx.Provider>;
}

export function useToasts(): ToastApi {
  const ctx = useContext(ToastCtx);
  if (!ctx) throw new Error("ToastProvider missing");
  return ctx;
}

// ------------------------------------------------------------------ playback

export type PlayTarget =
  | { local: { file_id: string } }
  | { media: { media_id: number } }
  | { anime: { anilist: number; episode: number; audio?: "sub" | "dub"; source?: string } }
  | { video: { release_id: string; caption_id?: string } }
  | { download: { download_id: string } }
  | { drive: { file_id: string } }
  | { youtube: { video: string; list?: string; embed?: boolean } };

const WAITING = new Set(["resolving", "launching"]);

/** What a starting video is doing, in the viewer's words (the job's own lines are for the logs). */
export function jobStatus(job: Job): string | null {
  for (let i = job.events.length - 1; i >= 0; i--) {
    const e = job.events[i];
    if (e.kind === "launched" || e.kind === "launching") return "Opening the player…";
    if (e.kind === "status" && e.message)
      return /another|next|other source|not offered|would not|restarted|lower/i.test(e.message) ? "Trying another version…" : "Getting it ready…";
    if (e.kind === "resolving") return "Finding the best version…";
  }
  return null;
}

/** Start playback and follow the job until the player is playing, or it failed. */
export function usePlay(onDone?: () => void) {
  const { push, update } = useToasts();
  const [busy, setBusy] = useState<string | null>(null);
  const [failure, setFailure] = useState<{ message: string; details: FailureDetail[] } | null>(null);
  const play = useCallback(
    async (target: PlayTarget, label: string, opts: { fromStart?: boolean } = {}) => {
      const key = JSON.stringify(target);
      setBusy(key);
      setPlaying("starting", true);                      // a trailer behind the page makes way
      setFailure(null);
      const tid = push({ kind: "info", title: PLAYER().opening, body: label }, 0);
      try {
        const start = () => post<Job>("/play", { ...target, from_start: !!opts.fromStart });
        let job = await start();
        // Anime: anime-sh searches providers and resolves hosts first (several seconds).
        // YouTube too: a video that is refused is asked about and opened again, which takes longer than a plain start.
        const slow = "anime" in target || "video" in target || job.kind !== "local";
        const follow = async () => {
          const deadline = Date.now() + (slow ? 120000 : 25000);
          while (WAITING.has(job.state) && Date.now() < deadline && !(job.embed && "item_id" in job.embed)) {
            await new Promise((r) => setTimeout(r, 600));
            job = await get<Job>(`/jobs/${job.id}`);
            const line = jobStatus(job);
            if (WAITING.has(job.state)) update(tid, { kind: "info", title: PLAYER().opening, body: line ? `${label} · ${line}` : label }, 0);
          }
        };
        await follow();
        // Age-restricted and not signed in: the sign-in opens by itself, and the video starts once it is done.
        if (job.state === "failed" && job.sign_in) {
          update(tid, { kind: "info", title: "Sign in to watch this", body: "It is age-restricted: use a spare account." }, 0);
          await post("/youtube/signin", {});
          let s: { signed_in: boolean; signing_in: boolean; sign_in_error: string | null };
          do {
            await new Promise((r) => setTimeout(r, 1500));
            s = await get("/youtube/settings");
          } while (s.signing_in);
          if (s.signed_in && !s.sign_in_error) {
            update(tid, { kind: "info", title: PLAYER().opening, body: label }, 0);
            job = await start();
            await follow();
          } else job = { ...job, message: s.sign_in_error ?? job.message };
        }
        // Our player could not open a YouTube video: YouTube's own player in the page takes over (tracked the same).
        // The job names the video, so this works for a resume from History / Continue too.
        const yt = (job.target as { youtube?: { video: string; list?: string | null } }).youtube;
        if (job.state === "failed" && job.embed && "fallback" in job.embed && yt) {
          update(tid, { kind: "info", title: PLAYER().opening, body: `${label} · Opening in YouTube's player…` }, 0);
          job = await post<Job>("/play", { youtube: { video: yt.video, ...(yt.list ? { list: yt.list } : {}), embed: true },
                                           from_start: !!opts.fromStart });
        }
        if (job.embed && "item_id" in job.embed) {
          setYouTubeScreen(job.embed);
          update(tid, { kind: "success", title: PLAYER().playing, body: job.label || label }, 4000);
        } else if (job.state === "failed") {
          const why = friendly(job.message, null);
          console.warn("could not play:", job.message, job.details);
          // The YouTube pages show only this note: it carries the reason.
          update(tid, { kind: "error", title: "Can't play this right now", body: job.kind === "youtube" ? why : label }, 10000);
          setFailure({ message: why, details: job.details ?? [] });
        } else if (job.state === "ended" || job.state === "cancelled") {
          update(tid, { kind: "info", title: PLAYER().closed, body: label }, 6000);
        } else if (WAITING.has(job.state)) {
          update(tid, { kind: "info", title: "Still opening…", body: label }, 8000);
        } else {
          const ep = job.kind === "anime" && job.episode != null ? ` · Episode ${job.episode}` : "";
          const at = job.start > 0 ? ` from ${clock(job.start)}` : "";
          update(tid, { kind: "success", title: PLAYER().playing, body: `${job.label || label}${ep}${at}` }, 5000);
        }
      } catch (e) {
        const msg = said(e);
        update(tid, { kind: "error", title: "Can't play this right now", body: msg }, 10000);
        setFailure({ message: msg, details: [] });
      } finally {
        setBusy(null);
        window.setTimeout(() => setPlaying("starting", false), 4000);      // by then the player is known to be there
        onDone?.();
      }
    },
    [push, update, onDone],
  );
  return { play, busy, failure };
}

