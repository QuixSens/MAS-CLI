//! Phase 0 spike: MovieBox-TUI's library behind a JSON-lines protocol on stdio.
//!
//! One request per line on stdin, one response per line on stdout:
//!     {"id": 1, "op": "details", "provider": "moviebox", "subject": "<subject id>"}
//!     {"id": 1, "ok": true, "result": [...]}
//!     {"id": 1, "ok": false, "error": {"kind": "unavailable", "message": "..."}}
//! Requests run concurrently; responses carry the request id.
//!
//! Every provider call is MovieBox-TUI's own code. What is re-implemented here
//! is only the TUI glue that lives in `impl App` (tui/app/requests.rs: which
//! client fetches streams; tui/app/playback.rs: handle_playback + launch_player:
//! mirror choice, 4KHDHub resolution, seed state file, DASH sidecar, mpv command).
//!
//! The browser-facing server never sees stream URLs: `releases` hands out
//! opaque release ids, and `play` takes one of those ids.
//!
//! This binary must not be named moviebox-tui.exe (the tracker detects the TUI
//! by image name), and it must answer `--proxy-for-vlc` itself because
//! moviebox_tui::proxy::spawn_sidecar re-launches `current_exe()` with it.

use std::collections::HashMap;
use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use moviebox_tui::history::{HistoryManager, PendingPlaybackState, WatchHistoryItem};
use moviebox_tui::player::{self, PlayerKind};
use moviebox_tui::providers::ReleaseProvider;
use moviebox_tui::providers::models::{
    MediaDetails, PlaybackSource, ProviderKind, Release, ResolutionIntent,
};
use moviebox_tui::service::MovieBoxService;
use serde_json::{Value, json};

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
    next_release: AtomicU64,
    out: Mutex<std::io::Stdout>,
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
        .ok_or_else(|| err("bad_request", format!("missing string field {key:?}")))
}

fn arg_usize(req: &Value, key: &str, default: usize) -> usize {
    req.get(key).and_then(Value::as_u64).map(|v| v as usize).unwrap_or(default)
}

fn arg_provider(req: &Value) -> Result<ProviderKind, OpError> {
    let raw = req.get("provider").and_then(Value::as_str).unwrap_or("moviebox");
    ProviderKind::parse(raw).ok_or_else(|| err("bad_request", format!("unknown provider {raw:?}")))
}

fn provider_err(e: impl std::fmt::Display) -> OpError {
    let message = e.to_string();
    let lower = message.to_lowercase();
    let kind = if lower.contains("timed out") || lower.contains("timeout") {
        "timeout"
    } else if lower.contains("not found") || lower.contains("404") {
        "not_found"
    } else if lower.contains("unavailable") {
        "unavailable"
    } else {
        "provider"
    };
    err(kind, message)
}

async fn with_timeout<T>(
    secs: u64,
    fut: impl std::future::Future<Output = T>,
) -> Result<T, OpError> {
    tokio::time::timeout(Duration::from_secs(secs), fut)
        .await
        .map_err(|_| err("timeout", format!("timed out after {secs}s")))
}

impl Bridge {
    async fn handle(&self, req: &Value) -> OpResult {
        match req.get("op").and_then(Value::as_str).unwrap_or("") {
            "version" => Ok(json!({
                "bridge": env!("CARGO_PKG_VERSION"),
                "pid": std::process::id(),
                "exe": std::env::current_exe().ok().map(|p| p.display().to_string()),
            })),
            "search" => self.search(req).await,
            "details" => self.details(req).await,
            "releases" => self.releases(req).await,
            "play" => self.play(req).await,
            "history" => Ok(Self::history()),
            other => Err(err("bad_request", format!("unknown op {other:?}"))),
        }
    }

    async fn search(&self, req: &Value) -> OpResult {
        let provider = arg_provider(req)?;
        let q = arg_str(req, "q")?;
        let page = arg_usize(req, "page", 1);
        let items = with_timeout(20, self.svc.search_typed(provider, q, page))
            .await?
            .map_err(provider_err)?;
        Ok(serde_json::to_value(items).unwrap_or(Value::Null))
    }

    async fn details(&self, req: &Value) -> OpResult {
        let provider = arg_provider(req)?;
        let id = arg_str(req, "subject")?.to_string();
        let details = with_timeout(20, self.svc.details_typed(provider, &id))
            .await?
            .map_err(provider_err)?;
        let value = serde_json::to_value(&details).unwrap_or(Value::Null);
        self.details.lock().unwrap().insert((provider, id), details);
        Ok(value)
    }

    /// tui/app/requests.rs: MovieBox uses its own client, the others their
    /// ReleaseProvider implementations. Movies are season 0 / episode 0.
    async fn releases(&self, req: &Value) -> OpResult {
        let provider = arg_provider(req)?;
        let id = arg_str(req, "subject")?.to_string();
        let season = arg_usize(req, "season", 0);
        let episode = arg_usize(req, "episode", 0);
        let fetched = match provider {
            ProviderKind::MovieBox => {
                with_timeout(30, ReleaseProvider::episode_streams(&self.svc.client, &id, season, episode)).await?
            }
            ProviderKind::FourKHdHub => {
                let client = self
                    .svc
                    .fourk_client
                    .as_ref()
                    .ok_or_else(|| err("unavailable", "4KHDHub client could not be created"))?;
                with_timeout(30, ReleaseProvider::episode_streams(client, &id, season, episode)).await?
            }
            other => {
                return Err(err("unsupported", format!("{} is out of scope for the spike", other.label())));
            }
        };
        let list = fetched.map_err(provider_err)?;
        let mut out = Vec::new();
        let mut store = self.releases.lock().unwrap();
        for release in list {
            let rid = format!("r{}", self.next_release.fetch_add(1, Ordering::Relaxed) + 1);
            out.push(json!({
                "release_id": rid,
                "filename": release.filename,
                "quality": release.quality,
                "codec": release.codec,
                "language": release.language,
                "size_bytes": release.size_bytes,
                "resolution": release.resolution_u64(),
                "mirrors": release.mirrors.iter().map(|m| m.label.clone()).collect::<Vec<_>>(),
                // Host only, for diagnostics; full URLs never leave the bridge.
                "host": release.direct_url().map(host_of),
            }));
            store.insert(rid, StoredRelease {
                provider,
                subject_id: id.clone(),
                season,
                episode,
                release,
            });
        }
        Ok(Value::Array(out))
    }

    /// tui/app/playback.rs handle_playback: MovieBox plays mirrors[0]
    /// directly, 4KHDHub is resolved first.
    async fn playback_source(&self, stored: &StoredRelease) -> Result<PlaybackSource, OpError> {
        let release = &stored.release;
        let first = release
            .mirrors
            .first()
            .cloned()
            .ok_or_else(|| err("no_stream", "No playable mirrors were found for this release."))?;
        let max_height = Some(release.resolution_u64()).filter(|&h| h > 0);
        match stored.provider {
            ProviderKind::FourKHdHub => {
                let client = self
                    .svc
                    .fourk_client
                    .as_ref()
                    .ok_or_else(|| err("unavailable", "4KHDHub client could not be created"))?;
                with_timeout(18, client.resolve_release(release, ResolutionIntent::Playback))
                    .await?
                    .map_err(provider_err)
            }
            _ => Ok(PlaybackSource {
                provider: release.provider,
                url: first.resolver_url.clone(),
                headers: first.headers.clone(),
                subtitle: None,
                source_label: first.label.clone(),
                max_height,
            }),
        }
    }

    /// tui/app/playback.rs launch_player, for mpv only.
    async fn play(&self, req: &Value) -> OpResult {
        let rid = arg_str(req, "release_id")?;
        let resume = req.get("resume_seconds").and_then(Value::as_u64).filter(|&s| s > 0);
        // Test hook: lets the spike driver quit mpv like a viewer would.
        let ipc_pipe = req.get("ipc_pipe").and_then(Value::as_str).map(str::to_string);
        let stored = {
            let mut store = self.releases.lock().unwrap();
            store.remove(rid).ok_or_else(|| err("not_found", format!("unknown release id {rid}")))?
        };
        let details = self
            .details
            .lock()
            .unwrap()
            .get(&(stored.provider, stored.subject_id.clone()))
            .cloned()
            .ok_or_else(|| err("bad_request", "call details for this title before play"))?;

        let source = self.playback_source(&stored).await?;
        if !source.url.starts_with("http://") && !source.url.starts_with("https://") {
            return Err(err("no_stream", "Only HTTP/HTTPS streams supported."));
        }

        let provider_key = stored.provider.cache_key();
        let mut item = WatchHistoryItem::from_details(provider_key, &details, stored.season, stored.episode);
        item.stream_filename = Some(stored.release.filename.clone());

        // Seed state, exactly as launch_player writes it for mpv: it carries
        // the title/type/year to both trackers.
        let state_path =
            player::tracker::state_file_path(provider_key, &stored.subject_id, stored.season, stored.episode);
        if let Some(path) = &state_path {
            let seed = PendingPlaybackState::from_item(&item, resume.unwrap_or(0), item.duration_seconds, false);
            std::fs::write(path, serde_json::to_string(&seed).unwrap_or_default())
                .map_err(|e| err("io", format!("seed state file: {e}")))?;
        }

        // DASH goes through the sidecar proxy even for mpv (eager_proxy).
        let mut link = source.url.clone();
        let mut sidecar = None;
        if player::is_dash_url(&link) {
            let (l, h, m) = (link.clone(), source.headers.clone(), source.max_height);
            match tokio::task::spawn_blocking(move || moviebox_tui::proxy::spawn_sidecar(&l, &h, None, m)).await {
                Ok(Ok((local, child))) => {
                    link = local;
                    sidecar = Some(child.id());
                }
                Ok(Err(e)) => eprintln!("sidecar failed, playing direct: {e}"),
                Err(e) => eprintln!("sidecar join error, playing direct: {e}"),
            }
        }

        let built = player::command(
            PlayerKind::Mpv,
            &link,
            None,
            &source.headers,
            None,
            resume,
            Some((provider_key, stored.subject_id.as_str(), stored.season, stored.episode)),
            source.max_height,
        );
        let mut cmd = std::process::Command::new(built.get_program());
        let mut args: Vec<std::ffi::OsString> = built.get_args().map(|a| a.to_os_string()).collect();
        if let Some(pipe) = &ipc_pipe {
            // Before the URL, which mpv_command appends last.
            let at = args.len().saturating_sub(1);
            args.insert(at, format!("--input-ipc-server={pipe}").into());
        }
        cmd.args(args);
        cmd.stdin(std::process::Stdio::null());
        cmd.stdout(std::process::Stdio::null());
        cmd.stderr(std::process::Stdio::null());
        player::configure_detached_process(&mut cmd);
        let child = cmd.spawn().map_err(|e| err("player", format!("failed to start mpv: {e}")))?;

        Ok(json!({
            "pid": child.id(),
            "player": built.get_program().to_string_lossy(),
            "identity": {
                "provider": provider_key, "subject_id": stored.subject_id,
                "season": stored.season, "episode": stored.episode,
            },
            "title": item.title,
            "resume_seconds": resume,
            "source_label": source.source_label,
            "host": host_of(&source.url),
            "via_sidecar": sidecar,
            "state_file": state_path.map(|p| p.display().to_string()),
        }))
    }

    /// What MovieBox-TUI shows at startup: HistoryManager::new() loads
    /// history.json and reconciles <data>/playback/*.json into it.
    fn history() -> Value {
        let h = HistoryManager::new();
        serde_json::to_value(&h.recent).unwrap_or(Value::Null)
    }

    fn send(&self, line: Value) {
        let mut out = self.out.lock().unwrap();
        let _ = writeln!(out, "{line}");
        let _ = out.flush();
    }
}

fn host_of(url: &str) -> String {
    url.split('/').take(3).collect::<Vec<_>>().join("/")
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    // Same contract as moviebox-tui's main.rs, for proxy::spawn_sidecar.
    if let Some(pos) = args.iter().position(|a| a == "--proxy-for-vlc") {
        let target = args.get(pos + 1).cloned().unwrap_or_default();
        let headers: Vec<(String, String)> =
            serde_json::from_str(args.get(pos + 2).map(String::as_str).unwrap_or("[]")).unwrap_or_default();
        let sub = args.get(pos + 3).cloned().filter(|s| !s.is_empty());
        let max_height = args.get(pos + 4).and_then(|s| s.parse::<u64>().ok()).filter(|&h| h > 0);
        moviebox_tui::proxy::run_sidecar(target, headers, sub, max_height).await;
        return;
    }

    // MovieBox's own log (MOVIEBOX_LOG_DIR), as the TUI does at startup.
    moviebox_tui::logging::init();

    let bridge = Arc::new(Bridge {
        svc: MovieBoxService::new(),
        details: Mutex::new(HashMap::new()),
        releases: Mutex::new(HashMap::new()),
        next_release: AtomicU64::new(0),
        out: Mutex::new(std::io::stdout()),
    });

    // Blocking stdin reader; each request runs on the runtime.
    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<String>();
    std::thread::spawn(move || {
        for line in std::io::stdin().lock().lines() {
            match line {
                Ok(l) if !l.trim().is_empty() => {
                    if tx.send(l).is_err() {
                        break;
                    }
                }
                Ok(_) => {}
                Err(_) => break,
            }
        }
    });

    let mut tasks = tokio::task::JoinSet::new();
    while let Some(line) = rx.recv().await {
        let b = bridge.clone();
        tasks.spawn(async move {
            let req: Value = match serde_json::from_str(&line) {
                Ok(v) => v,
                Err(e) => {
                    b.send(json!({"id": null, "ok": false, "error": {"kind": "bad_request", "message": e.to_string()}}));
                    return;
                }
            };
            let id = req.get("id").cloned().unwrap_or(Value::Null);
            let resp = match b.handle(&req).await {
                Ok(result) => json!({"id": id, "ok": true, "result": result}),
                Err(e) => json!({"id": id, "ok": false, "error": {"kind": e.kind, "message": e.message}}),
            };
            b.send(resp);
        });
    }
    // stdin closed: the parent is gone. Let in-flight requests finish.
    while tasks.join_next().await.is_some() {}
}
