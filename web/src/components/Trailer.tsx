// Trailers: silently behind a title's hero, or on their own in the theatre.
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { Trailer } from "../api";
import { isPhone, isTv } from "../tv/tv";
import { setPlaying, usePlaying } from "../player";
import { Art } from "./Art";
import { Icon } from "./Icon";

const PREF = "wt.trailers";
const HOST = "https://www.youtube-nocookie.com";
export const trailersWanted = () => { try { return localStorage.getItem(PREF) !== "0"; } catch { return true; } };
export function wantTrailers(on: boolean) { try { localStorage.setItem(PREF, on ? "1" : "0"); } catch { /* private window */ } }

/** Moving pictures nobody asked for: not on a TV, a metered line, or for someone who prefers stillness. */
function allowed(): boolean {
  if (isTv() || !trailersWanted() || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return false;
  const c = (navigator as unknown as { connection?: { saveData?: boolean; type?: string } }).connection;
  return !c?.saveData && c?.type !== "cellular";
}

/** The video id in a YouTube address, if it is one. */
export function youtubeKey(url: string | null | undefined): string | null {
  return /(?:v=|youtu\.be\/|embed\/)([\w-]{6,20})/.exec(url ?? "")?.[1] ?? null;
}

const embed = (key: string, p: Record<string, string | number>) =>
  `${HOST}/embed/${key}?${new URLSearchParams({ playsinline: "1", rel: "0", iv_load_policy: "3", enablejsapi: "1", origin: location.origin,
    ...Object.fromEntries(Object.entries(p).map(([k, v]) => [k, String(v)])) })}`;

type Say = (func: string, ...args: unknown[]) => void;

/** What the embedded player reports, and a way to tell it things. */
function usePlayer(onState: (state: number) => void, onTime: (at: number, total: number) => void, onError: () => void) {
  const frame = useRef<HTMLIFrameElement>(null);
  const cb = useRef({ onState, onTime, onError });
  cb.current = { onState, onTime, onError };
  const total = useRef(0);
  const heard = useRef(true);                                    // nothing to say before the frame is there
  const send = useCallback((o: object) => frame.current?.contentWindow?.postMessage(JSON.stringify({ id: 1, channel: "widget", ...o }), HOST), []);
  useEffect(() => {
    const on = (e: MessageEvent) => {
      if (e.origin !== HOST || e.source !== frame.current?.contentWindow || typeof e.data !== "string") return;
      let m: { event?: string; info?: unknown };
      try { m = JSON.parse(e.data); } catch { return; }
      heard.current = true;
      if (m.event === "onError") return cb.current.onError();
      const info = (m.event === "onStateChange" ? { playerState: m.info } : m.info) as
        { playerState?: number; currentTime?: number; duration?: number; videoData?: { errorCode?: unknown } } | null;
      if (!info || typeof info !== "object") return;
      if (info.videoData?.errorCode) cb.current.onError();
      if (typeof info.duration === "number" && info.duration > 0) total.current = info.duration;
      if (typeof info.playerState === "number") cb.current.onState(info.playerState);
      if (typeof info.currentTime === "number") cb.current.onTime(info.currentTime, total.current);
    };
    window.addEventListener("message", on);
    const hello = window.setInterval(() => { if (!heard.current) send({ event: "listening" }); }, 250);
    return () => { window.removeEventListener("message", on); window.clearInterval(hello); };
  }, [send]);
  const say = useCallback<Say>((func, ...args) => send({ event: "command", func, args }), [send]);
  const loaded = useCallback(() => {
    heard.current = false;
    send({ event: "listening" });
    for (const ev of ["onStateChange", "onError"]) send({ event: "command", func: "addEventListener", args: [ev] });
  }, [send]);
  return { frame, say, loaded };
}

/** The trailer behind a hero: fades in once it really plays, out before YouTube's end screen; the picture stays below.
 * `active`: this hero is the one being looked at. `onShown`: it can be seen now (or not any more). */
export function BackgroundTrailer({ trailers, active, muted, onShown, onEnd }: {
  trailers: Trailer[]; active: boolean; muted: boolean; onShown: (on: boolean) => void; onEnd?: () => void;
}) {
  const busy = usePlaying();
  const theatre = useTheatre();
  const [n, setN] = useState(0);
  const [ready, setReady] = useState(false);
  const [over, setOver] = useState(false);
  const [shown, setShown] = useState(false);
  const [seen, setSeen] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  const t = trailers[n];
  const on = active && !busy && !theatre && !!t && !over;
  useEffect(() => {                                              // the page first, then the trailer
    if (!on || ready || !allowed()) return;
    const timer = window.setTimeout(() => setReady(true), 1400);
    return () => window.clearTimeout(timer);
  }, [on, ready]);
  const reveal = useRef(0);
  const { frame, say, loaded } = usePlayer(
    (s) => {
      if (s === 1 && !reveal.current) reveal.current = window.setTimeout(() => setShown(true), 4200);      // YouTube shows its pause sign for the first 4 s
      if (s === 0) { setShown(false); setOver(true); }
    },
    (at, total) => { if (total > 20 && at > total - 6) { setShown(false); setOver(true); } },
    () => { setShown(false); if (n < Math.min(trailers.length, 3) - 1) { reveal.current = 0; setN(n + 1); } else setOver(true); },
  );
  useEffect(() => () => window.clearTimeout(reveal.current), []);
  const told = useRef({ onShown, onEnd });
  told.current = { onShown, onEnd };
  useEffect(() => { told.current.onShown(shown && on); }, [shown, on]);
  useEffect(() => { if (over) told.current.onEnd?.(); }, [over]);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const io = new IntersectionObserver((es) => setSeen(es[es.length - 1].intersectionRatio > 0.35), { threshold: [0, 0.35, 0.6] });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  const [hidden, setHidden] = useState(document.visibilityState === "hidden");
  useEffect(() => {
    const f = () => setHidden(document.visibilityState === "hidden");
    document.addEventListener("visibilitychange", f);
    return () => document.removeEventListener("visibilitychange", f);
  }, []);
  const run = on && seen && !hidden;
  useEffect(() => {
    if (!ready) return;
    say(run ? "playVideo" : "pauseVideo");
    if (run) return;
    // Out of sight while it stands still: YouTube draws its pause sign on it. It fades in again once it moves.
    window.clearTimeout(reveal.current);
    reveal.current = 0;
    setShown(false);
  }, [run, ready, say]);
  useEffect(() => { say(muted ? "mute" : "unMute"); if (!muted) say("setVolume", 60); }, [muted, shown, say]);
  return (
    <div ref={box} className={`stage-trailer ${shown && on ? "on" : ""}`} aria-hidden="true">
      {ready && t && !over && (
        <iframe key={t.key} ref={frame} onLoad={loaded} tabIndex={-1} title="Trailer" allow="autoplay; encrypted-media"
          referrerPolicy="strict-origin-when-cross-origin" src={embed(t.key, { autoplay: 1, mute: 1, controls: 0, disablekb: 1, fs: 0 })} />
      )}
    </div>
  );
}

// ------------------------------------------------------------------ the theatre

interface Show { title: string; trailers: Trailer[]; at: number }
let show: Show | null = null;
const subs = new Set<() => void>();
const set = (s: Show | null) => { show = s; setPlaying("theatre", !!s); subs.forEach((f) => f()); };
const useTheatre = () => useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f); }; }, () => show);

/** Show a trailer on its own, with sound. Back (the browser's, the phone's) closes it again. */
export function openTheatre(title: string, trailers: Trailer[], at = 0) {
  if (!trailers.length) return;
  history.pushState({ ...(history.state ?? {}), theatre: true }, "");
  set({ title, trailers, at });
}

export function Theatre() {
  const s = useTheatre();
  const ref = useRef<HTMLDialogElement>(null);
  const [at, setAt] = useState(0);
  useEffect(() => { if (s) setAt(s.at); }, [s]);
  useEffect(() => {
    const d = ref.current;
    if (s && d && !d.open) d.showModal();
    if (!s) return;
    const leave = () => set(null);
    window.addEventListener("popstate", leave);
    window.addEventListener("hashchange", leave);
    return () => { window.removeEventListener("popstate", leave); window.removeEventListener("hashchange", leave); };
  }, [s]);
  if (!s) return null;
  const close = () => { if (history.state?.theatre) history.back(); else set(null); };
  const t = s.trailers[at] ?? s.trailers[0];
  return (
    <dialog ref={ref} className="theatre" aria-label={`${s.title}: trailer`} onCancel={(e) => { e.preventDefault(); close(); }}>
      <header>
        <div className="theatre-name"><b className="ellipsis">{s.title}</b><span className="ellipsis">{t.name}</span></div>
        <button className="round" onClick={close} aria-label="Close" autoFocus><Icon name="x" size={18} /></button>
      </header>
      <div className="theatre-screen">
        <iframe key={t.key} title={t.name} src={embed(t.key, { autoplay: 1, fs: isPhone() ? 0 : 1, color: "white" })}
          allow="autoplay; fullscreen; encrypted-media" allowFullScreen referrerPolicy="strict-origin-when-cross-origin" />
      </div>
      {s.trailers.length > 1 && (
        <div className="theatre-list" role="group" aria-label="Videos">
          {s.trailers.map((x, i) => (
            <button key={x.key} aria-pressed={i === at} onClick={() => setAt(i)}>
              <Art title={x.name} shape="backdrop" showTitle={false} image={x.thumb} />
              <span>{x.name}</span>
            </button>
          ))}
        </div>
      )}
    </dialog>
  );
}
