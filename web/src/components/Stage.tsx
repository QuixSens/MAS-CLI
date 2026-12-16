// The stage: a title over the whole width, its picture, then its trailer, behind it. Title pages show one title,
// Home / Movies / Series / Anime open with a few that take turns.
import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import type { Trailer } from "../api";
import { isPhone, isTv } from "../tv/tv";
import { Art } from "./Art";
import { Icon } from "./Icon";
import { BackgroundTrailer, openTheatre } from "./Trailer";

export interface Act {
  key: string;
  title: string;
  logo?: string | null;
  /** The wide picture; `poster` (blurred) stands in, and is the picture of the old TV layout. */
  backdrop?: string | null;
  poster?: string | null;
  trailers?: Trailer[];
  eyebrow?: ReactNode;
  facts?: ReactNode[];
  genres?: string;
  synopsis?: string | null;
  actions?: ReactNode;
  /** Under the actions (title pages: audio choices and the like). */
  extra?: ReactNode;
  href?: string;
}

/** A title as its own lettering when there is a logo, else in type. */
export function TitleName({ title, logo, as: H = "h1" }: { title: string; logo?: string | null; as?: "h1" | "h2" }) {
  const [bad, setBad] = useState("");
  const size = title.length > 44 ? "xlong" : title.length > 22 ? "long" : "";
  return (
    <H className={`stage-title ${logo && bad !== logo ? "logo" : size}`}>
      {logo && bad !== logo ? <img src={logo} alt={title} draggable={false} onError={() => setBad(logo)} /> : title}
    </H>
  );
}

/** `genres` is last and takes a line of its own on a phone. */
export function Facts({ of, genres }: { of: ReactNode[]; genres?: string }) {
  const xs = of.filter(Boolean);
  return xs.length || genres ? <div className="stage-facts">{xs.map((x, i) => <span key={i}>{x}</span>)}{genres && <span className="fact-genres">{genres}</span>}</div> : null;
}

function Picture({ a, on, priority }: { a: Act; on: boolean; priority?: boolean }) {
  const [tall, setTall] = useState(false);
  const [dead, setDead] = useState("");
  const src = a.backdrop && a.backdrop !== dead ? a.backdrop : a.poster;
  const [loaded, setLoaded] = useState("");
  return (
    <div className={`stage-picture ${on ? "on" : ""} ${tall || src !== a.backdrop ? "tall" : ""} ${loaded === src ? "loaded" : ""}`}>
      {src && <img src={src} alt="" draggable={false} decoding="async" fetchPriority={priority ? "high" : undefined}
        onLoad={(e) => { setTall(e.currentTarget.naturalHeight > e.currentTarget.naturalWidth); setLoaded(src); }}
        onError={() => { if (src === a.backdrop) setDead(src); }} />}
    </div>
  );
}

const TURN_S = 11;
const TRAILER_S = 45;

export function Stage({ acts, page, busy }: { acts: Act[]; page?: boolean; busy?: boolean }) {
  const [at, setAt] = useState(0);
  const [shown, setShown] = useState(false);
  const [muted, setMuted] = useState(true);
  const [seen, setSeen] = useState<Set<number>>(new Set([0]));
  const n = acts.length;
  const i = Math.min(at, Math.max(0, n - 1));
  const a = acts[i];
  const turn = useCallback((to: number) => {
    const k = (to + n) % n;
    setShown(false);
    setAt(k);
    setSeen((s) => new Set(s).add(k).add((k + 1) % n));
  }, [n]);
  // Each act stays a while, longer when its trailer plays; nothing moves while the pointer or the keyboard is in the actions.
  const [gone, setGone] = useState(0);
  const held = useRef(false);
  const length = shown ? TRAILER_S : TURN_S;
  useEffect(() => setGone(0), [i, shown]);
  useEffect(() => {
    if (n < 2 || isTv()) return;
    if (gone === 2) setSeen((s) => (s.has((i + 1) % n) ? s : new Set(s).add((i + 1) % n)));
    if (gone >= length) { turn(i + 1); return; }
    const again = window.setInterval(() => { if (!held.current && document.visibilityState === "visible" && window.scrollY < 300) setGone((g) => g + 1); }, 1000);
    return () => window.clearInterval(again);
  }, [gone, length, n, i, turn]);
  const touch = useRef<{ x: number; y: number } | null>(null);
  if (!a) return <section className={`stage ${page ? "page" : ""} empty`} aria-busy="true"><div className="stage-body"><div className="skeleton stage-skel" /><div className="skeleton line" /><div className="skeleton line short" /></div></section>;
  const trailers = a.trailers ?? [];
  return (
    <section className={`stage ${page ? "page" : ""} ${shown ? "playing" : ""}`} aria-busy={busy || undefined} aria-roledescription={n > 1 ? "carousel" : undefined}
      onTouchStart={(e) => { touch.current = { x: e.touches[0].clientX, y: e.touches[0].clientY }; }}
      onTouchEnd={(e) => {
        const s = touch.current, t = e.changedTouches[0];
        if (n > 1 && s && Math.abs(t.clientX - s.x) > 48 && Math.abs(t.clientX - s.x) > 1.6 * Math.abs(t.clientY - s.y)) turn(t.clientX < s.x ? i + 1 : i - 1);
      }}>
      <div className="stage-back" aria-hidden="true">
        {acts.map((x, k) => (k === i || seen.has(k)) && <Picture key={x.key} a={x} on={k === i} priority={k === 0} />)}
        <BackgroundTrailer key={`${a.key}|${trailers[0]?.key ?? ""}`} trailers={trailers} active muted={muted} onShown={setShown} />
      </div>
      <div className="stage-shade" aria-hidden="true" />
      <div className="stage-body" key={a.key}
        onMouseEnter={() => { held.current = true; }} onMouseLeave={() => { held.current = false; }}
        onFocus={() => { held.current = true; }} onBlur={() => { held.current = false; }}>
        {a.eyebrow && <div className="stage-eyebrow">{a.eyebrow}</div>}
        {a.href ? <a href={a.href} className="stage-link"><TitleName title={a.title} logo={a.logo} /></a> : <TitleName title={a.title} logo={a.logo} />}
        <Facts of={a.facts ?? []} genres={a.genres} />
        {a.synopsis && <Synopsis text={a.synopsis} page={page} />}
        {a.actions && <div className="hero-actions">{a.actions}</div>}
        {a.extra}
      </div>
      <div className="stage-tools">
        {n > 1 && (
          <div className="stage-dots" role="group" aria-label="Featured titles">
            {acts.map((x, k) => (
              <button key={x.key} aria-label={x.title} aria-current={k === i ? "true" : undefined} onClick={() => turn(k)}>
                <i style={{ "--p": k === i ? `${Math.min(100, (100 * (gone + 1)) / length)}%` : "0%" } as CSSProperties} />
              </button>
            ))}
          </div>
        )}
        {shown && <button className="round" onClick={() => setMuted((m) => !m)} aria-label={muted ? "Sound on" : "Sound off"} title={muted ? "Sound on" : "Sound off"}>
          <Icon name={muted ? "mute" : "sound"} size={18} /></button>}
      </div>
    </section>
  );
}

function Synopsis({ text, page }: { text: string; page?: boolean }) {
  const [open, setOpen] = useState(false);
  const long = text.length > (isPhone() ? 130 : 260);
  if (!page || !long) return <p className="stage-synopsis">{text}</p>;
  return <button className={`stage-synopsis more ${open ? "open" : ""}`} aria-expanded={open} title={open ? undefined : "Read more"} onClick={() => setOpen((o) => !o)}>{text}</button>;
}

/** "Trailer" beside Play, when there is one. */
export function TrailerButton({ title, trailers }: { title: string; trailers?: Trailer[] }) {
  if (!trailers?.length || isTv()) return null;
  return <button className="btn" onClick={() => openTheatre(title, trailers)}><Icon name="trailer" size={17} />Trailer</button>;
}

/** The head of a title page. A TV keeps its compact layout: the poster beside the facts, nothing moving. */
export function TitleHero({ act, busy }: { act: Act; busy?: boolean }) {
  if (!isTv()) return <Stage acts={[act]} page busy={busy} />;
  return (
    <section className="anime-hero">
      <div className="hero-backdrop"><Art title={act.title} shape="banner" image={act.backdrop ?? act.poster} showTitle={false} /></div>
      <div className="anime-hero-body">
        <Art title={act.title} shape="poster" image={act.poster} showTitle={false} />
        <div className="anime-meta">
          {act.eyebrow && <div className="hero-eyebrow">{act.eyebrow}</div>}
          <h1 className="hero-title">{act.title}</h1>
          <div className="hero-facts">{[...(act.facts ?? []), act.genres].filter(Boolean).map((x, i) => <span key={i}>{x}</span>)}</div>
          {act.actions && <div className="hero-actions">{act.actions}</div>}
          {act.synopsis && <p className="synopsis">{act.synopsis}</p>}
          {act.extra}
        </div>
      </div>
    </section>
  );
}
