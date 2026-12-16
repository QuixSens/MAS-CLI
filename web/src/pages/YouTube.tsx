// YouTube: search, shows (playlists) with their episodes, following them; everything plays in our own player.
import { useEffect, useRef, useState } from "react";
import { post } from "../api";
import { Art } from "../components/Art";
import { Empty, ErrorState, Loading, Progress } from "../components/Bits";
import { Icon } from "../components/Icon";
import { duration, remaining } from "../format";
import { go, useApi, usePlay, useToasts } from "../hooks";
import { said } from "../wording";

interface Video { id: string; title: string; channel: string | null; duration: number | null; views?: number | null; thumb: string | null;
  media_id?: number; position?: number; watched?: boolean }
interface Episode extends Video { season: number; episode: number; name: string }
interface Show { list: string; title: string; channel: string | null; thumb: string | null; following?: boolean; new?: number }
interface Found { shows: Show[]; videos: Video[] }
interface Upload extends Video { published: string; channel_id: string }
interface Chan { channel: string; title: string; avatar: string | null; new: number; latest: string }
interface Subs { channels: Chan[] }
interface ChannelPage { channel: string; title: string; avatar: string | null; page: number; total: number | null; videos: Upload[]; more: boolean }
const isChannel = (id: string) => /^UC[\w-]{22}$/.test(id);

const ago = (iso: string) => {
  const d = (Date.now() - Date.parse(iso)) / 1000;
  if (!isFinite(d)) return null;
  const [n, u] = d < 3600 ? [Math.max(1, Math.round(d / 60)), "minute"] : d < 86400 ? [Math.round(d / 3600), "hour"]
    : d < 86400 * 30 ? [Math.round(d / 86400), "day"] : d < 86400 * 365 ? [Math.round(d / 86400 / 30), "month"] : [Math.round(d / 86400 / 365), "year"];
  return `${n} ${u}${n === 1 ? "" : "s"} ago`;
};
interface ShowPage { list: string; title: string; channel: string | null; description: string; art: string | null; following: boolean; episodes: Episode[] }

const views = (n: number | null | undefined) =>
  n == null ? null : n >= 1e9 ? `${(n / 1e9).toFixed(1)}B views` : n >= 1e6 ? `${(n / 1e6).toFixed(1)}M views` : n >= 1e3 ? `${Math.round(n / 1e3)}K views` : `${n} views`;

export function YouTubePage({ query, list }: { query: URLSearchParams; list?: string }) {
  return list ? (isChannel(list) ? <YouTubeChannel id={list} /> : <YouTubeShow list={list} />) : <YouTubeHome q={(query.get("q") ?? "").trim()} />;
}

function YouTubeHome({ q }: { q: string }) {
  const [text, setText] = useState(q);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => setText(q), [q]);
  const found = useApi<Found>(q ? `/youtube/search?q=${encodeURIComponent(q)}` : null, { live: false, cache: true });
  const following = useApi<{ items: Show[] }>(q ? null : "/youtube/following", { live: false });
  const subs = useApi<Subs>(q ? null : "/youtube/subscriptions", { live: false });
  const [manage, setManage] = useState(false);
  const { play, busy } = usePlay();
  const hasSubs = !!subs.data?.channels.length;
  return (
    <div className="page page-search">
      <form className="search-big" onSubmit={(e) => { e.preventDefault(); input.current?.blur(); const t = text.trim(); go(t ? `youtube?q=${encodeURIComponent(t)}` : "youtube"); }}>
        <Icon name="youtube" size={26} />
        <input ref={input} value={text} onChange={(e) => setText(e.target.value)} placeholder="Search YouTube" aria-label="Search YouTube" enterKeyHint="search" />
        {text && <button type="button" className="round small" aria-label="Clear" onClick={() => { setText(""); input.current?.focus(); }}><Icon name="x" size={14} /></button>}
      </form>
      <div className="results">
        {!q && hasSubs && <Subscriptions subs={subs.data!} manage={manage} setManage={setManage} reload={subs.reload} />}
        {!q && following.data && following.data.items.length > 0 && (
          <section className="section">
            <div className="section-head"><h2>Following</h2></div>
            <div className="stills">{following.data.items.map((s) => <ShowTile key={s.list} s={s} />)}</div>
          </section>
        )}
        {!q && following.data && following.data.items.length === 0 && subs.data && !hasSubs && (
          <Empty icon="youtube" title="Shows and videos from YouTube">Search for a show, open it and follow it: new episodes appear here.</Empty>
        )}
        {!q && subs.data && !hasSubs && (
          <section className="section">
            <div className="section-head"><h2>Your subscriptions</h2></div>
            <ManageSubs subs={subs.data} changed={subs.reload} />
          </section>
        )}
        {q && found.loading && <Loading shape="cards" rows={8} />}
        {q && found.error && <ErrorState error={found.error} retry={found.reload} />}
        {q && found.data && (
          <>
            {found.data.shows.length > 0 && (
              <section className="section">
                <div className="section-head"><h2>Shows</h2></div>
                <div className="stills">{found.data.shows.map((s) => <ShowTile key={s.list} s={s} />)}</div>
              </section>
            )}
            {found.data.videos.length > 0 && (
              <section className="section">
                <div className="section-head"><h2>Videos</h2></div>
                <div className="stills">{found.data.videos.map((v) => (
                  <VideoTile key={v.id} v={v} name={v.title} meta={[v.channel, duration(v.duration) || null, views(v.views)]}
                    starting={busy === JSON.stringify({ youtube: { video: v.id } })}
                    onPlay={() => play({ youtube: { video: v.id } }, v.title)} />
                ))}</div>
              </section>
            )}
            {!found.data.shows.length && !found.data.videos.length && <Empty icon="search" title={`Nothing found for “${q}”`}>Try fewer words, or another spelling.</Empty>}
          </>
        )}
      </div>
    </div>
  );
}

/** The channels as a strip (the most recently active first, a dot for what is new). A channel's videos are on its own page. */
function Subscriptions({ subs, manage, setManage, reload }: {
  subs: Subs; manage: boolean; setManage: (on: boolean) => void; reload: () => void;
}) {
  const [find, setFind] = useState("");
  const chans = find ? subs.channels.filter((c) => c.title.toLowerCase().includes(find.toLowerCase())) : subs.channels;
  return (
    <section className="section">
      <div className="section-head"><h2>Channels</h2>
        <button className="btn ghost small" onClick={() => setManage(!manage)} aria-expanded={manage}>{manage ? "Done" : "Manage"}</button></div>
      {manage && <ManageSubs subs={subs} changed={reload} />}
      {subs.channels.length > 8 && (
        <input className="yt-find" type="search" value={find} onChange={(e) => setFind(e.target.value)} placeholder="Find a channel" aria-label="Find a channel" />
      )}
      <div className="yt-channels" role="list">
        {chans.map((c) => (
          <a key={c.channel} className="yt-chan" role="listitem" href={`#/youtube/${c.channel}`}>
            <Avatar title={c.title} src={c.avatar} dot={c.new > 0 ? `${c.new} new` : undefined} />
            <b className="ellipsis">{c.title}</b>
            <small>{c.new > 0 ? `${c.new} new` : c.latest ? ago(c.latest) : ""}</small>
          </a>
        ))}
        {!chans.length && <p className="faint">No channel called “{find}”.</p>}
      </div>
    </section>
  );
}

/** A channel's profile picture; its first letter on a plain disc when there is none or it does not load. */
function Avatar({ title, src, dot, size }: { title: string; src: string | null; dot?: string; size?: number }) {
  const [bad, setBad] = useState(false);
  return (
    <span className="yt-chan-art" style={size ? { width: size, height: size } : undefined}>
      {src && !bad ? <img src={src} alt="" loading="lazy" onError={() => setBad(true)} /> : <i className="yt-letter" aria-hidden="true">{title.trim().charAt(0).toUpperCase() || "?"}</i>}
      {dot && <i className="yt-dot" aria-label={dot} />}
    </span>
  );
}

/** One channel: all its uploads, a page at a time. */
function YouTubeChannel({ id }: { id: string }) {
  const [page, setPage] = useState(0);
  const [videos, setVideos] = useState<Upload[]>([]);
  const ch = useApi<ChannelPage>(`/youtube/channel?id=${encodeURIComponent(id)}&page=${page}`, { live: false });
  const { play, busy } = usePlay(ch.reload);
  useEffect(() => { setPage(0); setVideos([]); }, [id]);
  useEffect(() => {          // pages add to the list; a video seen twice (a page boundary moved) stays once; a replay refreshes its progress
    if (!ch.data || ch.data.channel !== id) return;
    setVideos((old) => {
      const fresh = new Map(ch.data!.videos.map((v) => [v.id, v]));
      const merged = old.map((v) => fresh.get(v.id) ?? v);
      const have = new Set(old.map((v) => v.id));
      return [...merged, ...ch.data!.videos.filter((v) => !have.has(v.id))];
    });
  }, [ch.data, id]);
  const sentinel = useRef<HTMLDivElement>(null);
  const more = !!ch.data?.more && !ch.loading && !ch.error;
  useEffect(() => {          // reaching the end of the list asks for the next page, a screen ahead
    const el = sentinel.current;
    if (!el || !more) return;
    const io = new IntersectionObserver((e) => { if (e[0].isIntersecting) setPage((p) => p + 1); }, { rootMargin: "800px" });
    io.observe(el);
    return () => io.disconnect();
  }, [more, videos.length]);
  if (!videos.length && ch.loading) return <div className="page"><Loading shape="cards" rows={8} /></div>;
  if (!videos.length && (ch.error || !ch.data)) return <div className="page"><ErrorState error={ch.error} retry={ch.reload} /></div>;
  const d = ch.data;
  const loadingMore = ch.loading && page > 0;
  return (
    <div className="page yt-show">
      <header className="yt-head yt-chan-head"><Avatar title={d?.title ?? ""} src={d?.avatar ?? null} size={96} />
        <div className="yt-head-text"><h1>{d?.title}</h1>
          <p className="hero-facts"><span>{d?.total != null ? `${d.total} videos` : `${videos.length} videos`}</span></p></div></header>
      <section className="section">
        {!videos.length && <Empty icon="youtube" title="Nothing here">This channel has no videos to show.</Empty>}
        <div className="stills">{videos.map((v) => (
          <VideoTile key={v.id} v={v} name={v.title} meta={[v.duration ? duration(v.duration) : null, views(v.views)]}
            starting={busy === JSON.stringify({ youtube: { video: v.id } })} onPlay={() => play({ youtube: { video: v.id } }, v.title)} />
        ))}</div>
        {ch.error && page > 0 && <ErrorState error={ch.error} retry={ch.reload} />}
        {d?.more && !ch.error && <div ref={sentinel} className="yt-more" aria-hidden="true">
          {loadingMore && <Icon name="loader" size={16} className="spin" />}</div>}
      </section>
    </div>
  );
}

/** Adding channels (a link or @handle, or Google Takeout's subscriptions.csv) and removing them. No sign-in:
 * new uploads come from YouTube's public feeds. */
function ManageSubs({ subs, changed }: { subs: Subs; changed: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const { push } = useToasts();
  const file = useRef<HTMLInputElement>(null);
  const add = async () => {
    const t = text.trim();
    if (!t) return;
    setBusy(true);
    try { const r = await post<{ title: string }>("/youtube/subscriptions/add", { channel: t }); setText(""); push({ kind: "success", title: "Subscribed", body: r.title }); changed(); }
    catch (e) { push({ kind: "error", title: "Could not add that channel", body: said(e) }); }
    finally { setBusy(false); }
  };
  const load = async (f: File) => {
    setBusy(true);
    try {
      // Only the lines that name a channel, in parts the website accepts (it takes small requests).
      const lines = (await f.text()).split(/\r?\n/).filter((l) => /UC[\w-]{22}/.test(l)).map((l) => l.slice(0, 300));
      if (!lines.length) throw new Error("There are no YouTube channels in that file.");
      let added = 0;
      for (let i = 0; i < lines.length; i += 150) added += (await post<{ added: number }>("/youtube/subscriptions/import", { text: lines.slice(i, i + 150).join("\n") })).added;
      push({ kind: "success", title: "Subscriptions added", body: `${added} channel${added === 1 ? "" : "s"}` });
      changed();
    } catch (e) { push({ kind: "error", title: "Could not read that file", body: said(e) }); }
    finally { setBusy(false); if (file.current) file.current.value = ""; }
  };
  const remove = async (channel: string) => {
    try { await post("/youtube/subscriptions/remove", { channel }); changed(); }
    catch (e) { push({ kind: "error", title: "Could not remove it", body: said(e) }); }
  };
  return (
    <div className="panel yt-subs">
      <form className="yt-subs-add" onSubmit={(e) => { e.preventDefault(); (document.activeElement as HTMLElement | null)?.blur(); void add(); }}>
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Channel link or @handle" aria-label="Channel link or @handle" enterKeyHint="go" />
        <button className="btn" disabled={busy || !text.trim()}><Icon name="plus" size={16} />Add</button>
      </form>
      <p className="faint">Or bring all of them: in Google Takeout choose only YouTube, then “subscriptions”, and pick the <b>subscriptions.csv</b> it gives you.
        {" "}<button className="btn ghost small" disabled={busy} onClick={() => file.current?.click()}>Choose file</button></p>
      <input ref={file} type="file" accept=".csv,.opml,.xml,.txt" hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) void load(f); }} />
      <AgeSignIn />
      {subs.channels.length > 0 && (
        <ul className="yt-subs-list">
          {subs.channels.map((c) => (
            <li key={c.channel}><span className="ellipsis">{c.title}</span>
              <button className="btn ghost small" aria-label={`Remove ${c.title}`} onClick={() => void remove(c.channel)}><Icon name="x" size={13} /></button></li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The spare account's sign-in for age-restricted videos: a window on this computer where the user signs in. */
function AgeSignIn() {
  const settings = useApi<{ signed_in: boolean; can_sign_in: boolean; signing_in: boolean; sign_in_error: string | null }>(
    "/youtube/settings", { live: false });
  const { push } = useToasts();
  const waiting = !!settings.data?.signing_in;
  const reload = settings.reload;
  useEffect(() => {
    if (!waiting) return;
    const t = window.setInterval(reload, 2000);
    return () => window.clearInterval(t);
  }, [waiting, reload]);
  const send = async (path: string, body: object) => {
    try { await post(path, body); reload(); }
    catch (e) { push({ kind: "error", title: "That did not work", body: said(e) }); }
  };
  if (!settings.data?.can_sign_in) return null;
  const { signed_in: on, sign_in_error: error } = settings.data;
  return (
    <p className="faint">Age-restricted videos: {waiting ? "sign in to YouTube on the page that opened (on a computer, close that window when done)."
      : on ? "a sign-in is saved, used only for them." : "sign in with a spare adult account (not your main one: YouTube may block it)."}
      {!waiting && error && ` ${error}`}
      {" "}<button className="btn ghost small" disabled={waiting} onClick={() => void send("/youtube/signin", {})}>{on ? "Sign in again" : "Sign in"}</button>
      {on && !waiting && <button className="btn ghost small" onClick={() => void send("/youtube/cookies", { text: "" })}>Sign out</button>}</p>
  );
}

function ShowTile({ s }: { s: Show }) {
  return (
    <article className="still">
      <a className="still-art" href={`#/youtube/${s.list}`} aria-label={s.title}>
        <Art title={s.title} shape="backdrop" showTitle={false} image={s.thumb}>
          {!!s.new && <span className="art-badge yt-new">{s.new} new</span>}
        </Art>
      </a>
      <a className="still-text" href={`#/youtube/${s.list}`}>
        <b className="ellipsis">{s.title}</b>
        {s.channel && <small>{s.channel}</small>}
      </a>
    </article>
  );
}

function VideoTile({ v, name, meta, starting, onPlay, current }: {
  v: Video; name: string; meta: (string | null | undefined)[]; starting: boolean; onPlay: () => void; current?: boolean;
}) {
  const partial = !v.watched && !!v.position && !!v.duration && v.position > 0;
  // A pointer that rests here is likely to click: have the computer get the video ready, so it opens sooner.
  const rest = useRef(0);
  const calm = () => window.clearTimeout(rest.current);
  useEffect(() => calm, []);
  return (
    <article className={`still ${current ? "current" : ""} ${v.watched ? "watched" : ""}`} onPointerLeave={calm}
      onPointerEnter={(e) => { calm(); if (e.pointerType === "mouse") rest.current = window.setTimeout(() => void post("/youtube/prefetch", { video: v.id }).catch(() => {}), 350); }}>
      <button className="still-art" aria-label={`Play ${name}`} onClick={onPlay}>
        <Art title={name} shape="backdrop" showTitle={false} image={v.thumb}>
          <span className="play-disc">{starting ? <Icon name="loader" size={20} className="spin" /> : <Icon name="play" size={20} />}</span>
          {v.watched && <span className="art-badge seen" title="Watched"><Icon name="check" size={12} /></span>}
          {(v.watched || partial) && <div className={`overlay-progress ${v.watched ? "done" : ""}`}><Progress value={v.watched ? 1 : v.position! / v.duration!} /></div>}
        </Art>
      </button>
      <button className="still-text" onClick={onPlay}>
        <b>{name}</b>
        <small>{[partial ? remaining(v.position!, v.duration) : null, ...meta].filter(Boolean).join(" · ")}</small>
      </button>
    </article>
  );
}

function YouTubeShow({ list }: { list: string }) {
  const show = useApi<ShowPage>(`/youtube/show?list=${encodeURIComponent(list)}`, { live: false });
  const { play, busy } = usePlay(show.reload);
  const { push } = useToasts();
  const [following, setFollowing] = useState<boolean | null>(null);
  // The episode Play would start: got ready while the page is read.
  const upNextId = (show.data?.episodes.find((e) => !e.watched && (e.position ?? 0) > 0)
    ?? show.data?.episodes.find((e) => !e.watched) ?? show.data?.episodes[0])?.id;
  useEffect(() => {
    if (!upNextId) return;
    const timer = window.setTimeout(() => void post("/youtube/prefetch", { video: upNextId }).catch(() => {}), 800);
    return () => window.clearTimeout(timer);
  }, [upNextId]);
  if (show.loading && !show.data) return <div className="page"><Loading shape="cards" rows={8} /></div>;
  if (show.error || !show.data) return <div className="page"><ErrorState error={show.error} retry={show.reload} /></div>;
  const s = show.data;
  const on = following ?? s.following;
  const eps = s.episodes;
  // Where to go on: a started episode, else the first one not watched, else the first.
  const next = eps.find((e) => !e.watched && (e.position ?? 0) > 0) ?? eps.find((e) => !e.watched) ?? eps[0];
  const seasons = new Set(eps.map((e) => e.season)).size;
  const target = (e: Episode) => ({ youtube: { video: e.id, list } });
  const toggle = async () => {
    setFollowing(!on);
    try { await post("/youtube/follow", { list, on: !on }); }
    catch (err) { setFollowing(on); push({ kind: "error", title: on ? "Could not unfollow" : "Could not follow", body: said(err) }); }
  };
  return (
    <div className="page yt-show">
      <header className="yt-head">
        <Art title={s.title} shape="backdrop" showTitle={false} image={s.art} />
        <div className="yt-head-text">
          <h1>{s.title}</h1>
          <p className="hero-facts">{s.channel && <span>{s.channel}</span>}<span>{eps.length} episode{eps.length === 1 ? "" : "s"}</span></p>
          <div className="hero-actions">
            {next && (
              <button className="btn primary" onClick={() => play(target(next), `${s.title} · ${next.name}`)} disabled={busy !== null}>
                <Icon name={busy === JSON.stringify(target(next)) ? "loader" : "play"} size={16} className={busy === JSON.stringify(target(next)) ? "spin" : undefined} />
                {(next.position ?? 0) > 0 ? "Continue" : next === eps[0] ? "Play" : "Play next"}
                {eps.length > 1 && <span className="btn-sub">{seasons > 1 ? `S${next.season} E${next.episode}` : `E${next.episode}`}</span>}
              </button>
            )}
            <button className={`btn ${on ? "on" : ""}`} onClick={toggle} aria-pressed={on}>
              <Icon name={on ? "check" : "plus"} size={16} />{on ? "Following" : "Follow"}
            </button>
          </div>
          {s.description && <details className="yt-about"><summary>About</summary><p>{s.description}</p></details>}
        </div>
      </header>
      <section className="section">
        <div className="section-head"><h2>Episodes</h2></div>
        <div className="stills" role="list">
          {eps.map((e) => (
            <VideoTile key={e.id} v={e} current={e === next && (e.position ?? 0) > 0}
              name={`${seasons > 1 ? `S${e.season} E${e.episode}` : e.episode}. ${e.name}`}
              meta={[duration(e.duration) || null]} starting={busy === JSON.stringify(target(e))}
              onPlay={() => play(target(e), `${s.title} · ${e.name}`)} />
          ))}
        </div>
      </section>
    </div>
  );
}
