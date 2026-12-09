import { useMemo, useState } from "react";
import { ApiError, post, type DriveFile, type DriveStatus, type DriveStorage, type OlaFiles } from "../api";
import { Empty, ErrorState, Loading, Menu, Progress } from "../components/Bits";
import { ConfirmDialog } from "../components/Confirm";
import { Art } from "../components/Art";
import { Icon } from "../components/Icon";
import { clock } from "../format";
import { bucket, describe, leftover, size, titleOf } from "../releases";
import { useApi, usePlay, usePoll, useToasts } from "../hooks";

/** Storage as Google shows it (binary GB: a 15 GB plan is 15, not 16.1). */
const gb = (n: number | null) => `${((n ?? 0) / 2 ** 30).toFixed((n ?? 0) >= 10 * 2 ** 30 ? 0 : 1)} GB`;

/** My Drive: the videos in the Google account you keep for transfers, played through a local rclone server. */
export function DrivePage() {
  const status = useApi<DriveStatus>("/drive");
  const st = status.data;
  const { push } = useToasts();
  const [busy, setBusy] = useState(false);
  usePoll(() => { if (st?.connecting) status.reload(); }, 2000);

  const connect = async (client?: { client_id: string; client_secret: string }) => {
    setBusy(true);
    try {
      await post("/drive/connect", client ?? {});
      push({ kind: "info", title: "Sign in to Google in your browser", body: "Use the account you keep for transfers. Access is read-only." }, 10000);
      status.reload();
    } catch (e) {
      push({ kind: "error", title: "Could not start the sign-in", body: (e as Error).message }, 10000);
    } finally {
      setBusy(false);
    }
  };
  const cancel = async () => {
    try { await post("/drive/connect", { cancel: true }); status.reload(); }
    catch (e) { push({ kind: "error", title: "Could not cancel", body: (e as Error).message }); }
  };
  const disconnect = async () => {
    if (!window.confirm("Disconnect Google Drive? Your files stay in Drive; this PC forgets the sign-in.")) return;
    try { await post("/drive/disconnect", {}); status.reload(); }
    catch (e) { push({ kind: "error", title: "Could not disconnect", body: (e as Error).message }); }
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>My Drive</h1>
          <p>Videos you saved to your Google Drive. Progress is shared with the same film on other sources.</p>
        </div>
        {st?.connected && (
          <div className="toolbar">
            {st.account && <span className="chip outline" title="The Google account this PC reads">{st.account}</span>}
            <button className="btn small danger" onClick={disconnect}>Disconnect</button>
          </div>
        )}
      </div>
      {status.error ? <ErrorState error={status.error} retry={status.reload} /> : !st ? <Loading rows={3} /> :
        !st.installed ? (
          <Empty icon="alert" title="rclone is not installed">
            Run Setup-WatchTracker.cmd once more: it fetches rclone into tools\rclone. Then restart the website.
          </Empty>
        ) : !st.connected ? (
          <>
            <Empty icon="database" title={st.connecting ? "Waiting for Google…" : "Connect your Google Drive"}
              action={st.connecting
                ? <div className="toolbar"><span className="faint"><Icon name="loader" size={15} className="spin" /> Finish the sign-in in your browser</span>
                    <button className="btn" onClick={cancel}>Cancel</button></div>
                : <button className="btn primary" disabled={busy} onClick={() => connect()}>Connect Google Drive</button>}>
              A Google sign-in page opens in your browser. Choose the account you keep for transfers. This PC only gets
              read-only access, and the key stays in data\rclone on this PC. If Google says "Access blocked … rate limit",
              press Cancel and use your own Google client below.
            </Empty>
            {!st.connecting && <OwnClient busy={busy} onConnect={connect} />}
          </>
        ) : st.connecting ? (
          <Empty icon="database" title="Waiting for Google…"
            action={<div className="toolbar"><span className="faint"><Icon name="loader" size={15} className="spin" /> Finish the sign-in in your browser</span>
              <button className="btn" onClick={cancel}>Cancel</button></div>}>
            Sign in again with the account you keep for transfers.
          </Empty>
        ) : <DriveFiles canDelete={st.can_delete} onStatus={status.reload}
          onReconnect={async () => { await post("/drive/connect", { reconnect: true }); status.reload(); }} />}
    </>
  );
}

/** The viewer's own Google OAuth client: no shared sign-in limit (rclone's shared client hits Google's cap). */
function OwnClient({ busy, onConnect }: { busy: boolean; onConnect: (c: { client_id: string; client_secret: string }) => void }) {
  const [open, setOpen] = useState(false);
  const [id, setId] = useState("");
  const [secret, setSecret] = useState("");
  return (
    <section className="panel" style={{ padding: 16, marginTop: 16 }}>
      <div className="section-head" style={{ margin: 0 }}>
        <h3 style={{ margin: 0 }}>Use your own Google client</h3>
        <button className="btn small" onClick={() => setOpen((o) => !o)} aria-expanded={open}>{open ? "Hide" : "Show steps"}</button>
      </div>
      {open && (
        <>
          <ol style={{ lineHeight: 1.7, paddingLeft: 20 }}>
            <li>Open <a href="https://console.cloud.google.com/projectcreate" target="_blank" rel="noopener noreferrer">Google Cloud: new project</a>
              {" "}(signed in as your transfer account), name it e.g. "Watch Tracker" and create it.</li>
            <li>Enable the <a href="https://console.cloud.google.com/apis/library/drive.googleapis.com" target="_blank" rel="noopener noreferrer">Google Drive API</a> for that project.</li>
            <li>Open <a href="https://console.cloud.google.com/auth/branding" target="_blank" rel="noopener noreferrer">Google Auth Platform</a>, press Get started:
              any app name, your email, Audience <b>External</b>, finish.</li>
            <li>Under <a href="https://console.cloud.google.com/auth/audience" target="_blank" rel="noopener noreferrer">Audience</a>, press <b>Publish app</b>
              (in "Testing" the sign-in expires every 7 days). Google will call it unverified; that is fine for your own use.</li>
            <li>Under <a href="https://console.cloud.google.com/auth/clients" target="_blank" rel="noopener noreferrer">Clients</a>, Create client:
              type <b>Desktop app</b>. Copy its Client ID and Client secret here.</li>
            <li>Press Connect. On Google's "hasn't verified this app" page choose Advanced, then Go to (your app name), and allow.</li>
          </ol>
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end" }}>
            <div className="field" style={{ flex: "2 1 360px" }}>
              <label htmlFor="gc-id">Client ID</label>
              <input id="gc-id" className="input mono" value={id} spellCheck={false} placeholder="….apps.googleusercontent.com"
                onChange={(e) => setId(e.target.value.trim())} />
            </div>
            <div className="field" style={{ flex: "1 1 220px" }}>
              <label htmlFor="gc-secret">Client secret</label>
              <input id="gc-secret" className="input mono" type="password" value={secret} spellCheck={false}
                onChange={(e) => setSecret(e.target.value.trim())} />
            </div>
            <button className="btn primary" disabled={busy || !id.endsWith(".apps.googleusercontent.com") || secret.length < 10}
              onClick={() => onConnect({ client_id: id, client_secret: secret })}>Connect</button>
          </div>
          <div className="faint" style={{ fontSize: 12.5, marginTop: 8 }}>Both stay in data\rclone on this PC.</div>
        </>
      )}
    </section>
  );
}

function DriveFiles({ onReconnect, canDelete, onStatus }: { onReconnect: () => Promise<void>; canDelete: boolean; onStatus: () => void }) {
  const [fresh, setFresh] = useState(0);
  const { data, error, loading, reload } = useApi<{ files: DriveFile[] }>(`/drive/files${fresh ? `?fresh=1&n=${fresh}` : ""}`);
  const storage = useApi<DriveStorage>(`/drive/storage${fresh ? `?n=${fresh}` : ""}`);
  const { push } = useToasts();
  const [doomed, setDoomed] = useState<DriveFile | null>(null);
  const [permanent, setPermanent] = useState(true);
  const [emptying, setEmptying] = useState(false);
  const [working, setWorking] = useState(false);
  const act = async (fn: () => Promise<unknown>, fail: string) => {
    setWorking(true);
    try { await fn(); return true; }
    catch (e) { push({ kind: "error", title: fail, body: (e as Error).message }, 10000); return false; }
    finally { setWorking(false); }
  };
  const allowDelete = async () => {
    if (await act(() => post("/drive/allow-delete", {}), "Could not start the sign-in")) {
      setDoomed(null);
      push({ kind: "info", title: "Approve in your browser", body: "Google asks to allow full access to this Drive, so files can be deleted." }, 10000);
      onStatus();
    }
  };
  const remove = async () => {
    if (!doomed) return;
    const name = titleOf(doomed.name);
    if (await act(() => post("/drive/delete", { file_id: doomed.file_id, permanent }), "Could not delete")) {
      setDoomed(null);
      push({ kind: "info", title: permanent ? `Deleted ${name}` : `Moved ${name} to the Drive's trash` });
      setFresh((n) => n + 1);
    }
  };
  const emptyTrash = async () => {
    if (await act(() => post("/drive/empty-trash", {}), "Could not empty the trash")) {
      setEmptying(false);
      push({ kind: "info", title: "Trash emptied" });
      storage.reload();
    }
  };
  const sz = storage.data;
  const [filter, setFilter] = useState("");
  const [hideWatched, setHideWatched] = useState(false);
  const groups = useMemo(() => {
    const f = filter.trim().toLowerCase();
    const map = new Map<string, DriveFile[]>();
    for (const file of data?.files ?? []) {
      if (f && !`${file.folder}/${file.name}`.toLowerCase().includes(f)) continue;
      if (hideWatched && file.watched) continue;
      map.set(file.folder, [...(map.get(file.folder) ?? []), file]);
    }
    return [...map.entries()];
  }, [data, filter, hideWatched]);
  if (error instanceof ApiError && error.code === "drive_expired") {
    return (
      <Empty icon="alert" title="Google ended the Drive sign-in"
        action={<button className="btn primary" onClick={() => onReconnect().catch(() => {})}>Reconnect</button>}>
        While your Google client is in Testing mode, Google ends its sign-in every 7 days. Reconnect opens Google's
        sign-in page in your browser; choose the same account. (Publishing the client stops this.)
      </Empty>
    );
  }
  if (error) return <ErrorState error={error} retry={reload} />;
  return (
    <section className="section">
      <div className="toolbar">
        <label className="search-box" style={{ maxWidth: 360, flex: 1 }}>
          <Icon name="search" size={16} />
          <span className="sr-only">Filter files</span>
          <input value={filter} placeholder="Filter by name…" onChange={(e) => setFilter(e.target.value)} />
        </label>
        <label className="toggle"><input type="checkbox" checked={hideWatched} onChange={(e) => setHideWatched(e.target.checked)} />Hide watched</label>
        <span className="faint">{data ? `${data.files.length} ${data.files.length === 1 ? "video" : "videos"}` : ""}</span>
        <span style={{ flex: 1 }} />
        <button className="btn small" onClick={() => setFresh((n) => n + 1)}><Icon name="refresh" size={14} />Refresh</button>
      </div>
      {sz?.total ? (
        <div className="drive-storage">
          <span>{gb(sz.used)} of {gb(sz.total)} used</span>
          <Progress value={(sz.used ?? 0) / sz.total} />
          {(sz.trashed ?? 0) > 50e6 && <span className="faint">{size(sz.trashed)} in trash</span>}
          {(sz.trashed ?? 0) > 50e6 && <button className="btn ghost small" onClick={() => setEmptying(true)}>Empty trash</button>}
        </div>
      ) : null}
      {loading && !data ? <Loading rows={6} /> : groups.length === 0 ? (
        <Empty icon="video" title={data?.files.length ? "No videos match" : "No videos in this Drive yet"}>
          {data?.files.length ? "Clear the filter to see everything." : "Transfer a file to this account from OMDrive or GDFlix, then press Refresh."}
        </Empty>
      ) : groups.map(([folder, files]) => (
        <div key={folder} className="folder-group">
          {groups.length > 1 && <div className="folder-name"><Icon name="folder" size={15} />{folder || "My Drive"}<span className="faint">· {files.length}</span></div>}
          <div className="panel rels">{files.map((f) => <DriveRow key={f.file_id} file={f} onDone={reload} onDelete={(x) => { setPermanent(true); setDoomed(x); }} />)}</div>
        </div>
      ))}
      <ConfirmDialog open={!!doomed} busy={working} danger={canDelete}
        title={canDelete ? `Delete ${doomed ? titleOf(doomed.name) : ""}?` : "Allow deleting files"}
        confirmLabel={canDelete ? (permanent ? "Delete permanently" : "Move to trash") : "Allow in Google"}
        onConfirm={canDelete ? remove : allowDelete} onCancel={() => setDoomed(null)}>
        {canDelete ? (
          <div className="delete-choice">
            <label><input type="radio" name="del" checked={permanent} onChange={() => setPermanent(true)} />
              <span><b>Delete permanently</b><span className="faint">Frees {size(doomed?.size_bytes) ?? "its space"} now. Cannot be undone.</span></span></label>
            <label><input type="radio" name="del" checked={!permanent} onChange={() => setPermanent(false)} />
              <span><b>Move to trash</b><span className="faint">Restorable from drive.google.com for 30 days, but still uses storage until then.</span></span></label>
            {doomed?.position && !doomed.watched ? <p className="warn-text">You are part-way through this one. Your progress stays in the tracker.</p> : null}
          </div>
        ) : (
          <p>This PC can only read your Drive. Google will ask once more in your browser, this time to allow full access, so files can be deleted.</p>
        )}
      </ConfirmDialog>
      <ConfirmDialog open={emptying} busy={working} danger title="Empty the Drive's trash?" confirmLabel="Empty trash"
        onConfirm={emptyTrash} onCancel={() => setEmptying(false)}>
        <p>Permanently deletes everything in this Drive's trash and frees {size(sz?.trashed) ?? "its space"}. Cannot be undone.</p>
      </ConfirmDialog>
    </section>
  );
}

export function DriveRow({ file, onDone, onDelete }: { file: DriveFile; onDone?: () => void; onDelete?: (f: DriveFile) => void }) {
  const { play, busy } = usePlay(onDone);
  const target = { drive: { file_id: file.file_id } };
  const resumable = !file.watched && (file.position ?? 0) > 5;
  const q = bucket(null, file.name);
  const state = file.watched ? "Watched" : resumable && file.duration ? `${clock(file.position)} of ${clock(file.duration)}` : null;
  return (
    <div className="rel static drive-file">
      <Art title={titleOf(file.name)} shape="thumb" showTitle={false} image={file.artwork} fallback={file.thumb} frameBadge="" />
      <span className={`rel-q q-${q.toLowerCase()}`}>{q}</span>
      <div className="rel-main" title={file.name}>
        <div className="rel-what"><span className="ellipsis">{titleOf(file.name)}</span>
          {file.watched && <span className="chip good">Watched</span>}</div>
        <div className="rel-meta ellipsis">{[describe(file.name) || null, resumable ? state : null].filter(Boolean).join(" · ")}</div>
        {resumable && file.duration ? <Progress value={(file.position ?? 0) / file.duration} /> : null}
      </div>
      <span className="rel-size">{size(file.size_bytes) ?? ""}</span>
      <div className="rel-actions">
        <button className="btn small primary" disabled={!!busy} onClick={() => play(target, file.name)}>
          <Icon name="play" size={13} />{resumable ? `Resume ${clock(file.position)}` : "Play"}
        </button>
        {resumable && <button className="btn small icon-btn" disabled={!!busy} title="Play from the beginning"
          onClick={() => play(target, file.name, { fromStart: true })}><Icon name="restart" size={14} /></button>}
        {onDelete && <Menu label={`More for ${titleOf(file.name)}`} items={[{ label: "Delete…", icon: "trash", onSelect: () => onDelete(file) }]} />}
      </div>
    </div>
  );
}

/** Title page: this film / episode in your Drive (played from there, with seeking), and OlaMovies' files (opened in
 * the browser, to transfer into the Drive). Rows look like the release list's. */
export function ElsewherePanels({ title, year, series, season, episode, part }: {
  title: string; year: string | null; series: boolean; season: number; episode: number; part: "drive" | "ola";
}) {
  const q = `title=${encodeURIComponent(title)}&year=${encodeURIComponent((year ?? "").slice(0, 4))}&season=${season}&episode=${episode}`;
  const drive = useApi<{ connected: boolean; files: DriveFile[] }>(part === "drive" ? `/drive/find?${q}` : null);
  const [olaOpen, setOlaOpen] = useState(false);
  if (part === "drive") {
    if (!drive.data?.files.length) return null;
    return (
      <section className="section">
        <div className="section-head"><h2>In your Drive</h2></div>
        <div className="panel rels">{drive.data.files.map((f) => <DriveRel key={f.file_id} file={f} title={title} onDone={drive.reload} />)}</div>
      </section>
    );
  }
  return (
    <>
      <div className="ola-line">
        <button className="btn ghost small" onClick={() => setOlaOpen((o) => !o)} aria-expanded={olaOpen}>
          <Icon name="chevron" size={14} className={olaOpen ? "flip" : ""} />{olaOpen ? "Hide OlaMovies" : "More files on OlaMovies"}</button>
        {!olaOpen && <span className="faint">Remuxes and other encodes, to transfer into your Drive</span>}
      </div>
      {olaOpen && <OlaList q={`${q}&series=${series ? 1 : 0}`} title={title} />}
    </>
  );
}

function DriveRel({ file, title, onDone }: { file: DriveFile; title: string; onDone?: () => void }) {
  const { play, busy } = usePlay(onDone);
  const target = { drive: { file_id: file.file_id } };
  const resumable = !file.watched && (file.position ?? 0) > 5;
  const q = bucket(null, file.name);
  const state = file.watched ? "Watched" : resumable && file.duration ? `${clock(file.position)} of ${clock(file.duration)}` : null;
  return (
    <div className="rel static">
      <span className={`rel-q q-${q.toLowerCase()}`}>{q}</span>
      <div className="rel-main" title={file.name}>
        <div className="rel-what"><span className="ellipsis">{describe(file.name) || leftover(file.name, title) || file.name}</span></div>
        <div className="rel-meta ellipsis">{["My Drive", file.folder || null, state].filter(Boolean).join(" · ")}</div>
      </div>
      <span className="rel-size">{size(file.size_bytes) ?? ""}</span>
      <div className="rel-actions">
        <button className="btn small primary" disabled={!!busy} onClick={() => play(target, file.name)}>
          <Icon name="play" size={13} />{resumable ? `Resume ${clock(file.position)}` : "Play"}
        </button>
      </div>
    </div>
  );
}

function OlaList({ q, title }: { q: string; title: string }) {
  const { data, error, loading, reload } = useApi<OlaFiles>(`/olamovies?${q}`);
  if (error) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <Loading rows={3} />;
  if (!data?.post) return <div className="faint">OlaMovies has no post for this title.</div>;
  if (data.files.length === 0) return <div className="faint">Its post (<a href={data.post.url} target="_blank" rel="noopener noreferrer">{data.post.name}</a>) has no file for this episode.</div>;
  return (
    <>
      <div className="faint ola-how">Open a file, click it on OlaMovies (about 20 s), then <b>Transfer to Drive</b> on OMDrive. It then plays from your Drive here.</div>
      <div className="panel rels" aria-label="OlaMovies files">
        {data.files.map((f) => {
          const b = bucket(null, f.quality, f.filename);
          return (
            <div key={f.url} className="rel static">
              <span className={`rel-q q-${b.toLowerCase()}`}>{b === "Other" ? (f.quality ?? "?") : b}</span>
              <div className="rel-main" title={f.filename}>
                <div className="rel-what"><span className="ellipsis">{describe(f.filename) || leftover(f.filename, title) || f.filename}</span>
                  {f.pack && <span className="chip" title="A whole season in one file">Season pack</span>}</div>
                <div className="rel-meta ellipsis">{["OlaMovies", f.group].filter(Boolean).join(" · ")}</div>
              </div>
              <span className="rel-size">{f.size ?? ""}</span>
              <div className="rel-actions">
                <a className="btn small" href={f.url} target="_blank" rel="noopener noreferrer">Open<Icon name="external" size={13} /></a>
              </div>
            </div>
          );
        })}
      </div>
    </>
  );
}
