// Typed client for the local backend (src/watchweb). Shapes mirror
// src/watchweb/views.py and app.py; the backend's API tests pin the same keys.

import { friendly } from "./wording";

import type { YouTubeScreenItem } from "./player";
export type Origin = "anime" | "moviebox" | "local" | "drive" | "youtube" | "url" | "other";
export type Status = "watched" | "in_progress" | "started" | "unwatched";

export interface PlayCapability {
  web: boolean;
  reason: string | null;
}

/** The series-level identity of an item (for an episode: its show). */
export interface ShowRef {
  id: number;
  title: string;
  anime: number | null;
  video: { provider: string; subject: string } | null;
}

export interface ItemCopy {
  media_id: number;
  provider: string | null;
  origin: Origin;
  label: string;
  last_watched_at: number | null;
}

export interface Item {
  id: number;
  label: string;
  title: string;
  kind: "movie" | "series" | "episode" | "video";
  category: "anime" | "tv" | "film" | "other";
  year: number | null;
  season: number | null;
  episode: number | null;
  parent_id: number | null;
  origin: Origin;
  provider: string | null;
  provisional: boolean;
  duration: number | null;
  resume_position: number | null;
  resume_target: number;
  progress: number;
  coverage_seconds: number;
  coverage: number;
  watched: boolean;
  completion_count: number;
  status: Status;
  last_watched_at: number | null;
  viewing_seconds: number;
  session_count: number;
  source_app: string | null;
  play: PlayCapability;
  show?: ShowRef;
  artwork?: string | null; // poster; a lazy /api/v1/art/<id> that 404s when there is none
  thumb?: string | null; // small poster for list rows; lazy, may 404
  backdrop?: string | null; // wide slot; a portrait poster for MovieBox/4KHDHub titles; may 404 too
  group: string; // stable key of the logical title across sources
  frame: string | null; // a frame from a local file (same-origin JPEG; may 404): the poster fallback
  work_id: number | null; // the canonical film record (films only)
  copies: ItemCopy[]; // the same title's records from other sources
}

/** available = playback through anime-sh; catalog = AniList browsing (direct, no anime-sh). */
export interface AnimeStatus {
  available: boolean;
  catalog: boolean;
  reason: string | null;
}

export interface Session {
  id: string;
  media_id: number | null;
  label: string | null;
  source_app: string | null;
  launcher: string | null;
  started_at: number;
  ended_at: number | null;
  start_position: number | null;
  last_position: number | null;
  duration: number | null;
  viewing_seconds: number;
  content_seconds: number;
  seeks: number;
  pauses: number;
  speed: number | null;
  state: string;
  end_reason: string | null;
  completed: boolean;
  completion_note: string | null;
  rewatch: boolean;
}

export interface MediaDetail extends Item {
  identity_key: string;
  aliases: string[];
  tags: string[];
  external_ids: { namespace: string; value: string; source: string }[];
  sources: { kind: string; locator: string; replayable: boolean; last_seen: number }[];
  coverage_intervals: [number, number][];
  sessions: Session[];
  completions: { at: number; basis: string; source: string; session_id: string | null }[];
  children: { id: number; label: string }[];
  pending: number;
  note: string | null;
}

export interface NowPlaying {
  responding?: boolean;
  id: string;
  media_id: number | null;
  label: string | null;
  source_app: string;
  launcher: string | null;
  started_at: number;
  last_position: number | null;
  last_position_at: number | null;
  duration: number | null;
  active_seconds: number;
  paused: number | null;
  pid: number | null;
}

export interface WatchlistEntry {
  id: number;
  title: string;
  label: string;
  note: string | null;
  media_id: number | null;
  added_at: number;
  removed_at: number | null;
  watched: boolean;
  resume_position: number | null;
  item?: Item;
  identity_key?: string | null;
  kind?: string | null;
  year?: number | null;
  found_in?: string | null;
  artwork?: string | null;
  open?: { anime: number } | { video: { provider: string; subject: string } } | { find: { title: string; year: number | null; kind: string } } | null;
}

export interface Totals {
  viewing_seconds: number;
  sessions: number;
  completions: number;
  distinct_titles: number;
}

/** The show's finished episode, plus the one to watch next. */
export type UpNextItem = Item & { next_episode: number | null; next_season?: number | null };

export interface Home {
  now_playing: NowPlaying[];
  continue: Item[];
  up_next?: UpNextItem[];
  recent: Item[];
  watchlist: WatchlistEntry[];
  week: Totals;
  totals: Totals;
}

export interface Stats {
  period: string;
  sessions: number;
  viewing_seconds: number;
  media_seconds_played: number;
  distinct_titles: number;
  completions: number;
  completed_movies: number;
  completed_episodes: number;
  rewatches: number;
  distinct_completed: number;
  by_category: Record<string, { sessions: number; active_seconds: number }>;
  by_source: Record<string, { sessions: number; active_seconds: number }>;
  top_titles: { id: number; label: string; active_seconds: number; origin: Origin; provider: string | null }[];
}

export interface SearchHit {
  id: number;
  label: string;
  kind: string;
  category: string;
  provisional: number;
  watched: boolean;
  sessions: number;
  identity_key: string;
  origin: Origin;
  work_id?: number | null;
  anime?: number | null;
  show_id: number;
  show: string;
  art: string;
}

export interface Job {
  id: string;
  kind: string;
  label: string;
  start: number;
  created_at: number;
  state: "resolving" | "launching" | "playing" | "ended" | "failed" | "cancelled";
  pid: number | null;
  session_id: string | null;
  exit_code: number | null;
  message: string | null;
  /** YouTube: it failed for want of a sign-in (age-restricted). */
  sign_in?: boolean;
  episode: number | null;
  details?: FailureDetail[];
  target: Record<string, unknown>;
  events: JobEvent[];
  /** YouTube: `fallback` = our players could not open it (the page may play it in YouTube's frame); else what that frame plays. */
  embed?: { fallback: true } | YouTubeScreenItem;
}

/** What one source did in a play that failed. */
export interface FailureDetail {
  provider: string;
  reason: string;
}

export interface LocalRoot {
  index: number;
  path: string;
  exists: boolean;
}

export interface LocalFile {
  id: string;
  name: string;
  rel: string;
  folder: string;
  size: number;
  mtime: number;
  thumb: string; // same-origin frame JPEG; may 404
  media?: Item;
}

export interface LocalFiles {
  root: string;
  files: LocalFile[];
  scan: { dirs: number; skipped_links: number; errors: number; truncated: boolean; ms: number };
}

export interface Diagnostics {
  version: string;
  schema_version: number;
  counts: Record<string, number>;
  pending: number;
  last_session_at: number | null;
  synced_change_at?: number | null;
  daemon: { running: boolean; pid: number | null; heartbeat_age_s: number | null; heartbeat_fresh: boolean };
  server: { pid: number; port: number; uptime_s: number; bind: string };
  paths: Record<string, string>;
  mpv: string;
  mpv_present: boolean;
  video?: { available: boolean; reason: string | null; bridge: { running: boolean; pid?: number | null; generation?: number } };
}

export class ApiError extends Error {
  /** `detail` is the response's whole error object (e.g. work_id on a 409 "moved"). */
  constructor(public status: number, public code: string, message: string, public detail: Record<string, unknown> = {}) {
    super(message);
    this.name = "ApiError";
  }
}

let onSessionLost: (() => void) | null = null;
export function setSessionLostHandler(fn: () => void) {
  onSessionLost = fn;
}

async function handle<T>(r: Response): Promise<T> {
  if (r.ok) return (await r.json()) as T;
  let code = "http_" + r.status;
  let message = `Request failed (${r.status})`;
  let detail: Record<string, unknown> = {};
  try {
    const body = await r.json();
    if (body?.error) {
      code = body.error.code ?? code;
      message = body.error.message ?? message;
      detail = body.error;
    }
  } catch {
    /* not JSON */
  }
  // Only the server's own "no session" answer closes the app; any other refusal is shown where it happened.
  if (r.status === 401 && code === "no_session" && onSessionLost) onSessionLost();
  if (r.status >= 400) console.warn(`${code}: ${message}`);
  throw new ApiError(r.status, code, friendly(message, code), detail);
}

export async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const r = await fetch(`/api/v1${path}`, { credentials: "same-origin", signal });
  return handle<T>(r);
}

export async function post<T>(path: string, body: unknown = {}): Promise<T> {
  const r = await fetch(`/api/v1${path}`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-WT": "1" },
    body: JSON.stringify(body),
  });
  return handle<T>(r);
}

// ------------------------------------------------------------------ anime (Phase 2)

export interface Anime {
  anilist: number;
  mal: number | null;
  title: string;
  titles: { romaji: string | null; english: string | null; native: string | null };
  format: string | null;
  status: string | null;
  episodes: number | null;
  aired_through: number | null;
  season: string | null;
  year: number | null;
  genres: string[];
  synopsis: string | null;
  score: number | null;
  popularity: number | null;
  studio: string | null;
  duration_min: number | null;
  cover: string | null;
  banner: string | null;
  next_airing_episode: number | null;
  next_airing_at: number | null;
  airing_episode?: number;
  airing_at?: number;
  relation?: string;
}

export interface EpisodeState {
  media_id: number;
  resume_target: number;
  duration: number | null;
  watched: boolean;
  completion_count: number;
  coverage: number;
  last_watched_at: number | null;
  viewing_seconds: number;
}

export interface AnimeDetail extends Anime {
  relations: Anime[];
  tracker: Record<string, EpisodeState>;
  /** The language to open the show in when the URL names none: how it was last watched, else anime-sh's default. */
  audio?: { preferred: "sub" | "dub"; why: "last_played" | "default" };
}

export interface DiscoverSection {
  items: Anime[];
  error: string | null;
}

export interface AnimeDiscover {
  trending: DiscoverSection;
  season: DiscoverSection & { name: string; year: number };
  airing: DiscoverSection;
}

export interface AnimeSource {
  id: string;
  provider: string;
  title: string;
  episodes: number | null;
  audio: "sub" | "dub";
  confidence: number;
  /** false: the title doesn't confirm this is the season you opened. */
  season_ok?: boolean;
}

/** How one provider's search went, so a failure never reads as "not carried". */
export interface AnimeProviderStatus {
  name: string;
  status: "ok" | "no_match" | "filtered" | "timeout" | "blocked" | "error" | "crashed";
  detail: string | null;
  ms: number;
}

export interface AudioTracks {
  tracks: { lang: string; name: string }[];
  selected: string | null;
}

export interface AnimeEpisodes {
  available: number[];
  planned: number | null;
  aired_through: number | null;
  tracker: Record<string, EpisodeState>;
  error: string | null;
  ms: number;
}

export interface JobEvent {
  seq: number;
  t: number;
  kind: string;
  episode?: number | null;
  message?: string;
  error?: string;
  start_s?: number;
  proxied?: boolean;
  host?: string | null;
  position_s?: number;
  duration_s?: number;
  [k: string]: unknown;
}

// ------------------------------------------------------------------ movies & series (Phase 3, MovieBox bridge)

export type VideoProvider = "moviebox" | "fourkhdhub" | "hdhub4u" | "moviesdrive" | "movies4u" | "dudefilms" | "kmmovies" | "vegamovies" | "rogmovies" | "zinkmovies" | "cinevood";

/** One provider's copy of a film or show (search-all groups them). */
export interface VideoCopy {
  provider: VideoProvider;
  subject: string;
  title: string | null;
  year: string | null;
}

export interface Video {
  provider: VideoProvider;
  subject: string;
  title: string;
  type: "movie" | "series" | string;
  year: string | null;
  seasons: number | null;
  poster: string | null;
  metrics?: { trending: number | null; rating: number | null; recent_rating: number | null; popularity: number | null };
  copies?: VideoCopy[];       // search-all: every provider's copy, the first is the one opened
  sources?: VideoProvider[];
}

export interface VideoState extends EpisodeState {
  resume_position: number | null;
  elsewhere?: string | null; // provider id when this progress was recorded on another source's copy
}

export interface VideoTitle {
  provider: VideoProvider;
  subject: string;
  title: string;
  type: string;
  year: string | null;
  description: string | null;
  tagline: string | null;
  imdb_rating: string | null;
  director: string | null;
  stars: string | null;
  duration: string | null;
  genres: string[];
  poster: string | null;
  dubs: { subject: string; label: string; language: string; current: boolean }[];
  series: boolean;
  seasons: { number: number; episodes: { number: number; title: string | null; overview: string | null }[] }[];
  identity: string;
  tracker: Record<string, VideoState>;
  work_id: number | null;
}

export interface Trailer { key: string; name: string; type: string; thumb?: string | null }

/** How a title looks: its logo, wide pictures (`card` carries its name, `backdrop` does not) and its trailers. */
export interface Look {
  logo: string | null;
  card: string | null;
  backdrop: string | null;
  backdrop_full: string | null;
  trailers: Trailer[];
  certificate: string | null;
  runtime_min: number | null;
  seasons: number | null;
  genres: string[];
}

/** A title from the catalog (TMDB or Trakt): what exists and how it is rated; where to play it is found on click. */
export interface CatalogItem {
  id: string;
  type: "movie" | "series";
  title: string;
  year: string | null;
  rating: number | null;
  poster: string | null;
  backdrop?: string | null;
  overview: string | null;
  rank?: number;
  look?: Look;
}

/** The official record of a title (TMDB / Trakt), when one is connected and clearly is this title. */
export interface OfficialTitle {
  matched: boolean;
  id?: string;
  title?: string;
  year?: number | null;
  overview?: string | null;
  genres?: string[];
  imdb_rating?: string;
  poster?: string | null;
  backdrop?: string | null;
  cast?: string[];
  director?: string | null;
  runtime_min?: number | null;
  status?: string | null;
  seasons?: { number: number; episodes: OfficialEpisode[] }[];
  look?: Look | null;
  people?: { name: string; character: string | null; photo: string | null }[];
  similar?: CatalogItem[];
}
export interface OfficialEpisode {
  number: number; title: string | null; overview: string | null; air_date: string | null; runtime_min: number | null;
  still?: string | null;
}

export interface DriveStatus {
  installed: boolean;
  connected: boolean;
  connecting: boolean;
  account: string | null;
  serving: boolean;
  can_delete: boolean;
}

export interface DriveStorage {
  total: number | null;
  used: number | null;
  trashed: number | null;
  free: number | null;
}

export interface DriveFile {
  file_id: string;
  name: string;
  folder: string;
  size_bytes: number | null;
  modified: string | null;
  position: number | null;
  duration: number | null;
  watched: boolean;
  /** The film's / show's poster (files played before), else null; thumb: a frame of the file itself. */
  artwork?: string | null;
  thumb?: string | null;
}

export interface OlaFiles {
  post: { name: string; year: string; url: string } | null;
  files: { filename: string; size: string | null; quality: string | null; group: string | null; url: string;
    pack?: boolean | null }[];
}

export interface VideoRelease {
  release_id: string;
  filename: string;
  quality: string | null;
  resolution: number | null;
  size_bytes: number | null;
  codec: string | null;
  language: string | null;
  mirrors: string[];
  drive_page?: string | null; // a file page that can copy the file into your Google Drive (GDFlix)
  host: string | null;
  dash: boolean;
  captions: boolean;
  last_played: boolean;
  match?: number; // how like the release the viewer plays (0: another resolution, or nothing known)
  /** How the file was made ("REMUX", "BluRay", "WEB-DL", "WEBRip", "HDTV", "Theatre recording"), when its name says. */
  tier: string | null;
  theatre: boolean;
  /** The title the file names, when it shares no word with this title's (likely another show's file). */
  other_title: string | null;
  /** Higher is better; compares releases of one episode across sources. */
  rank: number[];
  /** It would not open a moment ago (listed last, skipped by fallbacks). */
  down: boolean;
}

export interface VideoDownload {
  download_id: string;
  provider: VideoProvider;
  subject: string;
  season: number;
  episode: number;
  title: string;
  release: string;
  file: string;
  size_bytes: number | null;
  done_bytes: number;
  state: "queued" | "downloading" | "complete" | "failed" | "cancelled";
  error: string | null;
  /** What a running download waits for (no network). */
  note?: string | null;
  poster?: string | null;
  speed_bps: number;
  eta_s: number | null;
  playable: boolean;
}

export interface VideoReleases {
  items: VideoRelease[];
  suggested: string | null;
  identity: string;
  /** Why this source's list may be partial this time (a page it could not read, its index being refreshed); null: complete. */
  incomplete?: string | null;
}

export interface VideoCaption {
  caption_id: string;
  name: string;
}

// ------------------------------------------------------------------ film pages (works)

export interface WorkSource extends Item {
  files: { path: string; exists: boolean }[];
  note: string | null;
  is_lead: boolean;
}

export interface WorkPage {
  work: {
    id: number; kind: "movie" | "series"; title: string; year: number | null;
    imdb_id: string | null; tmdb_id: string | null; wikidata_id: string | null;
    basis: "single" | "title" | "external-id" | "user"; locked: 0 | 1;
    identified_at: number | null; identify_note: string | null;
  };
  state: {
    status: Status; completed: boolean; completed_by: string | null; ever_completed: boolean;
    completion_count: number; last_completed_at: number | null; last_watched_at: number | null;
    viewing_seconds: number; session_count: number; manual_marks: number;
    lead: number; resume_target: number; duration: number | null; progress: number; rule: string;
  };
  sources: WorkSource[];
  sessions: Session[];
  completions: { at: number; basis: string; source: string; media_id: number }[];
  artwork: string | null;
  backdrop: string | null;
  frame: string | null;
  notes: { media_id: number; origin: Origin; provider: string | null; note: string }[];
  note_target: number;
  ambiguous: string[];
}

export interface Rating {
  status: "ok" | "unavailable" | "embed";
  label: string;
  value: number | null;
  scale: number | null;
  display: string | null;
  via: string | null;
  url: string | null;
  as_of: number | string | null;
  votes?: number | null;
  note: string | null;
  embed?: { url: string; by: "tmdb" | "imdb" | "slug" } | null;
  dated?: boolean;
}

export interface WorkMetadata {
  work_id: number;
  moved: boolean;
  identity: { status: "matched" | "ambiguous" | "none" | "error" | "unidentified"; note: string | null;
    imdb_id: string | null; tmdb_id: string | null; wikidata_id: string | null };
  title: string | null;
  original_title: string | null;
  release_date: string | null;
  year: number | null;
  tagline: string | null;
  synopsis: { text: string; source: string; url: string | null; license?: string } | null;
  poster: string | null;
  backdrop: string | null;
  artwork_source: string | null;
  directors: { name: string; job: string; image: string | null }[];
  directing: { name: string; job: string }[];
  cast: { name: string; character: string | null; image: string | null }[];
  people_source: string | null;
  genres: string[];
  runtime_minutes: number | null;
  languages: string[];
  original_language: string | null;
  countries: string[];
  companies: string[];
  facts_source: string | null;
  trailer: { url: string; name: string; thumbnail: string | null; source: string; site: string } | null;
  links: { letterboxd: string | null; imdb: string | null; rotten_tomatoes: string | null; tmdb: string | null;
    wikidata: string | null; wikipedia: string | null };
  reviews: {
    items: { author: string; excerpt: string; url: string | null; source: string; rating: number | null; rating_scale: number; created_at: string | number | null }[];
    source: string | null; note: string | null; elsewhere: { label: string; url: string }[];
  };
  related: {
    kind: "franchise" | "director" | "similar"; title: string; source: string;
    items: { title: string; year: number | null; imdb_id: string | null; poster: string | null; work_id: number | null; url: string | null }[];
  }[];
  ratings: { letterboxd: Rating; imdb: Rating; tmdb: Rating; rt_tomatometer: Rating; rt_audience: Rating };
  weighted: {
    score: number | null; scale: 10; approximate: true; min_sources: number; sources_used: number;
    contributions: { key: string; label: string; normalised: number; weight: number; effective_weight: number; points: number }[];
    missing: { key: string; label: string; weight: number }[];
    weights: Record<string, number>; explanation: string;
  };
  providers: { name: string; status: "ok" | "no_data" | "error" | "not_configured" | "unavailable" | "embed"; note: string | null }[];
  problems: { provider: string; error: string; stale?: boolean }[];
  stale: boolean;
  tmdb_used: boolean;
  fetched_at: number;
}

// ------------------------------------------------------------------ anime info (/anime/<id>/info)

export interface AnimePerson { id: number; name: string | null; native: string | null; image: string | null }
export interface AnimeRelItem {
  anilist: number | null; type: string; format: string | null; title: string; year: number | null; poster: string | null;
  episodes: number | null; status: string | null; in_library: boolean; url: string | null; relation?: string;
}
export interface AnimeRating {
  status: "ok" | "unavailable"; label: string; value: number | null; scale: number | null; display: string | null;
  votes: number | null; members: number | null; rank: number | null; popularity_rank: number | null; favourites: number | null;
  distribution: { score: number; amount: number }[] | null;
  rankings: { rank: number; type: "RATED" | "POPULAR"; all_time: boolean; text: string }[];
  mean?: number | null; via: string | null; url: string | null; as_of: number | null; stale: boolean; note: string | null;
}
export interface AnimeInfo {
  anilist: number; mal: number | null; kitsu: string | null;
  titles: { display: string; romaji: string | null; english: string | null; native: string | null; aka: string[] };
  format: string | null; format_code: string | null; status: string | null; status_code: string | null;
  source: string | null; country: string | null; episodes: number | null; duration_min: number | null;
  season: string | null; year: number | null; start_date: string | null; end_date: string | null;
  next_episode: { episode: number; at: number } | null;
  synopsis: { text: string; source: string; url: string } | null;
  genres: string[]; tags: { items: string[]; hidden_spoilers: number };
  poster: string | null; banner: string | null;
  age_rating: { rating: string; guide: string | null; source: string; adult: boolean } | null;
  studios: { animation: string[]; producers: string[] };
  staff: { id: number; name: string; native: string | null; image: string | null; roles: string[] }[];
  characters: { id: number; name: string; native: string | null; role: string | null; image: string | null;
    japanese: AnimePerson | null; english: AnimePerson | null }[];
  trailer: { url: string; thumbnail: string | null; site: string; source: string } | null;
  links: { anilist: string; mal: string | null; kitsu: string | null; official: string | null;
    streaming: { site: string; url: string; language: string | null }[] };
  ratings: { anilist: AnimeRating; mal: AnimeRating; kitsu: AnimeRating };
  relations: {
    order: AnimeRelItem[];
    groups: { kind: "order" | "side" | "alternative" | "recap" | "other"; title: string; items: AnimeRelItem[] }[];
    source: (AnimeRelItem & { id: number })[];
    recommendations: (AnimeRelItem & { votes: number })[];
    studio: { name: string; items: AnimeRelItem[] } | null;
  };
  providers: { name: string; status: "ok" | "no_data" | "error" | "stale" | "not_configured"; note: string | null }[];
  problems: { provider: string; error: string; stale?: boolean }[];
  stale: boolean; fetched_at: number;
}
