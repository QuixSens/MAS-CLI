import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { get, type CatalogItem } from "../api";
import { Empty, ErrorState, RailSection } from "../components/Bits";
import { CardSkeletons, CatalogCard, catalogHref, gridClass, usesPosters } from "../components/Cards";
import { Icon } from "../components/Icon";
import { catalogListed, ListButton } from "../components/MyList";
import { Stage, TrailerButton, type Act } from "../components/Stage";
import { go, useApi } from "../hooks";
import { ApiError } from "../api";
import { said } from "../wording";
import { DiscoverPage } from "./Discover";

type Kind = "movie" | "series";
type Named = { id: number | string; name: string };
interface Rows {
  rows: { id: string; title: string; items: CatalogItem[]; filter: Record<string, string | number> }[];
  filters: { genres: Named[]; services: Named[]; languages: Named[] };
}

/** A featured title as an act on the stage. */
export function spotlightAct(c: CatalogItem): Act {
  const look = c.look;
  return {
    key: c.id, title: c.title, logo: look?.logo, backdrop: look?.backdrop_full ?? c.backdrop, poster: c.poster, trailers: look?.trailers, href: catalogHref(c),
    facts: [c.rating ? <><Icon name="star" size={12} /> {c.rating.toFixed(1)}</> : null, c.year, c.type === "series" ? "Series" : "Movie", look?.certificate, look?.genres.slice(0, 2).join(", ")],
    synopsis: c.overview,
    actions: <>
      <a className="btn primary" href={catalogHref(c, true)}><Icon name="play" size={16} />Play</a>
      <TrailerButton title={c.title} trailers={look?.trailers} />
      <ListButton what={catalogListed(c)} />
    </>,
  };
}

export function useSpotlight(kind?: Kind, on = true) {
  return useApi<{ items: CatalogItem[] }>(on ? `/catalog/spotlight${kind ? `?k=${kind}` : ""}` : null, { cache: true, live: false });
}

const KEYS = ["genre", "year", "rating", "service", "lang", "sort"] as const;
type Key = (typeof KEYS)[number];
const years = () => {
  const now = new Date().getFullYear();
  return [...Array.from({ length: 6 }, (_, i) => String(now - i)), ...[2020, 2010, 2000, 1990, 1980, 1970].map((d) => `${d}s`)].map((y) => ({ id: y, name: y }));
};
const RATINGS = [9, 8, 7, 6].map((n) => ({ id: n, name: `${n} and up` }));
const SORTS = [{ id: "popular", name: "Most popular" }, { id: "rating", name: "Highest rated" }, { id: "new", name: "Newest" }];

/** Movies, or Series: what is being watched, genre by genre, or exactly what the filters ask for. */
export function BrowsePage({ kind, query }: { kind: Kind; query: URLSearchParams }) {
  const page = kind === "movie" ? "movies" : "series";
  const rows = useApi<Rows>(`/catalog/rows?k=${kind}`, { cache: true, live: false });
  const picked = Object.fromEntries(KEYS.map((k) => [k, query.get(k) ?? ""])) as Record<Key, string>;
  const filtering = KEYS.some((k) => picked[k]);
  const spot = useSpotlight(kind, !filtering);
  const acts = useMemo(() => (spot.data?.items ?? []).map(spotlightAct), [spot.data]);
  if (rows.error instanceof ApiError && rows.error.code === "no_catalog") return <DiscoverPage query={new URLSearchParams({ k: kind })} />;
  const pick = (n: Partial<Record<Key, string | number>>) => {
    const u = new URLSearchParams();
    for (const k of KEYS) { const v = n[k] ?? picked[k]; if (v) u.set(k, String(v)); }
    go(page + (u.size ? `?${u}` : ""), { replace: filtering });
  };
  const f = rows.data?.filters;
  const bar = (
    <div className="filters" role="group" aria-label="Filters">
      {usesPosters() && (
        <div className="segmented" role="group" aria-label="Type">
          <a className="seg-link" href="#/movies" aria-pressed={kind === "movie"}>Movies</a><a className="seg-link" href="#/series" aria-pressed={kind === "series"}>Series</a>
        </div>
      )}
      <Pick label="Genre" of={f?.genres} value={picked.genre} onPick={(v) => pick({ genre: v })} />
      <Pick label="Year" of={years()} value={picked.year} onPick={(v) => pick({ year: v })} />
      <Pick label="Rating" of={RATINGS} value={picked.rating} onPick={(v) => pick({ rating: v })} />
      <Pick label="Language" of={f?.languages} value={picked.lang} onPick={(v) => pick({ lang: v })} />
      <Pick label="Service" of={f?.services} value={picked.service} onPick={(v) => pick({ service: v })} />
      <Pick label="Sort" of={SORTS} value={picked.sort} onPick={(v) => pick({ sort: v })} />
      {filtering && <button className="link-button" onClick={() => go(page)}>Clear</button>}
      <Surprise kind={kind} picked={picked} />
    </div>
  );
  if (filtering) {
    return <><div className="page-head"><h1>{kind === "movie" ? "Movies" : "Series"}</h1></div>{bar}<Results key={query.toString()} kind={kind} picked={picked} /></>;
  }
  return (
    <>
      {(spot.loading || acts.length > 0) && <Stage acts={acts} />}
      {bar}
      {rows.error ? <ErrorState error={rows.error} retry={rows.reload} /> : !rows.data
        ? Array.from({ length: 3 }, (_, i) => <div key={i} className={`rail ${usesPosters() ? "posters" : ""}`} aria-busy="true" aria-label="Loading"><CardSkeletons n={6} /></div>)
        : rows.data.rows.map((r) => (
          <RailSection key={r.id} title={r.title} posters={usesPosters()}
            link={Object.keys(r.filter).length ? <a href={`#/${page}?${new URLSearchParams(Object.fromEntries(Object.entries(r.filter).map(([k, v]) => [k, String(v)])))}`}>See all</a> : undefined}>
            {r.items.map((c) => <CatalogCard key={c.id} c={c} />)}
          </RailSection>
        ))}
    </>
  );
}

const ask = (kind: Kind, picked: Record<Key, string>, page: number) =>
  `/catalog/browse?${new URLSearchParams({ k: kind, ...Object.fromEntries(Object.entries(picked).filter(([, v]) => v)), page: String(page) })}`;

/** The titles that fit, more of them as the end of the page comes near. */
function Results({ kind, picked }: { kind: Kind; picked: Record<Key, string> }) {
  const first = useApi<{ items: CatalogItem[]; pages: number; total: number }>(ask(kind, picked, 1), { cache: true, live: false });
  const [more, setMore] = useState<CatalogItem[][]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const next = more.length + 2;
  const left = !!first.data && next <= first.data.pages;
  const load = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try { const r = await get<{ items: CatalogItem[] }>(ask(kind, picked, next)); setMore((m) => [...m, r.items]); }
    catch (e) { setError(said(e)); }
    finally { setBusy(false); }
  };
  const ref = useRef(load);
  ref.current = load;
  useEffect(() => {
    const el = end.current;
    if (!el || !left || busy || error) return;
    const io = new IntersectionObserver((es) => { if (es.some((x) => x.isIntersecting)) void ref.current(); }, { rootMargin: "700px" });
    io.observe(el);
    return () => io.disconnect();
  }, [left, busy, error]);
  if (first.error) return <ErrorState error={first.error} retry={first.reload} />;
  if (!first.data) return <div className={gridClass()} aria-busy="true" aria-label="Loading"><CardSkeletons n={12} /></div>;
  const seen = new Set<string>();
  const items = [...first.data.items, ...more.flat()].filter((c) => !seen.has(c.id) && seen.add(c.id));
  if (!items.length) return <Empty icon="search" title="Nothing fits all of these">Remove a filter to see more.</Empty>;
  return (
    <>
      <div className={gridClass()}>{items.map((c) => <CatalogCard key={c.id} c={c} />)}{busy && <CardSkeletons n={6} />}</div>
      <div ref={end} />
      {error && <div className="inline-error" role="alert"><span className="muted">{error}</span><button className="btn small" onClick={load}>Try again</button></div>}
    </>
  );
}

/** Cannot decide? One title out of those the filters leave. */
function Surprise({ kind, picked }: { kind: Kind; picked: Record<Key, string> }) {
  const [busy, setBusy] = useState(false);
  const roll = async () => {
    setBusy(true);
    try {
      const any = Object.values(picked).some(Boolean);
      const p = any ? picked : { ...picked, rating: "7" };
      const one = await get<{ items: CatalogItem[]; pages: number }>(ask(kind, p, 1));
      const n = 1 + Math.floor(Math.random() * Math.min(one.pages, 15));
      const r = n === 1 ? one : await get<{ items: CatalogItem[] }>(ask(kind, p, n));
      const c = r.items[Math.floor(Math.random() * r.items.length)];
      if (c) window.location.hash = catalogHref(c);
    } catch { /* the button stays */ } finally { setBusy(false); }
  };
  return <button className="pick surprise" onClick={roll} disabled={busy}><Icon name={busy ? "loader" : "shuffle"} size={15} className={busy ? "spin" : ""} />Surprise me</button>;
}

/** A filter: a pill that opens its choices. */
function Pick({ label, of, value, onPick }: { label: string; of?: Named[]; value: string; onPick: (v: string) => void }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", key); };
  }, [open]);
  if (of && !of.length) return null;
  const chosen = of?.find((x) => String(x.id) === value);
  const choose = (v: string) => { setOpen(false); onPick(v); };
  const item = (v: string, name: ReactNode, on: boolean) => <button key={v} role="menuitemradio" aria-checked={on} onClick={() => choose(v)}>{name}{on && <Icon name="check" size={13} />}</button>;
  return (
    <div className="menu" ref={box}>
      <button className={`pick ${chosen ? "on" : ""}`} aria-haspopup="menu" aria-expanded={open} disabled={!of} onClick={() => setOpen((o) => !o)}>
        {chosen?.name ?? label}<Icon name="chevron" size={12} className={open ? "flip" : ""} /></button>
      {open && of && <div className={`menu-pop pick-pop ${of.length > 8 ? "two" : ""}`} role="menu" aria-label={label}>
        {label !== "Sort" && item("", "Any", !value)}{of.map((x) => item(String(x.id), x.name, String(x.id) === value || (label === "Sort" && !value && x.id === "popular")))}</div>}
    </div>
  );
}
