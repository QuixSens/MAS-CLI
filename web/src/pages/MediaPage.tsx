import { useEffect, useState, type CSSProperties } from "react";
import { post, type MediaDetail } from "../api";
import { Art } from "../components/Art";
import { ErrorState, Loading, Notice, OriginChip, StatusChip } from "../components/Bits";
import { isApp, isPhone } from "../tv/tv";
import { Icon } from "../components/Icon";
import { PlayButtons, RemoveFromHistory } from "../components/Media";
import { clock, dateTime, duration, percent, relative, sourceLabel, titleHref } from "../format";
import { go, libraryChanged, useApi, useToasts } from "../hooks";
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
      const r = await post<{ message: string }>(`/media/${data.id}/watched`, { watched });
      push({ kind: "success", title: watched ? "Marked as watched" : "Manual mark removed", body: r.message });
      libraryChanged();
      reload();
    } catch (x) {
      push({ kind: "error", title: "Could not change it", body: (x as Error).message });
    } finally {
      setBusy(false);
    }
  };
  const addToWatchlist = async () => {
    try {
      await post("/watchlist", { media_id: data.id });
      push({ kind: "success", title: "Added to your watchlist", body: data.label });
    } catch (x) {
      push({ kind: "error", title: "Could not add it", body: (x as Error).message });
    }
  };
  const manual = data.completions.some((c) => c.source === "user");
  const isSeries = data.kind === "series";
  return (
    <>
      <button className="btn ghost small" onClick={() => history.back()} style={{ alignSelf: "flex-start" }}>
        <Icon name="back" size={15} />Back</button>
      <section className="detail-head">
        <Art title={data.label} shape="poster" showTitle={false} image={data.artwork} fallback={data.frame} />
        <div className="detail-meta">
          <div className="card-meta" style={{ flexWrap: "wrap" }}>
            <OriginChip origin={data.origin} provider={data.provider} /><StatusChip item={data} />
            {data.provisional && <span className="chip warn">Unconfirmed identity</span>}
            <span className="chip outline">{data.kind}</span>
          </div>
          <h1>{data.label}</h1>
          {data.show?.anime != null && (
            <a className="link-button" href={`#/anime/${data.show.anime}`}>Open the show: episodes, sources, sub/dub →</a>
          )}
          {data.show?.video && (
            <a className="link-button" href={titleHref(data.show.video.provider, data.show.video.subject)}>Open the title: episodes, releases, audio →</a>
          )}
          {data.copies.length > 0 && (
            <div className="faint">Also watched on: {data.copies.map((c, i) => (
              <span key={c.media_id}>{i > 0 && " · "}
                <a href={`#/media/${c.media_id}`}>{sourceLabel(c.origin, c.provider)}</a> ({relative(c.last_watched_at)})</span>
            ))}</div>
          )}
          {!isSeries && (
            <>
              <div className="facts">
                <Fact label="Resume at" value={clock(data.resume_target)} />
                <Fact label="Length" value={clock(data.duration)} />
                <Fact label="Seen" value={percent(data.coverage)} />
                <Fact label="Viewing time" value={duration(data.viewing_seconds)} />
                <Fact label="Sessions" value={String(data.session_count)} />
                <Fact label="Completed" value={data.completion_count ? `×${data.completion_count}` : "no"} />
              </div>
              <Coverage d={data} />
            </>
          )}
          <div className="toolbar">
            {!isSeries && <PlayButtons item={data} onDone={reload} />}
            {!isSeries && !data.watched && <button className="btn" disabled={busy} onClick={() => mark(true)}><Icon name="check" size={15} />Mark watched</button>}
            {manual && <button className="btn ghost" disabled={busy} onClick={() => mark(false)}>Remove manual mark</button>}
            <button className="btn ghost" onClick={addToWatchlist}><Icon name="bookmark" size={15} />Add to watchlist</button>
            {(data.last_watched_at != null || data.session_count > 0 || isSeries) && <RemoveFromHistory item={data} onDone={reload} />}
          </div>
          {data.work_id != null && (
            <a className="link-button" href={`#/work/${data.work_id}`}>Film page →</a>
          )}
          {data.note && <div className="notice"><Icon name="info" size={16} /><div><b>Your note</b><div style={{ whiteSpace: "pre-wrap" }}>{data.note}</div></div></div>}
          {data.provisional && <Notice tone="warn">This title was identified from its file name only. Its history is kept;{" "}
            {isApp() ? <>correct it on the PC.</> : <>correct it with <code>.\watch.ps1 media edit {data.id}</code> or <code>media link</code> (identity fixes in the website come later).</>}</Notice>}
        </div>
      </section>

      {data.children.length > 0 && (
        <section className="section">
          <h2>Episodes in your history</h2>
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
          <h2>Viewing sessions</h2>
          <SessionsTable sessions={data.sessions} />
        </section>
      )}

      {!isPhone() && <section className="section">
        <h2>Identity</h2>
        <div className="panel" style={{ padding: "16px 18px" }}>
          <dl className="kv">
            <dt>Identity key</dt><dd className="mono">{data.identity_key}</dd>
            {data.sources.map((s, i) => (
              <span key={i} style={{ display: "contents" }}>
                <dt>{s.kind === "file" ? "File" : "Source"}</dt>
                <dd className="mono">{s.locator}{!s.replayable && <span className="faint"> (not replayable)</span>}</dd>
              </span>
            ))}
            {data.aliases.length > 1 && <><dt>Also known as</dt><dd>{data.aliases.join(" · ")}</dd></>}
            {data.external_ids.map((x) => <span key={x.namespace} style={{ display: "contents" }}><dt>{x.namespace}</dt><dd className="mono">{x.value}</dd></span>)}
            {data.completions.length > 0 && <><dt>Completed</dt><dd>{data.completions.map((c) => `${dateTime(c.at)} (${c.basis})`).join(", ")}</dd></>}
          </dl>
        </div>
      </section>}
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
      <label>Watched parts <span className="faint">(natural playback only - seeks skip ahead without counting)</span></label>
      <div className="coverage" title={`${percent(d.coverage)} of the title actually played`}>
        {d.coverage_intervals.map(([a, b], i) => (
          <span key={i} style={{ "--l": pct(a), "--w": pct(b - a) } as CSSProperties} title={`${clock(a)}–${clock(b)}`} />
        ))}
        {d.resume_target > 0 && <i style={{ "--l": pct(d.resume_target) } as CSSProperties} title={`Resume at ${clock(d.resume_target)}`} />}
      </div>
    </div>
  );
}
