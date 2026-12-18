// Trailers: silently behind a title's hero, or on their own in the theatre.
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { Trailer } from "../api";
import { isTv } from "../tv/tv";
import { post } from "../api";
import { usePlay } from "../hooks";
import { setPlaying, setYouTubeScreen, usePlaying, useYouTubeScreen } from "../player";
import { Art } from "./Art";
import { Icon } from "./Icon";

const PREF = "wt.trailers";
const HOST = "https://www.youtube-nocookie.com";
export const trailersWanted = () => { try { return localStorage.getItem(PREF) !== "0"; } catch { return true; } };
export function wantTrailers(on: boolean) { try { localStorage.setItem(PREF, on ? "1" : "0"); } catch { /* private window */ } }

/** Moving pictures nobody asked for: not on a metered line, or for someone who prefers stillness. */
function allowed(): boolean {
  if (!trailersWanted() || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return false;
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
function usePlayer(onState: (state: number) => void, onTime: (at: number, total: number) => void, onError: (code?: unknown) => void,
  onRate?: (rate: number) => void) {
  const frame = useRef<HTMLIFrameElement>(null);
  const cb = useRef({ onState, onTime, onError, onRate });
  cb.current = { onState, onTime, onError, onRate };
  const total = useRef(0);
  const heard = useRef(true);                                    // nothing to say before the frame is there
  const send = useCallback((o: object) => frame.current?.contentWindow?.postMessage(JSON.stringify({ id: 1, channel: "widget", ...o }), HOST), []);
  useEffect(() => {
    const on = (e: MessageEvent) => {
      if (e.origin !== HOST || e.source !== frame.current?.contentWindow || typeof e.data !== "string") return;
      let m: { event?: string; info?: unknown };
      try { m = JSON.parse(e.data); } catch { return; }
      heard.current = true;
      if (m.event === "onError") return cb.current.onError(m.info);
      const info = (m.event === "onStateChange" ? { playerState: m.info } : m.info) as
        { playerState?: number; currentTime?: number; duration?: number; playbackRate?: number; videoData?: { errorCode?: unknown } } | null;
      if (!info || typeof info !== "object") return;
      if (info.videoData?.errorCode) cb.current.onError(Number(info.videoData.errorCode) || info.videoData.errorCode);
      if (typeof info.duration === "number" && info.duration > 0) total.current = info.duration;
      if (typeof info.playbackRate === "number" && info.playbackRate > 0) cb.current.onRate?.(info.playbackRate);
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
  // A browser's (or the phone's) Back closes it through history. The TV's Back closes it as a layer (tv/nav.ts): an entry
  // of its own there could be taken by YouTube's frame, whose own navigation adds entries to the same history.
  if (!isTv()) history.pushState({ ...(history.state ?? {}), theatre: true }, "");
  set({ title, trailers, at });
}

export function Theatre() {
  const s = useTheatre();
  const ref = useRef<HTMLDialogElement>(null);
  const [at, setAt] = useState(0);
  const [refused, setRefused] = useState<Set<string>>(new Set());
  useEffect(() => { if (s) { setAt(s.at); setRefused(new Set()); } }, [s]);
  // Some trailers may not be played outside YouTube (their owner's choice): the next one plays instead.
  const { frame, loaded } = usePlayer(() => {}, () => {}, () => {
    const cur = show?.trailers[at];
    if (!cur) return;
    const gone = new Set(refused).add(cur.key);
    setRefused(gone);
    const next = show!.trailers.findIndex((x) => !gone.has(x.key));
    if (next >= 0) setAt(next);
  });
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
  const none = refused.has(t.key);
  return (
    <dialog ref={ref} className="theatre" aria-label={`${s.title}: trailer`} onCancel={(e) => { e.preventDefault(); close(); }}>
      <header>
        <div className="theatre-name"><b className="ellipsis">{s.title}</b><span className="ellipsis">{t.name}</span></div>
        <button className="round" onClick={close} aria-label="Close" autoFocus><Icon name="x" size={18} /></button>
      </header>
      <div className="theatre-screen">
        {none ? <p className="theatre-none">This trailer can't be played here.</p>
          : <iframe key={t.key} ref={frame} onLoad={loaded} title={t.name} src={embed(t.key, { autoplay: 1, fs: 1, color: "white" })}
            allow="autoplay; fullscreen; encrypted-media" allowFullScreen referrerPolicy="strict-origin-when-cross-origin" />}
      </div>
      {s.trailers.length > 1 && (
        <div className="theatre-list" role="group" aria-label="Videos">
          {s.trailers.map((x, i) => (
            <button key={x.key} aria-pressed={i === at} disabled={refused.has(x.key)} onClick={() => setAt(i)}>
              <Art title={x.name} shape="backdrop" showTitle={false} image={x.thumb} />
              <span>{x.name}</span>
            </button>
          ))}
        </div>
      )}
    </dialog>
  );
}

// ------------------------------------------------------------------ YouTube's own player as a tracked screen

type Cmd = { cmd: string; s?: number };
const YT = { ENDED: 0, PLAYING: 1, PAUSED: 2, BUFFERING: 3 };

/** A YouTube video our players could not open, played in YouTube's frame. The page is the screen: it tells the
 * website what plays (opened / tick / pause / resume / seek / ended / closed, as the phone's player does), so it lands
 * in history and Continue like any other play, and it passes over the parts SponsorBlock lists. */
export function YouTubeScreen() {
  const s = useYouTubeScreen();
  const ref = useRef<HTMLDialogElement>(null);
  const { play } = usePlay();
  const [note, setNote] = useState<string | null>(null);
  const [upNext, setUpNext] = useState(false);
  const st = useRef({ opened: false, closed: false, state: -1, pos: 0, dur: 0, rate: 1, at: 0, done: new Set<number>() });
  const chain = useRef<Promise<unknown>>(Promise.resolve());
  const item = useRef(s);
  item.current = s;

  const finish = useCallback((reason: string) => {
    const x = st.current;
    if (!x.closed && item.current) {
      x.closed = true;
      const id = item.current.item_id;
      chain.current = chain.current.then(() => post("/youtube/embed/event",
        { ev: "closed", item_id: id, reason, position_s: x.pos, duration_s: x.dur || undefined }).catch(() => {}));
    }
  }, []);
  const close = useCallback(() => {
    finish("quit");
    if (history.state?.ytscreen) history.back(); else setYouTubeScreen(null);
  }, [finish]);

  const { frame, say, loaded } = usePlayer(
    (state) => {
      const x = st.current, was = x.state;
      x.state = state;
      if (state === YT.PLAYING && !x.opened) { x.opened = true; send("opened", { position_s: x.pos, duration_s: x.dur || undefined }); }
      else if (state === YT.PLAYING && was === YT.PAUSED) send("resume", { position_s: x.pos });
      else if (state === YT.PAUSED && x.opened) send("pause", { position_s: x.pos });
      else if (state === YT.ENDED && x.opened && !x.closed) {
        send("ended", { position_s: x.dur || x.pos, duration_s: x.dur || undefined });
        x.closed = true;
        if (item.current?.next) setUpNext(true); else window.setTimeout(close, 1500);
      }
      x.at = performance.now();
    },
    (at, total) => {
      const x = st.current, now = performance.now();
      if (total > 0) x.dur = total;
      // A jump the viewer made (YouTube says nothing of seeks): far from where playing on would be by now.
      const expected = x.pos + (x.state === YT.PLAYING ? ((now - x.at) / 1000) * x.rate : 0);
      if (x.opened && !x.closed && Math.abs(at - expected) > 3) send("seek", { from_s: x.pos, to_s: at });
      x.pos = at; x.at = now;
      const k = item.current?.skips.findIndex((k, i) => !x.done.has(i) && at >= k.start && at < k.end - 1) ?? -1;
      if (k >= 0 && x.state === YT.PLAYING) {
        const sk = item.current!.skips[k];
        x.done.add(k);
        say("seekTo", sk.end, true);
        setNote(`${sk.label} skipped`);
        window.setTimeout(() => setNote(null), 2000);
      }
    },
    (code) => {
      const x = st.current;
      if (x.closed) return;
      // 101 / 150: the channel keeps this video on YouTube itself; others (2, 5, 100): not playable at all just now.
      const kept = Number(code) === 101 || Number(code) === 150;
      send("error", { code: `embed_${String(code ?? "")}`, message: kept ? "not allowed outside YouTube" : "YouTube's player could not play it",
        position_s: x.pos });
      finish("error");
      setNote(kept ? "Its channel only lets it play on YouTube itself." : "This video can't be played right now.");
    },
    (rate) => {
      const x = st.current;
      if (rate !== x.rate) { x.rate = rate; if (x.opened) send("speed", { speed: rate, position_s: x.pos }); }
    },
  );

  function send(ev: string, extra: Record<string, unknown> = {}) {
    const it = item.current;
    if (!it) return;
    chain.current = chain.current.then(async () => {
      const r = await post<{ alive: boolean; cmds: Cmd[] }>("/youtube/embed/event", { ev, item_id: it.item_id, ...extra }).catch(() => null);
      for (const c of r?.cmds ?? []) {
        if (c.cmd === "stop" && item.current === it) { st.current.closed = true; close(); }
        else if (c.cmd === "seek" && typeof c.s === "number") say("seekTo", c.s, true);
      }
    });
  }

  // A new item: fresh state, and the dialog shown.
  useEffect(() => {
    st.current = { opened: false, closed: false, state: -1, pos: s?.start ?? 0, dur: 0, rate: 1, at: performance.now(), done: new Set() };
    setUpNext(false); setNote(null);
    const d = ref.current;
    if (s && d && !d.open) d.showModal();
  }, [s]);
  // Every second, where it is (the tracker counts what was watched from these).
  useEffect(() => {
    if (!s) return;
    const t = window.setInterval(() => {
      const x = st.current;
      if (x.opened && !x.closed) send("tick", { position_s: x.pos, duration_s: x.dur || undefined, paused: x.state === YT.PAUSED,
        buffering: x.state === YT.BUFFERING, speed: x.rate });
    }, 1000);
    const leave = () => { finish("quit"); setYouTubeScreen(null); };
    window.addEventListener("popstate", leave);
    window.addEventListener("pagehide", leave);
    return () => { window.clearInterval(t); window.removeEventListener("popstate", leave); window.removeEventListener("pagehide", leave); };
  }, [s, finish]); // eslint-disable-line react-hooks/exhaustive-deps
  // The next episode, a moment after this one ends (or at once with the button).
  useEffect(() => {
    if (!upNext || !s?.next) return;
    const t = window.setTimeout(() => playNext(), 6000);
    return () => window.clearTimeout(t);
  }, [upNext, s]); // eslint-disable-line react-hooks/exhaustive-deps
  const playNext = () => {
    const n = s?.next;
    if (!n) return;
    setUpNext(false);
    void play({ youtube: { video: n.video, ...(s.list ? { list: s.list } : {}), embed: true } }, n.label);
  };

  if (!s) return null;
  return (
    <dialog ref={ref} className="theatre yt-screen" aria-label={s.title} onCancel={(e) => { e.preventDefault(); close(); }}>
      <header>
        <div className="theatre-name"><b className="ellipsis">{s.title}</b><span className="ellipsis">YouTube's player</span></div>
        <button className="round" onClick={close} aria-label="Close" autoFocus><Icon name="x" size={18} /></button>
      </header>
      <div className="theatre-screen">
        <iframe ref={frame} key={s.item_id} title={s.title} onLoad={loaded}
          src={embed(s.video, { autoplay: 1, fs: 1, color: "white", start: Math.floor(s.start) })}
          allow="autoplay; fullscreen; encrypted-media" allowFullScreen referrerPolicy="strict-origin-when-cross-origin" />
        {note && <div className="yt-note" role="status">{note}</div>}
        {upNext && s.next && (
          <div className="yt-next">
            <span className="faint">Up next</span>
            <b className="ellipsis">{s.next.label}</b>
            <div className="hero-actions">
              <button className="btn primary small" onClick={playNext}><Icon name="play" size={14} />Play now</button>
              <button className="btn small" onClick={close}>Close</button>
            </div>
          </div>
        )}
      </div>
    </dialog>
  );
}
