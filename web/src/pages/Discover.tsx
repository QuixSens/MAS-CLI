import { useEffect, useMemo, useRef, useState } from "react";
import { get, post, type CatalogItem, type OfficialTitle, type Video } from "../api";
import { APP } from "../brand";
import { Empty, ErrorState, Loading, RailSection } from "../components/Bits";
import { CatalogCard, gridClass } from "../components/Cards";
import { ListButton, officialListed } from "../components/MyList";
import { TitleHero, TrailerButton } from "../components/Stage";
import { Icon } from "../components/Icon";
import { officialPath, titleHref } from "../format";
import { go, useApi, useToasts } from "../hooks";
import { isApp } from "../tv/tv";
import { unique, VideoCard, type SearchFailure } from "./Video";
import { said } from "../wording";

export type CatalogHome = { configured: boolean; source: "trakt" | "tmdb" | null; rows: { id: string; title: string; items: CatalogItem[] }[] };
type SourceResults = { items: Video[]; pending?: string[]; sources?: Record<string, "ok" | SearchFailure> };

/** The sources' own search, polled while a slow source still answers. */
export function useSourceSearch(q: string | null) {
  const r = useApi<SourceResults>(q ? `/video/search?provider=all&q=${encodeURIComponent(q)}` : null, { cache: true });
  const pending = r.data?.pending ?? [];
  const reload = r.reload;
  useEffect(() => {
    if (!pending.length) return;
    const t = window.setTimeout(reload, 1000);
    return () => window.clearTimeout(t);
  }, [r.data, pending.length, reload]);
  return { ...r, pending };
}

/** Discover movies & series: a catalog's lists (Trakt or TMDB) and search; without a catalog key, MovieBox's
 * front page and a search of the sources themselves. */
export function DiscoverPage({ query: params }: { query: URLSearchParams }) {
  const query = (params.get("q") ?? "").trim();
  const kind = (["movie", "series"].includes(params.get("k") ?? "") ? params.get("k") : "all") as "all" | "movie" | "series";
  const [q, setQ] = useState(query);
  const [setup, setSetup] = useState(false);
  const status = useApi<{ sources: ("trakt" | "tmdb")[] }>("/catalog/status");
  const connected = status.data?.sources ?? [];
  const options = [...connected, "moviebox"] as Source[];
  // Which list: the URL's (Back keeps it), else the last one picked, else the preferred connected catalog.
  const wanted = (params.get("src") ?? localStorage.getItem(SRC_KEY) ?? "") as Source;
  const src: Source = options.includes(wanted) ? wanted : options[0];
  const nav = (n: { q?: string; k?: string; src?: Source }) => {
    const v = { q: query, k: kind, src: params.get("src") ?? "", ...n };
    const u = new URLSearchParams();
    if (v.src) u.set("src", v.src);
    if (v.q) u.set("q", v.q);
    if (v.k !== "all") u.set("k", v.k);
    const s = u.toString();
    go("discover" + (s ? "?" + s : ""), { replace: true });
  };
  const pick = (x: Source) => {
    try { localStorage.setItem(SRC_KEY, x); } catch { /* private window */ }
    nav({ src: x });
  };
  const navRef = useRef(nav);
  navRef.current = nav;
  useEffect(() => {
    if (q.trim() === query) return;
    const t = window.setTimeout(() => navRef.current({ q: q.trim() }), 300);
    return () => window.clearTimeout(t);
  }, [q, query]);
  useEffect(() => { setQ((c) => (c.trim() === query ? c : query)); }, [query]);

  const catalog = !!status.data && src !== "moviebox";
  const home = useApi<CatalogHome>(catalog ? `/catalog?source=${src}` : null, { cache: true });
  const found = useApi<{ items: CatalogItem[] }>(query && catalog ? `/catalog/search?source=${src}&q=${encodeURIComponent(query)}` : null, { cache: true });
  const sources = useSourceSearch(query && status.data && (!catalog || found.error) ? query : null);      // the lists are down: the sources still answer
  const byKind = <T extends { type: string }>(xs: T[]) => xs.filter((c) => kind === "all" || c.type === kind);

  if (status.error) return <ErrorState error={status.error} retry={status.reload} />;
  if (!status.data) return <Loading shape="posters" rows={5} />;
  const missing = (["trakt", "tmdb"] as const).filter((x) => !connected.includes(x));
  const kinds = (
    <div className="segmented" role="group" aria-label="Type">
      {(["all", "movie", "series"] as const).map((k) => (
        <button key={k} aria-pressed={kind === k} onClick={() => nav({ k })}>{k === "all" ? "All" : k === "movie" ? "Movies" : "Series"}</button>
      ))}
    </div>
  );
  let body;
  if (query && catalog && !found.error) {
    const shown = byKind(found.data?.items ?? []);
    body = !found.data ? <Loading shape="posters" rows={4} /> :
      !shown.length ? (
        <Empty icon="search" title="Nothing found" action={<a className="btn" href={`#/find?q=${encodeURIComponent(query)}`}>Search everywhere</a>}>
          Try fewer words, or another spelling.
        </Empty>
      ) : <div className="grid-anime">{shown.map((c) => <CatalogCard key={c.id} c={c} />)}</div>;
  } else if (query) {
    const shown = byKind(unique(sources.data?.items ?? []));
    body = sources.error ? <ErrorState error={sources.error} retry={sources.reload} /> :
      (!sources.data || (sources.pending.length > 0 && !shown.length)) ? <Loading shape="posters" rows={4} /> :
      !shown.length ? <Empty icon="search" title="Nothing found">Try fewer words.</Empty> :
      <div className="grid-anime">{shown.map((v) => <VideoCard key={`${v.provider}|${v.subject}`} v={v} />)}</div>;
  }
  const failed = catalog && !!home.error;
  return (
    <>
      <div className="page-head">
        <div><h1>Discover</h1></div>
        <label className="search-box" style={{ width: 360, maxWidth: "100%" }}>
          <Icon name="search" size={16} />
          <span className="sr-only">Search movies and series</span>
          <input value={q} placeholder="Search movies and series…" onChange={(e) => setQ(e.target.value)} autoFocus={!isApp()} />
        </label>
      </div>
      <div className="discover-offer">
        {options.length > 1 && (
          <div className="segmented" role="group" aria-label="Lists from">
            {options.map((x) => <button key={x} aria-pressed={src === x} onClick={() => pick(x)}>{SRC_LABEL[x]}</button>)}
          </div>
        )}
        {missing.length > 0 && !setup && (
          <button className="btn ghost small" onClick={() => setSetup(true)}>
            <Icon name="plus" size={14} />{connected.length ? `Connect ${missing.map((x) => SRC_LABEL[x]).join(" or ")}` : "Get recommendations"}
          </button>
        )}
      </div>
      {setup && <KeySetup initial={missing[0]} onDone={() => { setSetup(false); status.reload(); }} onCancel={() => setSetup(false)} />}
      {query ? (
        <section className="section">
          <div className="section-head"><h2>Results for “{query}”</h2>{kinds}</div>
          {(!catalog || found.error) && sources.pending.length > 0 && <div className="faint" role="status">Looking for more…</div>}
          {body}
        </section>
      ) : catalog && !failed ? (!home.data ? <Loading shape="posters" rows={5} /> : home.data.rows.map((r) => (
        <RailSection key={r.id} title={r.title} posters>
          {r.items.map((c) => <CatalogCard key={c.id} c={c} />)}
        </RailSection>
      ))) : (
        <>
          <MovieBoxFront />
        </>
      )}
    </>
  );
}

export type Source = "trakt" | "tmdb" | "moviebox";
export const SRC_KEY = "wt.discover.src";
export const SRC_LABEL: Record<Source, string> = { trakt: "Trakt", tmdb: "TMDB", moviebox: "Popular" };

/** MovieBox's own front page: Discover without a catalog key. */
function MovieBoxFront() {
  const status = useApi<{ available: boolean; reason: string | null }>("/video/status");
  const first = useApi<{ items: Video[] }>(status.data?.available ? "/video/home?page=1" : null, { cache: true });
  const [more, setMore] = useState<Video[][]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (status.data && !status.data.available) return <div className="panel"><Empty icon="alert" title="Nothing to show right now">Please try again later.</Empty></div>;
  if (first.error) return <ErrorState error={first.error} retry={first.reload} />;
  if (!first.data) return <Loading shape="posters" rows={5} />;
  const loadMore = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await get<{ items: Video[] }>(`/video/home?page=${more.length + 2}`);
      setMore((p) => [...p, r.items]);
    } catch (e) {
      setError(said(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="section">
      <div className="section-head"><h2>New and popular</h2></div>
      <div className="grid-anime">{unique([...first.data.items, ...more.flat()]).map((v) => <VideoCard key={`${v.provider}|${v.subject}`} v={v} />)}</div>
      <div style={{ display: "flex", gap: 12, alignItems: "center" }}>
        <button className="btn" onClick={loadMore} disabled={busy}><Icon name="plus" size={15} />{busy ? "Loading…" : "More"}</button>
        {error && <span className="field-error" role="alert">{error}</span>}
      </div>
    </section>
  );
}

/** One field for either key: a Trakt Client ID (recommended: no personal details) or a TMDB token. */
export function KeySetup({ onDone, onCancel, initial = "trakt" }: { onDone: () => void; onCancel?: () => void; initial?: "trakt" | "tmdb" }) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [which, setWhich] = useState<"trakt" | "tmdb">(initial);
  const { push } = useToasts();
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await post<{ source: string }>("/catalog/key", { key: key.trim() });
      push({ kind: "info", title: r.source === "trakt" ? "Trakt connected" : "TMDB connected" });
      onDone();
    } catch (e) {
      setError(said(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="panel" style={{ padding: 20, maxWidth: 760, marginBottom: 24 }}>
      <div className="section-head" style={{ margin: 0 }}>
        <h2 style={{ margin: 0 }}>Connect Trakt or TMDB</h2>
        <div className="segmented" role="group" aria-label="Catalog">
          <button aria-pressed={which === "trakt"} onClick={() => setWhich("trakt")}>Trakt</button>
          <button aria-pressed={which === "tmdb"} onClick={() => setWhich("tmdb")}>TMDB</button>
        </div>
      </div>
      {which === "trakt" ? (
        <>
          <p className="faint">Free. Adds trending and upcoming titles, and complete seasons and episodes.</p>
          <ol style={{ lineHeight: 1.8, paddingLeft: 20 }}>
            <li><a href="https://trakt.tv/auth/join" target="_blank" rel="noopener noreferrer">Create a Trakt account</a> (or sign in).</li>
            <li>Open <a href="https://trakt.tv/oauth/applications/new" target="_blank" rel="noopener noreferrer">New API app</a>. Trakt asks once to connect
              your GitHub account. Name: <b>{APP}</b>; Redirect URI: <code>urn:ietf:wg:oauth:2.0:oob</code>; leave the rest; Save.</li>
            <li>Copy its <b>Client ID</b> and paste it here.</li>
          </ol>
        </>
      ) : (
        <>
          <p className="faint">Free. Adds complete seasons and episodes, posters, cast, trailers, and what is popular on Netflix, Prime Video and JioHotstar.</p>
          <ol style={{ lineHeight: 1.8, paddingLeft: 20 }}>
            <li><a href="https://www.themoviedb.org/signup" target="_blank" rel="noopener noreferrer">Create a TMDB account</a> and confirm its email.</li>
            <li>Open <a href="https://www.themoviedb.org/settings/api" target="_blank" rel="noopener noreferrer">Settings → API</a> and request a key (type Developer, personal use).</li>
            <li>Copy the <b>API Read Access Token</b> (the long one) and paste it here.</li>
          </ol>
        </>
      )}
      <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
        <div className="field" style={{ flex: "1 1 380px" }}>
          <label htmlFor="catalog-key">{which === "trakt" ? "Client ID" : "API Read Access Token"}</label>
          <input id="catalog-key" className="input mono" type="password" value={key} spellCheck={false}
            onChange={(e) => setKey(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && key.trim()) save(); }} />
        </div>
        <button className="btn primary" disabled={busy || key.trim().length < 30} onClick={save}>{busy ? "Checking…" : "Connect"}</button>
        {onCancel && <button className="btn ghost" onClick={onCancel}>Cancel</button>}
      </div>
      {error && <div className="field-error" role="alert" style={{ marginTop: 8 }}>{error}</div>}
      <div className="faint" style={{ fontSize: 12.5, marginTop: 10 }}>Your other devices get it too when they are signed in to the same Google account (Settings). You can add the other one later; Trakt is used when both are there.</div>
    </section>
  );
}

// ------------------------------------------------------------------ find a title on the sources

const norm = (s: string) => s.toLowerCase().normalize("NFKD").replace(/[^\p{L}\p{N}]+/gu, " ").trim();

/** The season tag some sources put in a series' name: "S3", "S1-S5". */
const SEASONS = /\s+S\d{1,2}(\s*-\s*S?\d{1,2})?$/i;

/** Opens a Discover title on whichever source has it: search every source, then go straight to the title page
 * when one result is clearly it; otherwise show what was found. */
export function FindPage({ query: params }: { query: URLSearchParams }) {
  const title = (params.get("q") ?? "").trim();
  const kind = params.get("k");
  const year = params.get("y");
  const results = useSourceSearch(title || null);
  // What the title is, shown at once while the sources are asked for it.
  const official = useApi<OfficialTitle>(title && kind ? officialPath(title, year, kind === "series") : null, { cache: true, live: false }).data;
  const pending = results.pending;
  const items = results.data?.items ?? [];
  const match = useMemo(() => {
    const want = norm(title);
    const off = (v: Video) => (!year || !v.year ? 0 : Number(String(v.year).slice(0, 4)) - Number(year));
    const right = items.filter((v) => !kind || v.type === kind);
    const exact = right.filter((v) => norm(v.title) === want && Math.abs(off(v)) <= 1);
    if (exact.length) return exact;
    // "Kota Factory S3" (2024) is the show of 2019: the copy with the most seasons, its page has all of them.
    const tagged = right.filter((v) => v.type === "series" && SEASONS.test(v.title) && norm(v.title.replace(SEASONS, "")) === want && off(v) >= -1);
    const last = (v: Video) => Number(/(\d+)\s*$/.exec(v.title)?.[1] ?? 0);
    if (tagged.length) return [tagged.reduce((a, b) => (last(b) > last(a) ? b : a))];
    // The same name from another year: a later season or a remake, so the viewer chooses.
    const named = right.filter((v) => norm(v.title) === want);
    return named;
  }, [items, title, kind, year]);
  const done = !!results.data && !pending.length;
  const sure = match.length === 1 && Math.abs(match[0].year && year && !SEASONS.test(match[0].title) ? Number(String(match[0].year).slice(0, 4)) - Number(year) : 0) <= 1;
  // Exactly one: open it. (Several with one name, e.g. a remake, are left to the viewer.)
  useEffect(() => {
    if (sure && (done || (match[0].sources?.length && !SEASONS.test(match[0].title)))) {
      const v = match[0];
      const u = new URLSearchParams({ ct: title, ck: kind ?? "movie", ...(year ? { cy: year } : {}), ...(params.get("go") ? { go: "1" } : {}) });
      window.location.replace(`${titleHref(v.provider, v.subject)}${kind ? `&${u}` : ""}`);
    }
  }, [match, done, sure]); // eslint-disable-line react-hooks/exhaustive-deps

  const label = [title, year].filter(Boolean).join(" ");
  const o = official?.matched ? official : null;
  const looking = !results.error && (!done || sure);
  const others = match.length ? match : items.filter((v) => !kind || v.type === kind);
  const hero = kind && (
    <TitleHero busy={looking} act={{
      key: "find", title: o?.title ?? title, logo: o?.look?.logo, backdrop: o?.look?.backdrop_full ?? o?.backdrop, poster: o?.poster, trailers: o?.look?.trailers,
      facts: [o?.imdb_rating && <><Icon name="star" size={12} /> {o.imdb_rating}</>, o?.year ?? year, kind === "series" ? "Series" : "Movie", o?.look?.certificate, o?.genres?.slice(0, 2).join(", ")],
      synopsis: o?.overview,
      actions: <>
        <button className="btn primary" disabled>{looking ? <><Icon name="loader" size={16} className="spin" />Finding it…</> : match.length ? "Choose a version below" : "Not available yet"}</button>
        {o && <TrailerButton title={o.title ?? title} trailers={o.look?.trailers} />}
        <ListButton what={officialListed(o, kind === "series", { body: { title: label }, title, year, kind })} />
      </>,
    }} />
  );
  if (looking) return hero || <div className="state"><Icon name="loader" size={28} className="spin" /><h3>Looking for {label}…</h3></div>;
  return (
    <>
      {hero || <div className="page-head"><h1>{label}</h1></div>}
      {results.error ? <ErrorState error={results.error} retry={results.reload} /> : (
        <section className="section">
          <div className="section-head"><h2>{match.length ? "Which one are you looking for?" : others.length ? "Similar titles you can watch now" : "Not available yet"}</h2></div>
          {others.length ? <div className="grid-anime">{others.map((v) => <VideoCard key={`${v.provider}|${v.subject}`} v={v} />)}</div>
            : <p className="muted">New titles usually arrive a few weeks after their release. Add it to My List to find it again.</p>}
        </section>
      )}
      {!!o?.similar?.length && (
        <section className="section"><div className="section-head"><h2>More like this</h2></div>
          <div className={gridClass()}>{o.similar.slice(0, 12).map((c) => <CatalogCard key={c.id} c={c} />)}</div></section>
      )}
    </>
  );
}
