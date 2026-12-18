import { useState } from "react";
import type { Diagnostics } from "../api";
import { APP } from "../brand";
import { trailersWanted, wantTrailers } from "../components/Trailer";
import { KeySetup, SRC_KEY, SRC_LABEL, type Source } from "./Discover";
import { ErrorState, Loading } from "../components/Bits";
import { UpdateSettings } from "../components/AppUpdate";
import { Icon } from "../components/Icon";
import { SyncSettings } from "../components/Sync";
import { post } from "../api";
import { useApi, useToasts } from "../hooks";
import { isApp, useFeature } from "../tv/tv";
import { said } from "../wording";

export function SettingsPage() {
  const sync = useFeature("sync");
  const { data, error, loading, reload } = useApi<Diagnostics>("/diagnostics");
  if (error) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <Loading rows={4} />;
  if (!data) return null;
  return (
    <>
      <div className="page-head"><div><h1>Settings</h1></div></div>
      <Playback />
      <YouTubeSettings />
      {sync && <SyncSettings />}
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
        <p className="muted" style={{ marginTop: 0 }}>{APP} {data.version}</p>
        <p className="muted">This product uses the TMDB API but is not endorsed or certified by TMDB. Title data also comes from Trakt, AniList,
          Kitsu, MyAnimeList and Wikidata. {APP} is not endorsed or certified by Trakt.</p>
      </section>
    </>
  );
}

function Playback() {
  const [on, setOn] = useState(trailersWanted);
  return (
    <section className="panel" style={{ padding: "16px 18px" }}>
      <label className="toggle switch">
        <span><b>Trailers in the background</b><small>Play silently behind a title. {isApp() ? "Only on Wi-Fi." : ""}</small></span>
        <input type="checkbox" checked={on} onChange={(e) => { setOn(e.target.checked); wantTrailers(e.target.checked); }} />
      </label>
    </section>
  );
}

/** YouTube: passing over sponsor messages (SponsorBlock), in every player. */
function YouTubeSettings() {
  const on = useFeature("youtube");
  const st = useApi<{ skip_sponsors: boolean }>(on ? "/youtube/settings" : null, { live: false });
  const [skip, setSkip] = useState<boolean | null>(null);
  const { push } = useToasts();
  if (!on || !st.data) return null;
  const value = skip ?? st.data.skip_sponsors;
  const change = async (v: boolean) => {
    setSkip(v);
    try { await post("/youtube/settings", { skip_sponsors: v }); }
    catch (e) { setSkip(!v); push({ kind: "error", title: "Could not change it", body: said(e) }); }
  };
  return (
    <section className="panel" style={{ padding: "16px 18px" }}>
      <label className="toggle switch">
        <span><b>Skip sponsors on YouTube</b><small>Passes over sponsor messages and subscribe reminders, as marked by SponsorBlock's viewers.</small></span>
        <input type="checkbox" checked={value} onChange={(e) => void change(e.target.checked)} />
      </label>
    </section>
  );
}

/** Where titles and their details come from (Trakt / TMDB), and removing a connection. */
function CatalogSettings() {
  const st = useApi<{ source: string | null; sources: ("trakt" | "tmdb")[]; trakt: boolean; tmdb: boolean; tmdb_removable: boolean }>("/catalog/status");
  const [setup, setSetup] = useState(false);
  const [lists, setLists] = useState<string>(() => { try { return localStorage.getItem(SRC_KEY) ?? ""; } catch { return ""; } });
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
        {!s.source && <><dt>Not connected</dt><dd>Connect TMDB or Trakt for complete seasons, descriptions, trailers and recommendations</dd></>}
        {s.trakt && <><dt>Trakt</dt><dd>Connected <button className="btn ghost small" onClick={() => remove("trakt")}>Remove</button></dd></>}
        {s.tmdb && <><dt>TMDB</dt><dd>Connected{s.tmdb_removable ? <> <button className="btn ghost small" onClick={() => remove("tmdb")}>Remove</button></> : null}</dd></>}
        {s.sources.length > 0 && <><dt>Lists on Home</dt><dd>
          <div className="segmented" role="group" aria-label="Lists on Home">{([...s.sources, "moviebox"] as Source[]).map((x) => (
            <button key={x} aria-pressed={(lists || s.source) === x} onClick={() => { setLists(x); try { localStorage.setItem(SRC_KEY, x); } catch { /* private window */ } }}>{SRC_LABEL[x]}</button>
          ))}</div></dd></>}
      </dl>
      {!setup && !(s.trakt && s.tmdb) && <button className="btn small" style={{ marginTop: 12 }} onClick={() => setSetup(true)}><Icon name="plus" size={14} />Connect {s.tmdb ? "Trakt" : s.trakt ? "TMDB" : "TMDB or Trakt"}</button>}
      {setup && <KeySetup initial={s.tmdb ? "trakt" : "tmdb"} onDone={() => { setSetup(false); st.reload(); }} onCancel={() => setSetup(false)} />}
    </section>
  );
}
