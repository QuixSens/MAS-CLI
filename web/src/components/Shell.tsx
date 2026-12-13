import { useEffect, useRef, useState } from "react";
import { get, post, type Anime, type Diagnostics, type Job, type NowPlaying, type SearchHit, type Video } from "../api";
import { titleHref, unique } from "../pages/Video";
import { clock, launcherLabel, ORIGIN_LABEL } from "../format";
import { go, jobStatus, libraryChanged, usePoll, useToasts } from "../hooks";
import { isPhone, useFeature } from "../tv/tv";
import { Art } from "./Art";
import { Progress } from "./Bits";
import { Icon } from "./Icon";

export type Mode = "anime" | "video";

const NAV: { page: string; label: string; icon: string }[] = [
  { page: "home", label: "Home", icon: "home" },
  { page: "continue", label: "Continue Watching", icon: "resume" },
  { page: "watchlist", label: "Watchlist", icon: "bookmark" },
  { page: "history", label: "History", icon: "history" },
  { page: "stats", label: "Statistics", icon: "chart" },
  { page: "local", label: "Local Media", icon: "folder" },
  { page: "drive", label: "My Drive", icon: "database" },
];

export function Sidebar({ page, mode, setMode, diag }: {
  page: string; mode: Mode; setMode: (m: Mode) => void; diag: Diagnostics | null;
}) {
  const daemon = diag?.daemon;
  return (
    <aside className="sidebar" aria-label="Main">
      <div className="brand">
        <div className="brand-mark"><Icon name="play" size={15} /></div>
        <div>
          <div className="brand-name">Watch Tracker</div>
          <div className="brand-sub">Local library</div>
        </div>
      </div>
      <div className="mode-switch" role="group" aria-label="Discovery mode">
        <button className="anime" aria-pressed={mode === "anime"} onClick={() => setMode("anime")}
          title="Anime discovery and episodes">
          <Icon name="sparkle" size={15} /><span>Anime</span>
        </button>
        <button className="video" aria-pressed={mode === "video"} onClick={() => setMode("video")}
          title="Movie and series discovery">
          <Icon name="film" size={15} /><span>Movies & Series</span>
        </button>
      </div>
      <nav className="nav">
        <a href={mode === "anime" ? "#/anime" : "#/discover"}
          aria-current={page === "discover" || page === "anime" || page === "title" ? "page" : undefined}>
          <Icon name="compass" /><span>Discover</span>
        </a>
        <div className="nav-label">Library</div>
        {NAV.map((n) => (
          <a key={n.page} href={`#/${n.page}`} aria-current={page === n.page ? "page" : undefined}>
            <Icon name={n.icon} /><span>{n.label}</span>
          </a>
        ))}
      </nav>
      <div className="sidebar-foot">
        <nav className="nav">
          <a href="#/settings" aria-current={page === "settings" ? "page" : undefined}>
            <Icon name="settings" /><span>Settings & diagnostics</span>
          </a>
        </nav>
        <div className="tracker-status" title={daemon?.running ? "The background tracker is recording" :
          "The background tracker starts automatically when mpv plays"}>
          <i className={`dot ${daemon?.running ? "on" : "idle"}`} />
          <span>{daemon?.running ? "Tracker running" : "Tracker idle"}</span>
        </div>
      </div>
    </aside>
  );
}

const TV_NAV: { page: string; label: string; href: string; icon: string; also?: string[] }[] = [
  { page: "home", label: "Home", href: "#/home", icon: "home" },
  { page: "discover", label: "Movies & Series", href: "#/discover", icon: "film", also: ["title"] },
  { page: "anime", label: "Anime", href: "#/anime", icon: "sparkle" },
  { page: "continue", label: "Continue", href: "#/continue", icon: "play" },
  { page: "watchlist", label: "Watchlist", href: "#/watchlist", icon: "bookmark" },
  { page: "history", label: "History", href: "#/history", icon: "history" },
  { page: "stats", label: "Stats", href: "#/stats", icon: "chart" },
  { page: "search", label: "Search", href: "#/search", icon: "search" },
  { page: "settings", label: "Settings", href: "#/settings", icon: "settings" },
];

/** The TV's top bar: every page one D-pad press away, with text labels (no icon-only controls). */
export function TvNav({ page }: { page: string }) {
  const local = useFeature("local");
  const items = local ? [...TV_NAV.slice(0, 6), { page: "local", label: "Local", href: "#/local", icon: "folder" }, ...TV_NAV.slice(6)] : TV_NAV;
  return (
    <nav className="tv-nav" aria-label="Main">
      <div className="brand-mark" aria-hidden="true"><Icon name="play" size={15} /></div>
      {items.map((n) => (
        <a key={n.page} href={n.href} aria-current={page === n.page || n.also?.includes(page) ? "page" : undefined}>
          <Icon name={n.icon} size={18} /><span>{n.label}</span>
        </a>
      ))}
    </nav>
  );
}

const PHONE_NAV: { page: string; label: string; icon: string; also?: string[] }[] = [
  { page: "home", label: "Home", icon: "home" },
  { page: "discover", label: "Movies", icon: "film", also: ["title", "find"] },
  { page: "anime", label: "Anime", icon: "sparkle" },
  { page: "watchlist", label: "Watchlist", icon: "bookmark" },
  { page: "more", label: "More", icon: "more", also: ["continue", "history", "downloads", "stats", "settings"] },
];

/** The phone's bottom tabs. */
export function PhoneNav({ page }: { page: string }) {
  return (
    <nav className="phone-nav" aria-label="Main">
      {PHONE_NAV.map((n) => (
        <a key={n.page} href={`#/${n.page}`} aria-current={page === n.page || n.also?.includes(page) ? "page" : undefined}
          onClick={() => { if (page === n.page) window.scrollTo({ top: 0, behavior: "smooth" }); }}>
          <Icon name={n.icon} size={21} /><span>{n.label}</span>
        </a>
      ))}
    </nav>
  );
}

/** The phone's "More" tab: the pages that have no tab of their own. */
export function MorePage() {
  return (
    <>
      <div className="page-head"><h1>More</h1></div>
      <nav className="panel more-list" aria-label="More pages">
        {[["continue", "Continue watching", "resume"], ["downloads", "Downloads", "download"], ["history", "History", "history"], ["stats", "Statistics", "chart"],
          ["settings", "Settings and sync", "settings"]].map(([p, label, icon]) => (
          <a key={p} href={`#/${p}`}><Icon name={icon} /><span>{label}</span><Icon name="chevron" size={16} /></a>
        ))}
      </nav>
    </>
  );
}

export function Search({ mode, page }: { mode: Mode; page?: boolean }) {
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [catalog, setCatalog] = useState<Anime[] | null>(null);
  const [videos, setVideos] = useState<Video[] | null>(null);
  const [open, setOpen] = useState(false);
  const [sel, setSel] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const phone = isPhone();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement)?.closest("input, textarea");
      if ((e.key === "k" && (e.ctrlKey || e.metaKey)) || (e.key === "/" && !typing)) {
        e.preventDefault();
        input.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (!q.trim()) {
      setHits(null);
      setCatalog(null);
      setVideos(null);
      return;
    }
    const ctl = new AbortController();
    const t = window.setTimeout(() => {
      get<{ items: SearchHit[] }>(`/search?q=${encodeURIComponent(q.trim())}`, ctl.signal)
        .then((r) => { setHits(r.items); setSel(0); })
        .catch(() => {});
      if (mode === "anime") {
        get<{ items: Anime[] }>(`/anime/search?q=${encodeURIComponent(q.trim())}`, ctl.signal)
          .then((r) => setCatalog(r.items.slice(0, 6)))
          .catch(() => setCatalog([]));
        setVideos(null);
      } else {
        setCatalog(null);
        get<{ items: Video[] }>(`/video/search?provider=moviebox&q=${encodeURIComponent(q.trim())}`, ctl.signal)
          .then((r) => setVideos(unique(r.items).slice(0, 6)))
          .catch(() => setVideos([]));
      }
    }, 220);
    return () => { window.clearTimeout(t); ctl.abort(); };
  }, [q, mode]);

  const hitPath = (h: SearchHit) => h.anime != null ? `anime/${h.anime}` : h.work_id != null ? `work/${h.work_id}` : `media/${h.id}`;
  const choose = (h: SearchHit) => {
    setOpen(false);
    setQ("");
    go(hitPath(h));
  };

  return (
    <div className={`search ${page ? "search-page" : ""}`} onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && setOpen(false)}>
      <label className="search-box">
        <Icon name="search" size={17} />
        <span className="sr-only">Search your library</span>
        <input ref={input} value={q} placeholder={page || !phone ? "Search your library…" : "Search your library and titles…"} autoComplete="off" spellCheck={false}
          onFocus={() => setOpen(true)}
          onChange={(e) => { setQ(e.target.value); setOpen(true); }}
          onKeyDown={(e) => {
            if (!hits?.length) return;
            if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(hits.length - 1, s + 1)); }
            if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(0, s - 1)); }
            if (e.key === "Enter") { e.preventDefault(); choose(hits[sel]); }
            if (e.key === "Escape") { setOpen(false); input.current?.blur(); }
          }} />
        <span className="kbd">Ctrl K</span>
      </label>
      {(open || page) && hits && (
        <div className="search-results" role="listbox">
          {hits.length > 0 && (catalog || videos) && <div className="nav-label">In your library</div>}
          {hits.length === 0 && !catalog?.length && !videos?.length && <div className="search-empty">Nothing in your library matches “{q}”.</div>}
          {hits.map((h, i) => (
            <a key={h.id} href={`#/${hitPath(h)}`} role="option" aria-selected={i === sel}
              onMouseDown={(e) => { e.preventDefault(); choose(h); }}>
              <Art title={h.label} shape="thumb" />
              <div className="ellipsis">
                <div className="ellipsis"><b>{h.label}</b></div>
                <div className="faint">{ORIGIN_LABEL[h.origin]} · {h.kind}{h.watched ? " · watched" : ""}
                  {h.sessions ? ` · ${h.sessions} session${h.sessions > 1 ? "s" : ""}` : ""}</div>
              </div>
            </a>
          ))}
          {videos && videos.length > 0 && <div className="nav-label">Movies & series on MovieBox</div>}
          {videos?.map((v) => (
            <a key={`v${v.subject}`} href={titleHref(v.provider, v.subject)}
              onMouseDown={(e) => { e.preventDefault(); setOpen(false); setQ(""); window.location.hash = titleHref(v.provider, v.subject); }}>
              <Art title={v.title} shape="thumb" image={v.poster} />
              <div className="ellipsis">
                <div className="ellipsis"><b>{v.title}</b></div>
                <div className="faint">{[v.type === "series" ? "Series" : "Movie", v.year].filter(Boolean).join(" · ")}</div>
              </div>
            </a>
          ))}
          {catalog && catalog.length > 0 && <div className="nav-label">Anime on AniList</div>}
          {catalog?.map((a) => (
            <a key={`a${a.anilist}`} href={`#/anime/${a.anilist}`}
              onMouseDown={(e) => { e.preventDefault(); setOpen(false); setQ(""); go(`anime/${a.anilist}`); }}>
              <Art title={a.title} shape="thumb" image={a.cover} />
              <div className="ellipsis">
                <div className="ellipsis"><b>{a.title}</b></div>
                <div className="faint">{[a.format, a.year, a.episodes ? `${a.episodes} ep` : null].filter(Boolean).join(" · ")}</div>
              </div>
            </a>
          ))}
          <a href={`#/${mode === "anime" ? "anime" : "discover"}?q=${encodeURIComponent(q.trim())}`}
            onMouseDown={(e) => { e.preventDefault(); setOpen(false); setQ(""); go(`${mode === "anime" ? "anime" : "discover"}?q=${encodeURIComponent(q.trim())}`); }}>
            <Icon name="search" size={16} />
            <div className="ellipsis"><b>{mode === "anime" ? "Search anime" : "Search all sources"} for “{q.trim()}”</b></div>
          </a>
        </div>
      )}
      {page && !hits && <div className="search-empty">{q.trim() ? "Searching…" : "Press OK on the field to type. Results appear here as you type."}</div>}
    </div>
  );
}

type Nav = { canGoBack?: boolean; canGoForward?: boolean; addEventListener?: (t: string, f: () => void) => void;
  removeEventListener?: (t: string, f: () => void) => void };

/** Back / Forward through the pages visited (the browser's own history, like Alt+Left / Alt+Right). Edge's
 * Navigation API says whether there is anywhere to go; without it both stay enabled. */
export function HistoryNav() {
  const nav = (window as unknown as { navigation?: Nav }).navigation;
  const read = () => ({ back: nav?.canGoBack ?? true, fwd: nav?.canGoForward ?? true });
  const [can, setCan] = useState(read);
  useEffect(() => {
    const on = () => setCan(read());
    window.addEventListener("hashchange", on);
    nav?.addEventListener?.("currententrychange", on);
    return () => {
      window.removeEventListener("hashchange", on);
      nav?.removeEventListener?.("currententrychange", on);
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="history-nav" role="group" aria-label="Page history">
      <button className="btn ghost icon-btn" onClick={() => window.history.back()} disabled={!can.back}
        title="Back (Alt+Left)" aria-label="Back"><Icon name="back" size={17} /></button>
      <button className="btn ghost icon-btn" onClick={() => window.history.forward()} disabled={!can.fwd}
        title="Forward (Alt+Right)" aria-label="Forward"><Icon name="arrow" size={17} /></button>
    </div>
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
  usePoll(() => {
    get<{ active: NowPlaying[]; jobs: Job[] }>("/now-playing").then((r) => {
      setItems(r.active);
      setJobs(r.jobs);
      const now = new Set(r.active.map((n) => n.id));
      const ended = [...playing.current].some((id) => !now.has(id));
      playing.current = now;
      if (ended) {
        libraryChanged();
        window.setTimeout(libraryChanged, 4000);
      }
    }).catch(() => {});
  }, 2000);
  const opening = jobs.filter((j) => j.state === "resolving" || (j.state === "launching" && !items.some((n) => n.pid === j.pid)));
  const stoppable = (n: NowPlaying) => jobs.find((j) => j.kind === "anime" && j.pid != null && j.pid === n.pid &&
    (j.state === "playing" || j.state === "launching"));
  const stop = async (j: Job) => {
    try { await post(`/jobs/${j.id}/stop`, {}); } catch (e) { push({ kind: "error", title: "Could not stop", body: (e as Error).message }); }
  };
  const [stopping, setStopping] = useState<string | null>(null);
  // Any player, whoever started it - also one that has stopped responding.
  const stopPlayer = async (n: NowPlaying) => {
    setStopping(n.id);
    try { await post(`/players/${encodeURIComponent(n.id)}/stop`, {}); }
    catch (e) { push({ kind: "error", title: "Could not stop", body: (e as Error).message }); }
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
              <div className="faint">{n.responding === false ? "Not responding" : n.paused ? "Paused" : "Now playing"} · {launcherLabel(n.source_app, n.launcher)}</div>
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
