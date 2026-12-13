import { useEffect, useMemo, useRef, useState } from "react";
import { get, type Anime, type CatalogItem, type SearchHit } from "../api";
import { Empty } from "../components/Bits";
import { CardSkeletons, CatalogCard, gridClass } from "../components/Cards";
import { Icon } from "../components/Icon";
import { Art } from "../components/Art";
import { go, useApi } from "../hooks";
import { isPhone } from "../tv/tv";
import { AnimeCard } from "./Anime";
import { useSourceSearch, type CatalogHome } from "./Discover";
import { unique, VideoCard } from "./Video";

const RECENT = "wt.searches";
const recents = (): string[] => { try { return (JSON.parse(localStorage.getItem(RECENT) ?? "[]") as string[]).slice(0, 8); } catch { return []; } };
const saveRecents = (xs: string[]) => { try { localStorage.setItem(RECENT, JSON.stringify(xs.slice(0, 8))); } catch { /* private window */ } };

const hitPath = (h: SearchHit) => h.anime != null ? `anime/${h.anime}` : h.work_id != null ? `work/${h.work_id}` : `media/${h.show_id}`;

/** One search for everything: what you have watched, films and series, anime. The address keeps the words. */
export function SearchPage({ query: params }: { query: URLSearchParams }) {
  const query = (params.get("q") ?? "").trim();
  const [q, setQ] = useState(query);
  const [past, setPast] = useState(recents);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (q.trim() === query) return;
    const t = window.setTimeout(() => go("search" + (q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ""), { replace: true }), 280);
    return () => window.clearTimeout(t);
  }, [q, query]);
  useEffect(() => { setQ((c) => (c.trim() === query ? c : query)); }, [query]);
  useEffect(() => { if (!query || !isPhone()) input.current?.focus({ preventScroll: true }); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const status = useApi<{ sources: ("trakt" | "tmdb")[] }>("/catalog/status", { cache: true });
  const src = status.data && (status.data.sources.includes("tmdb") ? "tmdb" : status.data.sources[0]);
  const e = encodeURIComponent(query);
  const [hits, setHits] = useState<SearchHit[]>([]);
  useEffect(() => {
    if (!query) { setHits([]); return; }
    const ctl = new AbortController();
    get<{ items: SearchHit[] }>(`/search?q=${encodeURIComponent(query)}`, ctl.signal).then((r) => setHits(r.items.filter((h, i, all) => all.findIndex((x) => x.show_id === h.show_id) === i).slice(0, 6))).catch(() => {});
    return () => ctl.abort();
  }, [query]);
  const found = useApi<{ items: CatalogItem[] }>(query && src ? `/catalog/search?source=${src}&q=${e}` : null, { cache: true, exact: true });
  const direct = useSourceSearch(query && status.data && (!src || found.error) ? query : null);
  const anime = useApi<{ items: Anime[] }>(query ? `/anime/search?q=${e}` : null, { cache: true, exact: true });
  const hot = useApi<CatalogHome>(!query && src ? `/catalog?source=${src}` : null, { cache: true });

  const used = () => {                                         // a search that led somewhere is worth offering again
    if (!query) return;
    const next = [query, ...past.filter((x) => x.toLowerCase() !== query.toLowerCase())];
    setPast(next);
    saveRecents(next);
  };
  const titles = found.data?.items ?? [];
  const copies = unique(direct.data?.items ?? []);
  const cartoons = anime.data?.items ?? [];
  const waiting = !!query && ((!!src && !found.data && !found.error) || (!src && !direct.data && !direct.error));
  const none = !!query && !waiting && !titles.length && !copies.length && !hits.length && (!!anime.data || !!anime.error) && !cartoons.length && !direct.pending.length;
  const glow = useMemo(() => titles.map((t) => t.backdrop ?? t.poster).filter(Boolean)[0] ?? null, [titles]);
  return (
    <>
      <div className="glow" aria-hidden="true">{glow && <img key={glow} src={glow} alt="" />}</div>
      <label className="search-big">
        <Icon name="search" size={isPhone() ? 20 : 26} />
        <span className="sr-only">Search</span>
        <input ref={input} value={q} placeholder="Films, series, anime" autoComplete="off" spellCheck={false} enterKeyHint="search"
          onChange={(ev) => setQ(ev.target.value)} onKeyDown={(ev) => { if (ev.key === "Enter") { used(); ev.currentTarget.blur(); } if (ev.key === "Escape") setQ(""); }} />
        {q && <button type="button" className="round small" aria-label="Clear" onClick={() => { setQ(""); input.current?.focus(); }}><Icon name="x" size={14} /></button>}
      </label>
      <div className="results" onClickCapture={(ev) => { if ((ev.target as HTMLElement).closest("a")) used(); }}>
        {!query && past.length > 0 && (
          <section className="section">
            <div className="section-head"><h2>Recent searches</h2><button className="link-button" onClick={() => { setPast([]); saveRecents([]); }}>Clear</button></div>
            <div className="chips">{past.map((p) => <button key={p} className="pick" onClick={() => setQ(p)}>{p}</button>)}</div>
          </section>
        )}
        {!query && !!hot.data?.rows[0]?.items.length && (
          <section className="section">
            <div className="section-head"><h2>Popular right now</h2></div>
            <div className={gridClass()}>{hot.data.rows[0].items.slice(0, 12).map((c) => <CatalogCard key={c.id} c={c} />)}</div>
          </section>
        )}
        {hits.length > 0 && (
          <section className="section">
            <div className="section-head"><h2>In your library</h2></div>
            <div className="hits">{hits.map((h) => (
              <a key={h.id} href={`#/${hitPath(h)}`}>
                <Art title={h.show} shape="thumb" image={h.art} />
                <span><b className="ellipsis">{h.show}</b></span>
              </a>
            ))}</div>
          </section>
        )}
        {waiting && <section className="section"><div className={gridClass()} aria-busy="true" aria-label="Searching"><CardSkeletons n={8} /></div></section>}
        {titles.length > 0 && (
          <section className="section">
            <div className="section-head"><h2>Films and series</h2></div>
            <div className={gridClass()}>{titles.map((c) => <CatalogCard key={c.id} c={c} />)}</div>
          </section>
        )}
        {copies.length > 0 && (
          <section className="section">
            <div className="section-head"><h2>Films and series</h2></div>
            <div className="grid-anime">{copies.map((v) => <VideoCard key={`${v.provider}|${v.subject}`} v={v} />)}</div>
          </section>
        )}
        {cartoons.length > 0 && (
          <section className="section">
            <div className="section-head"><h2>Anime</h2></div>
            <div className="grid-anime">{cartoons.slice(0, 16).map((a) => <AnimeCard key={a.anilist} a={a} />)}</div>
          </section>
        )}
        {none && <Empty icon="search" title={`Nothing found for “${query}”`} action={<a className="btn" href={`#/find?q=${e}`}>Look everywhere</a>}>Try fewer words, or another spelling.</Empty>}
      </div>
    </>
  );
}
