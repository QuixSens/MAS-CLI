import { useEffect, useMemo, useState } from "react";
import qrcode from "qrcode-generator";
import { get, post } from "../api";
import { relative } from "../format";
import { libraryChanged, usePoll, useToasts } from "../hooks";
import { isApp, isPhone, useFeature } from "../tv/tv";
import { Icon } from "./Icon";

interface SyncStatus {
  connected: boolean; device: { name: string; platform: string }; has_client: boolean;
  signing_in: boolean; sign_in_error?: string | null;
  ok_at?: number | null; error?: string | null; code?: string | null; clock_skew_s?: number | null; skipped: number;
  devices: { name?: string; platform?: string }[];
}

type Native = { scanCode?: () => void };
const native = () => (window as unknown as { WTNative?: Native }).WTNative;

/** The sign-in as a QR code. Drawn here, in the page: the code never goes to any service. */
function Qr({ text }: { text: string }) {
  const { n, d } = useMemo(() => {
    const q = qrcode(0, "L");
    q.addData(text);
    q.make();
    const size = q.getModuleCount();
    let path = "";
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) if (q.isDark(y, x)) path += `M${x + 4} ${y + 4}h1v1h-1z`;
    return { n: size + 8, d: path };
  }, [text]);
  return (
    <svg className="qr" viewBox={`0 0 ${n} ${n}`} shapeRendering="crispEdges" role="img" aria-label="Sync code">
      <rect width={n} height={n} fill="#fff" /><path d={d} fill="#000" />
    </svg>
  );
}

/** History sync between this viewer's own devices, through a hidden app folder in their Google Drive. */
export function SyncSettings() {
  const { push } = useToasts();
  const canSignIn = useFeature("sync_connect");
  const [st, setSt] = useState<SyncStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const [typed, setTyped] = useState("");

  usePoll(() => {
    get<SyncStatus>("/sync").then((s) => setSt((old) => {
      if (old && s.ok_at && s.ok_at !== old.ok_at) libraryChanged();
      return s;
    })).catch(() => {});
  }, 3000);

  const run = async (path: string, body: object, failed: string) => {
    setBusy(true);
    try { setSt(await post<SyncStatus>(path, body)); return true; }
    catch (e) { push({ kind: "error", title: failed, body: (e as Error).message }); return false; }
    finally { setBusy(false); }
  };
  const pair = async (text: string) => {
    if (text.trim() && await run("/sync/pair", { code: text.trim() }, "Could not connect")) {
      setTyped("");
      push({ kind: "success", title: "Sync is on", body: "Your history from the other devices is on its way." });
    }
  };
  useEffect(() => {
    const on = (e: Event) => void pair(String((e as CustomEvent).detail ?? ""));
    window.addEventListener("wt-scan", on);
    return () => window.removeEventListener("wt-scan", on);
  }); // pair is new on every render
  // The code is a sign-in: it does not stay on the screen.
  useEffect(() => {
    if (!code) return;
    const t = window.setTimeout(() => setCode(null), 120_000);
    return () => window.clearTimeout(t);
  }, [code]);

  const show = async () => {
    try { setCode((await post<{ code: string }>("/sync/code")).code); }
    catch (e) { push({ kind: "error", title: "Could not make the code", body: (e as Error).message }); }
  };

  if (!st) return null;
  const others = st.devices.map((d) => d.name || "Another device");
  return (
    <section className="panel sync" style={{ padding: "16px 18px" }}>
      <h2 style={{ marginBottom: 4 }}>Sync</h2>
      <p className="muted" style={{ marginTop: 0 }}>
        Watch history, resume positions, the watchlist and your Trakt / TMDB connections on all your devices, through a private folder in your own Google Drive.
      </p>
      {st.connected ? (
        <>
          <dl className="kv">
            <dt>Status</dt>
            <dd>{st.error ? <span className="sync-bad">{st.error}</span> : st.ok_at ? `Synced ${relative(st.ok_at)}` : "First sync running…"}</dd>
            <dt>This device</dt><dd>{st.device.name}</dd>
            <dt>Other devices</dt><dd>{others.length ? others.join(", ") : "None yet"}</dd>
            {!!st.clock_skew_s && Math.abs(st.clock_skew_s) > 120 && (
              <><dt>Clock</dt><dd className="sync-bad">This device's clock is {Math.round(Math.abs(st.clock_skew_s) / 60)} min off. Correct it, or the order of your history will be wrong.</dd></>)}
            {st.skipped > 0 && <><dt>Not read</dt><dd>{st.skipped} file(s) from a newer version. Update this device.</dd></>}
          </dl>
          <div className="sync-actions">
            <button className="btn" disabled={busy} onClick={() => run("/sync/now", {}, "Could not sync")}><Icon name="refresh" size={15} />Sync now</button>
            {canSignIn && !code && <button className="btn" onClick={show}><Icon name="plus" size={15} />Add a device</button>}
            {canSignIn && st.code === "expired" && <button className="btn primary" onClick={() => run("/sync/connect", {}, "Could not connect")}>Connect again</button>}
            <button className="btn ghost" disabled={busy} onClick={() => { setCode(null); void run("/sync/disconnect", {}, "Could not disconnect"); }}>Turn off here</button>
          </div>
          {code && (
            <div className="sync-code">
              <Qr text={code} />
              <div>
                <p><b>On the phone:</b> Watch Tracker, More, Settings, Scan code.</p>
                <p className="muted">This code gives access to your sync folder. Show it only to your own devices. It hides by itself after two minutes.</p>
                <div className="sync-actions">
                  <button className="btn small" onClick={() => navigator.clipboard.writeText(code)
                    .then(() => push({ kind: "success", title: "Code copied" }), () => push({ kind: "error", title: "Could not copy" }))}>Copy as text</button>
                  <button className="btn ghost small" onClick={() => setCode(null)}>Hide</button>
                </div>
              </div>
            </div>
          )}
        </>
      ) : canSignIn ? (
        <>
          {st.sign_in_error && <p className="sync-bad">{st.sign_in_error}</p>}
          {st.has_client ? (
            <div className="sync-actions">
              <button className="btn primary" disabled={busy} onClick={() => run("/sync/connect", {}, "Could not connect")}>
                <Icon name="cloud" size={15} />{st.signing_in ? "Open Google's page again" : "Connect Google Drive"}</button>
              {st.signing_in && <span className="muted">Waiting for you to allow it in the browser…</span>}
            </div>
          ) : <p>Connect <a href="#/drive">My Drive</a> with your own Client ID first; sync uses the same one.</p>}
        </>
      ) : (
        <>
          <p>On the PC, open Settings, Sync, Add a device. Then {isPhone() ? "scan the code it shows" : "enter the code here"}.</p>
          <div className="sync-actions">
            {isPhone() && native()?.scanCode && <button className="btn primary" disabled={busy} onClick={() => native()!.scanCode!()}>Scan code</button>}
            <form className="sync-paste" onSubmit={(e) => { e.preventDefault(); void pair(typed); }}>
              <label className="search-box"><span className="sr-only">Sync code</span>
                <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="or paste the code" autoComplete="off" spellCheck={false} autoCapitalize="none" /></label>
              <button className="btn" disabled={busy || !typed.trim()}>{busy ? "Connecting…" : "Connect"}</button>
            </form>
          </div>
        </>
      )}
      {isApp() && st.connected && st.code === "expired" && <p>Turn sync off here, then scan a new code from the PC.</p>}
    </section>
  );
}
