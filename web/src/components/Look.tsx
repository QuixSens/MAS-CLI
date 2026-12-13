// How a title looks: its logo, wide artwork with and without its name, its trailers. Cards ask when they come near the
// screen; the asks of one moment travel together.
import { useEffect, useRef, useState, type RefObject } from "react";
import { get, type Look } from "../api";

export type Ask = { id: string } | { t: string; y?: number | null; k: "movie" | "series" };

const known = new Map<string, Look | null>();
const waiting = new Map<string, { ask: Ask; done: ((l: Look | null) => void)[]; tries: number }>();
let timer = 0;

const keyOf = (a: Ask) => ("id" in a ? a.id : `${a.k}|${a.t}|${a.y ?? ""}`);

function flush() {
  timer = 0;
  const batch = [...waiting.entries()].filter(([, w]) => w.tries >= 0).slice(0, 24);
  if (!batch.length) return;
  for (const [, w] of batch) w.tries = -1 - w.tries;             // on its way
  const settle = (key: string, look: Look | null, keep: boolean) => {
    const w = waiting.get(key);
    waiting.delete(key);
    if (keep) known.set(key, look);
    w?.done.forEach((f) => f(look));
  };
  get<{ items: (Look | null | "pending")[] }>(`/catalog/looks?q=${encodeURIComponent(JSON.stringify(batch.map(([, w]) => w.ask)))}`)
    .then((r) => batch.forEach(([key, w], i) => {
      const look = r.items[i] ?? null;
      if (look !== "pending") return settle(key, look, true);
      const tries = -w.tries;
      if (tries > 8) return settle(key, null, false);
      w.tries = tries;
      window.setTimeout(schedule, 1000);
    }))
    .catch(() => batch.forEach(([key]) => settle(key, null, false)));
  if ([...waiting.values()].some((w) => w.tries >= 0)) schedule();
}
function schedule() {
  if (!timer) timer = window.setTimeout(flush, 40);
}

/** undefined: not known yet; null: nothing is known about this title. */
export function useLook(ask: Ask | null): Look | null | undefined {
  const key = ask ? keyOf(ask) : "";
  const [got, setGot] = useState<{ key: string; look: Look | null } | null>(null);
  const ref = useRef(ask);
  ref.current = ask;
  useEffect(() => {
    const a = ref.current;
    if (!a || known.has(key)) return;
    let live = true;
    const done = (look: Look | null) => { if (live) setGot({ key, look }); };
    const w = waiting.get(key);
    if (w) w.done.push(done);
    else { waiting.set(key, { ask: a, done: [done], tries: 0 }); schedule(); }
    return () => { live = false; };
  }, [key]);
  if (!key) return null;
  if (known.has(key)) return known.get(key);
  return got?.key === key ? got.look : undefined;
}

/** True once the element is (nearly) on screen. */
export function useNear(ref: RefObject<HTMLElement | null>, margin = "300px"): boolean {
  const [near, setNear] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || near) return;
    if (typeof IntersectionObserver === "undefined") { setNear(true); return; }
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) setNear(true); }, { rootMargin: margin });
    io.observe(el);
    return () => io.disconnect();
  }, [near, ref, margin]);
  return near;
}
