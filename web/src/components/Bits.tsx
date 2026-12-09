import { Children, useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import type { FailureDetail, Item } from "../api";
import { ApiError } from "../api";
import { episodeTag, sourceLabel } from "../format";
import { isTv } from "../tv/tv";
import { Icon } from "./Icon";

export function Progress({ value, tone, thick }: { value: number; tone?: "good"; thick?: boolean }) {
  const pct = `${Math.round(Math.max(0, Math.min(1, value)) * 1000) / 10}%`;
  return (
    <div className={`progress ${tone ?? ""} ${thick ? "thick" : ""}`} role="progressbar" aria-label="Progress"
      aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)}>
      <span style={{ "--p": pct } as CSSProperties} />
    </div>
  );
}

export function StatusChip({ item }: { item: Item }) {
  if (item.status === "watched" || item.completion_count > 0) {
    return (
      <span className="chip good"><Icon name="check" size={12} />
        {item.completion_count > 1 ? `Watched ×${item.completion_count}` : "Watched"}</span>
    );
  }
  if (item.status === "in_progress") return <span className="chip accent">In progress</span>;
  if (item.status === "started") return <span className="chip">Started</span>;
  return <span className="chip outline">Not watched</span>;
}

export function OriginChip({ origin, provider }: { origin: string; provider?: string | null }) {
  return <span className={`chip ${origin === "anime" ? "anime" : ""}`}>{sourceLabel(origin, provider)}</span>;
}

export function EpisodeChip({ item }: { item: Item }) {
  const tag = episodeTag(item);
  return tag ? <span className="chip outline">{tag}</span> : null;
}

/** "12:31 / 23:40" while in progress; just the length once watched (resume restarts at 0:00). */
export function positionText(item: Item, clockFn: (s: number | null) => string): string {
  if (item.watched || item.status === "watched") return `${clockFn(item.duration)} long`;
  return `${clockFn(item.resume_target)} / ${clockFn(item.duration)}`;
}

export function Loading({ rows = 4, shape = "rows" }: { rows?: number; shape?: "rows" | "cards" }) {
  if (shape === "cards") {
    return (
      <div className="grid-cards" aria-busy="true" aria-label="Loading">
        {Array.from({ length: rows }, (_, i) => (
          <div key={i} className="card"><div className="skeleton backdrop" /><div className="skeleton line" /></div>
        ))}
      </div>
    );
  }
  return (
    <div className="panel" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => <div key={i} className="skeleton row" />)}
    </div>
  );
}

export function Empty({ icon = "info", title, children, action }: {
  icon?: string; title: string; children?: ReactNode; action?: ReactNode;
}) {
  return (
    <div className="state">
      <Icon name={icon} size={30} />
      <h3>{title}</h3>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const msg = error instanceof ApiError ? error.message
    : "The website could not reach its local server. Is it still running? Start it again with Start-Web.";
  return (
    <div className="state error" role="alert">
      <Icon name="alert" size={30} />
      <h3>Couldn't load this</h3>
      <p>{msg}</p>
      {retry && <button className="btn" onClick={retry}><Icon name="refresh" size={16} />Try again</button>}
    </div>
  );
}

export function Notice({ children, tone }: { children: ReactNode; tone?: "warn" }) {
  return <div className={`notice ${tone ?? ""}`}><Icon name={tone === "warn" ? "alert" : "info"} size={16} /><div>{children}</div></div>;
}

/** Why the last Play failed, source by source. */
export function PlayFailure({ failure }: { failure: { message: string; details: FailureDetail[] } | null }) {
  if (!failure) return null;
  // anime-sh repeats the per-source notes in brackets at the end of its message.
  const summary = failure.details.length ? failure.message.replace(/\s*\[[^\]]*\]\s*$/, "") : failure.message;
  return (
    <Notice tone="warn">
      <b>Could not play.</b> {summary}
      {failure.details.length > 0 && (
        <ul className="play-failure">
          {failure.details.map((d, i) => <li key={i}><b>{d.provider}:</b> {d.reason}</li>)}
        </ul>
      )}
    </Notice>
  );
}

/** A titled horizontal rail with scroll buttons (shown only when it overflows). */
export function RailSection({ title, link, posters, children }: {
  title: string; link?: ReactNode; posters?: boolean; children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [edge, setEdge] = useState({ overflow: false, start: true, end: true });
  const measure = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const overflow = el.scrollWidth > el.clientWidth + 1;
    setEdge((e) => {
      const n = { overflow, start: el.scrollLeft <= 1, end: el.scrollLeft + el.clientWidth >= el.scrollWidth - 1 };
      return n.overflow === e.overflow && n.start === e.start && n.end === e.end ? e : n;
    });
  }, []);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    measure();
    return () => ro.disconnect();
  });
  const scroll = (dir: number) => {
    const el = ref.current;
    if (el) el.scrollBy({ left: dir * el.clientWidth * 0.9, behavior: "smooth" });
  };
  return (
    <section className="section">
      <div className="section-head">
        <h2>{title}</h2>
        <div className="rail-tools">
          {edge.overflow && (
            <>
              <button className="rail-btn" aria-label="Scroll left" disabled={edge.start} onClick={() => scroll(-1)}>‹</button>
              <button className="rail-btn" aria-label="Scroll right" disabled={edge.end} onClick={() => scroll(1)}>›</button>
            </>
          )}
          {link}
        </div>
      </div>
      <div ref={ref} className={`rail ${posters ? "posters" : ""}`} role="list" aria-label={title} tabIndex={isTv() ? undefined : 0} onScroll={measure}>
        {Children.map(children, (c) => <div role="listitem">{c}</div>)}
      </div>
    </section>
  );
}

/** A small "⋯" menu: a button and the actions it opens. Closes on a pick, Escape or a click elsewhere. */
export function Menu({ label, items }: {
  label: string;
  items: ({ label: string; icon?: string; onSelect?: () => void; href?: string; hint?: string } | null | false | undefined)[];
}) {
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
  const shown = items.filter(Boolean) as { label: string; icon?: string; onSelect?: () => void; href?: string; hint?: string }[];
  if (!shown.length) return null;
  return (
    <div className="menu" ref={box}>
      <button className="btn ghost icon-btn" aria-label={label} title={label} aria-haspopup="menu" aria-expanded={open}
        onClick={(e) => { e.preventDefault(); e.stopPropagation(); setOpen((o) => !o); }}>
        <Icon name="more" size={18} />
      </button>
      {open && (
        <div className="menu-pop" role="menu">
          {shown.map((it) => it.href ? (
            <a key={it.label} role="menuitem" href={it.href} target="_blank" rel="noopener noreferrer" title={it.hint}
              onClick={(e) => { e.stopPropagation(); setOpen(false); }}>
              {it.icon && <Icon name={it.icon} size={15} />}<span>{it.label}</span><Icon name="external" size={13} className="menu-ext" />
            </a>
          ) : (
            <button key={it.label} role="menuitem" title={it.hint}
              onClick={(e) => { e.preventDefault(); e.stopPropagation(); setOpen(false); it.onSelect?.(); }}>
              {it.icon && <Icon name={it.icon} size={15} />}<span>{it.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
