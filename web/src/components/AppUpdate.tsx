import { said } from "../wording";
import { friendly } from "../wording";
import { useEffect, useRef, useState } from "react";
import { get, post } from "../api";
import { bytes } from "../format";
import { usePoll, useToasts } from "../hooks";
import { isPhone, useFeature } from "../tv/tv";
import { Icon } from "./Icon";

interface UpdateStatus {
  name: string; state: "none" | "checking" | "available" | "downloading" | "ready"; error?: string | null; done: number;
  latest: { name: string; code: number; size: number } | null;
}
const install = () => (window as unknown as { WTNative?: { installUpdate?: () => void } }).WTNative?.installUpdate?.();

/** The app's own updates, put into the private Drive folder by the PC (watchtracker.app_update). */
function useAppUpdate(on: boolean) {
  const { push } = useToasts();
  const [st, setSt] = useState<UpdateStatus | null>(null);
  const wanted = useRef(false);                       // the viewer asked for it here: go on to the installer when it is down
  const busy = st?.state === "checking" || st?.state === "downloading";
  usePoll(() => { if (on) get<UpdateStatus>("/app/update").then(setSt).catch(() => {}); }, busy ? 1000 : 60_000);
  useEffect(() => {
    if (!wanted.current || !st || busy) return;
    wanted.current = false;
    if (st.state === "ready") install();
    else if (st.error) push({ kind: "error", title: "The update could not be downloaded", body: friendly(st.error) });
  }, [st, busy, push]);
  const ask = async (path: string) => {
    try { setSt(await post<UpdateStatus>(path)); }
    catch (e) { wanted.current = false; push({ kind: "error", title: "Could not update", body: said(e) }); }
  };
  return {
    st, busy, check: () => ask("/app/update/check"),
    update: () => {
      if (st?.state === "ready") { install(); return; }
      wanted.current = true;
      void ask("/app/update/download");
    },
  };
}

function UpdateButton({ st, update }: { st: UpdateStatus; update: () => void }) {
  if (st.state === "downloading") return <span className="muted" role="status">{st.done ? `${Math.floor((100 * st.done) / (st.latest?.size || 1))}%` : "Connecting…"}</span>;
  return <button className="btn primary small" onClick={update}>{st.state === "ready" ? "Install" : "Update"}</button>;
}

/** Above the tabs when there is a newer version; "Not now" hides it until the app is opened again. */
export function UpdateBar() {
  const { st, update } = useAppUpdate(useFeature("app_update"));
  const [hidden, setHidden] = useState(false);
  if (hidden || !st?.latest || st.state === "checking" || st.state === "none") return null;
  return (
    <aside className="update-bar" aria-label="App update">
      <span>{st.state === "downloading" ? "Downloading the update" : "An update is available"}<small className="muted"> {bytes(st.latest.size)}</small></span>
      <UpdateButton st={st} update={update} />
      <button className="btn ghost small icon-btn" aria-label="Not now" onClick={() => setHidden(true)}><Icon name="x" size={16} /></button>
    </aside>
  );
}

export function UpdateSettings() {
  const on = useFeature("app_update") && isPhone();
  const { st, busy, check, update } = useAppUpdate(on);
  if (!on || !st) return null;
  return (
    <section className="panel sync" style={{ padding: "16px 18px" }}>
      <h2 style={{ marginBottom: 4 }}>App</h2>
      <p className="muted" style={{ marginTop: 0 }}>
        Version {st.name}. {st.state === "checking" ? "Looking for a newer one…" : st.error ? <span className="sync-bad">{friendly(st.error)}</span>
          : st.latest ? `Version ${st.latest.name} is available.` : "Up to date."}
      </p>
      <div className="sync-actions">
        {st.latest && st.state !== "checking" && <UpdateButton st={st} update={update} />}
        <button className="btn small" disabled={busy} onClick={check}><Icon name="refresh" size={15} />Check for updates</button>
      </div>
    </section>
  );
}
