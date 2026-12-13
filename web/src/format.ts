// Display formatting. Positions round to the nearest second, as the tracker's
// own CLI does (fmt_clock); nothing here changes what was measured.

export function clock(seconds: number | null | undefined): string {
  if (seconds == null || !isFinite(seconds)) return "--:--";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const mm = String(m).padStart(2, "0");
  const ss = String(sec).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

export function duration(seconds: number | null | undefined): string {
  if (!seconds || seconds < 0) return "0m";
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h >= 1) return m ? `${h}h ${m}m` : `${h}h`;
  if (m >= 1) return `${m}m`;
  return `${s}s`;
}

export function remaining(position: number | null, total: number | null): string | null {
  if (position == null || !total || total <= 0) return null;
  const left = Math.max(0, total - position);
  return left < 60 ? "under a minute left" : `${duration(left)} left`;
}

export function relative(ms: number | null | undefined): string {
  if (!ms) return "never";
  const diff = Date.now() - ms;
  const min = Math.round(diff / 60000);
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  const h = Math.round(min / 60);
  if (h < 24) return `${h} h ago`;
  const d = Math.round(h / 24);
  if (d === 1) return "yesterday";
  if (d < 7) return `${d} days ago`;
  return new Date(ms).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export function dateTime(ms: number | null | undefined): string {
  if (!ms) return "-";
  return new Date(ms).toLocaleString(undefined, {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function percent(ratio: number): string {
  return `${Math.round(Math.max(0, Math.min(1, ratio)) * 100)}%`;
}

export function bytes(n: number): string {
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`;
  if (n >= 1e6) return `${Math.round(n / 1e6)} MB`;
  return `${Math.max(1, Math.round(n / 1e3))} KB`;
}

const PROVIDER_LABEL: Record<string, string> = { moviebox: "MovieBox", fourkhdhub: "4KHDHub", hdhub4u: "HDHub4u", moviesdrive: "MoviesDrive", movies4u: "Movies4u", dudefilms: "DudeFilms", kmmovies: "KMMovies", vegamovies: "VegaMovies", rogmovies: "RogMovies", zinkmovies: "ZinkMovies", cinevood: "CineVood", dramachi: "Dramachi", addons: "Addons" };

/** Where a title comes from: "Anime", "MovieBox", "4KHDHub", "Local file"... */
export function sourceLabel(origin: string, provider?: string | null): string {
  if (origin === "moviebox" && provider) return PROVIDER_LABEL[provider] ?? provider;
  return ORIGIN_LABEL[origin] ?? origin;
}

/** "MovieBox · 4KHDHub": the other sources a title was also watched on. */
export function alsoOn(item: { copies: { origin: string; provider: string | null }[] }): string {
  return [...new Set(item.copies.map((c) => sourceLabel(c.origin, c.provider)))].join(" · ");
}

/** Episode tag for episodes, e.g. "S01E05" or "Episode 5"; null for everything else. */
export function episodeTag(item: { kind: string; season: number | null; episode: number | null }): string | null {
  if (item.kind !== "episode" || item.episode == null) return null;
  const ep = String(item.episode);
  if (item.season) return `S${String(item.season).padStart(2, "0")}E${ep.padStart(2, "0")}`;
  return `Episode ${ep}`;
}

/** The name to show: the series title for an episode (the tag carries the number). */
export function displayTitle(item: { kind: string; title: string; label: string; show?: { title: string } | null }): string {
  return item.kind === "episode" ? item.show?.title || item.title || item.label : item.label;
}

/** Where to look for a title on the streaming sources, when its own copy does not play on this device (a file or a
 * Drive film of the PC). Null for anime and for clips without a real title. */
export function findHref(item: { kind: string; category: string; title: string; label: string; year: number | null; provisional?: boolean; show?: { title: string } | null }): string | null {
  if (item.category === "anime" || item.kind === "video" || item.provisional) return null;
  const series = item.kind !== "movie";
  const q = new URLSearchParams({ q: item.kind === "episode" ? item.show?.title || item.title : item.title, k: series ? "series" : "movie" });
  if (!series && item.year) q.set("y", String(item.year));
  return `#/find?${q}`;
}

export function titleHref(provider: string, subject: string): string {
  return `#/title?p=${encodeURIComponent(provider)}&s=${encodeURIComponent(subject)}`;
}

/** The series page of an item: AniList page, MovieBox/4KHDHub title page, else the show's own media page. */
export function showHref(item: { id: number; work_id?: number | null; show?: { id: number; anime: number | null; video: { provider: string; subject: string } | null } | null }): string {
  const s = item.show;
  if (s?.anime != null) return `#/anime/${s.anime}`;
  if (s?.video) return titleHref(s.video.provider, s.video.subject);
  if (!s && item.work_id != null) return `#/work/${item.work_id}`;
  return `#/media/${s?.id ?? item.id}`;
}

/** An item's own detail page: the film page for films, else its media page. */
export function itemHref(item: { id: number; work_id?: number | null; kind?: string; show?: { anime: number | null } | null }): string {
  if (item.show?.anime != null && item.kind !== "episode") return `#/anime/${item.show.anime}`;
  return item.work_id != null ? `#/work/${item.work_id}` : `#/media/${item.id}`;
}

export const ORIGIN_LABEL: Record<string, string> = {
  anime: "Anime",
  moviebox: "MovieBox",
  local: "Local file",
  drive: "My Drive",
  url: "Stream",
  other: "Video",
};

export const SOURCE_LABEL: Record<string, string> = {
  "anime-sh": "anime-sh",
  moviebox: "MovieBox",
  mpv: "mpv",
  drive: "My Drive",
};

export function launcherLabel(source: string | null, launcher: string | null): string {
  if (launcher === "web") return "Website";
  if (launcher === "cli") return "watch play";
  if (launcher === "direct") return "mpv";
  return SOURCE_LABEL[source ?? ""] ?? source ?? "unknown";
}
