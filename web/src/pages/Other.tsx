import type { Diagnostics } from "../api";
import { ErrorState, Loading, Notice } from "../components/Bits";
import { Icon } from "../components/Icon";
import { UpdateSettings } from "../components/AppUpdate";
import { SyncSettings } from "../components/Sync";
import { dateTime, relative } from "../format";
import { post } from "../api";
import { useApi, useToasts } from "../hooks";
import { isApp, isPhone } from "../tv/tv";

export function SettingsPage() {
  const { data, error, loading, reload } = useApi<Diagnostics>("/diagnostics");
  if (error) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <Loading rows={4} />;
  if (!data) return null;
  const d = data.daemon;
  const tiles = (
      <div className="tiles">
        <div className="tile">
          <span className="tile-label">Background tracker</span>
          <span className="tile-value" style={{ fontSize: 20, display: "flex", alignItems: "center", gap: 10 }}>
            <i className={`dot ${d.running ? "on" : "idle"}`} />{d.running ? "Running" : "Idle"}</span>
          <span className="tile-sub">{d.running ? `pid ${d.pid}, heartbeat ${Math.round(d.heartbeat_age_s ?? 0)} s ago` : `Starts automatically whenever ${isApp() ? "something" : "mpv"} plays`}</span>
        </div>
        <div className="tile"><span className="tile-label">Titles</span><span className="tile-value">{data.counts.media}</span><span className="tile-sub">{data.counts.playback_session} sessions</span></div>
        <div className="tile"><span className="tile-label">Last session</span><span className="tile-value" style={{ fontSize: 20 }}>{relative(data.last_session_at)}</span><span className="tile-sub">{dateTime(data.last_session_at)}</span></div>
        <div className="tile"><span className="tile-label">Needs attention</span><span className="tile-value">{data.pending + data.counts.ingest_error}</span>
          <span className="tile-sub">{data.pending} identity question(s) · {data.counts.ingest_error} ingest error(s)</span></div>
      </div>
  );
  const installation = (
      <section className="panel" style={{ padding: "16px 18px" }}>
        <h2 style={{ marginBottom: 12 }}>This installation</h2>
        <dl className="kv">
          <dt>Website</dt><dd>version {data.version}, http://{data.server.bind}:{data.server.port} (pid {data.server.pid}, up {Math.round(data.server.uptime_s / 60)} min)</dd>
          <dt>Database</dt><dd className="mono">{data.paths.database} (schema v{data.schema_version})</dd>
          <dt>Player</dt><dd className="mono">{isApp() ? "Built-in player (Media3 ExoPlayer)" : data.mpv}</dd>
          <dt>Website settings</dt><dd className="mono">{data.paths.settings}</dd>
          <dt>Logs</dt><dd className="mono">{data.paths.logs}</dd>
        </dl>
      </section>
  );
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{isPhone() ? "Settings" : "Settings & diagnostics"}</h1>
        </div>
        {!isPhone() && <button className="btn" onClick={reload}><Icon name="refresh" size={15} />Refresh</button>}
      </div>
      <SyncSettings />
      <UpdateSettings />
      {!isPhone() && tiles}
      {!data.mpv_present && !isApp() && <Notice tone="warn">The bundled mpv is missing ({data.mpv}). Run .\Setup-WatchTracker.ps1.</Notice>}
      {(data.pending > 0 || data.counts.ingest_error > 0) && <Notice>See them with <code>.\watch.ps1 pending</code> and <code>.\watch.ps1 doctor</code>.</Notice>}
      <CatalogSettings />
      {isPhone() ? <details><summary className="muted">About this installation</summary><div className="phone-about">{tiles}{installation}</div></details> : installation}
      {!isApp() && (
        <section className="panel" style={{ padding: "16px 18px" }}>
          <h2 style={{ marginBottom: 4 }}>Player</h2>
          <p className="muted" style={{ marginTop: 0 }}>
            Press <kbd>?</kbd> in the player for every shortcut. Volume, sound profile, caption style and your preferred
            languages are remembered, so the next episode opens just as you left this one.
          </p>
          <dl className="kv">
            <dt>Play / pause</dt><dd><kbd>Space</kbd> or <kbd>K</kbd>, or click the picture</dd>
            <dt>Seek</dt><dd><kbd>←</kbd> <kbd>→</kbd> 5 s &middot; <kbd>J</kbd> <kbd>L</kbd> 10 s &middot; <kbd>Shift</kbd>+<kbd>←</kbd> <kbd>→</kbd> 30 s</dd>
            <dt>Volume</dt><dd><kbd>↑</kbd> <kbd>↓</kbd> or the mouse wheel &middot; <kbd>M</kbd> mutes</dd>
            <dt>Audio and subtitles</dt><dd><kbd>A</kbd> / <kbd>C</kbd> cycle tracks &middot; <kbd>Z</kbd> <kbd>X</kbd> adjust subtitle sync</dd>
            <dt>Sound profiles</dt><dd><kbd>E</kbd> cycles Original, Balanced, Dialogue boost, Night, Cinema, Music, Custom</dd>
            <dt>Menus</dt><dd><kbd>Tab</kbd> or right-click opens settings; arrows and <kbd>Enter</kbd> navigate them</dd>
            <dt>Episodes</dt><dd><kbd>G</kbd> opens the episode list (anime) or playlist &middot; <kbd>N</kbd> / <kbd>P</kbd> next / previous</dd>
            <dt>Per show</dt><dd>Settings &gt; This show remembers language, speed and the intro range for one show; skip length and autoplay are under Settings too</dd>
            <dt>Window</dt><dd><kbd>F</kbd> or double-click for fullscreen &middot; <kbd>T</kbd> keeps it on top &middot; <kbd>Q</kbd> closes</dd>
          </dl>
        </section>
      )}
      <section className="panel" style={{ padding: "16px 18px" }}>
        <h2 style={{ marginBottom: 12 }}>Credits</h2>
        <p className="muted">This product uses the TMDB API but is not endorsed or certified by TMDB. Discover lists can come from Trakt; this app is not endorsed or certified by Trakt. Anime data comes
          from AniList, Kitsu and MyAnimeList, and film identities from Wikidata.</p>
      </section>
      {!isApp() && <Notice>Tracking settings (completion threshold, resume rules) live in <code>config\watchtracker.toml</code>.
        Stop the website with <code>Stop-Web</code>. Anime it is playing closes too, with progress saved; MovieBox and local players stay open and are still tracked.</Notice>}
    </>
  );
}

/** Which catalog Discover uses (Trakt / TMDB / none: MovieBox's front page), and removing a key. */
function CatalogSettings() {
  const st = useApi<{ source: string | null; trakt: boolean; tmdb: boolean; tmdb_removable: boolean }>("/catalog/status");
  const { push } = useToasts();
  if (!st.data) return null;
  const remove = async (which: string) => {
    try { await post("/catalog/remove", { which }); st.reload(); }
    catch (e) { push({ kind: "error", title: "Could not remove", body: (e as Error).message }); }
  };
  const s = st.data;
  return (
    <section className="panel" style={{ padding: "16px 18px" }}>
      <h2 style={{ marginBottom: 12 }}>Discover</h2>
      <dl className="kv">
        <dt>Lists from</dt><dd>{s.source === "trakt" ? "Trakt" : s.source === "tmdb" ? "TMDB" : <>MovieBox's front page · <a href="#/discover">Connect Trakt or TMDB</a></>}</dd>
        {s.trakt && <><dt>Trakt</dt><dd>Connected <button className="btn ghost small" onClick={() => remove("trakt")}>Remove</button></dd></>}
        {s.tmdb && <><dt>TMDB</dt><dd>Connected{s.tmdb_removable ? <> <button className="btn ghost small" onClick={() => remove("tmdb")}>Remove</button></> : " (config\\metadata.toml)"}</dd></>}
      </dl>
    </section>
  );
}
