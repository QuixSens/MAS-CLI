import { said } from "../wording";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError, get, post, type OfficialEpisode, type OfficialTitle, type Video, type VideoCaption, type VideoCopy, type VideoRelease,
  type VideoReleases, type VideoState, type VideoTitle } from "../api";
import { Art } from "../components/Art";
import { Empty, ErrorState, Loading, Menu, PlayFailure, Progress } from "../components/Bits";
import { DownloadRow, useDownloads, useStartDownload } from "../components/DownloadRow";
import { CatalogCard, gridClass } from "../components/Cards";
import { ListButton, officialListed } from "../components/MyList";
import { People } from "../components/People";
import { TitleHero, TrailerButton } from "../components/Stage";
import { Icon } from "../components/Icon";
import { clock, duration, officialPath, relative, remaining, titleHref } from "../format";
import { go, useApi, usePlay, useToasts, type Loaded } from "../hooks";
import { isApp, isPhone, isTv, useFeature } from "../tv/tv";
import { ElsewherePanels } from "./Drive";
import { BUCKETS, bucket as bucketOf, describe as describeName, leftover, size } from "../releases";

const PROVIDER: Record<string, string> = { moviebox: "MovieBox", fourkhdhub: "4KHDHub", hdhub4u: "HDHub4u",
  moviesdrive: "MoviesDrive", movies4u: "Movies4u", dudefilms: "DudeFilms", kmmovies: "KMMovies",
  vegamovies: "VegaMovies", rogmovies: "RogMovies", zinkmovies: "ZinkMovies", cinevood: "CineVood", all: "All sources",
  drive: "My Drive", local: "a local file" };
export type SearchFailure = { code: string; message: string };

export { titleHref }; // lives in format.ts so Media/Library can use it without an import cycle

type Seasons = VideoTitle["seasons"];
const dayOf = (e: OfficialEpisode) => (e.air_date ? new Date(`${e.air_date}T00:00:00`) : null);
const airDate = (d: Date) => d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

/** The seasons and episodes to show: what is officially out, whatever the sources happened to upload or miscount.
 * A source's own extra episode stays only when it was watched; seasons the official record does not know mean the
 * sources number this show differently, and then their list is kept as it is. */
function officialSeasons(listed: Seasons, official: OfficialTitle | null, seen: (s: number, e: number) => boolean): Seasons {
  const known = official?.matched ? official.seasons ?? [] : [];
  if (!known.length) return listed;
  const last = Math.max(...known.map((s) => s.number));
  if (listed.some((s) => s.number > last)) return listed;
  const now = new Date();
  const out: Seasons = listed.filter((s) => !known.some((k) => k.number === s.number));
  for (const k of known) {
    const mine = new Map((listed.find((s) => s.number === k.number)?.episodes ?? []).map((e) => [e.number, e]));
    const episodes = k.episodes.filter((e) => { const d = dayOf(e); return mine.has(e.number) || (!!d && d <= now); })
      .map((e) => ({ number: e.number, title: e.title ?? mine.get(e.number)?.title ?? null, overview: e.overview ?? mine.get(e.number)?.overview ?? null }));
    for (const e of mine.values()) if (!k.episodes.some((x) => x.number === e.number) && seen(k.number, e.number)) episodes.push(e);
    if (episodes.length) out.push({ number: k.number, episodes: episodes.sort((a, b) => a.number - b.number) });
  }
  return out.sort((a, b) => a.number - b.number);
}

/** "Panchayat S1-S5", as MovieBox names it, without the seasons. */
const plainTitle = (t: string) => t.replace(/\s+S\d{1,2}(\s*-\s*S?\d{1,2})?$/i, "") || t;

/** "ptbr dub" as people say it. */
const dubName = (l: string) => {
  const m = /^(esla|ptbr|ptpt|eses|\w{2})(?= dub$)/i.exec(l);
  const code = m && ({ esla: "es", ptbr: "pt", ptpt: "pt", eses: "es" } as Record<string, string>)[m[1].toLowerCase()] || m?.[1];
  try { return code ? new Intl.DisplayNames(["en"], { type: "language" }).of(code) ?? l : l.replace(/ Audio$/, ""); } catch { return l; }
};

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
  const title = plainTitle(v.title);
  const kind = v.type === "series" ? (v.seasons ? `${v.seasons} season${v.seasons > 1 ? "s" : ""}` : "Series") : "Movie";
  return (
    <a className="anime-card" href={titleHref(v.provider, v.subject)} title={title}>
      <Art title={title} shape="poster" image={v.poster} showTitle={false}>
        {v.metrics?.rating ? <span className="art-badge chip">{v.metrics.rating.toFixed(1)}</span> : null}
      </Art>
      <div className="card-body">
        <div className="card-title">{title}</div>
        <div className="faint ellipsis">{[kind, v.year].filter(Boolean).join(" · ")}</div>
      </div>
    </a>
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
  // The name it was found by (Movies, Search), else the source's own: the record is there before the source has answered.
  const ct = query.get("ct");
  const official = useApi<OfficialTitle>(ct ? officialPath(ct, query.get("cy"), query.get("ck") !== "movie")
    : t ? officialPath(t.title, /^\d{4}/.exec(t.year ?? "")?.[0] ?? "", t.series) : null,
    { live: false, cache: true }).data;
  const listedSeasons = useMemo<Seasons>(() => {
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
  const seasons = useMemo(() => officialSeasons(listedSeasons, official, (s, e) => !!t?.tracker?.[epKey(s, e)]),
    [listedSeasons, official, t]);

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
  const titlePath = (subj: string, e?: string | null) => {
    const u = new URLSearchParams(query);
    for (const k of ["p", "s", "e", "go"]) u.delete(k);
    const rest = u.toString();
    return `title?p=${encodeURIComponent(provider)}&s=${encodeURIComponent(subj)}${rest ? `&${rest}` : ""}${e ? `&e=${encodeURIComponent(e)}` : ""}`;
  };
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
  // Sources not finished yet (asking, or asking again after a partial / failed answer); copies still being found.
  const stillAsking = [relState, ...others.map((c) => listing[`${c.provider}|${c.subject}`] ?? "loading")]
    .filter((s) => s === "loading" || s === "retrying").length;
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
  const downloads = useDownloads(!!t && canDownload);
  const startDownload = useStartDownload(downloads.reload);
  const copyKeys = useMemo(() => new Set([`${provider}|${subject}`, ...others.map((c) => `${c.provider}|${c.subject}`)]),
    [provider, subject, others]);
  const mine = (downloads.data?.items ?? []).filter((d) => copyKeys.has(`${d.provider}|${d.subject}`)
    && (!t?.series || !sel || (d.season === sel.season && d.episode === sel.episode)));
  const [opening, setOpening] = useState(false);
  const openFilm = async () => {
    setOpening(true);
    try {
      const r = await post<{ work_id: number }>("/video/register", { provider, subject });
      go(`work/${r.work_id}`);
    } catch (e) {
      push({ kind: "error", title: "Couldn't open the details", body: said(e) });
    } finally {
      setOpening(false);
    }
  };

  // Play asked for before there is anything to play (Play on Home, an episode's picture): it starts when the sources have
  // answered, or with the best there is after a few seconds.
  const [armed, setArmed] = useState<string | null>(query.get("go") === "1" ? "any" : null);
  const [patient, setPatient] = useState(true);
  const selKey = sel ? epKey(sel.season, sel.episode) : null;
  useEffect(() => {
    if (!armed) return;
    setPatient(true);
    const timer = window.setTimeout(() => setPatient(false), 5000);
    return () => window.clearTimeout(timer);
  }, [armed]);
  useEffect(() => {
    if (query.get("go") !== "1") return;                     // once: Back, or a reload, must not start it again
    go(titlePath(subject, query.get("e")), { replace: true });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  // The version Play would start: have its link found while the page is read, so Play starts sooner.
  useEffect(() => {
    if (!release) return;
    const timer = window.setTimeout(() => void post("/video/prepare", { release_id: release }).catch(() => {}), 1200);
    return () => window.clearTimeout(timer);
  }, [release]);
  const armedHere = !!armed && !!selKey && (armed === "any" || armed === selKey);
  useEffect(() => {
    if (!armedHere || !t || !sel || busy) return;
    if (release && (!discovering || !patient)) {
      setArmed(null);
      void play({ video: { release_id: release } }, `${plainTitle(t.title)}${t.series ? ` · ${tag(sel.season, sel.episode)}` : ""}`);
    } else if (!release && !discovering) setArmed(null);
  }, [armedHere, t, sel, busy, release, discovering, patient, play]);

  if (!subject) return <ErrorState error={new Error("no title")} />;
  if (detail.error) return <ErrorState error={detail.error} retry={detail.reload} />;
  if (!t) {
    const o = official?.matched ? official : null;
    if (!o) return isTv() ? <Loading rows={6} /> : <TitleHero act={{ key: "wait", title: ct ?? " " }} busy />;
    return <TitleHero busy act={{ key: "title", title: o.title ?? ct ?? "", logo: o.look?.logo, backdrop: o.look?.backdrop_full ?? o.backdrop, poster: o.poster, trailers: o.look?.trailers,
      synopsis: o.overview, facts: officialFacts(o, !!o.seasons), genres: o.genres?.slice(0, 3).join(", "), actions: <button className="btn primary" disabled><Icon name="loader" size={16} className="spin" />Loading…</button> }} />;
  }

  const st = sel ? tracker[epKey(sel.season, sel.episode)] : undefined;
  const resumable = !!st && !st.watched && st.resume_target > 0;
  const what = sel && t.series ? `${tag(sel.season, sel.episode)}` : "";
  const short = sel && t.series ? `S${sel.season} E${sel.episode}` : "";
  const label = `${plainTitle(t.title)}${what ? ` · ${what}` : ""}`;
  const target = { video: { release_id: release, ...(caption ? { caption_id: caption } : {}) } };
  const anyHistory = Object.keys(tracker).length > 0;
  const seasonObj = seasons.find((s) => s.number === shownSeason) ?? seasons[0];
  const mediaId = st?.media_id ?? Object.values(tracker)[0]?.media_id;
  // This copy's own details first; what it lacks comes from the title's other copies.
  const o = official?.matched ? official : null;
  const poster = o?.poster ?? t.poster ?? info.poster ?? null;
  const description = o?.overview ?? t.description ?? info.description ?? null;
  const genres = o?.genres?.length ? o.genres : t.genres.length ? t.genres : info.genres ?? [];
  const year = o?.year ?? t.year ?? info.year ?? null;
  const rating = o?.imdb_rating ?? t.imdb_rating ?? info.imdb_rating;
  const seasonInfo = seasons === listedSeasons ? undefined : o?.seasons?.find((s) => s.number === seasonObj?.number);
  const about = sel && sel.season === seasonInfo?.number ? seasonInfo.episodes.find((e) => e.number === sel.episode) : undefined;
  const coming = seasonInfo?.episodes.find((e) => { const d = dayOf(e); return !!d && d > new Date(); });
  const look = o?.look;
  const name = o?.title ?? plainTitle(t.title);
  const tvFacts = [t.series ? `${seasons.length} season${seasons.length === 1 ? "" : "s"}` : null, o?.runtime_min ? duration(o.runtime_min * 60) : t.duration ?? info.duration,
    rating ? `IMDb ${rating}` : null, o?.director ?? t.director ?? info.director, t.series ? null : o?.cast?.slice(0, 3).join(", ")];

  return (
    <>
      <TitleHero act={{
        key: "title", title: name, logo: look?.logo, backdrop: look?.backdrop_full ?? o?.backdrop, poster, trailers: look?.trailers, synopsis: description,
        genres: genres.slice(0, 3).join(", "),
        facts: isTv() ? [...tvFacts, year] : [
          rating && <><Icon name="star" size={12} /> {rating}</>, year, look?.certificate,
          t.series ? `${seasons.length} season${seasons.length === 1 ? "" : "s"}` : o?.runtime_min ? duration(o.runtime_min * 60) : t.duration ?? info.duration],
        actions: <>
          <button className="btn primary" disabled={!!busy || armedHere || (!release && !discovering)} onClick={() => (release ? play(target, label) : setArmed(selKey))}>
            {armedHere || (!release && discovering) ? <Icon name="loader" size={16} className="spin" /> : <Icon name="play" size={16} />}
            {armedHere ? "Starting…" : !release ? (discovering ? "Play" : "Not available") : resumable ? `Resume${what ? ` ${short}` : ""}` :
              t.series ? `Play ${short}` : anyHistory && st?.watched ? "Watch again" : "Play"}
          </button>
          {resumable && (
            <button className="btn" disabled={!!busy || !release} title={`Start over instead of ${clock(st!.resume_target)}`} onClick={() => play(target, label, { fromStart: true })}>
              <Icon name="restart" size={16} />Start over</button>
          )}
          <TrailerButton title={name} trailers={look?.trailers} />
          <ListButton what={officialListed(null, t.series, { body: { video: { provider, subject } }, key: `moviebox:${provider}:${subject}`, title: name, year, kind: t.series ? "series" : "movie" })} />
          {!t.series && (t.work_id != null ? <a className="btn" href={`#/work/${t.work_id}`}><Icon name="info" size={17} />{isPhone() ? "Details" : "Ratings & more"}</a>
            : <button className="btn" disabled={opening} onClick={openFilm}><Icon name="info" size={17} />{opening ? "Opening…" : isPhone() ? "Details" : "Ratings & more"}</button>)}
          {t.series && mediaId != null && <a className="btn" href={`#/media/${mediaId}?raw=1`} aria-label="History" title="History"><Icon name="history" size={17} />{isTv() ? "History" : null}</a>}
        </>,
        extra: <>
          {resumable && st!.duration ? <div className="stage-progress"><Progress value={st!.resume_target / st!.duration} /><span>{remaining(st!.resume_target, st!.duration)}</span></div> : null}
          {t.dubs.length > 1 && (
            <div className="segmented" role="group" aria-label="Audio">
              {t.dubs.map((d) => (
                // Replace, not push: switching audio refines this page, so Back should still leave it.
                // The episode on screen goes along (the dub's own "up next" would start at S1E1);
                // a dub without that episode falls back to its own.
                <button key={d.subject} aria-pressed={d.current}
                  onClick={() => !d.current && go(titlePath(d.subject, t.series && sel ? epKey(sel.season, sel.episode) : eParam),
                    { replace: true })}>{dubName(d.label)}</button>
              ))}
            </div>
          )}
        </>,
      }} />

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
          {!seasonObj?.episodes.length ? <Empty icon="tv" title="No episodes yet" /> : !isTv() && seasonInfo ? (
            <EpisodeCards key={seasonObj.number} season={seasonObj} more={seasonInfo.episodes} tracker={tracker} selected={sel?.season === seasonObj.number ? sel.episode : null}
              backdrop={o?.backdrop ?? poster} starting={armedHere || busy ? sel?.episode ?? null : null}
              onPick={(n, start) => { const k = epKey(seasonObj.number, n); if (start) setArmed(k); go(titlePath(subject, k), { replace: true }); }} />
          ) : (
            <>
              <div className="episodes" role="list">
                {seasonObj.episodes.map((e) => {
                  const s = tracker[epKey(seasonObj.number, e.number)];
                  const watched = !!s?.watched;
                  const partial = !!s && !watched && s.resume_target > 0;
                  const isSel = sel?.season === seasonObj.number && sel?.episode === e.number;
                  const sub = watched ? (s!.completion_count > 1 ? `Watched ×${s!.completion_count}` : "Watched")
                    : partial ? `${clock(s!.resume_target)} of ${clock(s!.duration)}` : "";
                  return (
                    <button key={e.number} role="listitem" aria-pressed={isSel}
                      className={`ep ${watched ? "watched" : ""} ${isSel ? "current" : ""}`}
                      title={[e.title, s?.last_watched_at ? `Watched ${relative(s.last_watched_at)}` : null].filter(Boolean).join(" · ") || undefined}
                      onClick={() => go(titlePath(subject, epKey(seasonObj.number, e.number)), { replace: true })}>
                      <span className="ep-num">{e.number}</span>
                      <span className="ep-sub">{watched && <Icon name="check" size={12} />}{sub}</span>
                      {partial && s?.duration ? <Progress value={s.resume_target / s.duration} /> : null}
                    </button>
                  );
                })}
              </div>
              {about && (about.title || about.overview) && (
                <div className="ep-about">
                  <h3>{about.number}. {about.title ?? `Episode ${about.number}`}</h3>
                  <div className="faint">{[dayOf(about) ? airDate(dayOf(about)!) : null, about.runtime_min ? `${about.runtime_min} min` : null].filter(Boolean).join(" · ")}</div>
                  {about.overview && <p className="synopsis">{about.overview}</p>}
                </div>
              )}
            </>
          )}
          {coming && <div className="faint">Episode {coming.number} arrives {airDate(dayOf(coming)!)}</div>}
        </section>
      )}

      {!isApp() && sel && <ElsewherePanels key={`d${sel.season}|${sel.episode}`} title={t.title} year={t.year} series={t.series}
        season={t.series ? sel.season : 0} episode={t.series ? sel.episode : 0} part="drive" />}

      <section className="section">
        <div className="section-head">
          <h2>Versions{t.series && sel ? ` · ${tag(sel.season, sel.episode)}` : ""}</h2>
          <div className="toolbar">
            <QualityFilter ranked={ranked} value={quality} onChange={setQuality} />
            {chosen?.captions && (
              <select id="subs" className="select" value={caption} onChange={(e) => setCaption(e.target.value)} aria-label="Subtitles"
                disabled={caps.loading || !caps.data?.items.length}>
                <option value="">{caps.loading ? "Loading subtitles…" : caps.data?.items.length ? "Subtitles: included" : "Subtitles: included"}</option>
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
            {ranked.length > 0 && <span>{ranked.length} version{ranked.length === 1 ? "" : "s"}</span>}
            {discovering && <span className="faint"><Icon name="loader" size={12} className="spin" /> Looking for more…</span>}
            <span className="faint rel-sources-hint">Sources</span>
          </summary>
          <div className="source-status" aria-label="Sources">
            <SourceStatus name={PROVIDER[t.provider] ?? t.provider} error={rel.error} retry={rel.reload}
              items={rel.data?.items} state={relState} incomplete={rel.data?.incomplete} />
            {sel && others.map((c) => (
              <CopyReleases key={`${c.provider}|${c.subject}`} copy={c} season={sel.season} episode={sel.episode}
                listed={listed} onLoad={remember} onState={report} />
            ))}
            {copiesPending.length > 0 && <span className="faint">Looking for more…</span>}
          </div>
        </details>
        <ReleaseList key={relPath ?? ""} ranked={ranked} title={t.title} release={release} best={best?.release_id} onPick={setRelease}
          onPlay={(id) => { setRelease(id); play({ video: { release_id: id, ...(caption && id === release ? { caption_id: caption } : {}) } }, label); }}
          onDownload={canDownload ? startDownload : undefined} busy={!!busy} filter={quality}
          empty={discovering ? "Looking for versions…" : "This isn't available right now. Please try again later."} />
        {mine.length > 0 && (
          <>
            <div className="section-head" style={{ marginTop: 12 }}><h3>Downloads</h3></div>
            <div className="panel list" aria-label="Downloads">
              {mine.map((d) => <DownloadRow key={d.download_id} d={d} busy={!!busy} reload={downloads.reload}
                onPlay={() => play({ download: { download_id: d.download_id } }, label)} />)}
            </div>
          </>
        )}
        {!isApp() && sel && <ElsewherePanels key={`${sel.season}|${sel.episode}`} title={t.title} year={t.year} series={t.series}
          season={t.series ? sel.season : 0} episode={t.series ? sel.episode : 0} part="ola" />}
      </section>

      {!isTv() && <People of={(o?.people ?? []).map((p) => ({ name: p.name, role: p.character, photo: p.photo }))} />}
      {!isTv() && !!o?.similar?.length && (
        <section className="section">
          <div className="section-head"><h2>More like this</h2></div>
          <div className={gridClass()}>{o.similar.slice(0, 12).map((c) => <CatalogCard key={c.id} c={c} />)}</div>
        </section>
      )}
    </>
  );
}

function officialFacts(o: OfficialTitle, series: boolean): ReactNode[] {
  return [o.imdb_rating && <><Icon name="star" size={12} /> {o.imdb_rating}</>, o.year, o.look?.certificate,
    series ? (o.look?.seasons ? `${o.look.seasons} season${o.look.seasons === 1 ? "" : "s"}` : "Series") : o.runtime_min ? duration(o.runtime_min * 60) : null];
}

const FIRST_EPISODES = 12;

/** A season as pictures: the still plays the episode, the text picks it (its versions are listed below). */
function EpisodeCards({ season, more, tracker, selected, backdrop, starting, onPick }: {
  season: Seasons[number]; more: OfficialEpisode[]; tracker: Record<string, VideoState>; selected: number | null; backdrop: string | null;
  starting: number | null; onPick: (episode: number, play: boolean) => void;
}) {
  const at = season.episodes.findIndex((e) => e.number === selected);
  const [all, setAll] = useState(false);
  const step = isPhone() ? 8 : FIRST_EPISODES;
  // Long seasons open around the episode up next, not at the beginning.
  const from = all || season.episodes.length <= step ? 0 : Math.max(0, Math.min(at < 0 ? 0 : at - 2, season.episodes.length - step));
  const shown = all ? season.episodes : season.episodes.slice(from, from + step);
  return (
    <>
      <div className="stills" role="list">
        {shown.map((e) => {
          const info = more.find((x) => x.number === e.number);
          const s = tracker[epKey(season.number, e.number)];
          const watched = !!s?.watched, partial = !!s && !watched && s.resume_target > 0 && !!s.duration;
          const name = e.title ?? `Episode ${e.number}`;
          return (
            <article key={e.number} role="listitem" className={`still ${selected === e.number ? "current" : ""} ${watched ? "watched" : ""}`}>
              <button className="still-art" aria-label={`Play episode ${e.number}, ${name}`} onClick={() => onPick(e.number, true)}>
                <Art title={name} shape="backdrop" showTitle={false} image={info?.still} fallback={backdrop}>
                  <span className="play-disc">{starting === e.number ? <Icon name="loader" size={20} className="spin" /> : <Icon name="play" size={20} />}</span>
                  {watched && <span className="art-badge seen" title="Watched"><Icon name="check" size={12} /></span>}
                  {partial && <div className="overlay-progress"><Progress value={s.resume_target / s.duration!} /></div>}
                </Art>
              </button>
              <button className="still-text" aria-pressed={selected === e.number} onClick={() => onPick(e.number, false)}>
                <b>{e.number}. {name}</b>
                <small>{[partial ? remaining(s.resume_target, s.duration) : info?.runtime_min ? `${info.runtime_min} min` : null, info && dayOf(info) ? airDate(dayOf(info)!) : null].filter(Boolean).join(" · ")}</small>
                {e.overview && <span>{e.overview}</span>}
              </button>
            </article>
          );
        })}
      </div>
      {season.episodes.length > step && (
        <button className="btn small show-all" onClick={() => setAll((x) => !x)}>{all ? "Show fewer" : `All ${season.episodes.length} episodes`}<Icon name="chevron" size={12} className={all ? "flip" : ""} /></button>
      )}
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

/** What a version is called when its file name says nothing. */
const PLAIN: Record<string, string> = { "4K": "Ultra HD", "1080p": "Full HD", "720p": "HD", SD: "Standard", Other: "Original" };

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
  // MovieBox plays its files but refuses to have them downloaded: the same file from another source, if there is one.
  const file = [r, ...also].find((x) => !x.dash && x.source !== "moviebox");
  const drive = r.drive_page ?? also.find((a) => a.drive_page)?.drive_page ?? null;
  const what = describeName(r.filename, r.theatre ? null : r.tier) || leftover(r.filename, title) || PLAIN[bucket(r)];
  const sources = [r, ...also].map((x) => PROVIDER[x.source] ?? x.source);
  const meta = [isPhone() ? size(r.size_bytes) : null, r.codec && codecName(r.codec), r.language, sources.length > 2 ? `${sources[0]} +${sources.length - 1}` : sources.join(", ")].filter(Boolean).join(" · ");
  const flags = [
    r.release_id === best && <span key="b" className="chip good" title="Best picture and sound">Best</span>,
    r.last_played && <span key="l" className="chip">Last watched</span>,
    r.theatre && <span key="t" className="chip warn" title="Recorded in a cinema: poor picture and sound">Theatre recording</span>,
    r.other_title && <span key="o" className="chip warn" title={`Looks like “${r.other_title}”`}>May be another title</span>,
    r.down && <span key="d" className="chip warn" title="Please try it again later">Unavailable</span>,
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
        {isPhone() && onDownload && file && (
          <button className="btn ghost small icon-btn" aria-label="Download" onClick={(e) => { e.stopPropagation(); onDownload(file.release_id); }}>
            <Icon name="download" size={17} />
          </button>
        )}
        {!isApp() && (
          <Menu label="More options" items={[
            onDownload && { label: "Download", icon: "download", onSelect: () => onDownload(r.release_id),
              hint: "Watch it without waiting, or offline" },
            !!drive && { label: "Save to Drive", icon: "cloud", href: drive,
              hint: "Opens a page where you can save it to your Google Drive" },
            canInspect && !r.dash && !tracks.text && { label: tracks.busy ? "Reading…" : "Show audio and subtitles", icon: "layers", onSelect: inspect,
              hint: "See which languages this version has" },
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
      <div className="panel rels" role="radiogroup" aria-label="Versions, best first">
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
function SourceStatus({ name, title, href, error, retry, items, state, incomplete }: {
  name: string; title?: string; href?: string; error: Error | null; retry?: () => void;
  items: VideoRelease[] | undefined; state: ListState; incomplete?: string | null;
}) {
  const n = items?.length ?? 0;
  const again = retry && <button className="btn ghost" style={small} onClick={retry}>Try again</button>;
  let text: ReactNode;
  let tone = "";
  if (state === "loading" || state === "retrying") text = n ? `${n} so far…` : "Loading…";
  else if (error && !n) { text = <>Not responding {again}</>; tone = "failed"; }
  else if (incomplete) { text = <>{n}, there may be more {again}</>; tone = "partial"; }
  else text = n ? String(n) : "None";
  return (
    <span className={`src ${tone}`} role="status" title={title}>
      <b>{href ? <a href={href}>{name}</a> : name}</b><span className="faint">·</span>{text}
    </span>
  );
}

/** Another provider's copy of this title: lists its releases for the same film / episode into the shared list. */
function CopyReleases({ copy, season, episode, listed, onLoad, onState }: {
  copy: VideoCopy; season: number; episode: number; listed: number;
  onLoad: (items: VideoRelease[], source: string, copy: string) => void;
  onState: (copy: string, state: ListState) => void;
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
    error={r.error} retry={reload} items={r.data?.items} state={state} incomplete={r.data?.incomplete} />;
}
