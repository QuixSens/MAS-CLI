import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";

// Artwork. Real covers come for anime (AniList), MovieBox and 4KHDHub titles
// (through the server's image proxy); everything else, and any image that is
// missing or fails, gets a stable two-tone cover generated from the title (same
// title, same colours), which also shows while the image loads.

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function glyph(title: string): string {
  // Letters only: "Backrooms (2026)" gives "BA", not "B2".
  const words = title.replace(/\([^)]*\)/g, " ").replace(/[^\p{L}\p{N}\s]/gu, " ").trim().split(/\s+/)
    .filter((w) => w && !/^\d+$/.test(w));
  if (!words.length) return "?";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[1][0]).toUpperCase();
}

type ImgState = { image: string; tries: number; status: "loading" | "loaded" | "failed"; portrait: boolean };
const RETRY_MS = [1500, 5000];

function withTry(url: string, n: number): string {
  return n ? `${url}${url.includes("?") ? "&" : "?"}r=${n}` : url;
}

export function Art({ title, shape = "poster", showTitle = true, image: primary, fallback, frameBadge = "Frame", children, className = "", priority }: {
  title: string;
  shape?: "poster" | "backdrop" | "thumb" | "banner";
  showTitle?: boolean;
  image?: string | null;
  /** Used when `image` is missing or fails to load (a frame from the file); shown with a "Frame" badge. */
  fallback?: string | null;
  frameBadge?: string;
  children?: ReactNode;
  className?: string;
  priority?: boolean;
}) {
  // The primary image's failure is remembered by URL; then the fallback takes over (with its own state below).
  const [dead, setDead] = useState<string | null>(null);
  const useFallback = !!fallback && (!primary || dead === primary);
  const image = useFallback ? fallback : primary;
  // State is keyed by the image URL, so a reused Art never shows the previous image's status.
  const [st, setSt] = useState<ImgState>({ image: image ?? "", tries: 0, status: "loading", portrait: false });
  const cur: ImgState = st.image === (image ?? "") ? st : { image: image ?? "", tries: 0, status: "loading", portrait: false };
  const timer = useRef<number>(0);
  useEffect(() => () => window.clearTimeout(timer.current), [image]);
  const tries = cur.tries;
  const src = image ? withTry(image, tries) : "";
  const update = useCallback((patch: Partial<ImgState>) => {
    if (!image) return;
    setSt((s) => {
      const base: ImgState = s.image === image ? s : { image, tries: 0, status: "loading", portrait: false };
      return base.tries === tries ? { ...base, ...patch } : s;
    });
  }, [image, tries]);
  const settle = useCallback((el: HTMLImageElement) => {
    update({ status: "loaded", portrait: el.naturalHeight > el.naturalWidth });
  }, [update]);
  const ref = useCallback((el: HTMLImageElement | null) => {
    if (el && el.complete && el.naturalWidth > 0) settle(el);
  }, [settle]);
  const onError = () => {
    if (tries < RETRY_MS.length && navigator.onLine) {
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => {
        setSt((s) => (s.image === image && s.tries === tries ? { image: image!, tries: tries + 1, status: "loading", portrait: false } : s));
      }, RETRY_MS[tries]);
    } else {
      if (!useFallback && primary && fallback) setDead(primary);
      update({ status: "failed" });
    }
  };
  const h = hash(title || "?");
  const style = { "--h1": h % 360, "--h2": (h >> 9) % 360 } as CSSProperties;
  const withImage = !!image && cur.status !== "failed";
  const loaded = withImage && cur.status === "loaded";
  const fill = loaded && cur.portrait && (shape === "backdrop" || shape === "banner");
  return (
    <div className={`art ${shape} ${loaded ? "has-img" : ""} ${fill ? "portrait-fill" : ""} ${className}`} style={style}>
      <div className="art-glyph">{glyph(title)}</div>
      {withImage && (
        <>
          {fill && <img className="art-fill" src={src} alt="" aria-hidden="true" decoding="async" draggable={false} />}
          <img key={src} ref={ref} className="art-img" src={src} alt="" decoding="async" draggable={false}
            loading={priority ? "eager" : "lazy"} fetchPriority={priority ? "high" : undefined}
            onLoad={(e) => settle(e.currentTarget)} onError={onError} />
        </>
      )}
      {showTitle && shape !== "thumb" && !loaded && <div className="art-title">{title}</div>}
      {useFallback && frameBadge && cur.status !== "failed" && (
        <span className="art-frame" title="A frame from your file, not a poster">{frameBadge}</span>
      )}
      {children}
    </div>
  );
}
