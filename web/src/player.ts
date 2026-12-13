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
