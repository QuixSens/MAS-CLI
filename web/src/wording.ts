// What the viewer reads when something goes wrong. The server's messages name parts of the machinery (they are right for
// the logs, where they stay); none of that belongs on the screen. A known code has its own sentence, an ordinary sentence
// is shown as it is, and anything technical becomes a plain one.

const OUT_OF_DATE = "This list is out of date. Please refresh and choose again.";
const UNAVAILABLE = "This title isn't available right now. Please try again later.";
const DRIVE = "Google Drive isn't responding. Please try again in a moment.";

const BY_CODE: Record<string, string> = {
  timeout: "This is taking longer than usual. Please try again.",
  bridge_stopped: "Something went wrong. Please try again.",
  bridge_unavailable: UNAVAILABLE,
  no_stream: UNAVAILABLE,
  gone: OUT_OF_DATE, unknown_release: OUT_OF_DATE, unknown_caption: OUT_OF_DATE, unknown_source: OUT_OF_DATE, unknown_file: OUT_OF_DATE,
  unavailable: "This video was moved or deleted.",
  path_refused: "This video can't be played.",
  too_many: "Several videos are already open. Close one and try again.",
  playing: "This title is playing. Close the player first.",
  not_stoppable: "The player couldn't be closed. Please close its window.",
  not_on_tv: "This isn't available on this device.",
  catalog_failed: "This isn't available right now. Please try again in a minute.",
  inspect_failed: "Details aren't available for this version.",
  not_a_file: "This version can't be downloaded. Please choose another.",
  drive_failed: DRIVE, drive_timeout: DRIVE, drive_serve_timeout: DRIVE,
  bad_client: "That Client ID isn't right. It ends with .apps.googleusercontent.com.",
  not_found: "This is no longer here.",
};

const TECHNICAL = new RegExp(["bridge", "\\bmpv\\b", "\\.ps1", "\\.cmd", "\\.toml", "logs?\\\\", "HTTP", "JSON", "exit \\d", "rclone", "ffmpeg", "network:",
  "Errno", "WinError", "Traceback", "\\w(Error|Exception)\\b", "anime-sh", "-TUI", "gzip", "://", "\\bids?\\b", "dataset", "answered \\d", "\\bjob\\b",
  "field\\(s\\)", "request failed", "must be", "[{}<>]"].join("|"), "i");

export const GENERIC = "Something went wrong. Please try again.";
export const OFFLINE = "Can't connect right now. Please try again.";

export function friendly(message: string | null | undefined, code?: string | null): string {
  if (code && BY_CODE[code]) return BY_CODE[code];
  const text = (message ?? "").trim();
  if (!text || text.length > 220 || TECHNICAL.test(text)) return GENERIC;
  const s = text[0].toUpperCase() + text.slice(1);
  return /[.!?…]$/.test(s) ? s : `${s}.`;
}

/** The same for anything caught: an answer of the server, or no answer at all. */
export const said = (e: unknown): string => (!(e instanceof Error) ? GENERIC
  : e.name === "ApiError" ? e.message : e instanceof TypeError ? OFFLINE : GENERIC);
