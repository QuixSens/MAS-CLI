import { useState, type ReactNode } from "react";
import { ApiError, post, type Item, type UpNextItem } from "../api";
import { alsoOn, clock, displayTitle, duration, episodeTag, findHref, itemHref, relative, remaining, showHref, sourceLabel } from "../format";
import { libraryChanged, usePlay, useToasts } from "../hooks";
import { isPhone, isTv } from "../tv/tv";
import { Art } from "./Art";
import { EpisodeChip, OriginChip, positionText, Progress, StatusChip } from "./Bits";
import { ConfirmDialog } from "./Confirm";
import { Icon } from "./Icon";

interface Removed { label: string; sessions: number; sources: number; whole_show: boolean }

/** Remove a title's viewing history - every source's copy of it - after a confirmation. */
export function RemoveFromHistory({ item, onDone, compact }: { item: Item; onDone?: () => void; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const { push } = useToasts();
  const ep = episodeTag(item);
  const name = displayTitle(item);
  const what = ep && !show ? `${name} · ${ep}` : name;
  const sources = [...new Set([sourceLabel(item.origin, item.provider), ...item.copies.map((c) => sourceLabel(c.origin, c.provider))])];
  const confirm = async () => {
    setBusy(true);
    try {
      const r = await post<Removed>(`/media/${item.id}/remove`, { show });
      setOpen(false);
      push({ kind: "success", title: "Removed from your history",
        body: `${r.label} · ${r.sessions} session${r.sessions === 1 ? "" : "s"}${r.sources > 1 ? ` from ${r.sources} sources` : ""}` });
      libraryChanged();
      onDone?.();
    } catch (e) {
      push({ kind: "error", title: "Could not remove it", body: e instanceof ApiError ? e.message : "The website could not reach its server." }, 10000);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <button className={`btn ghost danger ${compact ? "small" : ""}`} onClick={() => { setShow(false); setOpen(true); }}
        aria-label={`Remove ${what} from history`} title="Remove from history">
        <Icon name="trash" size={15} />{compact ? (isTv() ? "Remove" : "") : "Remove from history"}
      </button>
      <ConfirmDialog open={open} title="Remove from history?" confirmLabel="Remove" danger busy={busy}
        onConfirm={confirm} onCancel={() => setOpen(false)}>
        <p><b>{what}</b></p>
        <p className="muted">Deletes its viewing sessions, resume position, completion marks and the viewing time
          they add to your statistics{sources.length > 1 ? <> - from <b>{sources.join(" and ")}</b></> : null}, here and in
          the app's own history. The title stays findable and playable; watching it again starts a fresh history.
          A backup of the database is made first.</p>
        {ep && (
          <label className="toggle"><input type="checkbox" checked={show} disabled={busy} onChange={(e) => setShow(e.target.checked)} />
            Remove every episode of {name}</label>
        )}
      </ConfirmDialog>
    </>
  );
}

/** Can this item be marked completed from a list? Films go through their work, episodes/videos directly. */
export function canMarkCompleted(item: Item): boolean {
  return item.status !== "watched" && (item.work_id != null || item.kind === "episode" || item.kind === "movie" || item.kind === "video");
}

/** A compact "Mark completed" check button; the server decides whether anything changed. */
export function MarkCompleted({ item, onDone, label }: { item: Item; onDone?: () => void; label?: boolean }) {
  const [busy, setBusy] = useState(false);
  const { push } = useToasts();
  if (!canMarkCompleted(item)) return null;
  const name = [displayTitle(item), episodeTag(item)].filter(Boolean).join(" · ");
  const run = async () => {
    setBusy(true);
    try {
      const r = item.work_id != null
        ? await post<{ message: string }>(`/works/${item.work_id}/completed`, { completed: true })
        : await post<{ message: string }>(`/media/${item.id}/watched`, { watched: true });
      push({ kind: "success", title: "Marked as watched", body: `${name} · ${r.message}` });
      libraryChanged();
      onDone?.();
    } catch (e) {
      push({ kind: "error", title: "Could not mark it completed", body: e instanceof ApiError ? e.message : "The website could not reach its server." }, 10000);
    } finally {
      setBusy(false);
    }
  };
  return (
    <button className="btn ghost small" disabled={busy} onClick={run}
      aria-label={`Mark ${name} completed`} title="Mark completed">
      <Icon name="check" size={15} />{label ? "Mark completed" : isTv() ? "Mark watched" : ""}
    </button>
  );
}

export function PlayButtons({ item, onDone, compact }: { item: Item; onDone?: () => void; compact?: boolean }) {
  const { play, busy } = usePlay(onDone);
  if (!item.play.web) {
    const find = isPhone() ? findHref(item) : null;
    if (find) return <a className={`btn ${compact ? "small" : ""}`} href={find} title={item.play.reason ?? ""}><Icon name="search" size={14} />Find a source</a>;
    return <span className="faint" title={item.play.reason ?? ""}>{compact ? "Play in its app" : item.play.reason}</span>;
  }
  const target = { media: { media_id: item.id } };
  const resumable = item.resume_target > 0;
  return (
    <div className="card-actions">
      <button className={`btn primary ${compact ? "small" : ""}`} disabled={!!busy}
        onClick={() => play(target, item.label)}>
        <Icon name="play" size={14} />{resumable ? `Resume ${clock(item.resume_target)}` : "Play"}
      </button>
      {resumable && (
        <button className={`btn ${compact ? "small" : ""}`} disabled={!!busy} title="Play from the beginning"
          onClick={() => play(target, item.label, { fromStart: true })}>
          <Icon name="restart" size={15} />{compact && !isTv() ? "" : "Start over"}
        </button>
      )}
    </div>
  );
}

/** Tooltip: the series title plus the episode tag, e.g. "Frieren · S01E14". */
const tip = (item: Item) => [displayTitle(item), episodeTag(item)].filter(Boolean).join(" · ");

/** Landscape card for Continue Watching. */
export function ContinueCard({ item, onDone }: { item: Item; onDone?: () => void }) {
  const { play, busy } = usePlay(onDone);
  const left = remaining(item.resume_target, item.duration);
  const find = isPhone() ? findHref(item) : null;
  return (
    <article className="card">
      <Art title={displayTitle(item)} shape="backdrop" showTitle={false} image={item.backdrop ?? item.artwork} fallback={item.frame}>
        <span className="art-kind"><OriginChip origin={item.origin} provider={item.provider} /></span>
        <div className={`play-hover ${item.play.web ? "" : "off"}`}>
          <button className="play-disc" disabled={!item.play.web || !!busy}
            aria-label={item.play.web ? `Resume ${item.label}` : (item.play.reason ?? "Not playable here")}
            title={item.play.web ? `Resume at ${clock(item.resume_target)}` : (item.play.reason ?? "")}
            onClick={() => play({ media: { media_id: item.id } }, item.label)}>
            <Icon name="play" size={22} />
          </button>
        </div>
        <div className="overlay-progress"><Progress value={item.progress} /></div>
      </Art>
      <div className="card-body">
        <a className="card-title ellipsis" href={itemHref(item)} title={tip(item)}>{displayTitle(item)}</a>
        <div className="card-meta continue-meta">
          <EpisodeChip item={item} />
          <span className="nowrap">{clock(item.resume_target)} / {clock(item.duration)}</span>
          {left && <span className="faint ellipsis">· {left}</span>}
          <span style={{ flex: 1 }} />
          <MarkCompleted item={item} onDone={onDone} />
        </div>
        {!item.play.web && (find ? <a className="link-button" href={find}>Find a source that plays here</a>
          : <div className="faint ellipsis" title={item.play.reason ?? ""}>{item.play.reason}</div>)}
      </div>
    </article>
  );
}

/** The next episode of a show whose latest episode was finished. Anime plays from here;
 * other shows open their page, because only the provider knows whether the episode exists. */
export function UpNextCard({ item, onDone }: { item: UpNextItem; onDone?: () => void }) {
  const { play, busy } = usePlay(onDone);
  const anime = item.show?.anime ?? null;
  const n = item.next_episode;
  const what = `${displayTitle(item)} · ${item.season ? `S${String(item.season).padStart(2, "0")}E${String(n).padStart(2, "0")}` : `Episode ${n}`}`;
  return (
    <article className="card">
      <Art title={displayTitle(item)} shape="backdrop" showTitle={false} image={item.backdrop ?? item.artwork} fallback={item.frame}>
        <span className="art-kind"><OriginChip origin={item.origin} provider={item.provider} /></span>
        {anime != null && n != null && (
          <div className="play-hover">
            <button className="play-disc" disabled={!!busy} aria-label={`Play ${what}`} title={`Play ${what}`}
              onClick={() => play({ anime: { anilist: anime, episode: n } }, what)}>
              <Icon name="play" size={22} />
            </button>
          </div>
        )}
      </Art>
      <div className="card-body">
        <a className="card-title ellipsis" href={showHref(item)} title={what}>{displayTitle(item)}</a>
        <div className="card-meta">
          <span className="nowrap">{item.season ? `S${item.season} E${n}` : `Episode ${n}`}</span>
          <span className="faint ellipsis">· finished {relative(item.last_watched_at)}</span>
        </div>
      </div>
    </article>
  );
}

/** Compact poster card (recently watched rail). */
export function PosterCard({ item }: { item: Item }) {
  return (
    <a className="card" href={showHref(item)} title={displayTitle(item)}>
      <Art title={displayTitle(item)} shape="poster" image={item.artwork} fallback={item.frame} showTitle={false}>
        {item.progress > 0 && !item.watched && <div className="overlay-progress"><Progress value={item.progress} /></div>}
      </Art>
      <div className="card-body">
        <div className="card-title ellipsis">{displayTitle(item)}</div>
        <div className="card-meta"><StatusChip item={item} /><OriginChip origin={item.origin} provider={item.provider} /></div>
        <div className="faint ellipsis">{episodeTag(item) ? `${episodeTag(item)} · ` : ""}{relative(item.last_watched_at)}</div>
      </div>
    </a>
  );
}

export function ItemRow({ item, onDone, extra }: { item: Item; onDone?: () => void; extra?: ReactNode }) {
  return (
    <div className="row">
      <Art title={displayTitle(item)} shape="thumb" image={item.thumb ?? item.artwork} fallback={item.frame} />
      <div className="row-title">
        <a href={itemHref(item)} className="ellipsis" title={tip(item)}><b>{displayTitle(item)}</b></a>
        <div className="card-meta">
          <EpisodeChip item={item} />
          <OriginChip origin={item.origin} provider={item.provider} />
          <StatusChip item={item} />
          {item.copies.length > 0 && <span className="chip outline" title={`Also watched on ${alsoOn(item)}`}>Also on {alsoOn(item)}</span>}
          {item.provisional && <span className="chip warn" title="Identified from the file name only">Unconfirmed</span>}
        </div>
      </div>
      <div className="row-progress">
        <span>{positionText(item, clock)} · seen {Math.round(item.coverage * 100)}%</span>
        <Progress value={item.watched ? 1 : item.progress} tone={item.watched ? "good" : undefined} />
      </div>
      <div className="muted col-optional" title="Viewing time (pauses and seeks excluded)">{duration(item.viewing_seconds)}</div>
      <div className="faint col-optional nowrap">{relative(item.last_watched_at)}</div>
      <div className="row-actions">{extra ?? <PlayButtons item={item} onDone={onDone} compact />}<MarkCompleted item={item} onDone={onDone} /></div>
    </div>
  );
}
