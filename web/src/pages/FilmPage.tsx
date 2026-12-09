import { useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, post, type Rating, type WorkMetadata, type WorkPage, type WorkSource, type Item } from "../api";
import { Art } from "../components/Art";
import { Empty, ErrorState, Menu, Notice, Progress, RailSection, StatusChip } from "../components/Bits";
import { ConfirmDialog } from "../components/Confirm";
import { Icon } from "../components/Icon";
import { clock, dateTime, duration, relative, sourceLabel, titleHref } from "../format";
import { go, libraryChanged, useApi, usePlay, useToasts } from "../hooks";
import { SessionsTable } from "./Library";

const msg = (e: unknown) => (e instanceof ApiError ? e.message : "The website could not reach its server.");

function fmtDate(v: number | string | null | undefined): string | null {
  if (v == null || v === "") return null;
  const d = typeof v === "number" ? new Date(v) : new Date(/^\d{4}-\d{2}-\d{2}$/.test(v) ? `${v}T00:00:00` : v);
  if (isNaN(d.getTime())) return typeof v === "string" ? v : null;
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

function ext(url: string, children: ReactNode, label?: string) {
  return <a href={url} target="_blank" rel="noopener noreferrer" aria-label={label}>{children}</a>;
}

// ------------------------------------------------------------------ page

export function FilmPage({ id }: { id: string | null }) {
  const valid = id !== null && /^\d+$/.test(id);
  const wp = useApi<WorkPage>(valid ? `/works/${id}` : null);
  // The slow, external half: independent of the page, so playback works even if it fails. Not refetched on library changes.
  const md = useApi<WorkMetadata>(valid ? `/works/${id}/metadata` : null, { live: false });

  // Merged or renamed films answer 409 "moved" / moved:true: follow to the canonical film (replace, not push).
  const movedTo = wp.error instanceof ApiError && wp.error.code === "moved" ? Number(wp.error.detail.work_id) : null;
  const mdMoved = md.data?.moved && md.data.work_id !== Number(id) ? md.data.work_id : null;
  const target = movedTo || mdMoved;
  useEffect(() => {
    if (target) go(`work/${target}`, { replace: true });
  }, [target]);

  if (!valid) return <ErrorState error={new Error("bad id")} />;
  if (target) return <FilmSkeleton hint="Following this film to its current page…" />;
  if (wp.error && !wp.data) {
    return (
      <>
        <BackButton />
        <ErrorState error={wp.error} retry={wp.reload} />
      </>
    );
  }
  if (!wp.data) return <FilmSkeleton />;
  return <Film wp={wp.data} md={md} />;
}

function BackButton() {
  return <button className="btn ghost small" onClick={() => history.back()} style={{ alignSelf: "flex-start" }}>
    <Icon name="back" size={15} />Back</button>;
}

function FilmSkeleton({ hint }: { hint?: string }) {
  return (
    <div aria-busy="true" aria-label="Loading" style={{ display: "contents" }}>
      <div className="skeleton" style={{ height: 360, borderRadius: "var(--radius-xl)" }} />
      {hint && <div className="faint">{hint}</div>}
      <div className="skeleton" style={{ height: 180 }} />
    </div>
  );
}

function Film({ wp, md }: { wp: WorkPage; md: ReturnType<typeof useApi<WorkMetadata>> }) {
  const m = md.data;
  const { work, state } = wp;
  const title = m?.title || work.title;
  const metaPending = md.loading && !m;
  const idStatus = m?.identity.status;

  return (
    <>
      <BackButton />
      <Hero wp={wp} m={m} title={title} pending={metaPending} />

      {m && idStatus && idStatus !== "matched" && (
        <Notice tone="warn">
          <b>{idStatus === "ambiguous" ? "Several films could match this one." : idStatus === "error" ? "Could not identify this film."
            : "This film is not identified yet."}</b>{" "}
          {m.identity.note ?? "Details from the web are limited; your activity and playback below are not affected."}
        </Notice>
      )}
      {wp.ambiguous.map((a, i) => <Notice key={i} tone="warn">{a}</Notice>)}
      {md.error && !m && (
        <div className="panel inline-error" role="alert">
          <span className="muted">Film details could not be loaded ({msg(md.error)}). Your activity and playback still work.</span>
          <button className="btn small" onClick={md.reload}><Icon name="refresh" size={14} />Retry</button>
        </div>
      )}
      {metaPending && <div className="faint film-hint" role="status"><Icon name="loader" size={14} className="spin" /> Fetching film details… the first time can take up to 20 seconds.</div>}

      <div className="film-cols">
        <div className="film-side">
          <WatchPanel wp={wp} />
          <Notes wp={wp} />
        </div>
        <div className="film-main">
          <RatingsSection m={m} pending={metaPending} />
          <PeopleSection m={m} pending={metaPending} />
          <TrailerSection m={m} pending={metaPending} />
          <ReviewsSection m={m} pending={metaPending} />
        </div>
      </div>

      {m && m.related.filter((g) => g.items.length > 0).map((g) => (
        <RailSection key={g.kind + g.title} title={g.title} posters link={<span className="faint">via {g.source}</span>}>
          {g.items.map((r, i) => <RelatedCard key={i} r={r} />)}
        </RailSection>
      ))}
      {metaPending && (
        <section className="section" aria-hidden="true">
          <div className="skeleton" style={{ height: 24, width: 200 }} />
          <div className="rail posters">{Array.from({ length: 6 }, (_, i) => <div key={i} className="skeleton poster" style={{ aspectRatio: "2 / 3" }} />)}</div>
        </section>
      )}

      <details className="film-fold">
        <summary><h2>Viewing sessions <span className="faint">({wp.sessions.length})</span></h2></summary>
        {wp.sessions.length ? <SessionsTable sessions={wp.sessions} showTitle /> : <div className="panel"><Empty icon="history" title="No sessions yet" /></div>}
        {wp.completions.length > 0 && (
          <div className="panel" style={{ padding: "14px 18px", marginTop: 14 }}>
            <h3 style={{ marginBottom: 8 }}>Completions</h3>
            <ul className="film-list">
              {wp.completions.map((c, i) => (
                <li key={i}>{dateTime(c.at)} <span className="faint">· {c.basis} · {c.source === "user" ? "marked by you" : c.source}</span></li>
              ))}
            </ul>
          </div>
        )}
        <p className="faint" style={{ marginTop: 12 }}>
          <a href={`#/media/${state.lead}?raw=1`}>Technical details →</a> (identity key, aliases, watched intervals)
        </p>
      </details>

      <Footer wp={wp} m={m} />
    </>
  );
}

// ------------------------------------------------------------------ hero

function Hero({ wp, m, title, pending }: { wp: WorkPage; m: WorkMetadata | null; title: string; pending: boolean }) {
  const backdrop = m?.backdrop ?? wp.backdrop;
  const poster = m?.poster ?? wp.artwork;
  const year = m?.year ?? wp.work.year;
  const original = m?.original_title && m.original_title !== title ? m.original_title : null;
  const dirs = m?.directors ?? [];
  return (
    <header className="film-hero">
      <div className="film-backdrop" aria-hidden="true">
        {backdrop ? <Art title={title} shape="banner" showTitle={false} priority image={backdrop} />
          : poster ? <img className="film-backdrop-blur" src={poster} alt="" /> : <Art title={title} shape="banner" showTitle={false} />}
      </div>
      <div className="film-hero-body">
        <div className="film-poster">
          <Art title={title} shape="poster" showTitle image={poster} fallback={wp.frame} frameBadge="Frame from your file" priority />
        </div>
        <div className="film-info">
          <div className="hero-eyebrow">Film</div>
          <h1 className="film-title">{title}{year ? <span className="film-year"> ({year})</span> : null}</h1>
          {original && <div className="muted">Original title: <i>{original}</i></div>}
          {dirs.length > 0 && <div className="muted">Directed by <b>{dirs.map((d) => d.name).join(", ")}</b></div>}
          {m?.tagline && <p className="film-tagline">{m.tagline}</p>}
          <div className="film-chips">
            {m?.runtime_minutes ? <span className="chip outline">{duration(m.runtime_minutes * 60)}</span> : null}
            {m?.genres.map((g) => <span key={g} className="chip">{g}</span>)}
            {m?.languages.slice(0, 3).map((l) => <span key={l} className="chip outline">{l}</span>)}
          </div>
          {pending ? (
            <div aria-hidden="true" className="film-skel"><div className="skeleton line" /><div className="skeleton line" /><div className="skeleton line" style={{ width: "60%" }} /></div>
          ) : m?.synopsis ? (
            <div className="film-synopsis">
              <p>{m.synopsis.text}</p>
              <div className="faint film-source">
                Synopsis: {m.synopsis.url ? ext(m.synopsis.url, m.synopsis.source) : m.synopsis.source}
                {m.synopsis.license ? ` · ${m.synopsis.license}` : ""}
              </div>
            </div>
          ) : m ? <p className="faint">No synopsis available for this film.</p> : null}
        </div>
      </div>
    </header>
  );
}

// ------------------------------------------------------------------ ratings

function metricValue(r: Rating): string | null {
  if (r.status !== "ok" || r.value == null) return null;
  if (r.scale === 100) return `${Math.round(r.value)}%`;
  if (r.scale === 5 || r.scale === 10) return r.value.toFixed(1);
  return r.display;
}

function Metric({ r, unit, name }: { r: Rating; unit: string; name?: string }) {
  const v = metricValue(r);
  const asOf = fmtDate(r.as_of);
  const site = r.label.startsWith("Rotten Tomatoes") ? "Rotten Tomatoes" : r.label;   // where the link goes
  return (
    <div className="rating-metric">
      {name && <div className="rating-name">{name}</div>}
      {v != null ? (
        <>
          <div className="rating-value">{v}</div>
          <div className="rating-unit">{unit}{r.votes ? ` · ${r.votes.toLocaleString()} votes` : ""}</div>
        </>
      ) : (
        <>
          <div className="rating-value off">Unavailable</div>
          {r.note && <div className="rating-unit">{r.note}</div>}
        </>
      )}
      {(r.via || asOf) && v != null && (
        <div className="faint rating-small">{[r.via ? `via ${r.via}` : null, asOf ? `as of ${asOf}` : null].filter(Boolean).join(" · ")}
          {r.dated && <> <span className="chip warn">may be out of date</span></>}</div>
      )}
      {r.url && ext(r.url, <>{v != null ? "View" : "Check"} on {site} <Icon name="arrow" size={12} /></>, `${r.label} on ${site}`)}
    </div>
  );
}

// Letterboxd's official ratings-histogram embed. Cross-origin, so we can only time it out, not inspect it.
function LetterboxdEmbed({ r, title }: { r: Rating; title: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [late, setLate] = useState(false);
  const offline = typeof navigator !== "undefined" && navigator.onLine === false;
  useEffect(() => {
    const el = box.current;
    if (!el || typeof IntersectionObserver === "undefined") { setNear(true); return; }
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { setNear(true); io.disconnect(); } }, { rootMargin: "200px" });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  useEffect(() => {
    if (!near || loaded || offline) return;
    const t = setTimeout(() => setLate(true), 15000);
    return () => clearTimeout(t);
  }, [near, loaded, offline]);
  return (
    <div className="rating-metric">
      <div className="lb-embed" ref={box}>
        {offline ? <div className="faint lb-note">Offline — Letterboxd's ratings chart can't load.</div>
          : late && !loaded ? <div className="faint lb-note">Letterboxd's ratings chart didn't load (offline, or third-party content is blocked).</div>
          : near && r.embed && (
            <>
              {!loaded && <div className="skeleton lb-skel" role="status"><span className="faint">Loading Letterboxd ratings…</span></div>}
              <iframe src={r.embed.url} width="100%" height={150} frameBorder={0} scrolling="no" loading="lazy"
                title={`Letterboxd ratings for ${title}`} referrerPolicy="strict-origin-when-cross-origin"
                sandbox="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox" onLoad={() => setLoaded(true)} />
            </>
          )}
      </div>
      {loaded && <div className="faint rating-small">Chart and weighted average by Letterboxd. Blank? Open it on Letterboxd.</div>}
      {r.url && ext(r.url, <>View on Letterboxd <Icon name="arrow" size={12} /></>, "Film on Letterboxd")}
    </div>
  );
}

function RatingsSection({ m, pending }: { m: WorkMetadata | null; pending: boolean }) {
  const [why, setWhy] = useState(false);
  if (pending) {
    return (
      <section className="section" aria-label="Ratings loading">
        <h2>Ratings</h2>
        <div className="rating-grid" aria-hidden="true">{Array.from({ length: 4 }, (_, i) => <div key={i} className="skeleton" style={{ height: 130 }} />)}</div>
      </section>
    );
  }
  if (!m) return null;
  const { ratings: r, weighted: w } = m;
  const ok = (x?: Rating | null) => !!x && (x.status === "ok" || x.status === "embed") && (x.status === "embed" ? !!x.embed : x.value != null);
  const rt = [ok(r.rt_tomatometer) && <Metric key="t" r={r.rt_tomatometer} unit="% of critics positive" name="Tomatometer" />,
    ok(r.rt_audience) && <Metric key="a" r={r.rt_audience} unit="% audience" name="Audience score" />].filter(Boolean);
  const missing = [!ok(r.letterboxd) && "Letterboxd", !ok(r.imdb) && "IMDb", r.tmdb && !ok(r.tmdb) && "TMDB",
    !rt.length && "Rotten Tomatoes"].filter(Boolean) as string[];
  if (!ok(r.letterboxd) && !ok(r.imdb) && !ok(r.tmdb) && !rt.length) {
    return <section className="section"><h2>Ratings</h2><p className="faint">No ratings found for this film yet.</p></section>;
  }
  return (
    <section className="section">
      <h2>Ratings</h2>
      <div className="rating-grid">
        {w.score != null && (
          <article className="rating-card weighted" aria-label="Combined score">
            <h3>Combined <span className="faint rating-small">approximate</span></h3>
            <div className="rating-value">{w.score.toFixed(1)}<span className="rating-of"> / 10</span></div>
            <div className="rating-unit">from {w.sources_used} sources</div>
            <button className="btn ghost small" aria-expanded={why} onClick={() => setWhy((v) => !v)}>
              {why ? "Hide" : "How it's calculated"}</button>
            {why && (
              <>
                <div style={{ overflowX: "auto" }}>
                  <table className="table compact">
                    <thead><tr><th>Source</th><th className="num">/10</th><th className="num">Weight</th><th className="num">Points</th></tr></thead>
                    <tbody>
                      {w.contributions.map((c) => (
                        <tr key={c.key}><td>{c.label}</td><td className="num">{c.normalised.toFixed(1)}</td>
                          <td className="num">{Math.round(c.effective_weight * 100)}%</td><td className="num">{c.points.toFixed(2)}</td></tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="muted film-explain">{w.explanation}</p>
                {w.missing.length > 0 && <p className="faint rating-small">Not counted (never treated as 0): {w.missing.map((x) => x.label).join(", ")}.</p>}
                <div className="faint rating-small">Not endorsed by Letterboxd, IMDb or Rotten Tomatoes.</div>
              </>
            )}
          </article>
        )}
        {ok(r.imdb) && <article className="rating-card" aria-label="IMDb rating"><h3>IMDb</h3><Metric r={r.imdb} unit="out of 10" /></article>}
        {rt.length > 0 && (
          <article className={`rating-card ${rt.length > 1 ? "two" : ""}`} aria-label="Rotten Tomatoes ratings">
            <h3>Rotten Tomatoes</h3>
            <div className="rating-pair">{rt}</div>
          </article>
        )}
        {ok(r.tmdb) && <article className="rating-card" aria-label="TMDB rating"><h3>TMDB</h3><Metric r={r.tmdb!} unit="out of 10 · TMDB users" /></article>}
        {ok(r.letterboxd) && (
          <article className="rating-card two" aria-label="Letterboxd rating">
            <h3>Letterboxd</h3>
            {r.letterboxd.status === "embed" && r.letterboxd.embed
              ? <LetterboxdEmbed r={r.letterboxd} title={m.title ?? "this film"} />
              : <Metric r={r.letterboxd} unit="out of 5" />}
          </article>
        )}
      </div>
      {missing.length > 0 && <div className="faint rating-small">No rating found on {missing.join(", ")}.</div>}
    </section>
  );
}

// ------------------------------------------------------------------ watch: one resume point, every copy

/** Your progress on the film and how to play it. The copies (My Drive, a hub site, a local file) share one resume
 * point: whichever was watched last; each plays from there. */
function WatchPanel({ wp }: { wp: WorkPage }) {
  const { state, work } = wp;
  const [busy, setBusy] = useState(false);
  const { push } = useToasts();
  const { play, busy: playing } = usePlay(libraryChanged);
  const lead = wp.sources.find((s) => s.is_lead) ?? wp.sources[0];
  const playable = wp.sources.filter((s) => s.play.web);
  const first = lead?.play.web ? lead : playable[0];
  const chipItem = { ...(lead ?? {}), status: state.status, completion_count: state.completion_count } as Item;
  const resumable = state.progress > 0 && !state.completed && state.resume_target > 0;
  const set = async (completed: boolean) => {
    setBusy(true);
    try {
      const r = await post<{ message: string }>(`/works/${work.id}/completed`, { completed });
      push({ kind: "success", title: completed ? "Marked completed" : "Manual mark removed", body: r.message });
      libraryChanged();
    } catch (e) {
      push({ kind: "error", title: "Could not change it", body: msg(e) }, 10000);
    } finally {
      setBusy(false);
    }
  };
  const facts = [
    state.last_watched_at ? `Last watched ${relative(state.last_watched_at)}${lead && wp.sources.length > 1 ? ` on ${sourceLabel(lead.origin, lead.provider)}` : ""}` : "Not watched yet",
    state.completion_count ? `completed ${state.completion_count > 1 ? `${state.completion_count}×` : ""}${state.last_completed_at ? ` ${relative(state.last_completed_at)}` : ""}`.replace("completed  ", "completed ") : null,
    state.viewing_seconds ? `${duration(state.viewing_seconds)} viewed` : null,
  ].filter(Boolean).join(" · ");
  return (
    <section className="panel film-panel" aria-labelledby="film-watch">
      <div className="watch-head">
        <h2 id="film-watch">Watch</h2>
        <span title={state.rule}><StatusChip item={chipItem} /></span>
        {state.completed_by === "manual" && <span className="chip outline">marked by you</span>}
      </div>
      {resumable && (
        <div className="film-progress">
          <Progress value={state.progress} thick />
          <span className="faint">{clock(state.resume_target)} of {clock(state.duration)}</span>
        </div>
      )}
      <div className="faint watch-facts">{facts}</div>
      <div className="toolbar">
        {first && (
          <button className="btn primary" disabled={!!playing} onClick={() => play({ media: { media_id: first.id } }, first.label)}>
            <Icon name="play" size={14} />{resumable ? `Resume ${clock(state.resume_target)}` : state.completed ? "Watch again" : "Play"}
          </button>
        )}
        {first && resumable && (
          <button className="btn icon-btn" disabled={!!playing} title="Start over" aria-label="Start over"
            onClick={() => play({ media: { media_id: first.id } }, first.label, { fromStart: true })}><Icon name="restart" size={15} /></button>
        )}
        {!state.completed && <button className="btn ghost" disabled={busy} onClick={() => set(true)}><Icon name="check" size={15} />Mark completed</button>}
        {state.manual_marks > 0 && <button className="btn ghost" disabled={busy} onClick={() => set(false)}>Undo completed</button>}
      </div>
      {wp.sources.length > 0 && (
        <div className="copies">
          <div className="copies-head faint">{wp.sources.length > 1 ? "Your copies · each continues from the same point" : "Your copy"}</div>
          {wp.sources.map((s) => <CopyRow key={s.id} s={s} workId={work.id} many={wp.sources.length > 1} play={play} busy={!!playing} />)}
        </div>
      )}
      {wp.sources.length === 0 && <p className="faint">No playable copy is recorded for this film.</p>}
    </section>
  );
}

function CopyRow({ s, workId, many, play, busy }: {
  s: WorkSource; workId: number; many: boolean; busy: boolean;
  play: ReturnType<typeof usePlay>["play"];
}) {
  const [open, setOpen] = useState(false);
  const [splitting, setSplitting] = useState(false);
  const { push } = useToasts();
  const split = async () => {
    setSplitting(true);
    try {
      const r = await post<{ work_id: number }>(`/works/${workId}/split`, { media_id: s.id });
      setOpen(false);
      push({ kind: "success", title: "Moved into its own film", body: s.label });
      libraryChanged();
      if (r.work_id && r.work_id !== workId) go(`work/${r.work_id}`);
    } catch (e) {
      push({ kind: "error", title: "Could not split it", body: msg(e) }, 10000);
    } finally {
      setSplitting(false);
    }
  };
  const video = s.show?.video;
  const label = sourceLabel(s.origin, s.provider);
  const file = s.files[0];
  return (
    <div className="copy-row">
      <div className="copy-main">
        <b>{label}</b>
        <span className="faint ellipsis" title={file ? file.path : undefined}>
          {file ? (file.exists ? file.path.split(/[\\/]/).pop() : "file missing") : s.last_watched_at ? `watched ${relative(s.last_watched_at)}` : ""}
        </span>
      </div>
      <div className="copy-actions">
        {s.play.web ? (
          <button className="btn small" disabled={busy} onClick={() => play({ media: { media_id: s.id } }, s.label)}>
            <Icon name="play" size={12} />Play</button>
        ) : <span className="faint" title={s.play.reason ?? ""}>not playable here</span>}
        <Menu label={`More for the ${label} copy`} items={[
          video && { label: "Choose a release", icon: "layers", onSelect: () => { location.hash = titleHref(video.provider, video.subject); } },
          many && { label: "Not the same film?", icon: "x", onSelect: () => setOpen(true) },
        ]} />
      </div>
      <ConfirmDialog open={open} title="Not the same film?" confirmLabel="Move to its own film" busy={splitting}
        onConfirm={split} onCancel={() => setOpen(false)}>
        <p>Take the <b>{label}</b> copy <b>{s.label}</b> out of this film and give it a film page of its own. Its history moves with it.</p>
      </ConfirmDialog>
    </div>
  );
}

// ------------------------------------------------------------------ notes

function Notes({ wp }: { wp: WorkPage }) {
  const current = wp.notes.find((n) => n.media_id === wp.note_target)?.note ?? "";
  const [draft, setDraft] = useState(current);
  const [busy, setBusy] = useState(false);
  const { push } = useToasts();
  useEffect(() => setDraft(current), [current, wp.note_target]);
  const save = async () => {
    setBusy(true);
    try {
      await post(`/media/${wp.note_target}/note`, { note: draft.trim() ? draft : null });
      push({ kind: "success", title: "Note saved" });
      libraryChanged();
    } catch (e) {
      push({ kind: "error", title: "Could not save the note", body: msg(e) }, 10000);
    } finally {
      setBusy(false);
    }
  };
  const others = wp.notes.filter((n) => n.media_id !== wp.note_target);
  const [editing, setEditing] = useState(false);
  if (!current && !others.length && !editing) {
    return <button className="btn ghost note-add" onClick={() => setEditing(true)}><Icon name="plus" size={15} />Add a note</button>;
  }
  return (
    <section className="panel film-panel" aria-labelledby="film-notes">
      <h2 id="film-notes">Notes</h2>
      {others.map((n) => (
        <div key={n.media_id} className="film-note">
          {wp.notes.length > 1 && <div className="faint">{sourceLabel(n.origin, n.provider)}</div>}
          <div style={{ whiteSpace: "pre-wrap" }}>{n.note}</div>
        </div>
      ))}
      <div className="field">
        <label htmlFor="film-note-text">{others.length ? "Your note on the main copy" : "Your note"}</label>
        <textarea id="film-note-text" className="input film-textarea" rows={3} maxLength={4000} value={draft}
          placeholder="Anything worth remembering about this film" onChange={(e) => setDraft(e.target.value)} />
      </div>
      <div className="toolbar">
        <button className="btn" disabled={busy || draft === current} onClick={save}>{busy ? "Saving…" : "Save note"}</button>
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ cast, details

function Avatar({ name, src, round }: { name: string; src: string | null; round?: boolean }) {
  const [bad, setBad] = useState(false);
  const initials = name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "?";
  return (
    <span className={`avatar ${round ? "round" : ""}`}>
      {src && !bad ? <img src={src} alt={name} loading="lazy" decoding="async" onError={() => setBad(true)} /> : <span aria-hidden="true">{initials}</span>}
    </span>
  );
}

function PeopleSection({ m, pending }: { m: WorkMetadata | null; pending: boolean }) {
  if (pending) {
    return (
      <section className="section" aria-hidden="true">
        <div className="skeleton" style={{ height: 24, width: 140 }} />
        <div className="cast-grid">{Array.from({ length: 6 }, (_, i) => <div key={i} className="skeleton" style={{ height: 150 }} />)}</div>
      </section>
    );
  }
  if (!m) return null;
  const links = Object.entries({ Letterboxd: m.links.letterboxd, IMDb: m.links.imdb, "Rotten Tomatoes": m.links.rotten_tomatoes,
    TMDb: m.links.tmdb, Wikidata: m.links.wikidata, Wikipedia: m.links.wikipedia }).filter(([, u]) => !!u) as [string, string][];
  const release = fmtDate(m.release_date);
  return (
    <>
      <section className="section">
        <h2>Cast &amp; crew</h2>
        {m.directors.length > 0 && (
          <div className="cast-grid">
            {m.directors.map((d) => (
              <div key={d.name + d.job} className="cast-card">
                <Avatar name={d.name} src={d.image} round /><b>{d.name}</b><span className="faint">{d.job || "Director"}</span>
              </div>
            ))}
          </div>
        )}
        {m.directing.length > 0 && <div className="muted">Also: {m.directing.map((d) => `${d.name} (${d.job})`).join(" · ")}</div>}
        {m.cast.length > 0 ? (
          <div className="cast-grid">
            {m.cast.map((c, i) => (
              <div key={c.name + i} className="cast-card">
                <Avatar name={c.name} src={c.image} round /><b>{c.name}</b>{c.character && <span className="faint">{c.character}</span>}
              </div>
            ))}
          </div>
        ) : m.directors.length === 0 && <p className="faint">No cast or crew information found for this film.</p>}
        {m.people_source && <div className="faint film-source">People: {m.people_source}</div>}
      </section>

      <section className="section">
        <h2>Details</h2>
        <div className="panel" style={{ padding: "16px 18px" }}>
          <dl className="kv">
            {release && <><dt>Release date</dt><dd>{release}</dd></>}
            {m.runtime_minutes ? <><dt>Runtime</dt><dd>{duration(m.runtime_minutes * 60)}</dd></> : null}
            {m.languages.length > 0 && <><dt>Languages</dt><dd>{m.languages.join(", ")}</dd></>}
            {m.countries.length > 0 && <><dt>Countries</dt><dd>{m.countries.join(", ")}</dd></>}
            {m.companies.length > 0 && <><dt>Production</dt><dd>{m.companies.join(", ")}</dd></>}
            {links.length > 0 && <><dt>Elsewhere</dt><dd className="film-links">{links.map(([n, u]) => <span key={n}>{ext(u, n, `${n} page for this film`)}</span>)}</dd></>}
          </dl>
          {!release && !m.runtime_minutes && m.languages.length === 0 && m.countries.length === 0 && m.companies.length === 0 && links.length === 0 &&
            <p className="faint" style={{ margin: 0 }}>No further details found.</p>}
          {m.facts_source && <div className="faint film-source" style={{ marginTop: 10 }}>Facts: {m.facts_source}</div>}
        </div>
      </section>
    </>
  );
}

// ------------------------------------------------------------------ trailer, reviews

function TrailerSection({ m, pending }: { m: WorkMetadata | null; pending: boolean }) {
  if (pending) return <section className="section" aria-hidden="true"><div className="skeleton" style={{ height: 24, width: 120 }} /><div className="skeleton backdrop" /></section>;
  if (!m) return null;
  const t = m.trailer;
  return (
    <section className="section">
      <h2>Trailer</h2>
      {t ? (
        <a className="trailer" href={t.url} target="_blank" rel="noopener noreferrer" aria-label={`Watch the trailer on ${t.site || "YouTube"} (opens in a new tab)`}>
          <Art title={t.name} shape="backdrop" showTitle={false} image={t.thumbnail}>
            <div className="play-hover" style={{ opacity: 1 }}><span className="play-disc"><Icon name="play" size={22} /></span></div>
          </Art>
          <div className="faint">{t.name} · {t.site || "YouTube"}</div>
        </a>
      ) : <p className="faint">No trailer found.</p>}
    </section>
  );
}

function ReviewsSection({ m, pending }: { m: WorkMetadata | null; pending: boolean }) {
  if (pending) return <section className="section" aria-hidden="true"><div className="skeleton" style={{ height: 24, width: 120 }} /><div className="skeleton" style={{ height: 110 }} /></section>;
  if (!m) return null;
  const rv = m.reviews;
  if (!rv.items.length && !rv.elsewhere.length) return null;
  return (
    <section className="section">
      <h2>Reviews</h2>
      {rv.items.length > 0 ? (
        <div className="review-grid">
          {rv.items.map((r, i) => (
            <article key={i} className="review-card">
              <div className="review-head"><b>{r.author}</b>
                <span className="faint">{r.source}{fmtDate(r.created_at) ? ` · ${fmtDate(r.created_at)}` : ""}</span>
                {r.rating != null && <span className="chip accent">{r.rating}/{r.rating_scale}</span>}</div>
              <p>{r.excerpt}</p>
              {r.url && ext(r.url, "Read full review", `Read the full review by ${r.author}`)}
            </article>
          ))}
        </div>
      ) : null}
      {rv.elsewhere.length > 0 && (
        <div className="film-links">{rv.items.length === 0 && <span className="faint">Read reviews on</span>}
          {rv.elsewhere.map((e) => <span key={e.url}>{ext(e.url, e.label.replace(/ reviews?$/i, ""))}</span>)}</div>
      )}
    </section>
  );
}

function RelatedCard({ r }: { r: WorkMetadata["related"][number]["items"][number] }) {
  const body = (
    <>
      <Art title={r.title} shape="poster" image={r.poster} showTitle>
        {r.work_id != null && <span className="art-kind"><span className="chip good">In your library</span></span>}
      </Art>
      <div className="card-body">
        <div className="card-title ellipsis">{r.title}</div>
        {r.year ? <div className="faint">{r.year}</div> : null}
      </div>
    </>
  );
  if (r.work_id != null) return <a className="card" href={`#/work/${r.work_id}`} title={r.title}>{body}</a>;
  if (r.url) return <a className="card" href={r.url} target="_blank" rel="noopener noreferrer" title={`${r.title} (opens in a new tab)`}>{body}</a>;
  return <div className="card" title={r.title}>{body}</div>;
}

// ------------------------------------------------------------------ footer

function Footer({ wp, m }: { wp: WorkPage; m: WorkMetadata | null }) {
  void wp;
  if (!m) return null;
  const imdb = m.ratings.imdb.status === "ok" && /imdb datasets/i.test(m.ratings.imdb.via ?? "");
  return (
    <details className="film-footer film-fold">
      <summary><h2>About this data</h2></summary>
      {m.stale && <div className="faint">Showing saved details; they could not be refreshed just now.</div>}
      <ul className="provider-list">
        {m.providers.map((p) => (
          <li key={p.name}><b>{p.name}</b> <span className={`chip ${p.status === "ok" || p.status === "embed" ? "good" : p.status === "error" ? "warn" : "outline"}`}>{p.status.replace("_", " ")}</span>
            {p.note && <span className="faint"> {p.note}</span>}</li>
        ))}
        {m.problems.map((p, i) => <li key={`p${i}`} className="faint">{p.provider}: {p.error}{p.stale ? " (showing older data)" : ""}</li>)}
      </ul>
      <div className="faint film-attrib">
        <p>Data: Wikidata (CC0), Wikipedia (CC BY-SA)</p>
        {imdb && <p>IMDb ratings: Information courtesy of IMDb (https://www.imdb.com). Used with permission.</p>}
        {m.tmdb_used && <p className="tmdb-attrib"><img src="/tmdb-logo.svg" alt="TMDB" height={12} /> This product uses the TMDB API but is not endorsed or certified by TMDB.</p>}
        {m.ratings.letterboxd.status === "embed" && <p>Letterboxd ratings chart: embedded from Letterboxd (embed.letterboxd.com).</p>}
        <p>Custom weighted score is not endorsed by Letterboxd, IMDb or Rotten Tomatoes.</p>
      </div>
    </details>
  );
}
