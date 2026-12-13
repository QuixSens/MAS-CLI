import type { Diagnostics } from "../api";
import { ErrorState, Loading } from "../components/Bits";
import { UpdateSettings } from "../components/AppUpdate";
import { SyncSettings } from "../components/Sync";
import { post } from "../api";
import { useApi, useToasts } from "../hooks";
import { isApp } from "../tv/tv";
import { said } from "../wording";

export function SettingsPage() {
  const { data, error, loading, reload } = useApi<Diagnostics>("/diagnostics");
  if (error) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <Loading rows={4} />;
  if (!data) return null;
  return (
    <>
      <div className="page-head"><div><h1>Settings</h1></div></div>
      <SyncSettings />
      <UpdateSettings />
      <CatalogSettings />
      {!isApp() && (
        <section className="panel" style={{ padding: "16px 18px" }}>
          <h2 style={{ marginBottom: 12 }}>Player shortcuts</h2>
          <dl className="kv">
            <dt>Play or pause</dt><dd><kbd>Space</kbd> or <kbd>K</kbd>, or click the picture</dd>
            <dt>Play at 2×</dt><dd>Hold <kbd>Space</kbd></dd>
            <dt>Skip</dt><dd><kbd>←</kbd> <kbd>→</kbd> 5 s &middot; <kbd>J</kbd> <kbd>L</kbd> 10 s &middot; <kbd>Shift</kbd>+<kbd>←</kbd> <kbd>→</kbd> 30 s</dd>
            <dt>Volume</dt><dd><kbd>↑</kbd> <kbd>↓</kbd> or the mouse wheel &middot; <kbd>M</kbd> mutes</dd>
            <dt>Audio and subtitles</dt><dd><kbd>A</kbd> <kbd>C</kbd> &middot; subtitle timing <kbd>Z</kbd> <kbd>X</kbd></dd>
            <dt>Sound profile</dt><dd><kbd>E</kbd></dd>
            <dt>Episodes</dt><dd><kbd>G</kbd> &middot; <kbd>N</kbd> next &middot; <kbd>P</kbd> previous</dd>
            <dt>Settings</dt><dd><kbd>Tab</kbd> or right-click</dd>
            <dt>Fullscreen</dt><dd><kbd>F</kbd> or double-click</dd>
            <dt>All shortcuts</dt><dd><kbd>?</kbd></dd>
          </dl>
        </section>
      )}
      <section className="panel" style={{ padding: "16px 18px" }}>
        <h2 style={{ marginBottom: 12 }}>About</h2>
        <p className="muted" style={{ marginTop: 0 }}>Watch Tracker {data.version}</p>
        <p className="muted">This product uses the TMDB API but is not endorsed or certified by TMDB. Title data also comes from Trakt, AniList,
          Kitsu, MyAnimeList and Wikidata. Watch Tracker is not endorsed or certified by Trakt.</p>
      </section>
    </>
  );
}

/** Where titles and their details come from (Trakt / TMDB), and removing a connection. */
function CatalogSettings() {
  const st = useApi<{ source: string | null; trakt: boolean; tmdb: boolean; tmdb_removable: boolean }>("/catalog/status");
  const { push } = useToasts();
  if (!st.data) return null;
  const remove = async (which: string) => {
    try { await post("/catalog/remove", { which }); st.reload(); }
    catch (e) { push({ kind: "error", title: "Could not remove", body: said(e) }); }
  };
  const s = st.data;
  return (
    <section className="panel" style={{ padding: "16px 18px" }}>
      <h2 style={{ marginBottom: 12 }}>Titles and details</h2>
      <dl className="kv">
        {!s.source && <><dt>Not connected</dt><dd><a href="#/discover">Connect TMDB or Trakt</a> for complete seasons, descriptions and recommendations</dd></>}
        {s.trakt && <><dt>Trakt</dt><dd>Connected <button className="btn ghost small" onClick={() => remove("trakt")}>Remove</button></dd></>}
        {s.tmdb && <><dt>TMDB</dt><dd>Connected{s.tmdb_removable ? <> <button className="btn ghost small" onClick={() => remove("tmdb")}>Remove</button></> : null}</dd></>}
      </dl>
    </section>
  );
}
