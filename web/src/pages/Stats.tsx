import { useState, type CSSProperties } from "react";
import type { Stats } from "../api";
import { Empty, ErrorState, Loading } from "../components/Bits";
import { duration, sourceLabel } from "../format";
import { useApi } from "../hooks";

const PERIODS: [string, string][] = [["week", "7 days"], ["month", "30 days"], ["year", "Year"], ["all", "All time"]];
const CATEGORY: Record<string, string> = { anime: "Anime", tv: "TV series", film: "Movies", other: "Other videos", unidentified: "Unidentified" };
const SOURCE: Record<string, string> = { "anime-sh": "anime-sh", moviebox: "MovieBox-TUI", mpv: "mpv (website, watch play, direct)" };

export function StatsPage() {
  const [period, setPeriod] = useState("month");
  const { data, error, loading, reload } = useApi<Stats>(`/stats?period=${period}`);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Statistics</h1>
          <p>Viewing time is wall-clock time actually spent playing - pauses, seeks and buffering are excluded.
            Content played is media time, which differs at other speeds.</p>
        </div>
        <div className="segmented" role="group" aria-label="Period">
          {PERIODS.map(([v, l]) => <button key={v} aria-pressed={period === v} onClick={() => setPeriod(v)}>{l}</button>)}
        </div>
      </div>
      {error ? <ErrorState error={error} retry={reload} /> : loading && !data ? <Loading rows={5} /> : data && (
        data.sessions === 0 ? <Empty icon="chart" title="Nothing watched in this period">Pick a longer period, or watch something.</Empty> : (
          <>
            <section className="panel" style={{ padding: "22px 24px", display: "flex", gap: 30, alignItems: "flex-end", flexWrap: "wrap" }}>
              <div>
                <div className="tile-label">Viewing time</div>
                <div className="hero-figure">{duration(data.viewing_seconds)}</div>
              </div>
              <div className="muted" style={{ paddingBottom: 4 }}>
                {duration(data.media_seconds_played)} of content across {data.sessions.toLocaleString()} session{data.sessions === 1 ? "" : "s"}
              </div>
            </section>
            <div className="tiles">
              <Tile label="Titles watched" value={data.distinct_titles} />
              <Tile label="Completed" value={data.completions} sub={`${data.completed_movies} movies · ${data.completed_episodes} episodes`} />
              <Tile label="Rewatches completed" value={data.rewatches} />
              <Tile label="Sessions" value={data.sessions} />
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(380px, 1fr))", gap: 18 }}>
              <BarPanel title="Viewing time by type" rows={Object.entries(data.by_category).map(([k, v]) =>
                ({ label: CATEGORY[k] ?? k, seconds: v.active_seconds ?? 0, sessions: v.sessions }))} />
              <BarPanel title="Viewing time by player" rows={Object.entries(data.by_source).map(([k, v]) =>
                ({ label: SOURCE[k] ?? k, seconds: v.active_seconds ?? 0, sessions: v.sessions }))} />
            </div>
            <section className="panel" style={{ padding: "18px 20px" }}>
              <h2 style={{ marginBottom: 14 }}>Most watched</h2>
              {data.top_titles.length === 0 ? <p className="muted">Nothing identified yet.</p> : (
                <Bars rows={data.top_titles.map((t) => ({ key: String(t.id), label: t.label, note: sourceLabel(t.origin, t.provider),
                  seconds: t.active_seconds, href: `#/media/${t.id}` }))} wide />
              )}
            </section>
          </>
        )
      )}
    </>
  );
}

function Tile({ label, value, sub }: { label: string; value: number; sub?: string }) {
  return (
    <div className="tile">
      <span className="tile-label">{label}</span>
      <span className="tile-value">{value >= 10000 ? `${(value / 1000).toFixed(1)}K` : value.toLocaleString()}</span>
      {sub && <span className="tile-sub">{sub}</span>}
    </div>
  );
}

interface BarRow { key?: string; label: string; note?: string; seconds: number; sessions?: number; href?: string }

function BarPanel({ title, rows }: { title: string; rows: BarRow[] }) {
  return (
    <section className="panel" style={{ padding: "18px 20px" }}>
      <h2 style={{ marginBottom: 14 }}>{title}</h2>
      <Bars rows={rows.sort((a, b) => b.seconds - a.seconds)} />
    </section>
  );
}

/** One measure, one hue: horizontal bars from a single baseline, value at the tip
 *  in text colour, the exact numbers in each row's tooltip. */
function Bars({ rows, wide }: { rows: BarRow[]; wide?: boolean }) {
  const max = Math.max(1, ...rows.map((r) => r.seconds));
  return (
    <div className="bars">
      {rows.map((r) => {
        const tip = `${r.label}: ${duration(r.seconds)} viewing time${r.sessions != null ? `, ${r.sessions} session${r.sessions === 1 ? "" : "s"}` : ""}`;
        const text = <>{r.label}{r.note && <span className="faint"> · {r.note}</span>}</>;
        const label = r.href ? <a href={r.href} className="ellipsis">{text}</a> : <span className="ellipsis">{text}</span>;
        return (
          <div key={r.key ?? r.label} className={`bar-row ${wide ? "wide" : ""}`} title={tip}>
            {label}
            <div className="bar-track"><div className="bar-fill" style={{ "--w": `${(r.seconds / max) * 100}%` } as CSSProperties} /></div>
            <span className="bar-value">{duration(r.seconds)}</span>
          </div>
        );
      })}
    </div>
  );
}
