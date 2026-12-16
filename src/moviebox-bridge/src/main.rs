//! moviebox-bridge: MovieBox-TUI's library behind a JSON-lines protocol on stdio,
//! for the Watch Tracker website (src\watchweb\moviebox.py supervises it).
//!
//! One request per line on stdin, one response per line on stdout, matched by id;
//! requests run concurrently:
//!     {"id": 7, "op": "details", "provider": "moviebox", "subject": "<subject id>"}
//!     {"id": 7, "ok": true, "result": {...}}
//!     {"id": 7, "ok": false, "error": {"kind": "timeout", "message": "..."}}
//! Error kinds: bad_request, not_found, unavailable, timeout, provider, no_stream,
//! unsupported, player, io, not_seekable.
//!
//! Every provider, resolver and player call is MovieBox-TUI's own code. What is
//! re-implemented here is only the glue that lives in its TUI (`impl App`):
//! which client fetches an episode's streams (tui/app/requests.rs), mirror
//! choice and 4KHDHub resolution (tui/app/playback.rs handle_playback), and the
//! mpv launch (launch_player): seed state file, subtitle download, the DASH
//! sidecar proxy, player::command with MovieBox's own tracker options.
//!
//! The page never sees a stream URL: `releases` returns opaque release ids and
//! `play` takes one. This binary is not named moviebox-tui.exe (the tracker
//! detects the TUI by image name) and answers `--proxy-for-vlc` itself, because
//! moviebox_tui::proxy::spawn_sidecar re-launches the current executable.
//!
//! Test-only operations (test_play_url, tui_history, test_sleep, test_crash), the
//! `ipc_pipe` play option and the fake catalog (MOVIEBOX_BRIDGE_TEST_CATALOG)
//! exist only when MOVIEBOX_BRIDGE_TEST_OPS=1.

use std::collections::HashMap;
use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use moviebox_tui::history::{HistoryManager, PendingPlaybackState, WatchHistoryItem};
use moviebox_tui::player::{self, PlayerKind};
use moviebox_tui::providers::ReleaseProvider;
use moviebox_tui::providers::models::{
    MediaDetails, PlaybackSource, ProviderKind, Release, ResolutionIntent, SubtitleOption,
};
use moviebox_tui::service::MovieBoxService;
use serde_json::{Value, json};

const MAX_LINE: usize = 1 << 20;
const MAX_STORED: usize = 5000;
/// How long a link found ahead of Play is trusted, and how many are held.
const PREPARED_TTL: Duration = Duration::from_secs(10 * 60);
const MAX_PREPARED: usize = 32;

/// One release's link, found ahead of Play. Locked while it is being found, so a Play that comes meanwhile waits for it.
type Prepared = Arc<tokio::sync::Mutex<Option<(std::time::Instant, PlaybackSource)>>>;

struct StoredRelease {
    provider: ProviderKind,
    subject_id: String,
    season: usize,
    episode: usize,
    release: Release,
}

struct Bridge {
    svc: MovieBoxService,
    details: Mutex<HashMap<(ProviderKind, String), MediaDetails>>,
    releases: Mutex<HashMap<String, StoredRelease>>,
    captions: Mutex<HashMap<String, SubtitleOption>>,
    next: AtomicU64,
    out: Mutex<std::io::Stdout>,
    test_ops: bool,
    /// Test only: a fake catalog (MOVIEBOX_BRIDGE_TEST_CATALOG, a JSON file) that
    /// answers search / homepage / details / releases / captions instead of the
    /// providers, so the real play path (seed state, subtitle download, DASH
    /// sidecar, mpv) can be tested against a local server.
    catalog: Option<Value>,
    /// Streams resolved by the `stream` op (Android TV: the app's own player plays them):
    /// stream id -> the DASH sidecar and the downloaded subtitle that `stream_close` cleans up.
    streams: Mutex<HashMap<String, StreamHandle>>,
    prepared: Mutex<HashMap<String, Prepared>>,
}

struct StreamHandle {
    sidecar: Option<std::process::Child>,
    subtitle_file: Option<String>,
}

#[derive(Debug)]
struct OpError {
    kind: &'static str,
    message: String,
}

fn err(kind: &'static str, message: impl Into<String>) -> OpError {
    OpError { kind, message: message.into() }
}

type OpResult = Result<Value, OpError>;

fn arg_str<'a>(req: &'a Value, key: &str) -> Result<&'a str, OpError> {
    req.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty() && s.len() <= 2000)
        .ok_or_else(|| err("bad_request", format!("missing or invalid string field {key:?}")))
}

fn arg_usize(req: &Value, key: &str, default: usize) -> usize {
    req.get(key).and_then(Value::as_u64).map(|v| v.min(100_000) as usize).unwrap_or(default)
}

fn arg_provider(req: &Value) -> Result<ProviderKind, OpError> {
    let raw = req.get("provider").and_then(Value::as_str).unwrap_or("moviebox");
    match ProviderKind::parse(raw) {
        Some(p @ (ProviderKind::MovieBox | ProviderKind::FourKHdHub)) => Ok(p),
        Some(p) if p.is_hub_site() => Ok(p),
        Some(p) => Err(err("unsupported", format!("{} is not offered by the website yet", p.label()))),
        None => Err(err("bad_request", format!("unknown provider {raw:?}"))),
    }
}

fn provider_err(e: impl std::fmt::Display) -> OpError {
    let message = e.to_string();
    let lower = message.to_lowercase();
    let kind = if lower.contains("timed out") || lower.contains("timeout") {
        "timeout"
    } else if lower.contains("not found") || lower.contains("404") {
        "not_found"
    } else if lower.contains("unavailable") || lower.contains("exhausted") || lower.contains("connect") {
        "unavailable"
    } else {
        "provider"
    };
    err(kind, message)
}

/// Why a hub release would not open. "timeout" when its file hosts were too slow (worth another try), "no_stream"
/// when they answered and have no file: the website leaves only the latter out for a while.
fn hub_play_err(site: &str, why: &str) -> OpError {
    if why.contains("timed out") {
        return err("timeout", format!("{site}: the file hosts did not answer in time (a slow or lossy connection to them); try again"));
    }
    err("no_stream", format!("{site}: {}", why
        .replace("No working 4KHDHub mirrors found.", "no file host serves this release right now (or only one that cannot seek); pick another release.")
        .replace("4KHDHub", "the file host")))
}

async fn within<T>(secs: u64, fut: impl std::future::Future<Output = T>) -> Result<T, OpError> {
    tokio::time::timeout(Duration::from_secs(secs), fut)
        .await
        .map_err(|_| err("timeout", format!("the provider did not answer within {secs}s")))
}

fn cat_key(provider: ProviderKind, id: &str, season: usize, episode: usize) -> String {
    format!("{}|{id}|{season}|{episode}", provider.cache_key())
}

/// Whether a file can be read from the middle (byte ranges). Unknown counts as yes: the player finds out.
async fn can_seek(url: &str, headers: &[(String, String)]) -> bool {
    let Ok(client) = moviebox_tui::net::http_client_builder().build() else { return true };
    let mut req = client.get(url).header("Range", "bytes=4096-4099");
    for (name, value) in headers {
        req = req.header(name.as_str(), value.as_str());
    }
    match tokio::time::timeout(Duration::from_secs(8), req.send()).await {
        Ok(Ok(res)) => !res.status().is_success() || res.status().as_u16() == 206,
        _ => true,
    }
}

/// The file page of a host that can copy the file into the viewer's own Google Drive (GDFlix: log in with
/// "RClone [Drive Connect]" on a Google account kept for this). The website opens it in the browser; nothing here
/// signs in or handles a Google token.
fn drive_page(release: &Release) -> Value {
    release.mirrors.iter()
        .map(|m| m.resolver_url.as_str())
        .find(|u| u.starts_with("https://") && { let h = host_of(u).to_ascii_lowercase(); ["gdflix.", "fastdlserver.", "gdlink.", "only-apis."].iter().any(|g| h.contains(g)) })
        .map_or(Value::Null, |u| Value::String(u.to_string()))
}

fn host_of(url: &str) -> String {
    url.split('/').take(3).collect::<Vec<_>>().join("/")
}

impl StreamHandle {
    fn close(&mut self) {
        if let Some(mut sc) = self.sidecar.take() {
            let _ = sc.kill();
            let _ = sc.wait();
        }
        if let Some(path) = self.subtitle_file.take() {
            let _ = std::fs::remove_file(path);
        }
    }
}

impl Bridge {
    fn id(&self, prefix: &str) -> String {
        format!("{prefix}{}", self.next.fetch_add(1, Ordering::Relaxed) + 1)
    }

    async fn handle(&self, req: &Value) -> OpResult {
        match req.get("op").and_then(Value::as_str).unwrap_or("") {
            "version" => Ok(json!({
                "bridge": env!("CARGO_PKG_VERSION"), "pid": std::process::id(), "test_ops": self.test_ops,
                "test_catalog": self.catalog.is_some(),
                "providers": ["moviebox", "fourkhdhub", "hdhub4u", "moviesdrive", "movies4u", "dudefilms", "kmmovies", "vegamovies", "rogmovies", "zinkmovies", "cinevood"],
            })),
            "search" => self.search(req).await,
            "homepage" => self.homepage(req).await,
            "details" => self.details(req).await.map(|d| serde_json::to_value(d).unwrap_or(Value::Null)),
            "releases" => self.releases(req).await,
            "captions" => self.captions(req).await,
            "play" => self.play(req).await,
            "stream" => self.stream(req).await,
            "stream_close" => self.stream_close(req),
            "resolve" => self.resolve(req).await,
            "prepare" => self.prepare(req).await,
            "play_file" => self.play_file(req).await,
            "test_play_url" if self.test_ops => self.test_play_url(req).await,
            "tui_history" if self.test_ops => Ok(serde_json::to_value(&HistoryManager::new().recent).unwrap_or(Value::Null)),
            "test_sleep" if self.test_ops => {
                tokio::time::sleep(Duration::from_millis(arg_usize(req, "ms", 1000) as u64)).await;
                Ok(json!({"slept": true}))
            }
            "test_crash" if self.test_ops => std::process::exit(3),
            other => Err(err("bad_request", format!("unknown op {other:?}"))),
        }
    }

    async fn search(&self, req: &Value) -> OpResult {
        let provider = arg_provider(req)?;
        let q = arg_str(req, "q")?;
        let page = arg_usize(req, "page", 1).max(1);
        if let Some(cat) = &self.catalog {
            let needle = q.to_lowercase();
            let hits: Vec<Value> = cat["search"].as_array().cloned().unwrap_or_default().into_iter()
                .filter(|it| it["id"]["provider"] == provider.cache_key()
                        && it["title"].as_str().unwrap_or("").to_lowercase().contains(&needle))
                .collect();
            return Ok(Value::Array(hits));
        }
        let items = within(25, self.svc.search_typed(provider, q, page)).await?.map_err(provider_err)?;
        Ok(serde_json::to_value(items).unwrap_or(Value::Null))
    }

    async fn homepage(&self, req: &Value) -> OpResult {
        let tab = req.get("tab").and_then(Value::as_str).unwrap_or("2");
        if tab.len() > 16 || !tab.chars().all(|c| c.is_ascii_alphanumeric()) {
            return Err(err("bad_request", "invalid tab"));
        }
        let page = arg_usize(req, "page", 1).max(1);
        if let Some(cat) = &self.catalog {
            let items = if page == 1 { cat["home"].clone() } else { json!([]) };
            return Ok(json!({"items": items, "metrics": cat.get("metrics").cloned().unwrap_or(json!({}))}));
        }
        let (items, metrics) = within(25, self.svc.homepage(tab, page)).await?.map_err(provider_err)?;
        let metrics: serde_json::Map<String, Value> = metrics
            .into_iter()
            .map(|(k, m)| (k, json!({"trending": m.trending, "rating": m.rating, "recent_rating": m.recent_rating,
                                    "popularity": m.popularity})))
            .collect();
        Ok(json!({"items": items, "metrics": metrics}))
    }

    async fn details(&self, req: &Value) -> Result<MediaDetails, OpError> {
        let provider = arg_provider(req)?;
        let id = arg_str(req, "subject")?.to_string();
        self.details_for(provider, &id).await
    }

    async fn details_for(&self, provider: ProviderKind, id: &str) -> Result<MediaDetails, OpError> {
        let d = if let Some(cat) = &self.catalog {
            let v = cat["details"].get(format!("{}|{id}", provider.cache_key()))
                .cloned().ok_or_else(|| err("not_found", "not in the test catalog"))?;
            serde_json::from_value::<MediaDetails>(v).map_err(|e| err("provider", format!("test catalog: {e}")))?
        } else {
            within(25, self.svc.details_typed(provider, id)).await?.map_err(provider_err)?
        };
        let mut store = self.details.lock().unwrap();
        if store.len() > MAX_STORED {
            store.clear();
        }
        store.insert((provider, id.to_string()), d.clone());
        Ok(d)
    }

    /// tui/app/requests.rs: MovieBox through its own client, 4KHDHub and the hub
    /// sites through their ReleaseProvider. Movies are season 0 / episode 0.
    async fn releases(&self, req: &Value) -> OpResult {
        let provider = arg_provider(req)?;
        let id = arg_str(req, "subject")?.to_string();
        let season = arg_usize(req, "season", 0);
        let episode = arg_usize(req, "episode", 0);
        // Why the list may be incomplete (a hub site skipped a page or answered from an old index):
        // the website asks again rather than taking it as all there is.
        let mut incomplete: Option<String> = None;
        let list: Vec<Release> = if let Some(cat) = &self.catalog {
            let v = cat["releases"].get(cat_key(provider, &id, season, episode)).cloned().unwrap_or(json!([]));
            serde_json::from_value(v).map_err(|e| err("provider", format!("test catalog: {e}")))?
        } else if provider == ProviderKind::MovieBox {
            within(35, ReleaseProvider::episode_streams(&self.svc.client, &id, season, episode)).await?
                .map_err(provider_err)?
        } else if provider.is_hub_site() {
            let client = self.svc.hub(provider)
                .ok_or_else(|| err("unavailable", format!("{} client could not be created", provider.label())))?;
            let (list, why) = within(35, client.releases_checked(&id, season, episode)).await?
                .map_err(provider_err)?;
            incomplete = why;
            list
        } else {
            let client = self.svc.fourk_client.as_ref()
                .ok_or_else(|| err("unavailable", "4KHDHub client could not be created"))?;
            within(35, ReleaseProvider::episode_streams(client, &id, season, episode)).await?
                .map_err(provider_err)?
        };
        let mut out = Vec::new();
        let mut store = self.releases.lock().unwrap();
        if store.len() > MAX_STORED {
            store.clear();
        }
        for release in list {
            let rid = self.id("r");
            let url = release.direct_url().unwrap_or("");
            out.push(json!({
                "release_id": rid, "filename": release.filename, "quality": release.quality,
                "codec": release.codec, "language": release.language, "size_bytes": release.size_bytes,
                "resolution": release.resolution_u64(),
                "mirrors": release.mirrors.iter().map(|m| m.label.clone()).collect::<Vec<_>>(),
                "drive_page": drive_page(&release),
                "host": if url.is_empty() { Value::Null } else { Value::String(host_of(url)) },
                "dash": player::is_dash_url(url),
                "captions": provider == ProviderKind::MovieBox && release.resource_id.is_some(),
            }));
            store.insert(rid, StoredRelease { provider, subject_id: id.clone(), season, episode, release });
        }
        if let Some(cat) = &self.catalog {
            // Tests: catalog["incomplete"][key] makes that listing say it is partial.
            if let Some(why) = cat["incomplete"].get(cat_key(provider, &id, season, episode)).and_then(Value::as_str) {
                incomplete = Some(why.to_string());
            }
        }
        Ok(json!({"items": out, "incomplete": incomplete}))
    }

    fn stored(&self, rid: &str) -> Result<StoredRelease, OpError> {
        let store = self.releases.lock().unwrap();
        let s = store.get(rid).ok_or_else(|| err("not_found", "unknown release; list the releases again"))?;
        Ok(StoredRelease { provider: s.provider, subject_id: s.subject_id.clone(), season: s.season,
                           episode: s.episode, release: s.release.clone() })
    }

    async fn details_cached(&self, provider: ProviderKind, id: &str) -> Result<MediaDetails, OpError> {
        let hit = self.details.lock().unwrap().get(&(provider, id.to_string())).cloned();
        match hit {
            Some(d) => Ok(d),
            None => self.details_for(provider, id).await,
        }
    }

    /// External subtitles for a MovieBox release (tui: get_ext_captions + popup).
    async fn captions(&self, req: &Value) -> OpResult {
        let s = self.stored(arg_str(req, "release_id")?)?;
        let Some(rid) = s.release.resource_id.clone() else { return Ok(json!([])) };
        let details = self.details_cached(s.provider, &s.subject_id).await?;
        let subs = if let Some(cat) = &self.catalog {
            let v = cat["captions"].get(cat_key(s.provider, &s.subject_id, s.season, s.episode)).cloned().unwrap_or(json!([]));
            serde_json::from_value::<Vec<SubtitleOption>>(v).map_err(|e| err("provider", format!("test catalog: {e}")))?
        } else {
            within(20, self.svc.get_ext_captions(&s.subject_id, &rid, &details.sibling_ids(), s.season, s.episode))
                .await?
                .map_err(provider_err)?
        };
        let mut out = Vec::new();
        let mut store = self.captions.lock().unwrap();
        for sub in subs {
            let cid = self.id("c");
            out.push(json!({"caption_id": cid, "name": sub.name}));
            store.insert(cid, sub);
        }
        Ok(Value::Array(out))
    }

    /// tui/app/playback.rs handle_playback: 4KHDHub (and the hub sites, same hosts) is
    /// resolved first, the others play mirror 0.
    async fn playback_source(&self, s: &StoredRelease) -> Result<PlaybackSource, OpError> {
        let release = &s.release;
        let first = release.mirrors.first().cloned()
            .ok_or_else(|| err("no_stream", "No playable mirrors were found for this release."))?;
        match s.provider {
            ProviderKind::FourKHdHub => {
                let client = self.svc.fourk_client.as_ref()
                    .ok_or_else(|| err("unavailable", "4KHDHub client could not be created"))?;
                within(20, client.resolve_release(release, ResolutionIntent::Playback)).await?
                    .map_err(|e| hub_play_err("4KHDHub", e.user_message()))
            }
            p if p.is_hub_site() => {
                let client = self.svc.hub(p)
                    .ok_or_else(|| err("unavailable", format!("{} client could not be created", p.label())))?;
                within(20, client.resolve_release(release, ResolutionIntent::Playback)).await?
                    .map_err(|e| hub_play_err(p.label(), e.user_message()))
            }
            _ => Ok(PlaybackSource {
                provider: release.provider,
                url: first.resolver_url.clone(),
                headers: first.headers.clone(),
                subtitle: None,
                source_label: first.label.clone(),
                max_height: Some(release.resolution_u64()).filter(|&h| h > 0),
            }),
        }
    }

    /// The title page is open: find the chosen release's link now, so that Play starts without waiting for it.
    async fn prepare(&self, req: &Value) -> OpResult {
        let id = arg_str(req, "release_id")?;
        let s = self.stored(id)?;
        let slot = {
            let mut all = self.prepared.lock().unwrap();
            if all.len() >= MAX_PREPARED {
                all.clear();
            }
            all.entry(id.to_string()).or_default().clone()
        };
        let mut held = slot.lock().await;
        if held.as_ref().is_none_or(|(at, _)| at.elapsed() >= PREPARED_TTL) {
            *held = Some((std::time::Instant::now(), self.playback_source(&s).await?));
        }
        Ok(json!({"prepared": true}))
    }

    /// The link for Play: the one found ahead (used once: a second try asks again), else found now.
    async fn source_for_play(&self, id: &str, s: &StoredRelease) -> Result<PlaybackSource, OpError> {
        let slot = self.prepared.lock().unwrap().remove(id);
        if let Some(slot) = slot
            && let Some((at, source)) = slot.lock().await.take()
            && at.elapsed() < PREPARED_TTL
        {
            return Ok(source);
        }
        self.playback_source(s).await
    }

    /// A downloaded copy of a title (the website's downloads), played under the title's own identity so
    /// its progress is shared with the streamed copies. `growing`: still being downloaded, so mpv reads it
    /// through `appending://` and waits for data instead of stopping at the current end of the file.
    async fn play_file(&self, req: &Value) -> OpResult {
        let provider = arg_provider(req)?;
        let subject = arg_str(req, "subject")?.to_string();
        let season = arg_usize(req, "season", 0);
        let episode = arg_usize(req, "episode", 0);
        let path = std::path::PathBuf::from(arg_str(req, "path")?);
        if !path.is_absolute() || !path.is_file() {
            return Err(err("not_found", "the downloaded file is missing"));
        }
        let growing = req.get("growing").and_then(Value::as_bool).unwrap_or(false);
        let resume = req.get("resume_seconds").and_then(Value::as_u64).filter(|&v| v > 0);
        let details = self.details_cached(provider, &subject).await?;
        let provider_key = provider.cache_key();
        let mut item = WatchHistoryItem::from_details(provider_key, &details, season, episode);
        item.stream_filename = path.file_name().map(|n| n.to_string_lossy().into_owned());
        let shown = path.to_string_lossy().into_owned();
        let source = PlaybackSource {
            provider,
            url: if growing { format!("appending://{shown}") } else { shown },
            headers: Vec::new(),
            subtitle: None,
            source_label: "Downloaded".into(),
            max_height: None,
        };
        self.launch(provider_key, &subject, season, episode, item, source, None, resume, self.test_pipe(req)).await
    }

    /// The playable URL of a release, without launching a player (checks, downloads).
    async fn resolve(&self, req: &Value) -> OpResult {
        let s = self.stored(arg_str(req, "release_id")?)?;
        let source = self.playback_source(&s).await?;
        Ok(json!({"url": source.url, "headers": source.headers, "label": source.source_label,
                  "filename": s.release.filename}))
    }

    async fn play(&self, req: &Value) -> OpResult {
        let s = self.stored(arg_str(req, "release_id")?)?;
        let resume = req.get("resume_seconds").and_then(Value::as_u64).filter(|&v| v > 0);
        let subtitle = match req.get("caption_id").and_then(Value::as_str) {
            Some(cid) => Some(self.captions.lock().unwrap().get(cid).cloned()
                .ok_or_else(|| err("not_found", "unknown subtitle; list the subtitles again"))?.url),
            None => None,
        };
        let details = self.details_cached(s.provider, &s.subject_id).await?;
        let source = self.source_for_play(arg_str(req, "release_id")?, &s).await?;
        // Resuming needs a seekable file: from one that is not, the player would silently start at the beginning.
        if resume.is_some()
            && req.get("need_seek").and_then(Value::as_bool).unwrap_or(false)
            && !player::is_dash_url(&source.url)
            && !can_seek(&source.url, &source.headers).await
        {
            return Err(err("not_seekable", format!("{} cannot be resumed (its server does not support seeking)", source.source_label)));
        }
        let provider_key = s.provider.cache_key();
        let mut item = WatchHistoryItem::from_details(provider_key, &details, s.season, s.episode);
        item.stream_filename = Some(s.release.filename.clone());
        self.launch(provider_key, &s.subject_id, s.season, s.episode, item, source, subtitle, resume,
                    self.test_pipe(req)).await
    }

    /// Android TV (contract C3 in docs\TV.md): resolve like `play` (same playback_source, subtitle
    /// download, DASH sidecar) but launch no player and write no MovieBox seed state: the caller
    /// (the TV's own player and tracker) gets the URL, headers and identity and plays it itself.
    async fn stream(&self, req: &Value) -> OpResult {
        let s = self.stored(arg_str(req, "release_id")?)?;
        let subtitle_url = match req.get("caption_id").and_then(Value::as_str) {
            Some(cid) => Some(self.captions.lock().unwrap().get(cid).cloned()
                .ok_or_else(|| err("not_found", "unknown subtitle; list the subtitles again"))?.url),
            None => None,
        };
        let details = self.details_cached(s.provider, &s.subject_id).await?;
        let source = self.source_for_play(arg_str(req, "release_id")?, &s).await?;
        if !source.url.starts_with("http://") && !source.url.starts_with("https://") {
            return Err(err("no_stream", "Only HTTP/HTTPS streams supported."));
        }
        let item = WatchHistoryItem::from_details(s.provider.cache_key(), &details, s.season, s.episode);
        let mut subtitle_file = None;
        if let Some(url) = &subtitle_url {
            let name = if s.season > 0 || s.episode > 0 {
                format!("{} - S{:02}E{:02}", item.title, s.season.max(1), s.episode.max(1))
            } else {
                item.title.clone()
            };
            match within(20, self.svc.download_subtitle_file(url, &source.headers, Some(&name))).await {
                Ok(Ok(path)) => subtitle_file = Some(path.to_string_lossy().into_owned()),
                Ok(Err(e)) => eprintln!("subtitle download failed, giving the URL only: {e}"),
                Err(e) => eprintln!("subtitle download timed out, giving the URL only: {}", e.message),
            }
        }
        let mut link = source.url.clone();
        let mut sidecar = None;
        let dash = player::is_dash_url(&link);
        if dash {
            let (l, h, m) = (link.clone(), source.headers.clone(), source.max_height);
            match tokio::task::spawn_blocking(move || moviebox_tui::proxy::spawn_sidecar(&l, &h, None, m)).await {
                Ok(Ok((local, child))) => {
                    link = local;
                    sidecar = Some(child);
                }
                Ok(Err(e)) => eprintln!("DASH sidecar failed, giving the direct URL: {e}"),
                Err(e) => eprintln!("DASH sidecar join error, giving the direct URL: {e}"),
            }
        }
        // Through the sidecar the proxy adds the headers itself; direct, the player needs them.
        let via_sidecar = sidecar.is_some();
        let headers: serde_json::Map<String, Value> = if via_sidecar {
            serde_json::Map::new()
        } else {
            source.headers.iter().map(|(k, v)| (k.clone(), Value::String(v.clone()))).collect()
        };
        let stream_id = self.id("s");
        {
            let mut streams = self.streams.lock().unwrap();
            // A forgotten stream (the caller never closed it) must not leak its sidecar forever.
            if streams.len() > 64 {
                for (_, mut h) in streams.drain() {
                    h.close();
                }
            }
            streams.insert(stream_id.clone(), StreamHandle { sidecar, subtitle_file: subtitle_file.clone() });
        }
        Ok(json!({
            "url": link, "headers": headers, "title": item.title, "year": item.release_year,
            "stype": item.stype, "season": s.season, "episode": s.episode,
            "subtitle_file": subtitle_file, "subtitle_url": subtitle_url,
            "dash": dash, "via_sidecar": via_sidecar, "stream_id": stream_id,
            "max_height": source.max_height, "source_label": source.source_label,
            "filename": s.release.filename, "host": host_of(&source.url),
        }))
    }

    fn stream_close(&self, req: &Value) -> OpResult {
        let id = arg_str(req, "stream_id")?;
        let handle = self.streams.lock().unwrap().remove(id);
        let found = handle.is_some();
        if let Some(mut h) = handle {
            h.close();
        }
        Ok(json!({"closed": found}))
    }

    fn close_all_streams(&self) {
        let all: Vec<StreamHandle> = self.streams.lock().unwrap().drain().map(|(_, h)| h).collect();
        for mut h in all {
            h.close();
        }
    }

    fn test_pipe(&self, req: &Value) -> Option<String> {
        if !self.test_ops {
            return None;
        }
        req.get("ipc_pipe").and_then(Value::as_str).filter(|p| p.starts_with(r"\\.\pipe\")).map(str::to_string)
    }

    /// Test only: the launch path below with a given URL and identity (no provider).
    async fn test_play_url(&self, req: &Value) -> OpResult {
        let url = arg_str(req, "url")?.to_string();
        let provider_key = req.get("provider").and_then(Value::as_str).unwrap_or("moviebox").to_string();
        let subject = arg_str(req, "subject")?.to_string();
        let season = arg_usize(req, "season", 0);
        let episode = arg_usize(req, "episode", 0);
        let item = WatchHistoryItem {
            provider: provider_key.clone(), subject_id: subject.clone(),
            title: req.get("title").and_then(Value::as_str).unwrap_or("Test").to_string(), cover_url: None,
            stype: if season > 0 || episode > 0 { 2 } else { 1 },
            release_year: req.get("year").and_then(Value::as_str).unwrap_or("").to_string(),
            season, episode, timestamp: 0, duration_seconds: None, progress_seconds: 0, completed: false,
            stream_filename: Some("test".into()),
        };
        let source = PlaybackSource { provider: ProviderKind::MovieBox, url, headers: vec![], subtitle: None,
                                      source_label: "test".into(), max_height: None };
        let subtitle = req.get("subtitle_url").and_then(Value::as_str).map(str::to_string);
        let resume = req.get("resume_seconds").and_then(Value::as_u64).filter(|&v| v > 0);
        self.launch(&provider_key, &subject, season, episode, item, source, subtitle, resume, self.test_pipe(req)).await
    }

    /// tui/app/playback.rs launch_player, for mpv.
    #[allow(clippy::too_many_arguments)]
    async fn launch(&self, provider_key: &str, subject: &str, season: usize, episode: usize, item: WatchHistoryItem,
                    source: PlaybackSource, subtitle: Option<String>, resume: Option<u64>,
                    ipc_pipe: Option<String>) -> OpResult {
        let local = source.url.starts_with("appending://")
            || std::path::Path::new(&source.url).is_absolute() && std::path::Path::new(&source.url).is_file();
        if !local && !source.url.starts_with("http://") && !source.url.starts_with("https://") {
            return Err(err("no_stream", "Only HTTP/HTTPS streams supported."));
        }
        // The seed state carries title / type / year to both trackers (MovieBox's and ours).
        let state_path = player::tracker::state_file_path(provider_key, subject, season, episode);
        if let Some(path) = &state_path {
            let seed = PendingPlaybackState::from_item(&item, resume.unwrap_or(0), item.duration_seconds, false);
            std::fs::write(path, serde_json::to_string(&seed).unwrap_or_default())
                .map_err(|e| err("io", format!("seed state file: {e}")))?;
        }
        // Subtitles: downloaded to a local file as the TUI does; mpv falls back to the URL.
        let mut subtitle_arg = subtitle.clone();
        let mut subtitle_file = None;
        if let Some(url) = &subtitle {
            let name = if season > 0 || episode > 0 {
                format!("{} - S{:02}E{:02}", item.title, season.max(1), episode.max(1))
            } else {
                item.title.clone()
            };
            match within(20, self.svc.download_subtitle_file(url, &source.headers, Some(&name))).await {
                Ok(Ok(path)) => {
                    subtitle_arg = Some(path.to_string_lossy().into_owned());
                    subtitle_file = subtitle_arg.clone();
                }
                Ok(Err(e)) => eprintln!("subtitle download failed, passing the URL to mpv: {e}"),
                Err(e) => eprintln!("subtitle download timed out, passing the URL to mpv: {}", e.message),
            }
        }
        // DASH goes through the sidecar proxy even for mpv (launch_player's eager_proxy).
        let mut link = source.url.clone();
        let mut sidecar = None;
        let dash = player::is_dash_url(&link);
        if dash {
            let (l, h, m) = (link.clone(), source.headers.clone(), source.max_height);
            match tokio::task::spawn_blocking(move || moviebox_tui::proxy::spawn_sidecar(&l, &h, None, m)).await {
                Ok(Ok((local, child))) => {
                    link = local;
                    sidecar = Some(child);
                }
                Ok(Err(e)) => eprintln!("DASH sidecar failed, playing direct: {e}"),
                Err(e) => eprintln!("DASH sidecar join error, playing direct: {e}"),
            }
        }
        let built = player::command(PlayerKind::Mpv, &link, subtitle_arg.as_deref(), &source.headers, None, resume,
                                    Some((provider_key, subject, season, episode)), source.max_height);
        let mut cmd = std::process::Command::new(built.get_program());
        let mut args: Vec<std::ffi::OsString> = built.get_args().map(|a| a.to_os_string()).collect();
        if let Some(pipe) = &ipc_pipe {
            let at = args.len().saturating_sub(1);            // before the URL, which comes last
            args.insert(at, format!("--input-ipc-server={pipe}").into());
        }
        cmd.args(args).stdin(std::process::Stdio::null()).stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        player::configure_detached_process(&mut cmd);
        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(e) => {
                if let Some(mut sc) = sidecar {
                    let _ = sc.kill();
                    let _ = sc.wait();
                }
                if let Some(path) = &subtitle_file {
                    let _ = std::fs::remove_file(path);
                }
                return Err(err("player", format!("failed to start mpv: {e}")));
            }
        };
        let pid = child.id();
        let sidecar_pid = sidecar.as_ref().map(|c| c.id());
        // As launch_player does once mpv exits: stop the sidecar, delete the
        // downloaded subtitle. If the bridge dies first, the sidecar's own idle
        // watchdog ends it and the subtitle stays in MovieBox's cache\subs.
        let cleanup_sub = subtitle_file.clone();
        std::thread::spawn(move || {
            let started = std::time::Instant::now();
            let _ = child.wait();
            if let Some(mut sc) = sidecar {
                let _ = sc.kill();
                let _ = sc.wait();
            }
            if started.elapsed() >= Duration::from_secs(3)
                && let Some(path) = cleanup_sub
            {
                let _ = std::fs::remove_file(path);
            }
        });
        Ok(json!({
            "pid": pid, "title": item.title, "resume_seconds": resume,
            "identity": {"provider": provider_key, "subject_id": subject, "season": season, "episode": episode},
            "host": host_of(&source.url), "source_label": source.source_label, "dash": dash,
            "sidecar_pid": sidecar_pid, "via_sidecar": sidecar_pid.is_some(),
            "subtitle": subtitle.is_some(), "subtitle_file": subtitle_file,
            "state_file": state_path.map(|p| p.display().to_string()),
        }))
    }

    fn send(&self, line: Value) {
        let mut out = self.out.lock().unwrap();
        let _ = writeln!(out, "{line}");
        let _ = out.flush();
    }
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    // Same contract as moviebox-tui's main.rs, for proxy::spawn_sidecar (DASH, VLC).
    if let Some(pos) = args.iter().position(|a| a == "--proxy-for-vlc") {
        let target = args.get(pos + 1).cloned().unwrap_or_default();
        let headers: Vec<(String, String)> =
            serde_json::from_str(args.get(pos + 2).map(String::as_str).unwrap_or("[]")).unwrap_or_default();
        let sub = args.get(pos + 3).cloned().filter(|s| !s.is_empty());
        let max_height = args.get(pos + 4).and_then(|s| s.parse::<u64>().ok()).filter(|&h| h > 0);
        moviebox_tui::proxy::run_sidecar(target, headers, sub, max_height).await;
        return;
    }
    if args.iter().any(|a| a == "--version") {
        println!("moviebox-bridge {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    moviebox_tui::logging::init();   // MOVIEBOX_LOG_DIR, as the TUI does

    let test_ops = std::env::var("MOVIEBOX_BRIDGE_TEST_OPS").as_deref() == Ok("1");
    let catalog = std::env::var("MOVIEBOX_BRIDGE_TEST_CATALOG").ok().filter(|_| test_ops)
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str::<Value>(&s).ok());
    let bridge = Arc::new(Bridge {
        svc: MovieBoxService::new(),
        details: Mutex::new(HashMap::new()),
        releases: Mutex::new(HashMap::new()),
        captions: Mutex::new(HashMap::new()),
        next: AtomicU64::new(0),
        out: Mutex::new(std::io::stdout()),
        test_ops,
        catalog,
        streams: Mutex::new(HashMap::new()),
        prepared: Mutex::new(HashMap::new()),
    });

    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<String>();
    let reader_bridge = bridge.clone();
    std::thread::spawn(move || {
        let stdin = std::io::stdin();
        let mut lock = stdin.lock();
        let mut buf = Vec::new();
        loop {
            buf.clear();
            match lock.read_until(b'\n', &mut buf) {
                Ok(0) | Err(_) => break,
                Ok(_) if buf.len() > MAX_LINE => reader_bridge.send(json!({"id": null, "ok": false,
                    "error": {"kind": "bad_request", "message": "request line too long"}})),
                Ok(_) => {
                    let line = String::from_utf8_lossy(&buf).trim().to_string();
                    if !line.is_empty() && tx.send(line).is_err() {
                        break;
                    }
                }
            }
        }
    });

    let mut tasks = tokio::task::JoinSet::new();
    while let Some(line) = rx.recv().await {
        let req: Value = match serde_json::from_str(&line) {
            Ok(v) => v,
            Err(e) => {
                bridge.send(json!({"id": null, "ok": false, "error": {"kind": "bad_request", "message": e.to_string()}}));
                continue;
            }
        };
        if req.get("op").and_then(Value::as_str) == Some("shutdown") {
            bridge.send(json!({"id": req.get("id").cloned().unwrap_or(Value::Null), "ok": true, "result": "bye"}));
            break;
        }
        let b = bridge.clone();
        tasks.spawn(async move {
            let id = req.get("id").cloned().unwrap_or(Value::Null);
            let resp = match b.handle(&req).await {
                Ok(result) => json!({"id": id, "ok": true, "result": result}),
                Err(e) => json!({"id": id, "ok": false, "error": {"kind": e.kind, "message": e.message}}),
            };
            b.send(resp);
        });
    }
    // stdin closed or shutdown: let in-flight requests answer, but never hang on a stuck provider.
    let _ = tokio::time::timeout(Duration::from_secs(5), async { while tasks.join_next().await.is_some() {} }).await;
    bridge.close_all_streams();
}
