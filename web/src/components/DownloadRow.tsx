import { useCallback, useEffect } from "react";
import { post, type VideoDownload } from "../api";
import { clock } from "../format";
import { useApi, useToasts, type Loaded } from "../hooks";
import { size } from "../releases";
import { isPhone } from "../tv/tv";
import { Progress } from "./Bits";
import { Icon } from "./Icon";

type Downloads = { items: VideoDownload[]; free_bytes?: number };

const running = (d: VideoDownload) => d.state === "downloading" || d.state === "queued";

/** The downloads, asked again every 2 s while one is running. */
export function useDownloads(on = true): Loaded<Downloads> {
  const r = useApi<Downloads>(on ? "/video/downloads" : null);
  const { data, reload } = r;
  useEffect(() => {
    if (!data?.items.some(running)) return;
    const timer = window.setTimeout(reload, 2000);
    return () => window.clearTimeout(timer);
  }, [data, reload]);
  return r;
}

export function useStartDownload(done: () => void) {
  const { push } = useToasts();
  return useCallback(async (release_id: string) => {
    if (isPhone()) (window as unknown as { WTNative?: { askNotifications?: () => void } }).WTNative?.askNotifications?.();
    push({ kind: "info", title: "Starting the download…" }, 4000);
    try {
      await post("/video/download", { release_id });
      push({ kind: "success", title: "Downloading", body: isPhone() ? "It goes on in the background. Find it under More, Downloads."
        : "It is listed under Downloads below; play it from there." });
      done();
    } catch (e) {
      push({ kind: "error", title: "Could not start the download", body: (e as Error).message });
    }
  }, [push, done]);
}

const STATE: Record<VideoDownload["state"], [string, string]> = { queued: ["Waiting", "outline"], downloading: ["Downloading", "outline"],
  complete: ["Downloaded", "good"], failed: ["Stopped", "warn"], cancelled: ["Paused", "outline"] };

/** One download: how far it is, and Play / Pause / Continue / Delete. `title`: say which film it is (the Downloads page). */
export function DownloadRow({ d, title, busy, onPlay, reload }: {
  d: VideoDownload; title?: string; busy: boolean; onPlay: () => void; reload: () => void;
}) {
  const { push } = useToasts();
  const act = async (path: string, body: object, failed: string) => {
    try { await post(path, body); } catch (e) { push({ kind: "error", title: failed, body: (e as Error).message }); }
    reload();
  };
  const [label, tone] = STATE[d.state];
  const line = [d.state === "complete" ? size(d.size_bytes) : `${size(d.done_bytes) ?? "0 MB"}${d.size_bytes ? ` of ${size(d.size_bytes)}` : ""}`,
    d.state === "downloading" && d.speed_bps ? `${(d.speed_bps / 2 ** 20).toFixed(1)} MB/s` : null,
    d.eta_s != null ? `${clock(d.eta_s)} left` : null, d.note, d.error].filter(Boolean).join(" · ");
  const remove = () => {
    if (window.confirm(`Delete this download (${title ?? d.release})?`)) void act("/video/download/cancel", { download_id: d.download_id, delete: true }, "Could not delete");
  };
  return (
    <div className="row release download">
      <div className="row-title">
        <b className={title ? undefined : "ellipsis"} title={d.file}>{title ?? d.release}</b>
        <div className="card-meta" style={{ flexWrap: "wrap" }}>
          <span className={`chip ${tone}`}>{label}</span>
          <span className="faint">{line}</span>
        </div>
        {d.size_bytes && d.state !== "complete" ? <Progress value={d.done_bytes / d.size_bytes} /> : null}
      </div>
      <div className="toolbar">
        {(d.playable || !isPhone()) && (
          <button className="btn primary" disabled={busy || !d.playable}
            title={d.playable ? (d.state === "complete" ? "Play the downloaded file" : "Play while it downloads (you can seek within what has arrived)") : "Starts once the first 48 MB have arrived"}
            onClick={onPlay}><Icon name="play" size={14} />Play</button>
        )}
        {running(d)
          ? <button className="btn ghost" onClick={() => void act("/video/download/cancel", { download_id: d.download_id, delete: false }, "Could not pause")}>Pause</button>
          : <>
            {d.state !== "complete" && <button className="btn" onClick={() => void act("/video/download/resume", { download_id: d.download_id }, "Could not continue")}><Icon name="download" size={14} />Continue</button>}
            <button className="btn ghost" aria-label="Delete" onClick={remove}><Icon name="trash" size={14} />{isPhone() ? null : "Delete"}</button>
          </>}
      </div>
    </div>
  );
}
