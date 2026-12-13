import { said } from "../wording";
import { useEffect, useState, type CSSProperties } from "react";
import { post, type MediaDetail } from "../api";
import { Art } from "../components/Art";
import { ErrorState, Loading, OriginChip, StatusChip } from "../components/Bits";
import { Icon } from "../components/Icon";
import { PlayButtons, RemoveFromHistory } from "../components/Media";
import { clock, duration, percent, titleHref } from "../format";
import { go, libraryChanged, useApi, useToasts } from "../hooks";
import { isTv } from "../tv/tv";
import { SessionsTable } from "./Library";

export function MediaPage({ id, raw }: { id: string | null; raw?: boolean }) {
  const valid = id !== null && /^\d+$/.test(id);
  const { data, error, loading, reload } = useApi<MediaDetail>(valid ? `/media/${id}` : null);
  const { push } = useToasts();
  const [busy, setBusy] = useState(false);
  // A film has one page for all its copies: send the visitor there (replace, so Back skips this hop).
  const filmId = !raw && data?.kind === "movie" ? data.work_id : null;
  useEffect(() => {
    if (filmId != null) go(`work/${filmId}`, { replace: true });
  }, [filmId]);
  if (!valid) return <ErrorState error={new Error("bad id")} />;
  if (error) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <Loading rows={6} />;
  if (!data || filmId != null) return null;

  const mark = async (watched: boolean) => {
    setBusy(true);
    try {
      await post(`/media/${data.id}/watched`, { watched });
      push({ kind: "success", title: watched ? "Marked as watched" : "Mark removed", body: data.label });
      libraryChanged();
      reload();
    } catch (x) {
      push({ kind: "error", title: "Could not change it", body: said(x) });
    } finally {
      setBusy(false);
    }
  };
  const addToWatchlist = async () => {
    try {
      await post("/watchlist", { media_id: data.id });
      push({ kind: "success", title: "Added to your watchlist", body: data.label });
    } catch (x) {
      push({ kind: "error", title: "Could not add it", body: said(x) });
    }
  };
  const manual = data.completions.some((c) => c.source === "user");
  const isSeries = data.kind === "series";
  return (
    <>
      {isTv() && <button className="btn ghost small" onClick={() => history.back()} style={{ alignSelf: "flex-start" }}>
        <Icon name="back" size={15} />Back</button>}
      <section className="detail-head">
        <Art title={data.label} shape="poster" showTitle={false} image={data.artwork} fallback={data.frame} />
        <div className="detail-meta">
          <div className="card-meta" style={{ flexWrap: "wrap" }}>
            <OriginChip origin={data.origin} provider={data.provider} /><StatusChip item={data} />
          </div>
          <h1>{data.label}</h1>
          {data.show?.anime != null && (
            <a className="link-button" href={`#/anime/${data.show.anime}`}>All episodes →</a>
          )}
          {data.show?.video && (
            <a className="link-button" href={titleHref(data.show.video.provider, data.show.video.subject)}>{data.kind === "movie" ? "View title →" : "All episodes →"}</a>
          )}
          {!isSeries && (
            <>
              <div className="facts">
                <Fact label="Resume at" value={clock(data.resume_target)} />
                <Fact label="Length" value={clock(data.duration)} />
                <Fact label="Watched" value={percent(data.coverage)} />
                <Fact label="Watch time" value={duration(data.viewing_seconds)} />
                {data.completion_count > 1 && <Fact label="Times watched" value={String(data.completion_count)} />}
              </div>
              <Coverage d={data} />
            </>
          )}
          <div className="toolbar">
            {!isSeries && <PlayButtons item={data} onDone={reload} />}
            {!isSeries && !data.watched && <button className="btn" disabled={busy} onClick={() => mark(true)}><Icon name="check" size={15} />Mark watched</button>}
            {manual && <button className="btn ghost" disabled={busy} onClick={() => mark(false)}>Undo watched</button>}
            <button className="btn ghost" onClick={addToWatchlist}><Icon name="bookmark" size={15} />Add to watchlist</button>
            {(data.last_watched_at != null || data.session_count > 0 || isSeries) && <RemoveFromHistory item={data} onDone={reload} />}
          </div>
          {data.work_id != null && (
            <a className="link-button" href={`#/work/${data.work_id}`}>View title →</a>
          )}
          {data.note && <div className="notice"><Icon name="info" size={16} /><div><b>Your note</b><div style={{ whiteSpace: "pre-wrap" }}>{data.note}</div></div></div>}
        </div>
      </section>

      {data.children.length > 0 && (
        <section className="section">
          <h2>Episodes you watched</h2>
          <div className="panel list">
            {data.children.map((c) => (
              <a key={c.id} className="row child" href={`#/media/${c.id}`} style={{ gridTemplateColumns: "1fr auto" }}>
                <span className="ellipsis">{c.label}</span><Icon name="arrow" size={16} />
              </a>
            ))}
          </div>
        </section>
      )}

      {data.sessions.length > 0 && (
        <section className="section">
          <h2>Watch history</h2>
          <SessionsTable sessions={data.sessions} />
        </section>
      )}

    </>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return <div className="fact"><b>{value}</b><span>{label}</span></div>;
}

function Coverage({ d }: { d: MediaDetail }) {
  if (!d.duration) return null;
  const pct = (s: number) => `${Math.max(0, Math.min(100, (s / d.duration!) * 100))}%`;
  return (
    <div className="field">
      <label>Watched parts</label>
      <div className="coverage" title={`${percent(d.coverage)} watched`}>
        {d.coverage_intervals.map(([a, b], i) => (
          <span key={i} style={{ "--l": pct(a), "--w": pct(b - a) } as CSSProperties} title={`${clock(a)}–${clock(b)}`} />
        ))}
        {d.resume_target > 0 && <i style={{ "--l": pct(d.resume_target) } as CSSProperties} title={`Resume at ${clock(d.resume_target)}`} />}
      </div>
    </div>
  );
}
