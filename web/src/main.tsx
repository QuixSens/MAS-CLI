import { Component, StrictMode, useEffect, useRef, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { get, setSessionLostHandler, type Diagnostics } from "./api";
import { Empty } from "./components/Bits";
import { UpdateBar } from "./components/AppUpdate";
import { HistoryNav, MorePage, NowPlayingBar, PhoneNav, Search, Sidebar, Toasts, TvNav, type Mode } from "./components/Shell";
import { libraryChanged, ToastProvider, usePoll, useRoute } from "./hooks";
import { ContinuePage, HistoryPage, HomePage, WatchlistPage } from "./pages/Library";
import { LocalPage } from "./pages/Local";
import { DownloadsPage } from "./pages/Downloads";
import { DrivePage } from "./pages/Drive";
import { FilmPage } from "./pages/FilmPage";
import { MediaPage } from "./pages/MediaPage";
import { SettingsPage } from "./pages/Other";
import { AnimeDiscoverPage, AnimePage } from "./pages/Anime";
import { StatsPage } from "./pages/Stats";
import { DiscoverPage, FindPage } from "./pages/Discover";
import { VideoTitlePage } from "./pages/Video";
import { initSpatialNav } from "./tv/nav";
import { useFeature, useLayout, watchSession, type Layout } from "./tv/tv";
import "./styles.css";
import "./tv/tv-type.css";
import "./tv/tv.css";
import "./phone.css";

function loadMode(): Mode {
  try {
    return localStorage.getItem("wt.mode") === "anime" ? "anime" : "video";
  } catch {
    return "video";
  }
}

// The title page's identity is provider + subject: the episode (e) is a pick inside it, not a new page.
const titleKey = (q: URLSearchParams) => `${q.get("p")}|${q.get("s")}`;

/** A page that crashes while rendering must not take the whole window with it. */
class PageBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(error: unknown) { console.error("page failed to render", error); }
  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <Empty icon="alert" title="This page could not be shown"
        action={<button className="btn" onClick={() => window.location.reload()}>Reload</button>}>
        Something went wrong while drawing it. Other pages still work from the sidebar.
      </Empty>
    );
  }
}

/** TV only: the Ctrl+K library search as a page (the TV has no search box in a corner). */
function SearchPage({ initial }: { initial: Mode }) {
  const [mode, setMode] = useState<Mode>(initial);
  return (
    <>
      <div className="page-head">
        <div><h1>Search</h1><p>Your library first, then {mode === "anime" ? "AniList" : "MovieBox"}.</p></div>
        <div className="segmented" role="group" aria-label="Search in">
          <button aria-pressed={mode === "video"} onClick={() => setMode("video")}>Movies & Series</button>
          <button aria-pressed={mode === "anime"} onClick={() => setMode("anime")}>Anime</button>
        </div>
      </div>
      <Search mode={mode} page />
    </>
  );
}

function App({ layout }: { layout: Layout }) {
  const tv = layout === "tv", phone = layout === "phone";
  const route = useRoute();
  const local = useFeature("local");
  useEffect(() => { if (tv) initSpatialNav(); }, [tv]);
  // Back from the player: progress was just written (the TV's key handling does this itself).
  useEffect(() => {
    if (!phone) return;
    window.addEventListener("wt-resume", libraryChanged);
    return () => window.removeEventListener("wt-resume", libraryChanged);
  }, [phone]);
  const mainRef = useRef<HTMLElement>(null);
  const [mode, setModeState] = useState<Mode>(loadMode);
  const [diag, setDiag] = useState<Diagnostics | null>(null);
  const [lost, setLost] = useState(false);
  useEffect(() => setSessionLostHandler(() => setLost(true)), []);
  const synced = useRef<number | null | undefined>(undefined);
  usePoll(() => {
    get<Diagnostics>("/diagnostics").then((d) => {
      setDiag(d);
      // Another device's viewing arrived: what is on screen shows it without leaving the page.
      if (synced.current !== undefined && d.synced_change_at !== synced.current) libraryChanged();
      synced.current = d.synced_change_at ?? null;
    }).catch(() => {});
  }, 15000);
  const setMode = (m: Mode) => {
    setModeState(m);
    try { localStorage.setItem("wt.mode", m); } catch { /* private window */ }
    window.location.hash = m === "anime" ? "#/anime" : "#/discover";
  };
  useEffect(() => {
    const titles: Record<string, string> = { home: "Home", continue: "Continue watching", history: "History", stats: "Statistics",
      watchlist: "Watchlist", local: "Local media", drive: "My Drive", search: "Search", settings: "Settings", downloads: "Downloads", more: "More", discover: "Discover", find: "Movies & Series", media: "Title", work: "Film", anime: "Anime", title: "Movies & Series" };
    document.title = `${titles[route.page] ?? "Watch Tracker"} · Watch Tracker`;
  }, [route.page]);

  if (lost) {
    return (
      <div className="state" style={{ minHeight: "100vh", justifyContent: "center" }}>
        <Empty icon="alert" title="This window's session has ended"
          action={layout === "desktop" ? undefined : <button className="btn" onClick={() => window.location.reload()}>Open again</button>}>
          {layout !== "desktop" ? "The app restarted in the background." : <>The website restarted or the session expired. Open it again with Start-Web (Start-Web.cmd in the project folder).</>}
        </Empty>
      </div>
    );
  }

  // Anime pages are anime mode, Movies & Series pages movies mode; elsewhere the last choice.
  const shown: Mode = route.page === "anime" ? "anime" : route.page === "discover" || route.page === "find" || route.page === "title" ? "video" : mode;
  let page;
  switch (route.page) {
    case "home": page = <HomePage />; break;
    case "continue": page = <ContinuePage />; break;
    case "history": page = <HistoryPage />; break;
    case "stats": page = <StatsPage />; break;
    case "watchlist": page = <WatchlistPage />; break;
    case "local": page = local ? <LocalPage /> : <Empty icon="folder" title="Local media is not on this device">Files on the PC are only browsable from the PC.</Empty>; break;
    case "drive": page = local ? <DrivePage /> : <Empty icon="database" title="My Drive is on the PC">Drive files play in the PC's player.</Empty>; break;
    case "search": page = tv ? <SearchPage initial={loadMode()} /> : <Empty icon="compass" title="Page not found" action={<a className="btn" href="#/home">Go home</a>} />; break;
    case "media": page = <MediaPage key={route.param} id={route.param} raw={route.query.get("raw") === "1"} />; break;
    case "work": page = <FilmPage key={route.param} id={route.param} />; break;
    case "discover": page = <DiscoverPage query={route.query} />; break;
    case "find": page = <FindPage key={route.query.toString()} query={route.query} />; break;
    case "title": page = <VideoTitlePage key={titleKey(route.query)} query={route.query} />; break;
    case "anime": page = route.param ? <AnimePage key={route.param} id={route.param} query={route.query} /> : <AnimeDiscoverPage query={route.query} />; break;
    case "downloads": page = <DownloadsPage />; break;
    case "more": page = <MorePage />; break;
    case "settings": page = <SettingsPage />; break;
    default: page = <Empty icon="compass" title="Page not found" action={<a className="btn" href="#/home">Go home</a>} />;
  }
  return (
    <div className="app">
      <button className="skip-link" onClick={() => mainRef.current?.focus()}>Skip to content</button>
      {tv ? <div className="tv-top"><TvNav page={route.page} /><NowPlayingBar /></div>
        : phone ? null : <Sidebar page={route.page} mode={shown} setMode={setMode} diag={diag} />}
      <div className="main">
        {!tv && (!phone || LIBRARY_PAGES.has(route.page)) && <header className="topbar">{!phone && <HistoryNav />}<Search mode={shown} /></header>}
        <main className="content" key={route.page + (route.param ?? "") + (route.page === "title" ? titleKey(route.query) : "")} ref={mainRef} tabIndex={-1}><PageBoundary>{page}</PageBoundary></main>
      </div>
      {!tv && <NowPlayingBar />}
      {phone && <UpdateBar />}
      {phone && <PhoneNav page={route.page} />}
      <Toasts />
    </div>
  );
}

/** On a phone the library search is only on the library's pages: the others have their own, or need none. */
const LIBRARY_PAGES = new Set(["home", "continue", "history"]);

/** The layout is chosen once per mount: a late "this is the TV" answer from the session remounts the app. */
function Root() {
  const layout = useLayout();
  return <App key={layout} layout={layout} />;
}

watchSession();
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ToastProvider><Root /></ToastProvider>
  </StrictMode>,
);
