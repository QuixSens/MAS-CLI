import { Empty, ErrorState, Loading } from "../components/Bits";
import { DownloadRow, useDownloads } from "../components/DownloadRow";
import { bytes } from "../format";
import { usePlay } from "../hooks";

const tag = (s: number, e: number) => `S${String(s).padStart(2, "0")}E${String(e).padStart(2, "0")}`;

/** Everything downloaded or being downloaded. Needs no network: what is finished plays from here. */
export function DownloadsPage() {
  const r = useDownloads();
  const { play, busy } = usePlay();
  if (r.error && !r.data) return <ErrorState error={r.error} retry={r.reload} />;
  if (!r.data) return <Loading rows={3} />;
  const items = [...r.data.items].sort((a, b) => a.title.localeCompare(b.title) || a.season - b.season || a.episode - b.episode);
  const used = items.reduce((n, d) => n + d.done_bytes, 0);
  return (
    <>
      <div className="page-head"><div><h1>Downloads</h1>
        {items.length > 0 && <p>{[`${bytes(used)} used`, r.data.free_bytes != null ? `${bytes(r.data.free_bytes)} free` : null].filter(Boolean).join(", ")}</p>}</div></div>
      {items.length === 0
        ? <Empty icon="download" title="Nothing downloaded yet">Open a film or episode and press the download button next to a release.</Empty>
        : (
          <div className="panel list" aria-label="Downloads">
            {items.map((d) => {
              const name = d.season || d.episode ? `${d.title} ${tag(d.season, d.episode)}` : d.title;
              return <DownloadRow key={d.download_id} d={d} title={name} busy={!!busy} reload={r.reload}
                onPlay={() => play({ download: { download_id: d.download_id } }, name)} />;
            })}
          </div>
        )}
    </>
  );
}
