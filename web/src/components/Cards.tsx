// A title on a rail or in a grid: wide, titled artwork where there is room, a poster on a phone and a TV.
import { useRef, type ReactNode } from "react";
import type { CatalogItem } from "../api";
import { isPhone, isTv } from "../tv/tv";
import { Art } from "./Art";
import { catalogListed, ListButton } from "./MyList";
import { useLook, useNear, type Ask } from "./Look";

export const usesPosters = () => isPhone() || isTv();

export const askFor = (c: CatalogItem): Ask =>
  /^tmdb:/.test(c.id) ? { id: c.id } : { t: c.title, y: c.year ? Number(c.year) : null, k: c.type };

/** Opens a catalog title: its page is put together while the sources are asked for it. */
export function catalogHref(c: { title: string; type: string; year?: string | number | null }, play?: boolean): string {
  const u = new URLSearchParams({ q: c.title, k: c.type });
  if (c.year) u.set("y", String(c.year));
  if (play) u.set("go", "1");
  return `#/find?${u.toString()}`;
}

/** The wide picture of a title with its name on it: TMDB's titled artwork, or the plain picture under its logo. */
export function WideArt({ title, ask, image, children, className }: {
  title: string; ask: Ask | null; image?: string | null; children?: ReactNode; className?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const near = useNear(ref);
  const look = useLook(near ? ask : null);
  const known = !ask || (near && look !== undefined);
  const card = look?.card;
  return (
    <div ref={ref} className={`wide-art ${className ?? ""} ${known ? "known" : ""}`}>
      <Art title={title} shape="backdrop" showTitle={false} image={card ?? image ?? look?.backdrop}>
        {known && !card && <div className="wide-name">{look?.logo ? <img src={look.logo} alt="" draggable={false} /> : <b>{title}</b>}</div>}
        {children}
      </Art>
    </div>
  );
}

export function CatalogCard({ c }: { c: CatalogItem }) {
  const facts = [c.type === "series" ? "Series" : "Movie", c.year].filter(Boolean).join(" · ");
  if (usesPosters()) {
    return (
      <a className="anime-card" href={catalogHref(c)} title={c.title}>
        <Art title={c.title} shape="poster" image={c.poster} showTitle={!c.poster} />
        {isTv() && <div className="card-body"><div className="card-title">{c.title}</div><div className="faint ellipsis">{facts}</div></div>}
      </a>
    );
  }
  return (
    <article className="wide">
      <a href={catalogHref(c)} aria-label={[c.title, facts].join(", ")}>
        <WideArt title={c.title} ask={askFor(c)} image={c.backdrop} />
        <div className="wide-more"><b className="ellipsis">{c.title}</b>
          <span>{[c.year, c.type === "series" ? "Series" : "Movie", c.rating ? `★ ${c.rating.toFixed(1)}` : null].filter(Boolean).join("  ·  ")}</span></div>
      </a>
      <ListButton what={catalogListed(c)} round />
    </article>
  );
}

export function CardSkeletons({ n = 5 }: { n?: number }) {
  const posters = usesPosters();
  return <>{Array.from({ length: n }, (_, i) => <div key={i} className={`skeleton ${posters ? "poster" : "backdrop"}`} />)}</>;
}

export const gridClass = () => (usesPosters() ? "grid-anime" : "grid-wide");
