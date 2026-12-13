// The watchlist as every page sees it: is this title on it, and one button that puts it there or takes it off.
import { useEffect, useState, useSyncExternalStore } from "react";
import { get, post, type CatalogItem, type OfficialTitle, type WatchlistEntry } from "../api";
import { onLibraryChanged, useToasts } from "../hooks";
import { said } from "../wording";
import { Icon } from "./Icon";

let entries: WatchlistEntry[] | null = null;
let asking = false;
const subs = new Set<() => void>();
const tell = () => subs.forEach((f) => f());
function load() {
  if (asking) return;
  asking = true;
  get<{ items: WatchlistEntry[] }>("/watchlist").then((r) => { entries = r.items; tell(); }).catch(() => {}).finally(() => { asking = false; });
}
onLibraryChanged(() => { if (entries) load(); });
export const listChanged = load;

const useEntries = () => {
  useEffect(() => { if (!entries) load(); }, []);
  return useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f); }; }, () => entries);
};

const norm = (s: string) => s.toLowerCase().normalize("NFKD").replace(/[^\p{L}\p{N}]+/gu, " ").trim();

/** What to put on the list, and how an entry for it is recognised. */
export type Listed = { body: object; key?: string; title: string; year?: number | string | null; kind?: string };
export const catalogListed = (c: CatalogItem): Listed => ({
  body: { catalog: { id: c.id, title: c.title, kind: c.type, year: c.year, poster: c.poster } }, key: c.id, title: c.title, year: c.year, kind: c.type });

/** A title by its official record, or by what is known when there is none. */
export const officialListed = (o: OfficialTitle | null, series: boolean, or: Listed): Listed =>
  o?.id && o.title ? { ...or, body: { catalog: { id: o.id, title: o.title, kind: series ? "series" : "movie", year: o.year ?? null, poster: o.poster ?? null } }, key: or.key ?? o.id } : or;

function find(list: WatchlistEntry[] | null, w: Listed): WatchlistEntry | undefined {
  return list?.find((e) => (w.key && e.identity_key === w.key)
    || (!!w.kind && e.kind === w.kind && norm(e.title) === norm(w.title) && (!w.year || !e.year || Number(String(w.year).slice(0, 4)) === e.year)));
}

export function useMyList(w: Listed) {
  const list = useEntries();
  const { push } = useToasts();
  const [busy, setBusy] = useState(false);
  const entry = find(list, w);
  const toggle = async () => {
    setBusy(true);
    try {
      if (entry) await post(`/watchlist/${entry.id}/remove`, {});
      else await post("/watchlist", w.body);
      push({ kind: "success", title: entry ? "Removed from My List" : "Added to My List", body: w.title }, 3000);
      load();
    } catch (e) {
      push({ kind: "error", title: "Couldn't change My List", body: said(e) });
    } finally {
      setBusy(false);
    }
  };
  return { on: !!entry, busy, toggle };
}

/** "My List" next to Play; `round`: only the sign, on a card. */
export function ListButton({ what, round }: { what: Listed; round?: boolean }) {
  const { on, busy, toggle } = useMyList(what);
  const label = on ? `Remove ${what.title} from My List` : `Add ${what.title} to My List`;
  return round
    ? <button className="round small quick" disabled={busy} aria-pressed={on} aria-label={label} title={on ? "Remove from My List" : "Add to My List"}
        onClick={(e) => { e.preventDefault(); e.stopPropagation(); void toggle(); }}><Icon name={on ? "check" : "plus"} size={15} /></button>
    : <button className="btn" disabled={busy} aria-pressed={on} aria-label={label} onClick={toggle}><Icon name={on ? "check" : "plus"} size={16} />My List</button>;
}
