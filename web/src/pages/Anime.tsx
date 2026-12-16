import { useEffect, useMemo, useState, type ReactNode } from "react";
import { type Anime, type AnimeDetail, type AnimeInfo, type AnimeRating, type AnimeRelItem, AnimeStatus, AnimeDiscover, AnimeEpisodes, AnimeProviderStatus, AnimeSource, AudioTracks, EpisodeState, type Trailer } from "../api";
import { Art } from "../components/Art";
import { Empty, ErrorState, Loading, Notice, PlayFailure, Progress, RailSection } from "../components/Bits";
import { Icon } from "../components/Icon";
import { useLook, type Ask } from "../components/Look";
import { ListButton, type Listed } from "../components/MyList";
import { Stage, TitleHero, TrailerButton, type Act } from "../components/Stage";
import { youtubeKey } from "../components/Trailer";
import { clock, dateTime, duration, relative, remaining } from "../format";
import { post } from "../api";
import { go, useApi, usePlay, useToasts } from "../hooks";
import { isTv } from "../tv/tv";
import { said } from "../wording";

const PROVIDER_NAME: Record<string, string> = { anizone: "AniZone", hianime: "HiAnime", anikoto: "Anikoto" };

const FORMAT: Record<string, string> = { TV: "TV", MOVIE: "Movie", OVA: "OVA", ONA: "ONA", SPECIAL: "Special", MUSIC: "Music" };
const STATUS: Record<string, string> = { FINISHED: "Finished", RELEASING: "Airing", NOT_YET_RELEASED: "Upcoming",
  CANCELLED: "Cancelled", HIATUS: "On hiatus" };

function until(ms: number): string {
  const d = ms - Date.now();
  if (d <= 0) return "out now";
  const h = Math.round(d / 3600000);
  if (h < 1) return "within the hour";
  if (h < 24) return `in ${h} h`;
  return `in ${Math.round(h / 24)} d`;
}

export function AnimeCard({ a, sub }: { a: Anime; sub?: string }) {
  return (
    <a className="anime-card" href={`#/anime/${a.anilist}`} title={a.title}>
      <Art title={a.title} shape="poster" image={a.cover} showTitle={false}>
        {isTv() && a.score != null && <span className="art-badge chip">{a.score}%</span>}
      </Art>
      <div className="card-body">
        <div className="card-title">{a.title}</div>
        <div className="faint ellipsis">{sub ?? [FORMAT[a.format ?? ""] ?? a.format, a.year, a.episodes ? `${a.episodes} ep` : null].filter(Boolean).join(" · ")}</div>
      </div>
    </a>
  );
}

// ------------------------------------------------------------------ Discover

export function AnimeDiscoverPage({ query: params }: { query: URLSearchParams }) {
  // The URL is the source of truth, so Back from a show lands on the same results.
  const query = (params.get("q") ?? "").trim();
  const [q, setQ] = useState(query);
  useEffect(() => {
    if (q.trim() === query) return;
    const t = window.setTimeout(() => go("anime" + (q.trim() ? "?q=" + encodeURIComponent(q.trim()) : ""), { replace: true }), 300);
    return () => window.clearTimeout(t);
  }, [q, query]);
  // The URL changed from outside (sidebar link, Back/Forward): follow it.
  useEffect(() => { setQ((c) => (c.trim() === query ? c : query)); }, [query]);
  const status = useApi<AnimeStatus>("/anime/status");
  // Browsing is AniList direct; only playback needs anime-sh.
  const disc = useApi<AnimeDiscover>(status.data?.catalog ? "/anime/discover" : null, { cache: true });
  const results = useApi<{ items: Anime[] }>(query && status.data?.catalog ? `/anime/search?q=${encodeURIComponent(query)}` : null, { cache: true });
  if (status.data && !status.data.catalog) {
    return <div className="panel"><Empty icon="alert" title="Anime isn't available right now">Please try again later.</Empty></div>;
  }
  return (
    <>
      {isTv() ? (
        <div className="page-head">
          <div><h1>Discover anime</h1></div>
          <label className="search-box">
            <Icon name="search" size={16} />
            <span className="sr-only">Search anime</span>
            <input value={q} placeholder="Search anime…" onChange={(e) => setQ(e.target.value)} />
          </label>
        </div>
      ) : !query && <AnimeStage items={disc.data?.trending.items} />}
      {status.data && !status.data.available && <NoPlayback />}
      {query ? (
        <section className="section">
          <div className="section-head"><h2>Results for “{query}”</h2></div>
          {results.error ? <ErrorState error={results.error} retry={results.reload} /> :
            results.loading && !results.data ? <Loading shape="posters" rows={8} /> :
            !results.data?.items.length ? <Empty icon="search" title="Nothing found">Try fewer words, or the Japanese title.</Empty> :
            <div className="grid-anime">{results.data.items.map((a) => <AnimeCard key={a.anilist} a={a} />)}</div>}
        </section>
      ) : disc.error ? <ErrorState error={disc.error} retry={disc.reload} /> : !disc.data ? <Loading shape="posters" rows={8} /> : (
        <>
          <Section title="Trending now" s={disc.data.trending} render={(a) => <AnimeCard key={a.anilist} a={a} />} />
          <Section title="Airing this week" s={disc.data.airing}
            render={(a) => <AnimeCard key={`${a.anilist}-${a.airing_episode}`} a={a}
              sub={`Episode ${a.airing_episode} · ${until(a.airing_at ?? 0)}`} />} />
          <Section title={`${disc.data.season.name} ${disc.data.season.year}`} s={disc.data.season}
            render={(a) => <AnimeCard key={a.anilist} a={a} />} />
        </>
      )}
    </>
  );
}

/** Anime names a sequel; the catalog of films and shows knows the show as one. */
const showName = (t: string) => t.replace(/[\s:,-]+((the )?final season|season \d+|\d+(st|nd|rd|th) season|part \d+|cour \d+|s\d+)\b.*$/i, "").trim() || t;
export const animeAsk = (title: string, format: string | null, year: number | null): Ask =>
  format === "MOVIE" ? { t: title, y: year, k: "movie" } : { t: showName(title), y: showName(title) === title ? year : null, k: "series" };

function AnimeStage({ items }: { items?: Anime[] }) {
  const five = (items ?? []).slice(0, 5);
  // Always the same number of hooks: the places are fixed, the titles come when they come.
  const looks = [0, 1, 2, 3, 4].map((i) => useLook(five[i] ? animeAsk(five[i].title, five[i].format, five[i].year) : null)); // eslint-disable-line react-hooks/rules-of-hooks
  const acts: Act[] = five.map((a, i) => ({
    key: String(a.anilist), title: a.title, logo: looks[i]?.logo, backdrop: looks[i]?.backdrop_full ?? (looks[i] === undefined ? null : a.banner), poster: a.cover,
    trailers: looks[i]?.trailers, href: `#/anime/${a.anilist}`,
    facts: [a.score != null && <><Icon name="star" size={12} /> {(a.score / 10).toFixed(1)}</>, a.year, FORMAT[a.format ?? ""] ?? a.format, a.genres.slice(0, 2).join(", ")],
    synopsis: a.synopsis,
    actions: <>
      <a className="btn primary" href={`#/anime/${a.anilist}`}><Icon name="play" size={16} />Watch</a>
      <TrailerButton title={a.title} trailers={looks[i]?.trailers} />
      <ListButton what={animeListed(a.anilist, a.title)} />
    </>,
  }));
  return <Stage acts={acts} />;
}

const animeListed = (id: number, title: string): Listed => ({ body: { anime: { anilist: id } }, key: `anilist:${id}`, title });

function NoPlayback() {
  return <Notice tone="warn">Anime can't be played on this device right now.</Notice>;
}

function Section({ title, s, render }: { title: string; s: { items: Anime[]; error: string | null }; render: (a: Anime) => ReactNode }) {
  if (s.items.length) return <RailSection title={title} posters>{s.items.map(render)}</RailSection>;
  return (
    <section className="section">
      <div className="section-head"><h2>{title}</h2></div>
      {s.error ? <Notice tone="warn">This couldn't be loaded. Please try again later.</Notice> : <p className="muted">Nothing here right now.</p>}
    </section>
  );
}

// ------------------------------------------------------------------ Show page

export function AnimePage({ id, query }: { id: string | null; query: URLSearchParams }) {
  const valid = id !== null && /^\d+$/.test(id);
  const detail = useApi<AnimeDetail>(valid ? `/anime/${id}` : null);
  // The slow, external half: independent of the detail, so playback works even if it fails.
  const info = useApi<AnimeInfo>(valid ? `/anime/${id}/info` : null, { live: false });
  const status = useApi<AnimeStatus>("/anime/status");
  const canPlay = !!status.data?.available;
  // Sub/dub lives in the URL (replace, so Back leaves the page). Absent: the language the show was last
  // watched in, else anime-sh's default (detail.audio) - the same choice Continue watching resumes with.
  const asked = query.get("audio");
  const chosen: "sub" | "dub" | null = asked === "dub" || asked === "sub" ? asked
    : detail.data ? (detail.data.audio?.preferred ?? "sub") : detail.error ? "sub" : null;
  const audio: "sub" | "dub" = chosen ?? "sub";
  const setAudio = (a: "sub" | "dub") => go(`anime/${id}?audio=${a}`, { replace: true });
  // The source stays state: its ids are scoped to this server session, meaningless after a restart.
  const [source, setSource] = useState<string>("");
  // Not fetched until the language is known, so a dub show does not list sub sources first.
  const ready = valid && canPlay && chosen !== null;
  const sources = useApi<{ items: AnimeSource[]; providers?: AnimeProviderStatus[] }>(ready ? `/anime/${id}/sources?audio=${audio}` : null);
  const hasTracks = audio === "dub" && !!sources.data?.items.some((s) => s.provider === "anizone");
  const tracks = useApi<AudioTracks>(hasTracks ? `/anime/${id}/audio-tracks` : null);
  const problems = (sources.data?.providers ?? []).filter((p) => p.status !== "ok");
  const otherDubs = (tracks.data?.tracks ?? []).filter((t) => !/^(en|ja)/i.test(t.lang));
  const failed = problems.some((p) => p.status !== "no_match" && p.status !== "filtered");
  const episodes = useApi<AnimeEpisodes>(ready ? `/anime/${id}/episodes?audio=${audio}${source ? `&source=${source}` : ""}` : null);
  const { play, busy, failure } = usePlay(() => { detail.reload(); episodes.reload(); });
  const { push } = useToasts();
  useEffect(() => setSource(""), [audio]);
  const setDubLanguage = async (lang: string) => {
    try {
      await post(`/anime/${id}/audio-language`, { lang: lang || null });
      tracks.reload();
    } catch (e) {
      push({ kind: "error", title: "Could not save the language", body: said(e) });
    }
  };
  const tracker: Record<string, EpisodeState> = episodes.data?.tracker ?? detail.data?.tracker ?? {};
  const grid = useMemo(() => {
    const planned = episodes.data?.planned ?? detail.data?.episodes ?? null;
    const avail = new Set((episodes.data?.available ?? []).map((n) => `${n}`));
    const nums = new Set<number>(episodes.data?.available ?? []);
    for (let n = 1; planned && n <= planned; n++) nums.add(n);
    for (const k of Object.keys(tracker)) nums.add(Number(k));
    return [...nums].sort((a, b) => a - b).map((n) => ({ n, available: avail.size === 0 ? null : avail.has(`${n}`), state: tracker[`${n}`] }));
  }, [episodes.data, detail.data, tracker]);

  // The episode Play would start: find its stream while the page is read, so Play starts sooner.
  const soon = episodes.data ? (grid.filter((g) => g.state && !g.state.watched && g.state.resume_target > 0)
    .sort((x, y) => (y.state!.last_watched_at ?? 0) - (x.state!.last_watched_at ?? 0))[0]
    ?? grid.find((g) => !g.state?.watched && g.available !== false))?.n : undefined;
  const aniId = detail.data?.anilist;
  useEffect(() => {
    if (aniId == null || soon == null) return;
    const timer = window.setTimeout(() => void post("/anime/prepare",
      { anilist: aniId, episode: soon, audio, ...(source ? { source } : {}) }).catch(() => {}), 1200);
    return () => window.clearTimeout(timer);
  }, [aniId, soon, audio, source]);
  const known = detail.data;
  const look = useLook(known && !isTv() ? animeAsk(known.title, known.format, known.year) : null);
  if (!valid) return <ErrorState error={new Error("bad id")} />;
  if (detail.error) return <ErrorState error={detail.error} retry={detail.reload} />;
  if (!detail.data) return isTv() ? <Loading rows={6} /> : <TitleHero act={{ key: "wait", title: " " }} busy />;
  const a = detail.data;
  const i = info.data;
  const infoPending = info.loading && !i;
  const title = i?.titles.display || a.title;
  const poster = i?.poster ?? a.cover;
  const banner = i?.banner ?? a.banner ?? poster;
  const synopsis = i?.synopsis?.text ?? a.synopsis;
  const fmt = i ? i.format : a.format ? FORMAT[a.format] ?? a.format : null;
  const stat = i ? i.status : a.status ? STATUS[a.status] ?? a.status : null;
  const seasonYear = i ? [i.season, i.year].filter(Boolean).join(" ") : a.season && a.year ? `${a.season[0] + a.season.slice(1).toLowerCase()} ${a.year}` : "";
  const episodesN = i ? i.episodes : a.episodes;
  const durMin = i ? i.duration_min : a.duration_min;
  const dates = [...new Set([fuzzyDate(i?.start_date), fuzzyDate(i?.end_date)].filter(Boolean))];   // a film: one date
  const film = (i ? i.format_code : a.format) === "MOVIE" && (episodesN == null || episodesN <= 1);
  const nextEp = i ? i.next_episode : a.next_airing_episode != null && a.next_airing_at != null ? { episode: a.next_airing_episode, at: a.next_airing_at } : null;

  // The main action: resume the episode in progress, else the first not yet watched.
  const inProgress = grid.filter((g) => g.state && !g.state.watched && g.state.resume_target > 0)
    .sort((x, y) => (y.state!.last_watched_at ?? 0) - (x.state!.last_watched_at ?? 0))[0];
  const next = inProgress ?? grid.find((g) => !g.state?.watched && g.available !== false) ?? grid[0];
  const target = (n: number) => ({ anime: { anilist: a.anilist, episode: n, audio, ...(source ? { source } : {}) } });
  const label = (n: number) => `${a.title} · Episode ${n}`;

  const key = youtubeKey(i?.trailer?.url);
  // The anime's own trailer (its season's), then the show's.
  const trailers: Trailer[] = [...(key ? [{ key, name: "Trailer", type: "Trailer", thumb: i!.trailer!.thumbnail }] : []), ...(look?.trailers ?? [])];
  const score = i?.ratings.mal.value ?? (a.score != null ? a.score / 10 : null);
  const resuming = !!next?.state && !next.state.watched && next.state.resume_target > 0;
  return (
    <>
      <TitleHero busy={infoPending} act={{
        key: "anime", title, logo: look?.logo, backdrop: look?.backdrop_full ?? (look === undefined && !isTv() ? null : banner), poster, trailers, synopsis,
        facts: [score ? <><Icon name="star" size={12} /> {score.toFixed(1)}</> : null, seasonYear, fmt, i?.age_rating?.rating.split(" ")[0],
          episodesN != null && !film ? `${episodesN} episode${episodesN === 1 ? "" : "s"}` : durMin != null ? `${durMin} min` : null,
          stat === "Finished" ? null : stat],
        genres: (i?.genres ?? a.genres).slice(0, 3).join(", "),
        actions: next && <>
          <button className="btn primary" disabled={!!busy || !canPlay} onClick={() => play(target(next.n), label(next.n))}>
            <Icon name="play" size={16} />{film ? (resuming ? "Resume" : "Play") : `${resuming ? "Resume" : "Play"} episode ${next.n}`}
          </button>
          {resuming && (
            <button className="btn" disabled={!!busy || !canPlay} onClick={() => play(target(next.n), label(next.n), { fromStart: true })}>
              <Icon name="restart" size={16} />Start over</button>
          )}
          <TrailerButton title={title} trailers={trailers} />
          <ListButton what={animeListed(a.anilist, title)} />
        </>,
        extra: <>
          {resuming && next.state!.duration ? <div className="stage-progress"><Progress value={next.state!.resume_target / next.state!.duration} /><span>{remaining(next.state!.resume_target, next.state!.duration)}</span></div> : null}
          {nextEp && <div className="stage-note">Episode {nextEp.episode} airs {dateTime(nextEp.at)} ({until(nextEp.at)})</div>}
        </>,
      }} />

      <section className="section">
        <div className="section-head">
          <h2>Episodes</h2>
          <div className="toolbar">
            <div className="segmented" role="group" aria-label="Audio">
              <button aria-pressed={audio === "sub"} onClick={() => setAudio("sub")}>Sub</button>
              <button aria-pressed={audio === "dub"} onClick={() => setAudio("dub")}>Dub</button>
            </div>
            <label className="sr-only" htmlFor="src">Version</label>
            <select id="src" className="select" value={source} onChange={(e) => setSource(e.target.value)}
              disabled={sources.loading || !sources.data?.items.length}>
              <option value="">{sources.loading ? "Loading…" : sources.data?.items.length ? "Best version" : "Not available"}</option>
              {sources.data?.items.map((s) => (
                <option key={s.id} value={s.id}>{PROVIDER_NAME[s.provider] ?? s.provider} · {s.title}{s.episodes ? ` (${s.episodes} ep)` : ""}{s.season_ok === false ? " · other season" : ""}</option>
              ))}
            </select>
            {otherDubs.length > 0 && (
              <>
                <label className="sr-only" htmlFor="dub-language">Dub language</label>
                <select id="dub-language" className="select" value={tracks.data!.selected ?? ""}
                  onChange={(e) => setDubLanguage(e.target.value)}>
                  <option value="">English dub</option>
                  {otherDubs.map((t) => <option key={t.lang} value={t.lang}>{t.name}</option>)}
                </select>
              </>
            )}
          </div>
        </div>
        {failed && !sources.data?.items.length && (
          <div className="faint" role="status"><button className="btn ghost small" onClick={sources.reload}>Search again</button></div>
        )}
        <PlayFailure failure={failure} />
        {status.data && !status.data.available && <NoPlayback />}
        {episodes.error && <ErrorState error={episodes.error} retry={episodes.reload} />}
        {episodes.data?.error && <Notice tone="warn">Some episodes may not be listed. You can still try to play them.</Notice>}
        {!episodes.data && episodes.loading && <div className="faint">Loading episodes…</div>}
        {grid.length === 0 ? <Empty icon="tv" title="No episodes listed yet" /> : (
          <>
            <div className="episodes">
              {grid.map(({ n, available, state }) => {
                const watched = !!state?.watched;
                const partial = !!state && !watched && state.resume_target > 0;
                const cls = `ep ${watched ? "watched" : ""} ${next?.n === n ? "current" : ""} ${available === false ? "unavailable" : ""}`;
                const sub = watched ? (state!.completion_count > 1 ? `Watched ×${state!.completion_count}` : "Watched")
                  : partial ? `${clock(state!.resume_target)} of ${clock(state!.duration)}`
                  : available === false ? "Not available" : episodes.data ? "Not watched" : "";
                return (
                  <button key={n} className={cls} disabled={!!busy || !canPlay}
                    title={state?.last_watched_at ? `Last watched ${relative(state.last_watched_at)} · ${duration(state.viewing_seconds)} viewed` : undefined}
                    onClick={() => play(target(n), label(n))}>
                    <span className="ep-num">{n}</span>
                    <span className="ep-sub">{watched && <Icon name="check" size={12} />}{sub}</span>
                    {partial && state?.duration ? <Progress value={state.resume_target / state.duration} /> : null}
                  </button>
                );
              })}
            </div>
            <div className="ep-legend">
              <span><i className="lit" />Watched</span>
              <span><i className="ring" />Up next</span>
            </div>
          </>
        )}
      </section>

      {info.error && !i && (
        <div className="panel inline-error" role="alert">
          <span className="muted">Some details couldn't be loaded.</span>
          <button className="btn small" onClick={info.reload}><Icon name="refresh" size={14} />Try again</button>
        </div>
      )}
      {infoPending && <div className="faint film-hint" role="status"><Icon name="loader" size={14} className="spin" /> Loading details…</div>}
      {i ? <InfoSections i={i} dates={dates} source={i.source} /> : infoPending && <InfoSkeleton />}

      {!i && a.relations.length > 0 && (
        <section className="section">
          <h2>Related</h2>
          <div className="rail anime">{a.relations.map((r) => <AnimeCard key={`${r.relation}-${r.anilist}`} a={r}
            sub={`${(r.relation ?? "").replace(/_/g, " ").toLowerCase()}${r.year ? ` · ${r.year}` : ""}`} />)}</div>
        </section>
      )}
    </>
  );
}

// ------------------------------------------------------------------ info sections

const num = (n: number | null | undefined) => (n == null ? "" : n.toLocaleString());

function ext(url: string, children: ReactNode, label?: string) {
  return <a href={url} target="_blank" rel="noopener noreferrer" aria-label={label}>{children}</a>;
}

/** "YYYY-MM-DD" -> full date, "YYYY-MM" -> "Apr 2013", "YYYY" -> "2013". */
function fuzzyDate(v: string | null | undefined): string | null {
  const m = v ? /^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$/.exec(v) : null;
  if (!m) return v || null;
  if (m[3]) return new Date(`${v}T00:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  if (m[2]) return new Date(`${v}-01T00:00:00`).toLocaleDateString(undefined, { month: "short", year: "numeric" });
  return m[1];
}

function Avatar({ name, src, round }: { name: string; src: string | null; round?: boolean }) {
  const [bad, setBad] = useState(false);
  const initials = name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "?";
  return (
    <span className={`avatar ${round ? "round" : ""}`}>
      {src && !bad ? <img src={src} alt={name} loading="lazy" decoding="async" onError={() => setBad(true)} /> : <span aria-hidden="true">{initials}</span>}
    </span>
  );
}

function InfoSkeleton() {
  return (
    <section className="section" aria-hidden="true">
      <div className="skeleton" style={{ height: 24, width: 140 }} />
      <div className="rating-grid">{Array.from({ length: 3 }, (_, k) => <div key={k} className="skeleton" style={{ height: 150 }} />)}</div>
      <div className="cast-grid">{Array.from({ length: 6 }, (_, k) => <div key={k} className="skeleton" style={{ height: 110 }} />)}</div>
      <div className="rail posters">{Array.from({ length: 6 }, (_, k) => <div key={k} className="skeleton poster" style={{ aspectRatio: "2 / 3" }} />)}</div>
    </section>
  );
}

function AnimeMetric({ r, unit }: { r: AnimeRating; unit: string }) {
  const ok = r.status === "ok" && r.value != null;
  const v = !ok ? null : r.scale === 100 ? `${Math.round(r.value!)}%` : r.display ?? r.value!.toFixed(2);
  const mal = r.label === "MyAnimeList";
  return (
    <div className="rating-metric">
      {v != null ? (
        <>
          <div className="rating-value">{v}</div>
          <div className="rating-unit">{unit}</div>
        </>
      ) : (
        <>
          <div className="rating-value off">Unavailable</div>

        </>
      )}
      {v != null && (
        <div className="rating-facts">
          {r.rank != null && <span>#{num(r.rank)} highest rated</span>}
          {r.popularity_rank != null && <span>#{num(r.popularity_rank)} most popular</span>}
          {r.votes != null && <span>{mal ? `scored by ${num(r.votes)}` : `${num(r.votes)} ratings`}</span>}
          {r.members != null && <span>{num(r.members)} members</span>}
          {r.favourites != null && <span>{num(r.favourites)} favourites</span>}
        </div>
      )}
      {v != null && r.rankings.length > 0 && (
        <div className="film-chips">{r.rankings.slice(0, 4).map((k) => <span key={k.type + k.text} className="chip outline">{k.text}</span>)}</div>
      )}
      {r.url && ext(r.url, <>{v != null ? "View" : "Check"} on {r.label} <Icon name="arrow" size={12} /></>, `${r.label} page for this anime`)}
    </div>
  );
}

function Histogram({ dist }: { dist: { score: number; amount: number }[] }) {
  const max = Math.max(1, ...dist.map((d) => d.amount));
  return (
    <div className="histo" role="img" aria-label={`Score distribution: ${dist.map((d) => `${d.score}: ${num(d.amount)}`).join(", ")}`}>
      {dist.map((d) => (
        <span key={d.score} className="histo-col" title={`${d.score}: ${num(d.amount)} ratings`}>
          <i style={{ height: `${Math.max(3, (d.amount / max) * 100)}%` }} /><em>{d.score / 10}</em>
        </span>
      ))}
    </div>
  );
}

function RelCard({ r, sub }: { r: AnimeRelItem; sub?: string }) {
  const meta = sub ?? [r.relation, r.format, r.year].filter(Boolean).join(" · ");
  const body = (
    <>
      <Art title={r.title} shape="poster" image={r.poster} showTitle>
        {r.in_library && <span className="art-badge seen" title="In your library"><Icon name="check" size={12} /></span>}
      </Art>
      <div className="card-body">
        <div className="card-title ellipsis">{r.title}</div>
        {meta && <div className="faint ellipsis">{meta}</div>}
      </div>
    </>
  );
  if (r.anilist != null) return <a className="card" href={`#/anime/${r.anilist}`} title={r.title}>{body}</a>;
  if (r.url) return <a className="card" href={r.url} target="_blank" rel="noopener noreferrer" title={`${r.title} (opens in a new tab)`}>{body}</a>;
  return <div className="card" title={r.title}>{body}</div>;
}

function OrderStep({ r, after }: { r: AnimeRelItem; after?: boolean }) {
  return (
    <>
      {!after && <span className="order-arrow" aria-hidden="true">→</span>}
      <a className="order-step" href={r.anilist != null ? `#/anime/${r.anilist}` : r.url ?? undefined} title={r.title}>
        <Art title={r.title} shape="poster" image={r.poster} showTitle={false} />
        <div className="card-body">
          <div className="faint">{r.relation}</div>
          <div className="card-title ellipsis">{r.title}</div>
          <div className="faint">{[r.format, r.year].filter(Boolean).join(" · ")}</div>
        </div>
      </a>
      {after && <span className="order-arrow" aria-hidden="true">→</span>}
    </>
  );
}

function InfoSections({ i, dates, source }: { i: AnimeInfo; dates: (string | null)[]; source: string | null }) {
  const { ratings: r, relations: rel } = i;
  const title = i.titles.display;
  const prev = rel.order.filter((o) => o.relation === "Prequel");
  const nextUp = rel.order.filter((o) => o.relation !== "Prequel");
  const chars = i.characters.slice(0, 12);
  const mal = i.providers.find((p) => p.name.toLowerCase().includes("myanimelist"));
  const kitsu = i.providers.find((p) => p.name.toLowerCase().includes("kitsu"));
  const catalogues = [["AniList", i.links.anilist], ["MyAnimeList", i.links.mal], ["Kitsu", i.links.kitsu]].filter(([, u]) => !!u) as [string, string][];
  const stream = i.links.streaming;
  return (
    <>
      <section className="section">
        <h2>Ratings</h2>
        <div className="rating-grid">
          <article className="rating-card" aria-label="AniList rating">
            <h3>AniList</h3>
            <AnimeMetric r={r.anilist} unit="average score" />
            {r.anilist.distribution && r.anilist.distribution.length > 0 && <Histogram dist={r.anilist.distribution} />}
          </article>
          <article className="rating-card" aria-label="MyAnimeList rating">
            <h3>MyAnimeList</h3>
            <AnimeMetric r={r.mal} unit="out of 10" />
          </article>
          <article className="rating-card" aria-label="Kitsu rating">
            <h3>Kitsu</h3>
            <AnimeMetric r={r.kitsu} unit="average rating" />
          </article>
        </div>
        <div className="faint rating-small">Scores as shown on each site.</div>
      </section>

      {rel.order.length > 0 && (
        <section className="section">
          <h2>Watch order</h2>
          <div className="order-strip">
            {prev.map((o) => <OrderStep key={`p${o.anilist}`} r={o} after />)}
            <div className="order-step here" aria-current="true">
              <div className="order-here">This {i.format_code === "MOVIE" ? "film" : "title"}</div>
              <div className="card-title">{title}</div>
            </div>
            {nextUp.map((o) => <OrderStep key={`s${o.anilist}`} r={o} />)}
          </div>
        </section>
      )}

      {chars.length > 0 && (
        <section className="section">
          <h2>Characters &amp; voice cast</h2>
          <div className="char-grid">
            {chars.map((c) => (
              <div key={c.id} className="char-row">
                <div className="char-side">
                  <Avatar name={c.name} src={c.image} round />
                  <div><b>{c.name}</b>{c.role && <div className="faint">{c.role}</div>}</div>
                </div>
                {c.japanese ? (
                  <div className="char-side right">
                    <div><b>{c.japanese.name ?? c.japanese.native}</b>
                      {c.japanese.native && c.japanese.name && <div className="faint">{c.japanese.native}</div>}
                      {c.english?.name && <div className="faint">English: {c.english.name}</div>}</div>
                    <Avatar name={c.japanese.name ?? c.japanese.native ?? "?"} src={c.japanese.image} round />
                  </div>
                ) : c.english?.name ? <div className="faint char-side right">English: {c.english.name}</div> : null}
              </div>
            ))}
          </div>
        </section>
      )}

      {(i.staff.length > 0 || i.studios.animation.length > 0 || i.studios.producers.length > 0) && (
        <section className="section">
          <h2>Staff &amp; studios</h2>
          <div className="muted">{[dates.length ? `Aired ${dates.join(" – ")}` : null, source ? (source === "Original" ? "Original story" : `${source} adaptation`) : null,
            i.titles.native !== title ? i.titles.native : null, i.titles.romaji !== title ? i.titles.romaji : null].filter(Boolean).join(" · ")}</div>
          {i.staff.length > 0 && (
            <div className="staff-grid">
              {i.staff.map((p) => (
                <div key={p.id} className="staff-card">
                  <Avatar name={p.name} src={p.image} round />
                  <div><b>{p.name}</b><div className="faint">{p.roles.join(" · ")}</div></div>
                </div>
              ))}
            </div>
          )}
          {i.studios.animation.length > 0 && <div className="muted">Animation studio: <b>{i.studios.animation.join(", ")}</b></div>}
          {i.studios.producers.length > 0 && <div className="muted">Producers: {i.studios.producers.join(", ")}</div>}
        </section>
      )}

      {(stream.length > 0 || i.links.official) && (
        <div className="anime-watch">
          {(stream.length > 0 || i.links.official) && (
            <section className="section">
              <h2>Where to watch</h2>
              <div className="film-chips">
                {stream.map((s) => (
                  <a key={s.url} className="chip outline" href={s.url} target="_blank" rel="noopener noreferrer">
                    {s.site}{s.language && <span className="faint"> {s.language}</span>}
                  </a>
                ))}
                {i.links.official && <a className="chip outline" href={i.links.official} target="_blank" rel="noopener noreferrer">Official site</a>}
              </div>
            </section>
          )}
        </div>
      )}

      {(i.genres.length > 0 || i.tags.items.length > 0) && (
        <section className="section">
          <h2>Genres &amp; tags</h2>
          <div className="film-chips">
            {i.genres.map((g) => <span key={g} className="chip">{g}</span>)}
            {i.tags.items.map((t) => <span key={t} className="chip outline">{t}</span>)}
            {i.tags.hidden_spoilers > 0 && <span className="faint">+{i.tags.hidden_spoilers} spoiler tags hidden</span>}
          </div>
        </section>
      )}

      {rel.groups.filter((g) => g.kind !== "order" && g.items.length > 0).map((g) => (
        <RailSection key={g.kind + g.title} title={g.title} posters>{g.items.map((x, k) => <RelCard key={`${x.anilist}-${k}`} r={x} />)}</RailSection>
      ))}
      {rel.source.length > 0 && (
        <RailSection title="Source material" posters>{rel.source.map((x) => <RelCard key={x.id} r={x} />)}</RailSection>
      )}
      {rel.recommendations.length > 0 && (
        <RailSection title="You might also like" posters>
          {rel.recommendations.map((x, k) => <RelCard key={`${x.anilist}-${k}`} r={x} sub={`${num(x.votes)} votes`} />)}
        </RailSection>
      )}
      {rel.studio && rel.studio.items.length > 0 && (
        <RailSection title={`More from ${rel.studio.name}`} posters>
          {rel.studio.items.map((x, k) => <RelCard key={`${x.anilist}-${k}`} r={x} />)}
        </RailSection>
      )}

      <footer className="film-footer">
        <div className="faint film-attrib">
          <p>Anime data: AniList (anilist.co)</p>
          {(kitsu?.status === "ok" || kitsu?.status === "stale") && <p>Kitsu ratings and age ratings: Kitsu (kitsu.app)</p>}
          {(mal?.status === "ok" || mal?.status === "stale") && <p>MyAnimeList data via the official MyAnimeList API</p>}
        </div>
        {catalogues.length > 0 && <div className="film-links">{catalogues.map(([n, u]) => <span key={n}>{ext(u, n, `${n} page for this anime`)}</span>)}</div>}
      </footer>
    </>
  );
}
