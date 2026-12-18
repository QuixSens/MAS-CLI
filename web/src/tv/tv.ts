// TV mode (Android TV WebView, 960x540 CSS px, D-pad only). Activation contract (docs\TV.md, C5):
//   * the user agent contains "WatchTrackerTV/", or
//   * GET /api/v1/session says platform == "android-tv", or
//   * ?tv=1 was opened once in a desktop browser (remembered in localStorage "wt.tv"); ?tv=0 forgets it.
// The mode is the class `tv` on <html>; every TV rule in tv.css is scoped under it, so without the
// class nothing about the desktop layout changes.

import { useEffect, useState } from "react";
import { get } from "../api";

const KEY = "wt.tv";

function detect(): boolean {
  const ua = /WatchTrackerTV\//.test(navigator.userAgent);
  try {
    const q = new URLSearchParams(window.location.search).get("tv");
    if (q === "1") localStorage.setItem(KEY, "1");
    else if (q === "0") localStorage.removeItem(KEY);
    return ua || q === "1" || localStorage.getItem(KEY) === "1";
  } catch {
    return ua; // storage blocked
  }
}

let on = detect();
if (on) document.documentElement.classList.add("tv");

// The phone (same Android app): the user agent contains "WatchTrackerPhone/", or the session says android-phone, or
// ?phone=1 was opened (for this page load only). The class `phone` on <html> scopes phone.css.
let phone = !on && (/WatchTrackerPhone\//.test(navigator.userAgent) || new URLSearchParams(window.location.search).get("phone") === "1");
if (phone) document.documentElement.classList.add("phone");

const bus = new EventTarget();

/** True when the TV layout is active. Read at render time; a late switch (session says android-tv) remounts the app. */
export const isTv = () => on;

export const isPhone = () => phone;

/** The Android app, TV or phone: playback is its own player screen, and nothing of the PC (mpv, files) is here. */
export const isApp = () => on || phone;

function enablePhone() {
  if (on || phone) return;
  phone = true;
  document.documentElement.classList.add("phone");
  bus.dispatchEvent(new Event("tv"));
}

/** Switch to the TV layout after the fact (the session said so). */
export function enableTv() {
  if (on) return;
  on = true;
  document.documentElement.classList.add("tv");
  bus.dispatchEvent(new Event("tv"));
}

export type Layout = "tv" | "phone" | "desktop";
const layout = (): Layout => (on ? "tv" : phone ? "phone" : "desktop");

export function useLayout(): Layout {
  const [v, setV] = useState(layout);
  useEffect(() => {
    const f = () => setV(layout());
    bus.addEventListener("tv", f);
    return () => bus.removeEventListener("tv", f);
  }, []);
  return v;
}

// ------------------------------------------------------------------ session (C4)

export interface SessionInfo {
  platform?: "desktop" | "android-tv" | "android-phone";
  features?: { local?: boolean; downloads?: boolean; inspect?: boolean; drive?: boolean; stop_any?: boolean; sync_connect?: boolean; sync?: boolean; app_update?: boolean; youtube?: boolean };
}

let session: SessionInfo | null = null;
let asked: Promise<SessionInfo | null> | null = null;

export function loadSession(): Promise<SessionInfo | null> {
  asked ??= get<SessionInfo>("/session").then((s) => { session = s; bus.dispatchEvent(new Event("session")); return s; }).catch(() => null);
  return asked;
}

export type Feature = "local" | "downloads" | "inspect" | "drive" | "sync_connect" | "sync" | "app_update" | "youtube";

/**
 * Is a desktop-only feature available here? Always on the desktop. In the Android app the session decides;
 * a desktop browser emulating the TV (?tv=1) has no session proof, so it behaves like the TV: off.
 */
export function useFeature(name: Feature): boolean {
  const app = useLayout() !== "desktop";
  const [, tick] = useState(0);
  useEffect(() => {
    if (!app) return;
    const f = () => tick((n) => n + 1);
    bus.addEventListener("session", f);
    void loadSession();
    return () => bus.removeEventListener("session", f);
  }, [app]);
  if (!app) return true;
  return session?.platform?.startsWith("android") ? session.features?.[name] === true : false;
}

/** Called once at start: a session that says android-tv / android-phone switches the layout on. */
export function watchSession() {
  void loadSession().then((s) => { if (s?.platform === "android-tv") enableTv(); else if (s?.platform === "android-phone") enablePhone(); });
}
