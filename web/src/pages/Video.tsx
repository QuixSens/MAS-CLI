import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, get, post, type Video, type VideoCaption, type VideoCopy, type VideoProvider, type VideoRelease,
  type VideoDownload, type VideoReleases, type VideoState, type VideoTitle } from "../api";
import { Art } from "../components/Art";
import { Empty, ErrorState, Loading, Menu, PlayFailure, Progress } from "../components/Bits";
import { Icon } from "../components/Icon";
import { clock, duration, relative, titleHref } from "../format";
import { go, useApi, usePlay, useToasts, type Loaded } from "../hooks";
import { isTv, useFeature } from "../tv/tv";
import { ElsewherePanels } from "./Drive";
import { BUCKETS, bucket as bucketOf, describe as describeName, leftover, size } from "../releases";

const PROVIDER: Record<string, string> = { moviebox: "MovieBox", fourkhdhub: "4KHDHub", hdhub4u: "HDHub4u",
  moviesdrive: "MoviesDrive", movies4u: "Movies4u", dudefilms: "DudeFilms", kmmovies: "KMMovies",
  vegamovies: "VegaMovies", rogmovies: "RogMovies", zinkmovies: "ZinkMovies", cinevood: "CineVood", all: "All sources",
  drive: "My Drive", local: "a local file" };
const PROVIDERS = ["moviebox", "fourkhdhub", "hdhub4u", "moviesdrive", "movies4u", "dudefilms", "kmmovies", "vegamovies", "rogmovies", "zinkmovies", "cinevood"] as const;
type SearchFailure = { code: string; message: string };

export { titleHref }; // lives in format.ts so Media/Library can use it without an import cycle

/** Higher first; releases that just failed last. */
function better(a: VideoRelease, b: VideoRelease): number {
  if (a.down !== b.down) return a.down ? 1 : -1;
  const ra = a.rank ?? [], rb = b.rank ?? [];
  for (let i = 0; i < Math.max(ra.length, rb.length); i++) {
    const d = (rb[i] ?? 0) - (ra[i] ?? 0);
    if (d) return d;
  }
  return 0;
}

function epKey(season: number, episode: number): string {
  return season > 0 || episode > 0 ? `s${season}e${episode}` : "movie";
}

function tag(season: number, episode: number): string {
  return `S${String(season).padStart(2, "0")}E${String(episode).padStart(2, "0")}`;
}

/** MovieBox lists a show once per season with the same id: one card per title. */
export function unique(items: Video[]): Video[] {
  const seen = new Set<string>();
  return items.filter((v) => {
    const k = `${v.provider}|${v.subject}`;
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
}

export function VideoCard({ v }: { v: Video }) {
  const kind = v.type === "series" ? (v.seasons ? `${v.seasons} season${v.seasons > 1 ? "s" : ""}` : "Series") : "Movie";
  return (
    <a className="anime-card" href={titleHref(v.provider, v.subject)} title={v.title}>
      <Art title={v.title} shape="poster" image={v.poster} showTitle={false}>
        {v.metrics?.rating ? <span className="art-badge chip">{v.metrics.rating.toFixed(1)}</span> : null}
      </Art>
      <div className="card-body">
        <div className="card-title">{v.title}</div>
        <div className="faint ellipsis">{[kind, v.year].filter(Boolean).join(" · ")}</div>
        {v.sources && <div className="faint ellipsis" title="Where it is">{v.sources.map((p) => PROVIDER[p] ?? p).join(" · ")}</div>}
      </div>
    </a>
  );
}

// ------------------------------------------------------------------ Discover

type Status = { available: boolean; reason: string | null };

let keptPages: Video[][] = []; // loaded front-page pages, so Back restores them

export function VideoDiscoverPage({ query: params }: { query: URLSearchParams }) {
  // The URL is the source of truth, so Back from a title lands on the same results.
  const query = (params.get("q") ?? "").trim();
  const provider = ((PROVIDERS as readonly string[]).includes(params.get("p") ?? "") ? params.get("p") : "all") as VideoProvider | "all";
  const kind = (["movie", "series"].includes(params.get("k") ?? "") ? params.get("k") : "all") as "all" | "movie" | "series";
  const order = (["year", "rating", "title"].includes(params.get("o") ?? "") ? params.get("o") : "source") as "source" | "year" | "rating" | "title";
  const [q, setQ] = useState(query);
  const [pages, setPages] = useState<Video[][]>(keptPages);
  const [more, setMore] = useState<{ busy: boolean; error: string | null }>({ busy: false, error: null });
  const nav = (n: { q?: string; p?: string; k?: string; o?: string }) => {
    const u = new URLSearchParams();
    const v = { q: query, p: provider, k: kind, o: order, ...n };
    if (v.q) u.set("q", v.q);
    if (v.p !== "all") u.set("p", v.p);
    if (v.k !== "all") u.set("k", v.k);
    if (v.o !== "source") u.set("o", v.o);
    const s = u.toString();
    go("discover" + (s ? "?" + s : ""), { replace: true });
  };
  const navRef = useRef(nav);
  navRef.current = nav;
  useEffect(() => {
    if (q.trim() === query) return;
    const t = window.setTimeout(() => navRef.current({ q: q.trim() }), 300);
    return () => window.clearTimeout(t);
  }, [q, query]);
  // The URL changed from outside (sidebar link, Back/Forward): follow it.
  useEffect(() => { setQ((c) => (c.trim() === query ? c : query)); }, [query]);
  const status = useApi<Status>("/video/status");
  const home = useApi<{ page: number; items: Video[] }>(status.data?.available ? "/video/home?page=1" : null, { cache: true });
  const results = useApi<{ items: Video[]; pending?: string[]; sources?: Record<string, "ok" | SearchFailure> }>(query && status.data?.available
    ? `/video/search?provider=${provider}&q=${encodeURIComponent(query)}` : null, { cache: true });
  // A slow source doesn't hold up the rest: ask again for what it finds.
  const pending = results.data?.pending ?? [];
  const reloadResults = results.reload;
  useEffect(() => {
    if (!pending.length) return;
    const t = window.setTimeout(reloadResults, 1000);
    return () => window.clearTimeout(t);
  }, [results.data, pending.length, reloadResults]);
  useEffect(() => { if (home.data) setPages((p) => (p[0] === home.data!.items ? p : [home.data!.items])); }, [home.data]);
  useEffect(() => { keptPages = pages; }, [pages]);

  const loadMore = async () => {
    setMore({ busy: true, error: null });
    try {
      const r = await get<{ items: Video[] }>(`/video/home?page=${pages.length + 1}`);
      setPages((p) => [...p, r.items]);
      setMore({ busy: false, error: null });
    } catch (e) {
      setMore({ busy: false, error: e instanceof ApiError ? e.message : "The website could not reach its server." });
    }
  };
  // Sorting uses only what the sources actually report: a title without a year or rating sorts last, never invented.
  const sorted = (items: Video[]) => {
    if (order === "source") return items;
    const num = (x: string | number | null | undefined) => (x == null || x === "" || Number.isNaN(Number(x)) ? null : Number(x));
    const key = (v: Video) => order === "year" ? num(v.year) : order === "rating" ? num(v.metrics?.rating) : null;
    return [...items].sort((a, b) => {
      if (order === "title") return a.title.localeCompare(b.title, undefined, { sensitivity: "base" });
      const ka = key(a), kb = key(b);
      if (ka == null && kb == null) return 0;
      if (ka == null) return 1;
      if (kb == null) return -1;
      return kb - ka;
    });
  };
  const shown = (items: Video[]) => sorted(unique(items).filter((v) => kind === "all" || v.type === kind));
  const hasRatings = (items: Video[]) => items.some((v) => v.metrics?.rating != null);

  if (status.data && !status.data.available) {
    return <div className="panel"><Empty icon="alert" title="Movies & Series are not available">{status.data.reason}</Empty></div>;
  }
  const loaded = query ? (results.data?.items ?? []) : pages.flat();
  const filters = (
    <div className="toolbar">
      <div className="segmented" role="group" aria-label="Type">
        {(["all", "movie", "series"] as const).map((k) => (
          <button key={k} aria-pressed={kind === k} onClick={() => nav({ k })}>{k === "all" ? "All" : k === "movie" ? "Movies" : "Series"}</button>
        ))}
      </div>
      <label className="sort-select">
        <span className="sr-only">Sort by</span>
        <select value={order} onChange={(e) => nav({ o: e.target.value })} aria-label="Sort by">
          <option value="source">Sort: source order</option>
          <option value="year">Sort: newest first</option>
          {hasRatings(loaded) && <option value="rating">Sort: highest rated</option>}
          <option value="title">Sort: title A to Z</option>
        </select>
      </label>
    </div>
  );
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Discover movies & series</h1>
          
        </div>
        <div className="toolbar">
          <div className="segmented" role="group" aria-label="Provider">
            {(["all", ...PROVIDERS] as const).map((p) => (
              <button key={p} aria-pressed={provider === p} onClick={() => nav({ p })}>{PROVIDER[p]}</button>
            ))}
          </div>
          <label className="search-box" style={{ width: 320, maxWidth: "100%" }}>
            <Icon name="search" size={16} />
            <span className="sr-only">Search {PROVIDER[provider]}</span>
            <input value={q} placeholder={`Search ${PROVIDER[provider]}…`} onChange={(e) => setQ(e.target.value)} autoFocus={!isTv()} />
          </label>
        </div>
      </div>
      {query ? (
        <section className="section">
          <div className="section-head"><h2>{provider === "all" ? "Results" : `${PROVIDER[provider]} results`} for “{query}”</h2>{filters}</div>
          {results.data?.sources && Object.entries(results.data.sources).some(([, s]) => s !== "ok") && (
            <div className="faint" role="status">
              {Object.entries(results.data.sources).filter(([, s]) => s !== "ok").map(([p, s]) =>
                `${PROVIDER[p] ?? p}: ${(s as SearchFailure).code === "timeout" ? "did not answer in time" : (s as SearchFailure).message}`).join(" · ")}
            </div>
          )}
          {pending.length > 0 && (
            <div className="faint" role="status">Still searching {pending.map((p) => PROVIDER[p] ?? p).join(", ")}…</div>
          )}
          {results.error ? <ErrorState error={results.error} retry={results.reload} /> :
            (results.loading && !results.data) || (pending.length > 0 && !shown(results.data?.items ?? []).length) ? <Loading shape="cards" rows={4} /> :
            !results.data || !shown(results.data.items).length ? <Empty icon="search" title="Nothing found">Try fewer words{provider === "all" ? "" : ", or All sources"}.</Empty> :
            <div className="grid-anime">{shown(results.data.items).map((v) => <VideoCard key={`${v.provider}|${v.subject}`} v={v} />)}</div>}
        </section>
      ) : provider !== "moviebox" && provider !== "all" ? (
        <div className="panel"><Empty icon="search" title={`Search ${PROVIDER[provider]}`}>
          {PROVIDER[provider]} has no front page here; search for a title above.
          {provider !== "fourkhdhub" && " Its first search loads the site's catalog index, a few seconds."}
        </Empty></div>
      ) : home.error ? <ErrorState error={home.error} retry={home.reload} /> : !home.data ? <Loading shape="cards" rows={5} /> : (
        <section className="section">
          <div className="section-head"><h2>On MovieBox now</h2>{filters}</div>
          <div className="grid-anime">{shown(pages.flat()).map((v) => <VideoCard key={`${v.provider}|${v.subject}`} v={v} />)}</div>
          <div style={{ display: "flex", gap: 12, alignItems: "center" }}>
            <button className="btn" onClick={loadMore} disabled={more.busy}><Icon name="plus" size={15} />{more.busy ? "Loading…" : "More"}</button>
            {more.error && <span className="field-error" role="alert">{more.error}</span>}
          </div>
        </section>
      )}
    </>
  );
}

// ------------------------------------------------------------------ Title page

type Known = VideoRelease & { source: string; copy: string; stable: string };
/** One source's release listing: asking, asking again (after a partial or failed answer), or settled. */
type ListState = "loading" | "retrying" | "partial" | "failed" | "done";
// A source whose list came back partial (a page it could not read, its catalog being refreshed) or that failed
// for a reason that may pass is asked again: three times, waiting longer each time, then the page says so.
const REASK_MS = [2000, 5000, 12000];

function useReask(r: Loaded<VideoReleases>, path: string | null): ListState {
  const [tries, setTries] = useState(0);
  useEffect(() => setTries(0), [path]);
  const transient = !!r.error && (!(r.error instanceof ApiError) || r.error.status >= 500 || r.error.status === 0);
  const again = !r.loading && (!!r.data?.incomplete || transient);
  const reload = r.reload;
  useEffect(() => {
    if (!again || tries >= REASK_MS.length) return;
    const timer = window.setTimeout(() => { setTries((n) => n + 1); reload(); }, REASK_MS[tries]);
    return () => window.clearTimeout(timer);
  }, [again, tries, reload, r.data, r.error]);
  if (path === null || (r.loading && !r.data)) return "loading";
  if (again) return tries < REASK_MS.length ? "retrying" : r.error ? "failed" : "partial";
  if (r.error) return "failed";
  return r.loading ? "retrying" : "done";
}

export function VideoTitlePage({ query }: { query: URLSearchParams }) {
  const provider = query.get("p") ?? "moviebox";
  const subject = query.get("s") ?? "";
  const base = `provider=${encodeURIComponent(provider)}&subject=${encodeURIComponent(subject)}`;
  const detail = useApi<VideoTitle>(subject ? `/video/title?${base}` : null);
  const t = detail.data;
  const tracker: Record<string, VideoState> = t?.tracker ?? {};

  // The same title on the other providers: their releases are listed with this copy's.
  // Not `live`: a finished episode refreshes the page's progress (detail), it must not ask every source again.
  const copies = useApi<{ items: VideoCopy[]; pending?: string[] }>(t ? `/video/copies?${base}` : null, { live: false });
  const others = (copies.data?.items ?? []).filter((c) => !(c.provider === provider && c.subject === subject));
  // Seasons and episodes only another copy has (MovieBox had Panchayat S1-4, HDHub4u S5 too) join this copy's list;
  // and what the other copies say about the title fills what this one lacks (MoviesDrive's post: no poster, no synopsis).
  const extra = useApi<{ seasons: VideoTitle["seasons"]; info?: Partial<VideoTitle> }>(
    t && others.length && (t.series || !t.poster || !t.description) ? `/video/seasons?${base}&n=${others.length}` : null,
    { live: false });
  const info = extra.data?.info ?? {};
  const seasons = useMemo<VideoTitle["seasons"]>(() => {
    const own = t?.seasons ?? [];
    const more = extra.data?.seasons ?? [];
    if (!more.length) return own;
    const byNumber = new Map(own.map((s) => [s.number, { ...s, episodes: [...s.episodes] }]));
    for (const s of more) {
      const mine = byNumber.get(s.number);
      if (!mine) { byNumber.set(s.number, s); continue; }
      const have = new Set(mine.episodes.map((e) => e.number));
      mine.episodes.push(...s.episodes.filter((e) => !have.has(e.number)));
      mine.episodes.sort((a, b) => a.number - b.number);
    }
    return [...byNumber.values()].sort((a, b) => a.number - b.number);
  }, [t, extra.data]);

  // Up next among some episodes: the one in progress most recently, else the first not watched, else the first.
  const upNext = useCallback((list: VideoTitle["seasons"]) => {
    const eps = list.flatMap((s) => s.episodes.map((e) => ({ season: s.number, episode: e.number })));
    const partial = eps.map((e) => ({ ...e, st: tracker[epKey(e.season, e.episode)] }))
      .filter((e) => e.st && !e.st.watched && e.st.resume_target > 0)
      .sort((a, b) => (b.st!.last_watched_at ?? 0) - (a.st!.last_watched_at ?? 0))[0];
    return partial ?? eps.find((e) => !tracker[epKey(e.season, e.episode)]?.watched) ?? eps[0] ?? null;
  }, [tracker]);
  const next = useMemo(() => (!t ? null : !t.series ? { season: 0, episode: 0 } : upNext(seasons)), [t, seasons, upNext]);

  // The picked episode lives in the URL (e=s1e3) so refresh restores it; ignored if this title has no such episode.
  const eParam = query.get("e");
  const pick = useMemo(() => {
    const m = /^s(\d+)e(\d+)$/.exec(eParam ?? "");
    if (!m || !t?.series) return null;
    const [season, episode] = [Number(m[1]), Number(m[2])];
    return seasons.some((s) => s.number === season && s.episodes.some((e) => e.number === episode)) ? { season, episode } : null;
  }, [eParam, t, seasons]);
  const [season, setSeason] = useState<number | null>(null);
  const sel = pick ?? next;
  const titlePath = (subj: string, e?: string | null) =>
    `title?p=${encodeURIComponent(provider)}&s=${encodeURIComponent(subj)}${e ? `&e=${encodeURIComponent(e)}` : ""}`;
  const shownSeason = season ?? sel?.season ?? seasons[0]?.number ?? 1;

  // Another season: its episode up next is selected too, so its releases are listed at once.
  const pickSeason = (n: number) => {
    setSeason(n);
    const target = upNext(seasons.filter((s) => s.number === n));
    if (target) go(titlePath(subject, epKey(target.season, target.episode)), { replace: true });
  };

  const relPath = t && sel ? `/video/releases?${base}&season=${sel.season}&episode=${sel.episode}` : null;
  const rel = useApi<VideoReleases>(relPath, { exact: true, live: false });
  const relState = useReask(rel, relPath);
  // Sources still searching when the list came back: ask again, their copies join as they answer.
  const copiesPending = copies.data?.pending ?? [];
  const reloadCopies = copies.reload;
  useEffect(() => {
    if (!copiesPending.length) return;
    const timer = window.setTimeout(reloadCopies, 1000);
    return () => window.clearTimeout(timer);
  }, [copies.data, copiesPending.length, reloadCopies]);
  // Release and subtitle picks stay state: their ids are scoped to this server session, meaningless after a restart.
  // Every source's releases for the episode; the pick is the viewer's, else the file played last time,
  // else the best graded one across all sources (it may change as slower sources answer).
  // The viewer's pick is kept as copy|file|quality: a source listed again (it was partial, or a play failed)
  // hands out new release ids for the same files, and the pick must survive that.
  const [picked, setPicked] = useState<string>("");
  const [known, setKnown] = useState<Record<string, Known>>({});
  const remember = useCallback((items: VideoRelease[], source: string, copy: string) => {
    setKnown((k) => {
      // A copy listed again replaces its old entries (merged by file, never duplicated).
      const kept = Object.fromEntries(Object.entries(k).filter(([, r]) => r.copy !== copy));
      return Object.assign(kept, ...items.map((r) => ({ [r.release_id]: { ...r, source, copy, stable: `${copy}|${r.filename}|${r.quality ?? ""}` } })));
    });
  }, []);
  // How far each other source's listing is (this copy's is relState): the page says when discovery is still going.
  const [listing, setListing] = useState<Record<string, ListState>>({});
  const report = useCallback((copy: string, s: ListState) => setListing((m) => (m[copy] === s ? m : { ...m, [copy]: s })), []);
  useEffect(() => { setPicked(""); setKnown({}); }, [sel?.season, sel?.episode]);
  useEffect(() => { if (rel.data) remember(rel.data.items, provider, `${provider}|${subject}`); }, [rel.data, provider, subject, remember]);
  const ranked = useMemo(() => Object.values(known).sort(better), [known]);
  const byStable = useMemo(() => new Map(ranked.map((r) => [r.stable, r.release_id])), [ranked]);
  const best = ranked.find((r) => !r.down && !r.theatre && !r.other_title) ?? null;
  const lastPlayed = ranked.find((r) => r.last_played && !r.down) ?? null;
  // Not offered any more, or another episode: the release most like the one the viewer plays (same resolution).
  const alike = useMemo(() => ranked.filter((r) => (r.match ?? 0) > 0 && !r.down && !r.theatre && !r.other_title)
    .sort((a, b) => (b.match ?? 0) - (a.match ?? 0))[0] ?? null, [ranked]);
  const pickedId = (picked && byStable.get(picked)) || "";
  const release = pickedId || lastPlayed?.release_id || alike?.release_id || best?.release_id || ranked[0]?.release_id || "";
  const setRelease = (id: string) => setPicked(known[id]?.stable ?? "");
  const chosen = known[release] ?? null;
  const sourceCount = new Set(ranked.map((r) => r.copy)).size;
  // Sources not finished yet (asking, or asking again after a partial / failed answer); copies still being found.
  const stillAsking = [relState, ...others.map((c) => listing[`${c.provider}|${c.subject}`] ?? "loading")]
    .filter((s) => s === "loading" || s === "retrying").length;
  const failedSources = [relState, ...others.map((c) => listing[`${c.provider}|${c.subject}`])].filter((s) => s === "failed").length;
  const discovering = stillAsking > 0 || copiesPending.length > 0 || (copies.loading && !copies.data);
  const caps = useApi<{ items: VideoCaption[] }>(chosen?.captions ? `/video/captions?release=${chosen.release_id}` : null);
  const [caption, setCaption] = useState<string>("");
  const [quality, setQuality] = useState<string>("all");
  useEffect(() => setCaption(""), [release]);

  const { play, busy, failure } = usePlay(() => detail.reload());
  // A play that failed marked its release down on the server: list every source again to show it.
  const [listed, setListed] = useState(0);
  const reloadRel = rel.reload;
  useEffect(() => {
    if (!failure) return;
    setPicked("");
    setListed((n) => n + 1);
    reloadRel();
  }, [failure, reloadRel]);
  const { push } = useToasts();
  const canDownload = useFeature("downloads");
  // Downloads of this title (any of its copies; for a show, the selected episode's).
  const downloads = useApi<{ items: VideoDownload[] }>(t ? "/video/downloads" : null);
  const copyKeys = useMemo(() => new Set([`${provider}|${subject}`, ...others.map((c) => `${c.provider}|${c.subject}`)]),
    [provider, subject, others]);
  const mine = (downloads.data?.items ?? []).filter((d) => copyKeys.has(`${d.provider}|${d.subject}`)
    && (!t?.series || !sel || (d.season === sel.season && d.episode === sel.episode)));
  const downloading = mine.some((d) => d.state === "downloading" || d.state === "queued");
  const reloadDownloads = downloads.reload;
  useEffect(() => {
    if (!downloading) return;
    const timer = window.setTimeout(reloadDownloads, 2000);
    return () => window.clearTimeout(timer);
  }, [downloads.data, downloading, reloadDownloads]);
  const startDownload = async (id: string) => {
    try {
      await post("/video/download", { release_id: id });
      push({ kind: "success", title: "Downloading", body: "It is listed under Downloads below; play it from there." });
      reloadDownloads();
    } catch (e) {
      push({ kind: "error", title: "Could not start the download", body: (e as Error).message });
    }
  };
  const stopDownload = async (d: VideoDownload, remove: boolean) => {
    try {
      await post("/video/download/cancel", { download_id: d.download_id, delete: remove });
      reloadDownloads();
    } catch (e) {
      push({ kind: "error", title: remove ? "Could not delete" : "Could not stop", body: (e as Error).message });
    }
  };
  const addToWatchlist = async () => {
    try {
      const r = await post<{ existing: boolean }>("/watchlist", { video: { provider, subject } });
      push({ kind: r.existing ? "info" : "success", title: r.existing ? "Already on your watchlist" : "Added to your watchlist", body: t?.title });
    } catch (e) {
      push({ kind: "error", title: "Could not add", body: (e as Error).message });
    }
  };

  const [opening, setOpening] = useState(false);
  const openFilm = async () => {
    setOpening(true);
    try {
      const r = await post<{ work_id: number }>("/video/register", { provider, subject });
      go(`work/${r.work_id}`);
    } catch (e) {
      push({ kind: "error", title: "Could not open the film page", body: (e as Error).message });
    } finally {
      setOpening(false);
    }
  };

  if (!subject) return <ErrorState error={new Error("no title")} />;
  if (detail.error) return <ErrorState error={detail.error} retry={detail.reload} />;
  if (!t) return <Loading rows={6} />;

  const st = sel ? tracker[epKey(sel.season, sel.episode)] : undefined;
  const resumable = !!st && !st.watched && st.resume_target > 0;
  const what = sel && t.series ? `${tag(sel.season, sel.episode)}` : "";
  const label = `${t.title}${what ? ` · ${what}` : ""}`;
  const target = { video: { release_id: release, ...(caption ? { caption_id: caption } : {}) } };
  const anyHistory = Object.keys(tracker).length > 0;
  const seasonObj = seasons.find((s) => s.number === shownSeason) ?? seasons[0];
  const mediaId = st?.media_id ?? Object.values(tracker)[0]?.media_id;
  // This copy's own details first; what it lacks comes from the title's other copies.
  const poster = t.poster ?? info.poster ?? null;
  const description = t.description ?? info.description ?? null;
  const genres = t.genres.length ? t.genres : info.genres ?? [];
  const year = t.year ?? info.year ?? null;
  const facts = [t.series ? `${seasons.length} season${seasons.length === 1 ? "" : "s"}` : null, t.duration ?? info.duration,
    (t.imdb_rating ?? info.imdb_rating) ? `IMDb ${t.imdb_rating ?? info.imdb_rating}` : null, t.director ?? info.director];

  return (
    <>
      <section className="anime-hero">
        <div className="hero-backdrop"><Art title={t.title} shape="banner" image={poster} showTitle={false} /></div>
        <div className="anime-hero-body">
          <Art title={t.title} shape="poster" image={poster} showTitle={false} />
          <div className="anime-meta">
            <div className="card-meta" style={{ flexWrap: "wrap" }}>
              <span className="faint">{[t.series ? "Series" : "Movie", year, genres.slice(0, 3).join(", ")].filter(Boolean).join(" · ")}</span>
            </div>
            <h1 className="hero-title">{t.title}</h1>
            <div className="hero-facts">
              {facts.filter(Boolean).map((x, i) => <span key={i}>{x}</span>)}
            </div>
            {description && <p className="synopsis">{description}</p>}
            {st?.elsewhere && resumable && <div className="faint">Continues where you left off on {PROVIDER[st.elsewhere] ?? st.elsewhere}</div>}
            {t.dubs.length > 1 && (
              <div className="toolbar" aria-label="Audio">
                <span className="faint">Audio</span>
                <div className="segmented" role="group">
                  {t.dubs.map((d) => (
                    // Replace, not push: switching audio refines this page, so Back should still leave it.
                    // The episode on screen goes along (the dub's own "up next" would start at S1E1);
                    // a dub without that episode falls back to its own.
                    <button key={d.subject} aria-pressed={d.current}
                      onClick={() => !d.current && go(titlePath(d.subject, t.series && sel ? epKey(sel.season, sel.episode) : eParam),
                        { replace: true })}>{d.label}</button>
                  ))}
                </div>
              </div>
            )}
            <div className="hero-actions">
              <button className="btn primary" disabled={!!busy || !release} onClick={() => play(target, label)}>
                <Icon name="play" size={14} />
                {!release ? (discovering ? "Finding releases…" : "No release") :
                  resumable ? `Resume${what ? ` ${what}` : ""} · ${clock(st!.resume_target)}` :
                  t.series ? `${anyHistory ? "Play" : "Start watching"} ${what}` : anyHistory && st?.watched ? "Watch again" : "Play"}
              </button>
              {resumable && (
                <button className="btn" disabled={!!busy || !release} onClick={() => play(target, label, { fromStart: true })}>
                  <Icon name="restart" size={15} />Start over
                </button>
              )}
              <button className="btn ghost" onClick={addToWatchlist}><Icon name="bookmark" size={15} />Watchlist</button>
              {!t.series && (t.work_id != null
                ? <a className="btn ghost" href={`#/work/${t.work_id}`}><Icon name="film" size={15} />Film page</a>
                : <button className="btn ghost" disabled={opening} onClick={openFilm}><Icon name="film" size={15} />{opening ? "Opening…" : "Film page"}</button>)}
              {t.series && mediaId != null && <a className="btn ghost" href={`#/media/${mediaId}?raw=1`}><Icon name="history" size={15} />History</a>}
            </div>
          </div>
        </div>
      </section>

      {t.series && (
        <section className="section">
          <div className="section-head">
            <h2>Episodes</h2>
            <div className="toolbar">
              <label className="sr-only" htmlFor="season">Season</label>
              <select id="season" className="select" value={shownSeason} onChange={(e) => pickSeason(Number(e.target.value))}>
                {seasons.map((s) => <option key={s.number} value={s.number}>Season {s.number} ({s.episodes.length})</option>)}
              </select>
            </div>
          </div>
          {!seasonObj?.episodes.length ? <Empty icon="tv" title="No episodes listed" /> : (
            <>
              <div className="episodes" role="list">
                {seasonObj.episodes.map((e) => {
                  const s = tracker[epKey(seasonObj.number, e.number)];
                  const watched = !!s?.watched;
                  const partial = !!s && !watched && s.resume_target > 0;
                  const isSel = sel?.season === seasonObj.number && sel?.episode === e.number;
                  const sub = watched ? (s!.completion_count > 1 ? `Watched ×${s!.completion_count}` : "Watched")
                    : partial ? `${clock(s!.resume_target)} of ${clock(s!.duration)}` : "Not watched";
                  return (
                    <button key={e.number} role="listitem" aria-pressed={isSel}
                      className={`ep ${watched ? "watched" : ""} ${isSel ? "current" : ""}`}
                      title={[e.title, s?.elsewhere ? `played on ${PROVIDER[s.elsewhere] ?? s.elsewhere}` : null, s?.last_watched_at ? `last watched ${relative(s.last_watched_at)} · ${duration(s.viewing_seconds)} viewed` : null].filter(Boolean).join(" · ") || undefined}
                      onClick={() => go(titlePath(subject, epKey(seasonObj.number, e.number)), { replace: true })}>
                      <span className="ep-num">{e.number}</span>
                      <span className="ep-sub">{watched && <Icon name="check" size={12} />}{sub}</span>
                      {partial && s?.duration ? <Progress value={s.resume_target / s.duration} /> : null}
                    </button>
                  );
                })}
              </div>
              <div className="ep-legend">
                <span><i style={{ background: "var(--good)" }} />Watched</span>
                <span><i style={{ background: "var(--accent)" }} />Selected</span>
              </div>
            </>
          )}
        </section>
      )}

      {!isTv() && sel && <ElsewherePanels key={`d${sel.season}|${sel.episode}`} title={t.title} year={t.year} series={t.series}
        season={t.series ? sel.season : 0} episode={t.series ? sel.episode : 0} part="drive" />}

      <section className="section">
        <div className="section-head">
          <h2>Releases{t.series && sel ? ` · ${tag(sel.season, sel.episode)}` : ""}</h2>
          <div className="toolbar">
            <QualityFilter ranked={ranked} value={quality} onChange={setQuality} />
            {chosen?.captions && (
              <select id="subs" className="select" value={caption} onChange={(e) => setCaption(e.target.value)} aria-label="Subtitles"
                disabled={caps.loading || !caps.data?.items.length}>
                <option value="">{caps.loading ? "Loading subtitles…" : caps.data?.items.length ? "Subtitles: built-in only" : "No external subtitles"}</option>
                {caps.data?.items.map((c) => <option key={c.caption_id} value={c.caption_id}>Subtitles: {c.name}</option>)}
              </select>
            )}
          </div>
        </div>
        <PlayFailure failure={failure} />
        {/* Every source's releases in one list, best first. How each source's listing went is one quiet line;
            its details (asking, failed, partial: ask again) open below it. The listings stay mounted either way. */}
        <details className="rel-sources">
          <summary>
            {ranked.length > 0 && <span>{ranked.length} release{ranked.length === 1 ? "" : "s"} from {sourceCount} source{sourceCount === 1 ? "" : "s"}</span>}
            {discovering && <span className="faint"><Icon name="loader" size={12} className="spin" /> asking {Math.max(stillAsking, copiesPending.length, 1)} more…</span>}
            {failedSources > 0 && <span className="warn-text">{failedSources} did not answer</span>}
            <span className="faint rel-sources-hint">Sources</span>
          </summary>
          <div className="source-status" aria-label="Sources">
            <SourceStatus name={PROVIDER[t.provider] ?? t.provider} error={rel.error} retry={rel.reload}
              items={rel.data?.items} state={relState} incomplete={rel.data?.incomplete} what={what} />
            {sel && others.map((c) => (
              <CopyReleases key={`${c.provider}|${c.subject}`} copy={c} season={sel.season} episode={sel.episode}
                listed={listed} onLoad={remember} onState={report} what={what} />
            ))}
            {copiesPending.length > 0 && <span className="faint">Still searching {copiesPending.map((p) => PROVIDER[p] ?? p).join(", ")}…</span>}
          </div>
        </details>
        <ReleaseList key={relPath ?? ""} ranked={ranked} title={t.title} release={release} best={best?.release_id} onPick={setRelease}
          onPlay={(id) => { setRelease(id); play({ video: { release_id: id, ...(caption && id === release ? { caption_id: caption } : {}) } }, label); }}
          onDownload={canDownload ? startDownload : undefined} busy={!!busy} filter={quality}
          empty={discovering ? "Asking the sources for releases…" : `No source has releases${what ? ` for ${what}` : ""} right now.`} />
        {mine.length > 0 && (
          <>
            <div className="section-head" style={{ marginTop: 12 }}><h3>Downloads</h3></div>
            <div className="panel list" aria-label="Downloads">
              {mine.map((d) => (
                <div key={d.download_id} className="row release">
                  <div className="row-title">
                    <b className="ellipsis" title={d.file}>{d.release}</b>
                    <div className="card-meta" style={{ flexWrap: "wrap" }}>
                      <span className={`chip ${d.state === "complete" ? "good" : d.state === "failed" ? "warn" : "outline"}`}>{d.state}</span>
                      <span className="faint">{[`${size(d.done_bytes) ?? "0 MB"}${d.size_bytes ? ` of ${size(d.size_bytes)}` : ""}`,
                        d.state === "downloading" && d.speed_bps ? `${(d.speed_bps / 2 ** 20).toFixed(1)} MB/s` : null,
                        d.eta_s != null ? `done in ${clock(d.eta_s)}` : null, d.error].filter(Boolean).join(" · ")}</span>
                    </div>
                    {d.size_bytes && d.state !== "complete" ? <Progress value={d.done_bytes / d.size_bytes} /> : null}
                  </div>
                  <div className="toolbar">
                    <button className="btn primary" disabled={!!busy || !d.playable}
                      title={d.playable ? (d.state === "complete" ? "Play the downloaded file" : "Play while it downloads (you can seek within what has arrived)") : "Starts once the first 48 MB have arrived"}
                      onClick={() => play({ download: { download_id: d.download_id } }, label)}>
                      <Icon name="play" size={14} />Play
                    </button>
                    {d.state === "downloading" || d.state === "queued"
                      ? <button className="btn ghost" onClick={() => stopDownload(d, false)}><Icon name="x" size={14} />Stop</button>
                      : <button className="btn ghost" onClick={() => stopDownload(d, true)}><Icon name="trash" size={14} />Delete</button>}
                  </div>
                </div>
              ))}
            </div>
          </>
        )}
        {!isTv() && sel && <ElsewherePanels key={`${sel.season}|${sel.episode}`} title={t.title} year={t.year} series={t.series}
          season={t.series ? sel.season : 0} episode={t.series ? sel.episode : 0} part="ola" />}
      </section>
    </>
  );
}

// ------------------------------------------------------------------ Releases per source

interface FileTracks {
  duration_s: number | null;
  video: { codec: string; width: number | null; height: number | null; hdr: boolean }[];
  audio: { language: string | null; codec: string; channels: string | null }[];
  subtitles: { language: string | null; codec: string }[];
}

/** "h264 (High)" -> "H.264"; "dts (dca) (DTS-HD MA)" -> "DTS-HD MA". */
function codecName(raw: string): string {
  const inner = [...raw.matchAll(/\(([^)]+)\)/g)].map((m) => m[1]).pop();
  const base = raw.split(" ")[0];
  const named: Record<string, string> = { h264: "H.264", hevc: "HEVC", av1: "AV1", eac3: "E-AC-3", ac3: "AC-3", aac: "AAC",
    truehd: "TrueHD", dts: "DTS", flac: "FLAC", opus: "Opus", subrip: "SRT", hdmv_pgs_subtitle: "PGS", ass: "ASS" };
  if (base === "dts" && inner && /DTS/.test(inner)) return inner;
  if (base === "truehd" && inner && /Atmos/.test(inner)) return "TrueHD Atmos";
  return named[base] ?? base;
}

function tracksLine(t: FileTracks): string {
  const v = t.video[0];
  const video = v ? `${codecName(v.codec)} ${v.width}×${v.height}${v.hdr ? " HDR" : ""}` : "no video";
  const audio = t.audio.map((a) => `${(a.language ?? "?").toUpperCase()} ${codecName(a.codec)}${a.channels ? ` ${a.channels.replace("(side)", "")}` : ""}`);
  const subs = [...new Set(t.subtitles.map((x) => x.language ?? "?"))];
  return [video, `Audio: ${audio.join(", ") || "none"}`, `Subtitles: ${subs.length ? subs.join(", ") : "none"}`].join(" · ");
}

const bucket = (r: VideoRelease) => bucketOf(r.resolution, r.quality, r.filename);

/** One file, as several sources list it (MoviesDrive, ZinkMovies and HDHub4u often link the same upload). */
type Group = { r: Known; also: Known[] };

/** The same file on several sources -> one row: same quality bucket and size within 1 %. Best ranked first. */
function groupReleases(ranked: Known[]): Group[] {
  const out: Group[] = [];
  for (const r of ranked) {
    const g = r.size_bytes && r.size_bytes > 50e6 ? out.find((x) => x.r.size_bytes && bucket(x.r) === bucket(r)
      && Math.abs(x.r.size_bytes - r.size_bytes!) / x.r.size_bytes < 0.01 && !!x.r.theatre === !!r.theatre) : undefined;
    if (g && g.r.source !== r.source && !g.also.some((a) => a.source === r.source)) g.also.push(r);
    else if (!g) out.push({ r, also: [] });
  }
  return out;
}

function ReleaseRow({ g, title, release, best, onPick, onPlay, onDownload, busy }: {
  g: Group; title: string; release: string; best?: string; onPick: (id: string) => void; onPlay: (id: string) => void;
  onDownload?: (id: string) => void; busy: boolean;
}) {
  const { r, also } = g;
  const canInspect = useFeature("inspect");
  const [tracks, setTracks] = useState<{ busy?: boolean; text?: string; error?: string }>({});
  const inspect = async () => {
    setTracks({ busy: true });
    try {
      setTracks({ text: tracksLine(await get<FileTracks>(`/video/inspect?release=${encodeURIComponent(r.release_id)}`)) });
    } catch (err) {
      setTracks({ error: (err as Error).message });
    }
  };
  const selected = r.release_id === release || also.some((a) => a.release_id === release);
  const drive = r.drive_page ?? also.find((a) => a.drive_page)?.drive_page ?? null;
  const what = describeName(r.filename, r.theatre ? null : r.tier) || leftover(r.filename, title) || "Release";
  const sources = [r, ...also].map((x) => PROVIDER[x.source] ?? x.source);
  const meta = [r.codec, r.language, sources.length > 2 ? `${sources[0]} +${sources.length - 1}` : sources.join(", ")].filter(Boolean).join(" · ");
  const flags = [
    r.release_id === best && <span key="b" className="chip good" title="Best of every source: resolution, how it was made, then size">Best</span>,
    r.last_played && <span key="l" className="chip">Played last time</span>,
    r.theatre && <span key="t" className="chip warn" title="Filmed in a cinema (CAM / TS / TC): poor picture and sound">Theatre recording</span>,
    r.other_title && <span key="o" className="chip warn" title="The file is named after another title; the source may have filed it under the wrong show">Named “{r.other_title}”</span>,
    r.down && <span key="d" className="chip warn" title="It would not open a moment ago; it is tried again in half an hour">Down just now</span>,
  ].filter(Boolean);
  return (
    <div className={`rel ${selected ? "selected" : ""} ${r.down ? "down" : ""}`} onClick={() => onPick(r.release_id)}>
      <input type="radio" name="release" className="sr-only" value={r.release_id} checked={selected}
        onChange={() => onPick(r.release_id)} aria-label={[r.quality, what, size(r.size_bytes), sources[0]].filter(Boolean).join(", ")} />
      <span className={`rel-q q-${bucket(r).toLowerCase()}`}>{bucket(r) === "Other" ? (r.quality ?? "?") : bucket(r)}</span>
      <div className="rel-main" title={[r.filename, ...also.map((a) => a.filename)].filter((f, i, a) => a.indexOf(f) === i).join("\n")}>
        <div className="rel-what">
          <span className="ellipsis">{what}</span>
          {flags}
        </div>
        <div className="rel-meta ellipsis" title={sources.length > 2 ? `On ${sources.join(", ")}` : undefined}>{meta}</div>
        {tracks.text && <div className="rel-tracks">{tracks.text}</div>}
        {tracks.error && <div className="rel-tracks">{tracks.error}</div>}
      </div>
      <span className="rel-size">{size(r.size_bytes) ?? ""}</span>
      <div className="rel-actions">
        <button className="btn small rel-play" disabled={busy} aria-label={`Play ${[r.quality, what].filter(Boolean).join(" ")}`}
          onClick={(e) => { e.stopPropagation(); onPlay(r.release_id); }}>
          <Icon name="play" size={13} />Play
        </button>
        {!isTv() && (
          <Menu label="More for this release" items={[
            onDownload && { label: "Download", icon: "download", onSelect: () => onDownload(r.release_id),
              hint: "Save it, then play it from Downloads below (best for big files and hosts that cannot seek)" },
            !!drive && { label: "Save to Drive", icon: "cloud", href: drive,
              hint: "Opens the file's GDFlix page: sign in there with your Drive account to copy it into your Google Drive" },
            canInspect && !r.dash && !tracks.text && { label: tracks.busy ? "Reading…" : "Inspect tracks", icon: "layers", onSelect: inspect,
              hint: "Read the start of the file: its real video, audio and subtitle tracks (names are often wrong)" },
          ]} />
        )}
      </div>
    </div>
  );
}

const SHOWN_RELEASES = 8;

/** Every source's releases of the selected film / episode, best first; one row per file, a quality filter on top. */
function ReleaseList({ ranked, title, release, best, onPick, onPlay, onDownload, busy, empty, filter }: {
  ranked: Known[]; title: string; release: string; best?: string; onPick: (id: string) => void; onPlay: (id: string) => void;
  onDownload?: (id: string) => void; busy: boolean; empty: string; filter: string;
}) {
  const [all, setAll] = useState(false);
  useEffect(() => setAll(false), [filter]);
  const groups = useMemo(() => groupReleases(ranked), [ranked]);
  if (!ranked.length) return <div className="faint rel-empty">{empty}</div>;
  const inFilter = filter === "all" ? groups : groups.filter((g) => bucket(g.r) === filter);
  const top = all ? inFilter : inFilter.slice(0, SHOWN_RELEASES);
  // The selected release stays visible even when it ranks lower down.
  const sel = inFilter.find((g) => g.r.release_id === release || g.also.some((a) => a.release_id === release));
  const shown = !sel || top.includes(sel) ? top : [...top, sel];
  return (
    <>
      <div className="panel rels" role="radiogroup" aria-label="Releases, best first">
        {shown.map((g) => <ReleaseRow key={g.r.release_id} g={g} title={title} release={release} best={best} onPick={onPick}
          onPlay={onPlay} onDownload={onDownload} busy={busy} />)}
      </div>
      {inFilter.length > SHOWN_RELEASES && (
        <button className="btn ghost small rel-more" onClick={() => setAll((a) => !a)}>
          <Icon name="chevron" size={14} className={all ? "flip" : ""} />{all ? "Show fewer" : `Show ${inFilter.length - SHOWN_RELEASES} more`}
        </button>
      )}
    </>
  );
}

/** The quality filter above the list: only the qualities there are, with how many files each. */
function QualityFilter({ ranked, value, onChange }: { ranked: Known[]; value: string; onChange: (v: string) => void }) {
  const groups = useMemo(() => groupReleases(ranked), [ranked]);
  const counts = BUCKETS.map((b) => [b, groups.filter((g) => bucket(g.r) === b).length] as const).filter(([, n]) => n > 0);
  if (counts.length < 2) return null;
  return (
    <div className="segmented" role="group" aria-label="Quality">
      <button aria-pressed={value === "all"} onClick={() => onChange("all")}>All</button>
      {counts.map(([b, n]) => <button key={b} aria-pressed={value === b} onClick={() => onChange(b)}>{b} <span className="faint">{n}</span></button>)}
    </div>
  );
}

const small = { padding: "2px 8px", fontSize: 12 } as const;

/** One source's listing state for the selected film / episode, in one line: its releases are in the shared list.
 * A partial answer is said so and asked again by itself (a few times); never shown as all there is. */
function SourceStatus({ name, title, href, error, retry, items, state, incomplete, what }: {
  name: string; title?: string; href?: string; error: Error | null; retry?: () => void;
  items: VideoRelease[] | undefined; state: ListState; incomplete?: string | null; what: string;
}) {
  const n = items?.length ?? 0;
  const again = retry && <button className="btn ghost" style={small} onClick={retry}>Ask again</button>;
  let text: ReactNode;
  let tone = "";
  if (state === "loading") text = "asking…";
  else if (state === "retrying") text = error && !n ? `did not answer (${error.message}); asking again…` : `${n} so far; asking again…`;
  else if (error && !n) { text = <>failed: {error.message} {again}</>; tone = "failed"; }
  else if (incomplete) { text = <>{n}, some may be missing ({incomplete}) {again}</>; tone = "partial"; }
  else text = n ? `${n} release${n === 1 ? "" : "s"}` : `none${what ? ` for ${what}` : ""}`;
  return (
    <span className={`src ${tone}`} role="status" title={title}>
      <b>{href ? <a href={href}>{name}</a> : name}</b><span className="faint">·</span>{text}
    </span>
  );
}

/** Another provider's copy of this title: lists its releases for the same film / episode into the shared list. */
function CopyReleases({ copy, season, episode, listed, onLoad, onState, what }: {
  copy: VideoCopy; season: number; episode: number; listed: number;
  onLoad: (items: VideoRelease[], source: string, copy: string) => void;
  onState: (copy: string, state: ListState) => void; what: string;
}) {
  const q = `provider=${encodeURIComponent(copy.provider)}&subject=${encodeURIComponent(copy.subject)}`;
  const path = `/video/releases?${q}&season=${season}&episode=${episode}`;
  const r = useApi<VideoReleases>(path, { exact: true, live: false });
  const state = useReask(r, path);
  const key = `${copy.provider}|${copy.subject}`;
  const reload = r.reload;
  useEffect(() => { if (listed) reload(); }, [listed, reload]);
  useEffect(() => { if (r.data) onLoad(r.data.items, copy.provider, key); }, [r.data, copy.provider, key, onLoad]);
  useEffect(() => { onState(key, state); }, [key, state, onState]);
  const title = copy.title ? `${copy.title}${copy.year ? ` (${copy.year})` : ""}` : undefined;
  return <SourceStatus name={PROVIDER[copy.provider] ?? copy.provider} title={title} href={titleHref(copy.provider, copy.subject)}
    error={r.error} retry={reload} items={r.data?.items} state={state} incomplete={r.data?.incomplete} what={what} />;
}
