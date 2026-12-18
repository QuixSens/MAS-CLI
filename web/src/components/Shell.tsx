import { said } from "../wording";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { APP } from "../brand";
import { setPlaying } from "../player";
import { Brand } from "./Brand";
import { get, post, type Job, type NowPlaying } from "../api";
import { clock } from "../format";
import { go, jobStatus, libraryChanged, usePoll, useToasts } from "../hooks";
import { useFeature, type Feature } from "../tv/tv";
import { Progress } from "./Bits";
import { Icon } from "./Icon";

export type Mode = "anime" | "video";

const ROOTS = new Set(["home", "movies", "series", "anime", "watchlist", "search"]);
const MAIN: { page: string; label: string }[] = [
  { page: "home", label: "Home" }, { page: "movies", label: "Movies" }, { page: "series", label: "Series" },
  { page: "anime", label: "Anime" }, { page: "youtube", label: "YouTube" }, { page: "watchlist", label: "My List" },
];
const LIBRARY: { page: string; label: string; icon: string }[] = [
  { page: "continue", label: "Continue watching", icon: "resume" },
  { page: "history", label: "History", icon: "history" },
  { page: "stats", label: "Statistics", icon: "chart" },
  { page: "downloads", label: "Downloads", icon: "download" },
  { page: "local", label: "On this computer", icon: "folder" },
  { page: "drive", label: "My Drive", icon: "database" },
  { page: "settings", label: "Settings", icon: "settings" },
];

/** The desktop's floating bar: the brand, the five places in a pill whose light slides to where you are, search and the library. */
export function TopNav({ page, detail }: { page: string; detail: boolean }) {
  const pill = useRef<HTMLElement>(null);
  const [light, setLight] = useState<{ left: number; width: number } | null>(null);
  const [scrolled, setScrolled] = useState(false);
  const here = detail ? "" : page;
  useLayoutEffect(() => {
    const el = pill.current;
    if (!el) return;
    const place = () => {
      const a = el.querySelector<HTMLElement>("[aria-current]");
      setLight(a ? { left: a.offsetLeft, width: a.offsetWidth } : null);
    };
    place();
    void document.fonts?.ready.then(place);
    const ro = new ResizeObserver(place);
    ro.observe(el);
    return () => ro.disconnect();
  }, [here]);
  useEffect(() => {
    const on = () => setScrolled(window.scrollY > 24);
    on();
    window.addEventListener("scroll", on, { passive: true });
    return () => window.removeEventListener("scroll", on);
  }, []);
  const back = detail || !ROOTS.has(page);
  return (
    <header className={`top ${scrolled ? "scrolled" : ""}`}>
      <div className="top-side">
        {back && <button className="round" onClick={() => (window.history.length > 1 ? window.history.back() : go("home"))} aria-label="Back" title="Back (Alt+Left)"><Icon name="back" size={17} /></button>}
        <a className="brand" href="#/home" aria-label={`${APP}, home`}><Brand /></a>
      </div>
      <nav className="pill" aria-label="Main" ref={pill}>
        {light && <i className="pill-light" style={{ transform: `translateX(${light.left}px)`, width: light.width }} />}
        {MAIN.map((n) => <a key={n.page} href={`#/${n.page}`} aria-current={here === n.page ? "page" : undefined}>{n.label}</a>)}
      </nav>
      <div className="top-side end">
        <a className="round" href="#/search" aria-label="Search" title="Search (Ctrl+K)" aria-current={page === "search" ? "page" : undefined}><Icon name="search" size={18} /></a>
        <LibraryMenu page={page} />
      </div>
    </header>
  );
}

const LIBRARY_NEEDS: Record<string, Feature> = { downloads: "downloads", local: "local", drive: "drive" };

function LibraryMenu({ page }: { page: string }) {
  const [open, setOpen] = useState(false);
  const has = { downloads: useFeature("downloads"), local: useFeature("local"), drive: useFeature("drive") } as Record<string, boolean>;
  const items = LIBRARY.filter((l) => !LIBRARY_NEEDS[l.page] || has[l.page]);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => setOpen(false), [page]);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", key); };
  }, [open]);
  return (
    <div className="menu" ref={box}>
      <button className="round" aria-label="Library and settings" title="Library and settings" aria-haspopup="menu" aria-expanded={open}
        aria-current={items.some((l) => l.page === page) ? "page" : undefined} onClick={() => setOpen((o) => !o)}><Icon name="library" size={18} /></button>
      {open && (
        <nav className="menu-pop library-pop" aria-label="Library">
          {items.map((l) => (
            <a key={l.page} href={`#/${l.page}`} aria-current={page === l.page ? "page" : undefined} onClick={() => setOpen(false)}>
              <Icon name={l.icon} size={17} /><span>{l.label}</span></a>
          ))}
        </nav>
      )}
    </div>
  );
}

const PHONE_NAV: { page: string; label: string; icon: string; also?: string[] }[] = [
  { page: "home", label: "Home", icon: "home" },
  { page: "movies", label: "Browse", icon: "compass", also: ["series", "title", "find", "work"] },
  { page: "anime", label: "Anime", icon: "sparkle" },
  { page: "youtube", label: "YouTube", icon: "youtube" },
  { page: "search", label: "Search", icon: "search" },
  { page: "more", label: "Library", icon: "library", also: ["watchlist", "continue", "history", "downloads", "stats", "settings"] },
];

/** The phone's tabs: a floating pill at the thumb; the tab you are on spells out its name. */
export function PhoneNav({ page }: { page: string }) {
  const nav = useRef<HTMLElement>(null);
  const pill = useRef<HTMLSpanElement>(null);
  const at = useRef<{ x: number; w: number } | null>(null);
  const active = PHONE_NAV.findIndex((n) => page === n.page || !!n.also?.includes(page));
  // One light pill that glides to the tab you chose. It follows the tab while the labels open and close
  // (their width changes for 0.4 s), on a spring, so it never jumps; with reduced motion it simply moves.
  useLayoutEffect(() => {
    const n = nav.current, p = pill.current;
    if (!n || !p) return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let raf = 0, last = performance.now();
    const until = last + 700;
    const step = (now: number) => {
      const a = n.querySelector<HTMLElement>('a[aria-current="page"]');
      if (!a) { p.style.opacity = "0"; return; }
      const target = { x: a.offsetLeft, w: a.offsetWidth };
      const cur = at.current;
      if (!cur || still) at.current = target;
      else {
        const k = 1 - Math.exp(-(now - last) / 65);       // ~65 ms time constant: quick, no overshoot
        at.current = { x: cur.x + (target.x - cur.x) * k, w: cur.w + (target.w - cur.w) * k };
      }
      last = now;
      p.style.opacity = "1";
      p.style.transform = `translateX(${at.current.x}px)`;
      p.style.width = `${at.current.w}px`;
      if (now < until && !still) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [active]);
  return (
    <nav className="phone-nav" aria-label="Main" ref={nav}>
      <span className="phone-nav-pill" ref={pill} aria-hidden="true" />
      {PHONE_NAV.map((n, i) => {
        const on = i === active;
        return (
          <a key={n.page} href={`#/${n.page}`} aria-label={n.label} aria-current={on ? "page" : undefined}
            onClick={() => { if (on) window.scrollTo({ top: 0, behavior: "smooth" }); }}>
            <Icon name={n.icon} size={21} solid={on && n.icon !== "search"} /><span>{n.label}</span>
          </a>
        );
      })}
    </nav>
  );
}

/** The phone's Library tab: everything that is yours. */
export function MorePage() {
  return (
    <>
      <div className="page-head"><h1>Library</h1></div>
      <nav className="more-list" aria-label="Library pages">
        {[["watchlist", "My List", "bookmark"], ["continue", "Continue watching", "resume"], ["downloads", "Downloads", "download"],
          ["history", "History", "history"], ["stats", "Statistics", "chart"], ["settings", "Settings", "settings"]].map(([p, label, icon]) => (
          <a key={p} href={`#/${p}`}><Icon name={icon} size={21} /><span>{label}</span><Icon name="next" size={14} /></a>
        ))}
      </nav>
    </>
  );
}

/** Live from watch.db: what the tracker is recording right now, from any player. */
export function NowPlayingBar() {
  const [items, setItems] = useState<NowPlaying[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const { push } = useToasts();
  // A player that stops (an episode finished, or was closed) changed the library: every page showing progress
  // (the title page's episode marks, Continue Watching) fetches again, once now and once when the tracker has
  // written its last events - no manual refresh.
  const playing = useRef<Set<string>>(new Set());
  // One missed answer is a hiccup; after two the server is gone, and a bar it can no longer update or stop must go.
  const missed = useRef(0);
  // A hidden page does not poll, but it is still open: say so now and then, or the server closes as idle under it.
  useEffect(() => {
    const t = window.setInterval(() => {
      if (document.visibilityState !== "visible") get("/now-playing").catch(() => {});
    }, 5 * 60_000);
    return () => window.clearInterval(t);
  }, []);
  usePoll(() => {
    get<{ active: NowPlaying[]; jobs: Job[] }>("/now-playing").then((r) => {
      missed.current = 0;
      setItems(r.active);
      setJobs(r.jobs);
      setPlaying("player", r.active.length > 0 || r.jobs.some((j) => j.state === "resolving" || j.state === "launching"));
      const now = new Set(r.active.map((n) => n.id));
      const ended = [...playing.current].some((id) => !now.has(id));
      playing.current = now;
      if (ended) {
        libraryChanged();
        window.setTimeout(libraryChanged, 4000);
      }
    }).catch(() => {
      if (++missed.current < 2) return;
      setItems([]);
      setJobs([]);
      setPlaying("player", false);
    });
  }, 2000);
  const opening = jobs.filter((j) => j.state === "resolving" || (j.state === "launching" && !items.some((n) => n.pid === j.pid)));
  const stoppable = (n: NowPlaying) => jobs.find((j) => j.kind === "anime" && j.pid != null && j.pid === n.pid &&
    (j.state === "playing" || j.state === "launching"));
  const stop = async (j: Job) => {
    try { await post(`/jobs/${j.id}/stop`, {}); } catch (e) { push({ kind: "error", title: "Could not stop", body: said(e) }); }
  };
  const [stopping, setStopping] = useState<string | null>(null);
  // Any player, whoever started it - also one that has stopped responding.
  const stopPlayer = async (n: NowPlaying) => {
    setStopping(n.id);
    try { await post(`/players/${encodeURIComponent(n.id)}/stop`, {}); }
    catch (e) { push({ kind: "error", title: "Could not stop", body: said(e) }); }
    finally { setStopping(null); }
  };
  const desktop = useFeature("local");
  if (!items.length && !opening.length) return null;
  return (
    <div className="now-playing" aria-live="polite">
      {opening.slice(0, 2).map((j) => (
        <div key={j.id} className="np-item">
          <Icon name="loader" size={18} className="spin" />
          <div className="ellipsis">
            <div className="faint">Opening{j.episode != null ? ` episode ${j.episode}` : ""}…</div>
            <b className="ellipsis">{j.label}</b>
          </div>
          <span className="np-status ellipsis">{jobStatus(j) ?? ""}</span>
          {j.kind === "anime" || desktop ? <button className="btn small" onClick={() => stop(j)}>Cancel</button> : <span />}
        </div>
      ))}
      {items.slice(0, 2).map((n) => {
        const job = stoppable(n);
        const ratio = n.duration ? (n.last_position ?? 0) / n.duration : 0;
        return (
          <div key={n.id} className="np-item">
            <div className={`np-eq ${n.paused ? "paused" : ""}`} aria-hidden="true"><i /><i /><i /></div>
            <div className="ellipsis">
              <div className="faint">{n.responding === false ? "Not responding" : n.paused ? "Paused" : "Now playing"}</div>
              {n.media_id ? <a href={`#/media/${n.media_id}`} className="ellipsis"><b>{n.label}</b></a>
                : <b>Identifying…</b>}
            </div>
            <div className="np-time">
              <span>{clock(n.last_position)} / {clock(n.duration)}</span>
              <Progress value={ratio} />
            </div>
            {desktop ? <button className="btn small" disabled={stopping === n.id} onClick={() => stopPlayer(n)}>
                <Icon name="x" size={13} />{stopping === n.id ? "Stopping…" : "Stop"}</button>
              : job ? <button className="btn small" onClick={() => stop(job)}><Icon name="x" size={13} />Stop</button>
              : <span />}
          </div>
        );
      })}
    </div>
  );
}

export function Toasts() {
  const { toasts, dismiss } = useToasts();
  return (
    <div className="toasts" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className={`toast ${t.kind}`} role={t.kind === "error" ? "alert" : "status"}>
          <span className="ico"><Icon name={t.kind === "error" ? "alert" : t.kind === "success" ? "check" : "loader"}
            size={18} className={t.kind === "info" ? "spin" : ""} /></span>
          <div className="ellipsis">
            <div className="toast-title">{t.title}</div>
            {t.body && <div className="toast-body">{t.body}</div>}
          </div>
          <button className="btn ghost icon small close" aria-label="Dismiss" onClick={() => dismiss(t.id)}>
            <Icon name="x" size={14} />
          </button>
        </div>
      ))}
    </div>
  );
}
