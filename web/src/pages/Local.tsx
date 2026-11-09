import { useMemo, useState, type FormEvent } from "react";
import { ApiError, post, type LocalFile, type LocalFiles, type LocalRoot } from "../api";
import { Art } from "../components/Art";
import { Empty, ErrorState, Loading, Notice, positionText, Progress, StatusChip } from "../components/Bits";
import { Icon } from "../components/Icon";
import { bytes, clock, itemHref } from "../format";
import { go, libraryChanged, useApi, usePlay, useToasts } from "../hooks";

export function LocalPage() {
  const roots = useApi<{ roots: LocalRoot[] }>("/local");
  const [active, setActive] = useState(0);
  const [adding, setAdding] = useState(false);
  const list = roots.data?.roots ?? [];
  const current = list[Math.min(active, Math.max(0, list.length - 1))];
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Local media</h1>
          <p>Video files in the folders you add here. Playing one opens it in the bundled mpv; the tracker recognises
            it again later even after a rename (by content), so its history and resume position follow it.</p>
        </div>
        <button className="btn primary" onClick={() => setAdding((a) => !a)}><Icon name="plus" size={16} />Add folder</button>
      </div>
      {adding && <AddFolder onAdded={(n) => { setAdding(false); roots.reload(); setActive(n - 1); }} onCancel={() => setAdding(false)} />}
      {roots.error ? <ErrorState error={roots.error} retry={roots.reload} /> : roots.loading && !roots.data ? <Loading rows={3} /> :
        list.length === 0 ? (
          <Empty icon="folder" title="No library folders yet"
            action={!adding && <button className="btn primary" onClick={() => setAdding(true)}><Icon name="plus" size={16} />Add a folder</button>}>
            Add a folder that holds your videos, for example D:\Videos. Sub-folders are included.
          </Empty>
        ) : (
          <>
            <div className="roots" role="group" aria-label="Library folders">
              {list.map((r) => (
                <button key={r.path} className="root-tab" aria-pressed={current?.path === r.path} onClick={() => setActive(r.index)} title={r.path}>
                  <Icon name="folder" size={15} /><span className="ellipsis">{r.path}</span>
                  {!r.exists && <span className="chip warn">missing</span>}
                </button>
              ))}
            </div>
            {current && <RootFiles key={current.path} root={current} onRemoved={() => { setActive(0); roots.reload(); }} />}
          </>
        )}
    </>
  );
}

function AddFolder({ onAdded, onCancel }: { onAdded: (count: number) => void; onCancel: () => void }) {
  const [path, setPath] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    setBusy(true);
    try {
      const r = await post<{ roots: LocalRoot[] }>("/local/roots", { path });
      onAdded(r.roots.length);
    } catch (x) {
      setErr((x as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="panel" style={{ padding: 16, display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" }} onSubmit={submit}>
      <div className="field" style={{ flex: "1 1 360px" }}>
        <label htmlFor="root-path">Folder path</label>
        <input id="root-path" className="input mono" value={path} autoFocus placeholder="D:\Videos" spellCheck={false}
          onChange={(e) => setPath(e.target.value)} aria-invalid={!!err} aria-describedby={err ? "root-err" : undefined} />
      </div>
      <button className="btn primary" type="submit" disabled={!path.trim() || busy}>Add</button>
      <button className="btn ghost" type="button" onClick={onCancel}>Cancel</button>
      {err && <div id="root-err" className="field-error" role="alert" style={{ flexBasis: "100%" }}>{err}</div>}
      <div className="faint" style={{ flexBasis: "100%", fontSize: 12.5 }}>
        Paste a folder path from Explorer's address bar. Local drives only; network shares are not supported.
      </div>
    </form>
  );
}

function RootFiles({ root, onRemoved }: { root: LocalRoot; onRemoved: () => void }) {
  const { data, error, loading, reload } = useApi<LocalFiles>(`/local/files?root=${root.index}`);
  const [filter, setFilter] = useState("");
  const [hideWatched, setHideWatched] = useState(false);
  const { push } = useToasts();
  const groups = useMemo(() => {
    const f = filter.trim().toLowerCase();
    const map = new Map<string, LocalFile[]>();
    for (const file of data?.files ?? []) {
      if (f && !file.rel.toLowerCase().includes(f) && !(file.media?.label.toLowerCase().includes(f))) continue;
      if (hideWatched && file.media?.watched) continue;
      const k = file.folder || "";
      map.set(k, [...(map.get(k) ?? []), file]);
    }
    return [...map.entries()];
  }, [data, filter, hideWatched]);

  const remove = async () => {
    if (!window.confirm(`Remove ${root.path} from the library? Files and their history are not touched.`)) return;
    try {
      await post("/local/roots/remove", { path: root.path });
      push({ kind: "info", title: "Folder removed from the library", body: root.path });
      onRemoved();
    } catch (x) {
      push({ kind: "error", title: "Could not remove the folder", body: (x as Error).message });
    }
  };

  if (error) return <ErrorState error={error} retry={reload} />;
  const tracked = data?.files.filter((f) => f.media).length ?? 0;
  return (
    <section className="section">
      <div className="toolbar">
        <label className="search-box" style={{ maxWidth: 360, flex: 1 }}>
          <Icon name="search" size={16} />
          <span className="sr-only">Filter files</span>
          <input value={filter} placeholder="Filter by name…" onChange={(e) => setFilter(e.target.value)} />
        </label>
        <label className="toggle"><input type="checkbox" checked={hideWatched} onChange={(e) => setHideWatched(e.target.checked)} />Hide watched</label>
        <span className="faint">{data ? `${data.files.length} videos · ${tracked} in your history` : ""}</span>
        <span style={{ flex: 1 }} />
        <button className="btn small" onClick={reload}><Icon name="refresh" size={14} />Rescan</button>
        <button className="btn small danger" onClick={remove}><Icon name="trash" size={14} />Remove folder</button>
      </div>
      {data?.scan.truncated && <Notice tone="warn">This folder has more videos than one list shows; only the first 20,000 are listed.</Notice>}
      {loading && !data ? <Loading rows={6} /> : groups.length === 0 ? (
        <Empty icon="video" title={data?.files.length ? "No videos match" : "No videos in this folder"}>
          {data?.files.length ? "Clear the filter to see everything." : "Supported: MKV, MP4, AVI, MOV, WebM, TS and other common containers."}
        </Empty>
      ) : groups.map(([folder, files]) => (
        <div key={folder} className="folder-group">
          <div className="folder-name"><Icon name="folder" size={15} />{folder || "Top level"}<span className="faint">· {files.length}</span></div>
          <div className="panel">{files.map((f) => <FileRow key={f.id} file={f} onDone={reload} />)}</div>
        </div>
      ))}
    </section>
  );
}

function FileRow({ file, onDone }: { file: LocalFile; onDone: () => void }) {
  const { play, busy } = usePlay(onDone);
  const [opening, setOpening] = useState(false);
  const { push } = useToasts();
  const m = file.media;
  // A never-played file has no record yet: register it (idempotent), then open its page.
  const details = async () => {
    setOpening(true);
    try {
      const r = await post<{ media_id: number; work_id: number | null }>("/local/register", { file_id: file.id });
      if (!m) libraryChanged();
      go(r.work_id != null ? `work/${r.work_id}` : `media/${r.media_id}`);
    } catch (e) {
      push({ kind: "error", title: "Could not open its details", body: e instanceof ApiError ? e.message : "The website could not reach its server." }, 10000);
      setOpening(false);
    }
  };
  const label = m?.label ?? file.name;
  const resumable = !!m && m.resume_target > 0;
  const target = { local: { file_id: file.id } };
  return (
    <div className="file-row">
      <Art title={label} shape="thumb" image={m?.artwork} fallback={m?.frame ?? file.thumb} />
      <div className="row-title">
        {m ? <a href={itemHref(m)} className="ellipsis"><b>{m.label}</b></a> : <b className="ellipsis">{file.name}</b>}
        <div className="card-meta">
          {m ? <StatusChip item={m} /> : <span className="chip outline">New</span>}
          {m?.provisional && <span className="chip warn" title="Identified from the file name only">Unconfirmed</span>}
          <span className="faint ellipsis" title={file.rel}>{m ? file.name : ""}</span>
        </div>
      </div>
      <div className="row-progress col-optional">
        {m ? <><span>{positionText(m, clock)}</span><Progress value={m.watched ? 1 : m.progress} tone={m.watched ? "good" : undefined} /></>
          : <span className="faint">Not played yet</span>}
      </div>
      <div className="faint col-optional nowrap">{bytes(file.size)}</div>
      <div className="row-actions">
        <button className="btn small" disabled={opening} onClick={details} aria-label={`Details for ${label}`}>
          {opening ? "Opening…" : "Details"}</button>
        <button className="btn primary small" disabled={!!busy} onClick={() => play(target, label)}>
          <Icon name="play" size={13} />{resumable ? `Resume ${clock(m!.resume_target)}` : "Play"}
        </button>
        {resumable && <button className="btn small" disabled={!!busy} title="Play from the beginning"
          onClick={() => play(target, label, { fromStart: true })}><Icon name="restart" size={14} /></button>}
      </div>
    </div>
  );
}
