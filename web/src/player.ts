// Is something playing (or about to)? Trailers behind a page stay quiet then.
import { useSyncExternalStore } from "react";

const why = new Set<string>();
const subs = new Set<() => void>();
export function setPlaying(reason: string, on: boolean) {
  if (why.has(reason) === on) return;
  if (on) why.add(reason); else why.delete(reason);
  subs.forEach((f) => f());
}
export const usePlaying = () => useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f); }; }, () => why.size > 0);

/** A YouTube video the page itself plays, in YouTube's frame (when our players cannot open it); tracked like any play. */
export interface YouTubeScreenItem {
  item_id: string; video: string; list: string | null; start: number; title: string;
  next: { video: string; label: string } | null;
  skips: { start: number; end: number; label: string }[];
}
let screen: YouTubeScreenItem | null = null;
const screenSubs = new Set<() => void>();
export function setYouTubeScreen(item: YouTubeScreenItem | null) {
  if (item && !screen) history.pushState({ ...(history.state ?? {}), ytscreen: true }, "");   // Back closes it
  screen = item;
  setPlaying("youtube", !!item);
  screenSubs.forEach((f) => f());
}
export const useYouTubeScreen = () =>
  useSyncExternalStore((f) => { screenSubs.add(f); return () => { screenSubs.delete(f); }; }, () => screen);
