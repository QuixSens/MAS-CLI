/** Reading a release's file name for people: its quality bucket and what it is, in words. Shared by the title
 * page's release list, its Drive / OlaMovies rows and My Drive. */

export const BUCKETS = ["4K", "1080p", "720p", "SD", "Other"] as const;

/** "4K" | "1080p" | "720p" | "SD" | "Other", from a height and / or a quality label or file name. */
export function bucket(height: number | null | undefined, ...names: (string | null | undefined)[]): string {
  const text = names.filter(Boolean).join(" ");
  const h = height || Number(/(\d{3,4})p\b/i.exec(text)?.[1] ?? 0);
  if (h >= 1800 || /\b(4k|2160p|uhd)\b/i.test(text)) return "4K";
  if (h >= 900) return "1080p";
  if (h >= 650) return "720p";
  return h > 0 ? "SD" : "Other";
}

const TIERS: [RegExp, string][] = [[/\bREMUX\b/i, "REMUX"], [/\bBlu-?Ray\b|\bBDRip\b/i, "BluRay"], [/\bWEB-?DL\b/i, "WEB-DL"],
  [/\bWEB-?Rip\b/i, "WEBRip"], [/\bHDTV\b/i, "HDTV"], [/\bDVDRip\b/i, "DVDRip"], [/\b(HDTC|HDCAM|CAM|HDTS|TS)\b/, "Theatre recording"]];

const STREAMERS: [RegExp, string][] = [[/\b(AMZN|Amazon)\b/i, "Amazon"], [/\b(NF|Netflix)\b/, "Netflix"], [/\b(DSNP|Disney)\b/i, "Disney+"],
  [/\b(iT|iTunes)\b/, "iTunes"], [/\bATVP\b/, "Apple TV+"], [/\b(HMAX|MAX)\b/, "Max"], [/\b(JHS|JioHotstar|Hotstar|HS)\b/, "Hotstar"],
  [/\bZEE5\b/i, "ZEE5"], [/\b(SONY|SonyLIV)\b/i, "SonyLIV"], [/\bHULU\b/i, "Hulu"], [/\bJioCinema\b/i, "JioCinema"]];

/** What a file is, in words: "WEB-DL · Dolby Vision · HDR10+ · Amazon · Atmos" (empty when its name says none of it). */
export function describe(filename: string, tier?: string | null): string {
  const n = filename.replace(/[._]/g, " ");
  const bits: string[] = [];
  const t = tier ?? TIERS.find(([re]) => re.test(n))?.[1];
  if (t) bits.push(t);
  if (/\b(DV|DoVi|Dolby ?Vision)\b/i.test(n)) bits.push("Dolby Vision");
  if (/HDR10(\+|Plus)/i.test(n)) bits.push("HDR10+");
  else if (/\bHDR(10)?\b/i.test(n)) bits.push("HDR");
  const s = STREAMERS.find(([re]) => re.test(n));
  if (s) bits.push(s[1]);
  if (/\bAtmos\b/i.test(n)) bits.push("Atmos");
  if (/\b(10 ?bit)\b/i.test(n) && /\b(x265|HEVC|H 265)\b/i.test(n) && bits.length < 2) bits.push("10-bit");
  return bits.join(" · ");
}

/** The readable part of a release filename: "Heart of the Beast (2026)", "Panchayat S04E05". */
export function titleOf(filename: string): string {
  const n = filename.replace(/\.[a-z0-9]{2,4}$/i, "").replace(/[._]/g, " ").replace(/\s+/g, " ").trim();
  const ep = n.match(/\bS(\d{1,2})\s?E(\d{1,3})\b/i);
  const cut = n.search(/[([]?\b(19|20)\d{2}\b|\bS\d{1,2}\s?E\d{1,3}\b|\b(2160|1080|720|480)p\b|\b4k\b|\[/i);
  const name = (cut > 0 ? n.slice(0, cut) : n).replace(/[\s([-]+$/, "").trim();
  if (!name || name.length > 80) return filename;
  const year = n.match(/\b(19|20)\d{2}\b/)?.[0];
  return [name, ep ? `S${ep[1].padStart(2, "0")}E${ep[2].padStart(2, "0")}` : year ? `(${year})` : null].filter(Boolean).join(" ");
}

/** A name that says none of that: what is left after the title, year, size and resolution ("x264", "Hindi ORG"). */
export function leftover(filename: string, title: string): string {
  let n = filename.replace(/\.[a-z0-9]{2,4}$/i, "").replace(/[._]/g, " ");
  const words = title.toLowerCase().split(/\W+/).filter(Boolean);
  for (const w of words) n = n.replace(new RegExp(`\\b${w.replace(/[^a-z0-9]/g, "")}\\b`, "i"), " ");
  n = n.replace(/\[[^\]]*\b(GB|MB)\]|\b\d+(\.\d+)?\s?(GB|MB)\b/gi, " ").replace(/\b(19|20)\d{2}\b/g, " ")
    .replace(/\b(2160|1080|720|480|360)p\b|\b4k\b/gi, " ")
    // Episode tags and codecs are shown elsewhere in the row.
    .replace(/\bS\d{1,2}\s?E\d{1,3}\b|\b(EP?|Episode)\s?\d{1,3}\b|\b(single )?episodes? links?\b|\b(hevc|avc|x26[45]|h\.?26[45]|10bit|8bit)\b/gi, " ")
    .replace(/[[\]()–—|/\\-]+/g, " ").replace(/(^|\s)\S(?=\s|$)/g, " ").replace(/\s+/g, " ").trim();
  return n.length > 2 && n.length <= 48 ? n : "";
}

export function size(bytes: number | null | undefined): string | null {
  // MovieBox sometimes reports one placeholder size (~0.8 MB) for every release; no film is that small.
  if (!bytes || bytes < 50e6) return null;
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.round(bytes / 1e6)} MB`;
}
