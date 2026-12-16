import { Component, StrictMode, useEffect, useRef, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/instrument-sans/standard.css";
import { APP } from "./brand";
import { get, post, setSessionLostHandler, type Diagnostics } from "./api";
import { Empty } from "./components/Bits";
import { Icon } from "./components/Icon";
import { UpdateBar } from "./components/AppUpdate";
import { Mark } from "./components/Brand";
import { Theatre, YouTubeScreen } from "./components/Trailer";
import { MorePage, NowPlayingBar, PhoneNav, Search, Toasts, TopNav, TvNav, type Mode } from "./components/Shell";
import { go, libraryChanged, ToastProvider, usePoll, useRoute } from "./hooks";
import { ContinuePage, HistoryPage, HomePage, WatchlistPage } from "./pages/Library";
import { LocalPage } from "./pages/Local";
import { DownloadsPage } from "./pages/Downloads";
import { DrivePage } from "./pages/Drive";
import { YouTubePage } from "./pages/YouTube";
import { FilmPage } from "./pages/FilmPage";
import { MediaPage } from "./pages/MediaPage";
import { SettingsPage } from "./pages/Other";
import { AnimeDiscoverPage, AnimePage } from "./pages/Anime";
import { StatsPage } from "./pages/Stats";
import { BrowsePage } from "./pages/Browse";
import { SearchPage } from "./pages/Search";
import { DiscoverPage, FindPage } from "./pages/Discover";
import { VideoTitlePage } from "./pages/Video";
import { initSpatialNav } from "./tv/nav";
import { useFeature, useLayout, watchSession, type Layout } from "./tv/tv";
import "./styles.css";
import "./stage.css";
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
        Something went wrong. Please try again, or open another page.
      </Empty>
    );
  }
}

/** TV only: the Ctrl+K library search as a page (the TV has no search box in a corner). */
function TvSearchPage({ initial }: { initial: Mode }) {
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
  const youtube = useFeature("youtube");
  useEffect(() => { if (tv) initSpatialNav(); }, [tv]);
  // Back from the player: progress was just written (the TV's key handling does this itself).
  useEffect(() => {
    if (!phone) return;
    window.addEventListener("wt-resume", libraryChanged);
    return () => window.removeEventListener("wt-resume", libraryChanged);
  }, [phone]);
  const mainRef = useRef<HTMLElement>(null);
  const [lost, setLost] = useState(false);
  useEffect(() => setSessionLostHandler(() => setLost(true)), []);
  const synced = useRef<number | null | undefined>(undefined);
  usePoll(() => {
    get<Diagnostics>("/diagnostics").then((d) => {
      // Another device's viewing arrived: what is on screen shows it without leaving the page.
      if (synced.current !== undefined && d.synced_change_at !== synced.current) libraryChanged();
      synced.current = d.synced_change_at ?? null;
    }).catch(() => {});
  }, 15000);
  // What would be resumed next is made ready while the app is open. Asked often so that it happens soon after a play
  // ends; the server does it only when there is something new to do.
  usePoll(() => void post("/warm", {}).catch(() => {}), 20_000);
  // The old Discover address: its searches and lists are the Search, Movies and Series pages now (a TV keeps it).
  const old = !tv && route.page === "discover";
  const oldQuery = route.query.toString();
  useEffect(() => {
    if (!old) return;
    const u = new URLSearchParams(oldQuery), q = u.get("q");
    go(q ? `search?q=${encodeURIComponent(q)}` : u.get("k") === "series" ? "series" : "movies", { replace: true });
  }, [old, oldQuery]);
  useEffect(() => {
    if (tv) return;
    const onKey = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement)?.closest?.("input, textarea, select");
      if ((e.key === "k" && (e.ctrlKey || e.metaKey)) || (e.key === "/" && !typing)) { e.preventDefault(); go("search"); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tv]);
  useEffect(() => {
    const titles: Record<string, string> = { home: "Home", continue: "Continue watching", history: "History", stats: "Statistics",
      watchlist: "My List", movies: "Movies", series: "Series", local: "On this computer", drive: "My Drive", youtube: "YouTube", search: "Search", settings: "Settings", downloads: "Downloads", more: "Library", discover: "Discover", find: "Movies & Series", media: "Title", work: "Film", anime: "Anime", title: "Movies & Series" };
    document.title = route.page === "home" ? APP : `${titles[route.page] ?? APP} · ${APP}`;
  }, [route.page]);

  if (lost) {
    return (
      <div className="state" style={{ minHeight: "100vh", justifyContent: "center" }}>
        <Empty icon="alert" title={`${APP} was closed`}
          action={layout === "desktop" ? undefined : <button className="btn" onClick={() => window.location.reload()}>Open again</button>}>
          {layout !== "desktop" ? "Open it again to continue." : "Please start it again from your computer to continue."}
        </Empty>
      </div>
    );
  }

  let page;
  switch (route.page) {
    case "home": page = <HomePage />; break;
    case "continue": page = <ContinuePage />; break;
    case "history": page = <HistoryPage />; break;
    case "stats": page = <StatsPage />; break;
    case "watchlist": page = <WatchlistPage />; break;
    case "local": page = local ? <LocalPage /> : <Empty icon="folder" title="Not available on this device">Your local videos are on your computer.</Empty>; break;
    case "drive": page = local ? <DrivePage /> : <Empty icon="database" title="Not available on this device">My Drive is available on your computer.</Empty>; break;
    case "youtube": page = youtube ? <YouTubePage key={route.param ?? ""} list={route.param || undefined} query={route.query} /> : <Empty icon="youtube" title="Not available on this device">YouTube is available on your computer.</Empty>; break;
    case "search": page = tv ? <TvSearchPage initial={loadMode()} /> : <SearchPage query={route.query} />; break;
    case "movies": page = <BrowsePage key="movies" kind="movie" query={route.query} />; break;
    case "series": page = <BrowsePage key="series" kind="series" query={route.query} />; break;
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
        : phone ? <PhoneTop page={route.page} detail={!!route.param} />
          : <TopNav page={route.page} detail={!!route.param || route.page === "title" || route.page === "find"} />}
      <div className="main">
        <main className={`content page-${route.page}`} key={route.page + (route.param ?? "") + (route.page === "title" ? titleKey(route.query) : "")} ref={mainRef} tabIndex={-1}><PageBoundary>{page}</PageBoundary></main>
      </div>
      {!tv && <NowPlayingBar />}
      {phone && <UpdateBar />}
      {phone && <PhoneNav page={route.page} />}
      {!tv && <Theatre />}
      {!tv && <YouTubeScreen />}
      <Toasts />
    </div>
  );
}

/** On a phone the bar only carries the brand, and Back where a page has no tab of its own. */
function PhoneTop({ page, detail }: { page: string; detail: boolean }) {
  const tab = ["home", "movies", "series", "anime", "search", "more"].includes(page) && !detail;
  if (tab && page !== "home") return null;
  return (
    <header className="phone-top">
      {tab ? <a href="#/home" aria-label={APP}><Mark size={26} /></a>
        : <button className="round" aria-label="Back" onClick={() => (history.length > 1 ? history.back() : go("home"))}><Icon name="back" size={17} /></button>}
    </header>
  );
}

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
