import { said } from "../wording";
import { useMemo, useState, type FormEvent } from "react";
import { post, type Home, type Video, type Item, type UpNextItem, type Session, type WatchlistEntry } from "../api";
import { Art } from "../components/Art";
import { Empty, EpisodeChip, ErrorState, Loading, OriginChip, Progress, RailSection } from "../components/Bits";
import { Icon } from "../components/Icon";
import { askOf, ContinueCard, ItemRow, MarkCompleted, PlayButtons, PosterCard, RemoveFromHistory, UpNextCard } from "../components/Media";
import { clock, dateTime, displayTitle, duration, episodeTag, shortTag, findHref, itemHref, relative, remaining, showHref, titleHref } from "../format";
import { useApi, usePlay, useToasts } from "../hooks";
import { isTv } from "../tv/tv";
import { CardSkeletons, CatalogCard, catalogHref, usesPosters } from "../components/Cards";
import { useLook } from "../components/Look";
import { listChanged } from "../components/MyList";
import { Stage, TrailerButton, type Act } from "../components/Stage";
import { spotlightAct, useSpotlight } from "./Browse";
import type { CatalogHome } from "./Discover";
import { unique, VideoCard } from "./Video";

function count(n: number) {
  return n >= 10000 ? `${(n / 1000).toFixed(1)}K` : n.toLocaleString();
}

// ------------------------------------------------------------------ Home

export function HomePage() {
  const { data, error, loading, reload } = useApi<Home>("/home");
  if (error) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <HomeSkeleton />;
  if (!data) return null;
  return isTv() ? <TvHome data={data} reload={reload} /> : <FrontPage data={data} reload={reload} />;
}

/** Home on the desktop and the phone: what you were watching, then what everyone is. */
function FrontPage({ data, reload }: { data: Home; reload: () => void }) {
  const lead = data.continue[0] as Item | undefined;
  const look = useLook(lead ? askOf(lead) : null);
  const spot = useSpotlight();
  const { play, busy } = usePlay(reload);
  const acts: Act[] = (spot.data?.items ?? []).slice(0, 5).map(spotlightAct);
  if (lead) {
    const title = displayTitle(lead);
    const find = lead.play.web ? null : findHref(lead);
    acts.unshift({
      key: "resume", title, logo: look?.logo, backdrop: look?.backdrop_full ?? (look === undefined ? null : lead.backdrop ?? lead.frame), poster: lead.artwork,
      trailers: look?.trailers, href: showHref(lead), eyebrow: "Continue watching",
      facts: [shortTag(lead), remaining(lead.resume_target, lead.duration)],
      actions: <>
        {lead.play.web ? <button className="btn primary" disabled={!!busy} onClick={() => play({ media: { media_id: lead.id } }, lead.label)}><Icon name="play" size={16} />Resume</button>
          : find ? <a className="btn primary" href={find}><Icon name="play" size={16} />Find it</a> : null}
        <TrailerButton title={title} trailers={look?.trailers} />
        <a className="btn" href={showHref(lead)}><Icon name="info" size={17} />More info</a>
      </>,
      extra: <div className="stage-progress"><Progress value={lead.progress} /></div>,
    });
  }
  // The row lists every title, the banner's too: the banner moves on to other titles and scrolls away.
  return (
    <>
      {acts.length || spot.loading ? <Stage acts={acts} /> : (
        <div className="page-head"><div><h1>{data.totals.sessions ? "You're all caught up" : "Find something to watch"}</h1>
          <p>Whatever you watch is kept here, ready to continue where you left off.</p></div></div>
      )}
      {data.continue.length > 0 && (
        <RailSection title="Continue watching" link={<a href="#/continue">See all</a>}>
          {data.continue.map((i) => <ContinueCard key={i.group} item={i} onDone={reload} />)}
        </RailSection>
      )}
      {(data.up_next?.length ?? 0) > 0 && (
        <RailSection title="Next episodes">{data.up_next!.map((i) => <UpNextCard key={i.group} item={i} onDone={reload} />)}</RailSection>
      )}
      {data.watchlist.length > 0 && (
        <RailSection title="My List" posters link={<a href="#/watchlist">See all</a>}>
          {data.watchlist.slice(0, 18).map((w) => <WatchlistCard key={w.id} w={w} />)}
        </RailSection>
      )}
      <CatalogRails data={data} />
      {data.recent.length > 0 && (
        <RailSection title="Recently watched" posters link={<a href="#/history">History</a>}>
          {data.recent.map((i) => <PosterCard key={i.group} item={i} />)}
        </RailSection>
      )}
    </>
  );
}

/** The lists picked in Settings (TMDB, Trakt or the sources' own front page). */
function CatalogRails({ data }: { data: Home }) {
  const pref = (() => { try { return localStorage.getItem("wt.discover.src"); } catch { return null; } })();
  const home = useApi<CatalogHome>(pref === "moviebox" ? null : `/catalog${pref ? `?source=${pref}` : ""}`, { cache: true, live: false });
  const seen = useMemo(() => new Set([...data.continue, ...data.recent].flatMap((i) => i.show?.video ? [`${i.show.video.provider}|${i.show.video.subject}`] : [])), [data]);
  if (pref === "moviebox" || home.error || (home.data && !home.data.rows.length)) return <CatalogRail exclude={seen} />;
  if (!home.data) return <div className={`rail ${usesPosters() ? "posters" : ""}`} aria-busy="true" aria-label="Loading"><CardSkeletons n={6} /></div>;
  return <>{home.data.rows.map((r) => <RailSection key={r.id} title={r.title} posters={usesPosters()}>{r.items.map((c) => <CatalogCard key={c.id} c={c} />)}</RailSection>)}</>;
}

function TvHome({ data, reload }: { data: Home; reload: () => void }) {
  const [lead, ...rest] = data.continue;
  const fresh = data.totals.sessions === 0;
  const seen = new Set([...data.continue, ...data.recent].flatMap((i) => i.show?.video ? [`${i.show.video.provider}|${i.show.video.subject}`] : []));
  return (
    <>
      {lead ? <Hero item={lead} onDone={reload} /> : (
        <section className="hero">
          <Art title={fresh ? "Welcome" : "All caught up"} shape="backdrop" showTitle={false} />
          <div className="hero-body">
            <div className="hero-eyebrow">{fresh ? "Welcome" : "Nothing in progress"}</div>
            <h1 className="hero-title">{fresh ? "Find something to watch" : "You're all caught up"}</h1>
            <p className="muted">{fresh
              ? "Whatever you watch is kept here, ready to continue where you left off."
              : "Find something new to watch."}</p>
            <div className="hero-actions">
              <a className="btn primary" href="#/discover"><Icon name="play" size={16} />Browse movies &amp; series</a>
              {!fresh && <a className="btn" href="#/history"><Icon name="history" size={16} />History</a>}
            </div>
          </div>
        </section>
      )}

      {rest.length > 0 && (
        <RailSection title="Continue watching" link={<a href="#/continue">See all</a>}>
          {rest.map((i) => <ContinueCard key={i.group} item={i} onDone={reload} />)}
        </RailSection>
      )}

      {(data.up_next?.length ?? 0) > 0 && (
        <RailSection title="Up next">
          {data.up_next!.map((i) => <UpNextCard key={i.group} item={i} onDone={reload} />)}
        </RailSection>
      )}

      <CatalogRail exclude={seen} />

      {data.recent.length > 0 && (
        <RailSection title="Recently watched" posters link={<a href="#/history">History</a>}>
          {data.recent.map((i) => <PosterCard key={i.group} item={i} />)}
        </RailSection>
      )}

      {data.watchlist.length === 0 ? (
        <section className="section">
          <div className="section-head"><h2>Watchlist</h2><a href="#/watchlist">Manage</a></div>
          <div className="panel"><Empty icon="bookmark" title="Nothing on your watchlist">
            Add titles from their page to watch them later.</Empty></div>
        </section>
      ) : (
        <RailSection title="Watchlist" posters link={<a href="#/watchlist">Manage</a>}>
          {data.watchlist.slice(0, 18).map((w) => <WatchlistCard key={w.id} w={w} />)}
        </RailSection>
      )}

      <section className="section">
        <div className="section-head"><h2>This week</h2><a href="#/stats">Statistics</a></div>
        <div className="tiles">
          <Tile label="Viewing time" value={duration(data.week.viewing_seconds)}
            sub={`${duration(data.totals.viewing_seconds)} in total`} />
          <Tile label="Sessions" value={count(data.week.sessions)} sub={`${count(data.totals.sessions)} in total`} />
          <Tile label="Completed" value={count(data.week.completions)} sub={`${count(data.totals.completions)} in total`} />
          <Tile label="Titles watched" value={count(data.week.distinct_titles)}
            sub={`${count(data.totals.distinct_titles)} in total`} />
        </div>
      </section>
    </>
  );
}

function HomeSkeleton() {
  return (
    <div aria-busy="true" aria-label="Loading" style={{ display: "contents" }}>
      {isTv() ? <div className="skeleton" style={{ height: 300, borderRadius: "var(--radius-xl)" }} /> : <Stage acts={[]} />}
      <div className="rail"><SkeletonCards n={4} /></div>
      <div className="rail posters"><SkeletonCards n={8} poster /></div>
    </div>
  );
}

function SkeletonCards({ n, poster }: { n: number; poster?: boolean }) {
  return <>{Array.from({ length: n }, (_, i) => (
    <div key={i} className="card">
      <div className={`skeleton ${poster ? "poster" : "backdrop"}`} /><div className="skeleton line" />
    </div>
  ))}</>;
}

/** What's trending (TMDB, when connected; else MovieBox's front page), fetched on its own so it never holds up
 * the rest of Home. */
function CatalogRail({ exclude }: { exclude: Set<string> }) {
  // the list picked on Discover (TMDB / Trakt / MovieBox), else the preferred connected catalog
  const pref = (() => { try { return localStorage.getItem("wt.discover.src"); } catch { return null; } })();
  const tmdb = useApi<CatalogHome>(pref === "moviebox" ? null : `/catalog${pref ? `?source=${pref}` : ""}`, { cache: true });
  const status = useApi<{ available: boolean }>(pref === "moviebox" || tmdb.data && !tmdb.data.configured || tmdb.error ? "/video/status" : null);
  const ok = !!status.data?.available;
  const home = useApi<{ items: Video[] }>(ok ? "/video/home?page=1" : null);
  const first = tmdb.data?.rows[0];
  if (first?.items.length) {
    return <RailSection title={first.title} posters link={<a href="#/discover">Discover</a>}>
      {first.items.map((c) => <CatalogCard key={c.id} c={c} />)}</RailSection>;
  }
  if (tmdb.loading && !tmdb.data) return null;
  if (!ok) return null;
  const items = home.data ? unique(home.data.items).filter((v) => !exclude.has(`${v.provider}|${v.subject}`)).slice(0, 18) : [];
  const link = <a href="#/discover">Browse</a>;
  if (items.length) return <RailSection title="New and popular" posters link={link}>{items.map((v) => <VideoCard key={`${v.provider}|${v.subject}`} v={v} />)}</RailSection>;
  return (
    <section className="section">
      <div className="section-head"><h2>New and popular</h2>{link}</div>
      {home.error ? (
        <div className="panel inline-error" role="alert">
          <span className="muted">This couldn't be loaded.</span>
          <button className="btn small" onClick={home.reload}><Icon name="refresh" size={14} />Try again</button>
        </div>
      ) : home.data ? <div className="panel inline-error"><span className="muted">You have seen everything here.</span></div>
        : <div className="rail posters" aria-busy="true" aria-label="Loading"><SkeletonCards n={8} poster /></div>}
    </section>
  );
}

function wlHref(w: WatchlistEntry): string | null {
  if (w.item) return showHref(w.item);
  if (w.open && "find" in w.open) return catalogHref({ title: w.open.find.title, type: w.open.find.kind, year: w.open.find.year });
  return w.open && "anime" in w.open ? `#/anime/${w.open.anime}`
    : w.open && "video" in w.open ? titleHref(w.open.video.provider, w.open.video.subject) : null;
}

function WatchlistCard({ w, onRemove }: { w: WatchlistEntry; onRemove?: () => void }) {
  const href = wlHref(w);
  const done = w.watched || w.item?.status === "watched";
  const partial = !done && (w.item?.progress ?? 0) > 0;
  const body = (
    <>
      <Art title={w.label} shape="poster" showTitle={!w.artwork && !w.item?.artwork} image={w.artwork ?? w.item?.artwork} fallback={w.item?.frame}>
        {done && <span className="art-badge seen" title="Watched"><Icon name="check" size={12} /></span>}
        {partial && <div className="overlay-progress"><Progress value={w.item!.progress} /></div>}
      </Art>
      <div className="card-body">
        <div className="card-title ellipsis">{w.label}</div>
        <div className="faint ellipsis">{[w.kind === "anime" ? "Anime" : w.kind === "series" ? "Series" : w.kind === "movie" ? "Movie" : null, w.year, w.note].filter(Boolean).join(" · ")}</div>
      </div>
    </>
  );
  return (
    <article className="card listed" title={w.label}>
      {href ? <a className="card-link" href={href}>{body}</a> : body}
      {onRemove && <button className="round small quick" aria-label={`Remove ${w.label} from My List`} title="Remove from My List" onClick={onRemove}><Icon name="x" size={14} /></button>}
    </article>
  );
}

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="tile">
      <span className="tile-label">{label}</span>
      <span className="tile-value">{value}</span>
      {sub && <span className="tile-sub">{sub}</span>}
    </div>
  );
}

function Hero({ item, onDone }: { item: Item; onDone: () => void }) {
  const left = remaining(item.resume_target, item.duration);
  const title = displayTitle(item);
  return (
    <section className="anime-hero home-hero">
      <div className="hero-backdrop">
        <Art title={title} shape="banner" showTitle={false} priority image={item.backdrop ?? item.artwork} fallback={item.frame} />
      </div>
      <div className="anime-hero-body">
        <Art title={title} shape="poster" showTitle={false} image={item.artwork} fallback={item.frame} />
        <div className="anime-meta">
          <div className="hero-eyebrow">Continue watching</div>
          <a href={showHref(item)} title={[title, episodeTag(item)].filter(Boolean).join(" · ")}><h1 className="hero-title">{title}</h1></a>
          <div className="hero-facts">
            <EpisodeChip item={item} />
            <OriginChip origin={item.origin} provider={item.provider} />
            <span>{clock(item.resume_target)} of {clock(item.duration)}</span>
            {left && <span>{left}</span>}
            <span>{relative(item.last_watched_at)}</span>
          </div>
          <Progress value={item.progress} thick />
          <div className="hero-actions">
            <PlayButtons item={item} onDone={onDone} />
            <MarkCompleted item={item} onDone={onDone} label />
            <a className="btn ghost" href={itemHref(item)}>Details</a>
          </div>
        </div>
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ Continue watching

export function ContinuePage() {
  const { data, error, loading, reload } = useApi<{ items: Item[]; up_next?: UpNextItem[] }>("/continue");
  const next = data?.up_next ?? [];
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Continue watching</h1>
          <p>Pick up where you left off.</p>
        </div>
      </div>
      {error ? <ErrorState error={error} retry={reload} /> : loading && !data ? <Loading shape="cards" rows={6} /> :
        data && data.items.length === 0 && next.length === 0 ? <Empty icon="play" title="Nothing to continue">Titles you start appear here.</Empty> :
        <>
          {(data?.items.length ?? 0) > 0 && <div className="grid-cards compact">{data?.items.map((i) => <ContinueCard key={i.group} item={i} onDone={reload} />)}</div>}
          {next.length > 0 && (
            <section className="section">
              <div className="section-head"><h2>Up next</h2></div>
              <div className="grid-cards compact">{next.map((i) => <UpNextCard key={i.group} item={i} onDone={reload} />)}</div>
            </section>
          )}
        </>}
    </>
  );
}

// ------------------------------------------------------------------ History

const TYPES: [string, string][] = [["", "All"], ["anime", "Anime"], ["movie", "Movies"], ["series", "Series"], ["video", "Videos"]];

export function HistoryPage() {
  const [view, setView] = useState<"titles" | "sessions">("titles");
  const [type, setType] = useState("");
  const [incomplete, setIncomplete] = useState(false);
  const [completed, setCompleted] = useState(false);
  const qs = `?limit=200${type ? `&type=${type}` : ""}${incomplete ? "&incomplete=1" : ""}${completed ? "&status=completed" : ""}`;
  const titles = useApi<{ items: Item[] }>(view === "titles" ? `/history${qs}` : null);
  const sessions = useApi<{ items: Session[] }>(view === "sessions" ? `/sessions?limit=200${type ? `&type=${type}` : ""}` : null);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>History</h1>
          <p>Everything you have watched.</p>
        </div>
      </div>
      <div className="toolbar">
        <div className="segmented" role="group" aria-label="View">
          <button aria-pressed={view === "titles"} onClick={() => setView("titles")}>Titles</button>
          <button aria-pressed={view === "sessions"} onClick={() => setView("sessions")}>Sessions</button>
        </div>
        <div className="segmented" role="group" aria-label="Type">
          {TYPES.map(([v, l]) => <button key={v} aria-pressed={type === v} onClick={() => setType(v)}>{l}</button>)}
        </div>
        {view === "titles" && (
          <>
            <label className="toggle"><input type="checkbox" checked={incomplete}
              onChange={(e) => { setIncomplete(e.target.checked); if (e.target.checked) setCompleted(false); }} />In progress</label>
            <label className="toggle"><input type="checkbox" checked={completed}
              onChange={(e) => { setCompleted(e.target.checked); if (e.target.checked) setIncomplete(false); }} />Completed</label>
          </>
        )}
      </div>
      {view === "titles" ? <TitleList state={titles} /> : <SessionList state={sessions} />}
    </>
  );
}

function TitleList({ state }: { state: ReturnType<typeof useApi<{ items: Item[] }>> }) {
  const { data, error, loading, reload } = state;
  if (error) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <Loading rows={8} />;
  if (!data?.items.length) return <Empty icon="history" title="No history yet">Titles you watch appear here.</Empty>;
  return (
    <div className="panel list">
      <div className="row list-head"><span /><span>Title</span><span>Progress</span><span className="col-optional">Watch time</span><span className="col-optional">Last watched</span><span /></div>
      {data.items.map((i) => <ItemRow key={i.group} item={i} onDone={reload}
        extra={<><PlayButtons item={i} onDone={reload} compact /><RemoveFromHistory item={i} onDone={reload} compact /></>} />)}
    </div>
  );
}

function SessionList({ state }: { state: ReturnType<typeof useApi<{ items: Session[] }>> }) {
  const { data, error, loading, reload } = state;
  if (error) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <Loading rows={8} />;
  if (!data?.items.length) return <Empty icon="history" title="No sessions yet" />;
  return <SessionsTable sessions={data.items} showTitle />;
}

export function SessionsTable({ sessions, showTitle }: { sessions: Session[]; showTitle?: boolean }) {
  return (
    <div className="panel" style={{ overflowX: "auto" }}>
      <table className="table">
        <thead><tr>
          <th>Started</th>{showTitle && <th>Title</th>}<th>Watched</th>
          <th className="num">Watch time</th><th />
        </tr></thead>
        <tbody>
          {sessions.map((s) => (
            <tr key={s.id}>
              <td className="nowrap">{dateTime(s.started_at)}</td>
              {showTitle && <td>{s.media_id ? <a href={`#/media/${s.media_id}`}>{s.label}</a> : <span className="faint">{s.label ?? "Unknown title"}</span>}</td>}
              <td className="nowrap mono">{clock(s.start_position)} → {clock(s.last_position)}</td>
              <td className="num">{duration(s.viewing_seconds)}</td>
              <td className="nowrap">
                {s.state === "active" && <span className="chip accent">Playing</span>}
                {s.completed && <span className="chip good"><Icon name="check" size={12} />Completed</span>}
                {s.rewatch && <span className="chip">Rewatch</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------ Watchlist

const LISTS: [string, string][] = [["", "All"], ["movie", "Movies"], ["series", "Series"], ["anime", "Anime"]];

export function WatchlistPage() {
  const { data, error, loading, reload } = useApi<{ items: WatchlistEntry[] }>("/watchlist");
  const [kind, setKind] = useState("");
  const { push } = useToasts();
  const changed = () => { reload(); listChanged(); };
  const remove = async (w: WatchlistEntry) => {
    try {
      await post(`/watchlist/${w.id}/remove`, {});
      push({ kind: "success", title: "Removed from My List", body: w.label }, 3000);
    } catch (x) { push({ kind: "error", title: "Couldn't remove it", body: said(x) }); }
    changed();
  };
  const all = [...(data?.items ?? [])].reverse();                    // the newest first
  const items = kind ? all.filter((w) => w.kind === kind || (w.kind == null && w.item && (kind === "anime" ? w.item.category === "anime" : w.item.category !== "anime" && w.item.kind === (kind === "movie" ? "movie" : "episode")))) : all;
  return (
    <>
      <div className="page-head">
        <h1>My List</h1>
        {all.length > 0 && !isTv() && (
          <div className="segmented" role="group" aria-label="Type">{LISTS.map(([v, l]) => <button key={v} aria-pressed={kind === v} onClick={() => setKind(v)}>{l}</button>)}</div>
        )}
      </div>
      {isTv() && <AddByName onAdded={changed} />}
      {error ? <ErrorState error={error} retry={reload} /> : loading && !data ? <Loading shape="posters" rows={6} /> :
        !all.length ? <Empty icon="bookmark" title="Your list is empty" action={<a className="btn" href="#/movies">Browse movies</a>}>Press + on any title to keep it here.</Empty> :
        isTv() ? <div className="panel list">{items.map((w) => <WatchlistRow key={w.id} w={w} onChange={changed} />)}</div> :
        <div className="grid-anime">{items.map((w) => <WatchlistCard key={w.id} w={w} onRemove={() => void remove(w)} />)}</div>}
      {!isTv() && <details className="fold"><summary>Add by name</summary><AddByName onAdded={changed} /></details>}
    </>
  );
}

function AddByName({ onAdded }: { onAdded: () => void }) {
  const [title, setTitle] = useState("");
  const [note, setNote] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const { push } = useToasts();
  const add = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    try {
      await post("/watchlist", { title, note: note || null });
      push({ kind: "success", title: "Added to My List", body: title }, 3000);
      setTitle(""); setNote("");
      onAdded();
    } catch (x) { setErr(said(x)); }
  };
  return (
    <form className="panel add-form" onSubmit={add}>
      <div className="field" style={{ flex: "2 1 260px" }}>
        <label htmlFor="wl-title">Title</label>
        <input id="wl-title" className="input" value={title} maxLength={300} placeholder="e.g. Perfect Blue" onChange={(e) => setTitle(e.target.value)} required />
      </div>
      <div className="field" style={{ flex: "1 1 200px" }}>
        <label htmlFor="wl-note">Note (optional)</label>
        <input id="wl-note" className="input" value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
      </div>
      <button className="btn primary" type="submit" disabled={!title.trim()}><Icon name="plus" size={16} />Add</button>
      {err && <div className="field-error" role="alert" style={{ flexBasis: "100%" }}>{err}</div>}
    </form>
  );
}

function WatchlistRow({ w, onChange }: { w: WatchlistEntry; onChange: () => void }) {
  const { push } = useToasts();
  const remove = async () => {
    try {
      await post(`/watchlist/${w.id}/remove`, {});
      push({ kind: "info", title: "Removed from your watchlist", body: w.label });
      onChange();
    } catch (x) {
      push({ kind: "error", title: "Could not remove", body: said(x) });
    }
  };
  const actions = (
    <>
      {w.item && w.item.play.web && <PlayButtons item={w.item} onDone={onChange} compact />}
      <button className="btn ghost small danger" onClick={remove} aria-label={`Remove ${w.label}`}><Icon name="trash" size={15} /></button>
    </>
  );
  if (w.item) return <ItemRow item={w.item} extra={actions} />;
  const href = wlHref(w);
  const head = (
    <>
      <b className="ellipsis">{w.label}</b>
      <div className="card-meta">
        <span className="chip outline">Not watched yet</span>
        {w.found_in === "anilist" && <span className="chip anime">Anime</span>}
        {(w.kind || w.year) && <span className="faint">{[w.kind === "anime" ? null : w.kind, w.year].filter(Boolean).join(" · ")}</span>}
        {w.note && <span className="faint ellipsis">{w.note}</span>}
      </div>
    </>
  );
  return (
    <div className="row wl-row">
      <Art title={w.label} shape="thumb" image={w.artwork} />
      {href ? <a className="row-title wl-open" href={href}>{head}</a> : <div className="row-title">{head}</div>}
      <div className="faint">Added {relative(w.added_at)}</div>
      <span className="col-optional" /><span className="col-optional" />
      <div className="row-actions">{actions}</div>
    </div>
  );
}

