//! Async client for the native `poe-overlay-web` WebKitGTK session bridge.
//!
//! Executes same-origin `/api/trade2/*` requests inside a real WebKitGTK browser context sharing
//! persistent cookies (`cache_dir/webkit-data/cookies.sqlite`) with `poe-overlay auth`, returning
//! HTTP status, response headers (including `X-Rate-Limit-*` / `Retry-After`), and body text.

use anyhow::{Context, Result, anyhow};
use reqwest::header::{HeaderMap, HeaderName, HeaderValue};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, Command};
use tokio::sync::{Mutex, oneshot};
use tracing::{debug, info, warn};

#[derive(Debug)]
pub struct RawHttpResponse {
    pub status: u16,
    pub headers: HeaderMap,
    pub body: String,
}

#[derive(Debug, Serialize)]
struct BridgeRequest<'a> {
    id: u64,
    method: &'a str,
    path: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    body: Option<&'a str>,
    timeout_ms: u64,
}

#[derive(Debug, Deserialize)]
struct BridgeResponse {
    id: u64,
    status: u16,
    #[serde(default)]
    headers: Vec<(String, String)>,
    #[serde(default)]
    body: String,
    #[serde(default)]
    error: Option<String>,
}

struct LiveBridge {
    _child: Child,
    stdin: ChildStdin,
    pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<RawHttpResponse>>>>>,
}

pub struct WebBridgeClient {
    bin_path: PathBuf,
    data_dir: Option<PathBuf>,
    live: Mutex<Option<LiveBridge>>,
    next_id: AtomicU64,
}

impl WebBridgeClient {
    pub fn new(bin_path: PathBuf, data_dir: Option<PathBuf>) -> Self {
        Self {
            bin_path,
            data_dir,
            live: Mutex::new(None),
            next_id: AtomicU64::new(1),
        }
    }

    /// Ensure the `poe-overlay-web --bridge` child process is running BEFORE acquiring a
    /// `RateLimiter` permit so spawn errors never consume a quota reservation.
    pub async fn ensure_started(&self) -> Result<()> {
        let mut guard = self.live.lock().await;
        if guard.is_some() {
            return Ok(());
        }
        *guard = Some(self.spawn_bridge()?);
        Ok(())
    }

    /// Shut down the running bridge process so the next request spawns a fresh instance
    /// (picking up newly saved cookies after `poe-overlay auth`).
    pub async fn reset(&self) {
        let mut guard = self.live.lock().await;
        *guard = None;
    }

    fn spawn_bridge(&self) -> Result<LiveBridge> {
        let mut cmd = Command::new(&self.bin_path);
        cmd.arg("--bridge")
            .arg("--parent-pid")
            .arg(std::process::id().to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        if let Some(ref dir) = self.data_dir {
            cmd.arg("--data-dir").arg(dir);
        }
        info!(bin = %self.bin_path.display(), "spawning poe-overlay-web WebKitGTK bridge");
        let mut child = cmd
            .spawn()
            .with_context(|| format!("failed to spawn {}", self.bin_path.display()))?;
        let stdin = child
            .stdin
            .take()
            .context("poe-overlay-web stdin unavailable")?;
        let stdout = child
            .stdout
            .take()
            .context("poe-overlay-web stdout unavailable")?;
        let pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<RawHttpResponse>>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        let pending_reader = pending.clone();

        tokio::spawn(async move {
            let mut reader = BufReader::new(stdout).lines();
            while let Ok(Some(line)) = reader.next_line().await {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                match serde_json::from_str::<BridgeResponse>(trimmed) {
                    Ok(resp) => {
                        let tx = pending_reader.lock().await.remove(&resp.id);
                        if let Some(tx) = tx {
                            let res = if let Some(err) = resp.error {
                                Err(anyhow!("webkit bridge fetch failed: {err}"))
                            } else {
                                let mut hmap = HeaderMap::new();
                                for (k, v) in resp.headers {
                                    if let (Ok(name), Ok(val)) = (
                                        HeaderName::from_bytes(k.as_bytes()),
                                        HeaderValue::from_str(&v),
                                    ) {
                                        hmap.append(name, val);
                                    }
                                }
                                Ok(RawHttpResponse {
                                    status: resp.status,
                                    headers: hmap,
                                    body: resp.body,
                                })
                            };
                            let _ = tx.send(res);
                        }
                    }
                    Err(e) => {
                        debug!(error = %e, "ignoring non-JSON line from poe-overlay-web");
                    }
                }
            }
            let mut map = pending_reader.lock().await;
            for (_, tx) in map.drain() {
                let _ = tx.send(Err(anyhow!("poe-overlay-web bridge exited unexpectedly")));
            }
        });

        Ok(LiveBridge {
            _child: child,
            stdin,
            pending,
        })
    }

    pub async fn request(
        &self,
        method: &str,
        path: &str,
        body: Option<&str>,
        timeout: Duration,
    ) -> Result<RawHttpResponse> {
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let (tx, rx) = oneshot::channel();

        let write_res: Result<()> = {
            let mut guard = self.live.lock().await;
            if guard.is_none() {
                *guard = Some(self.spawn_bridge()?);
            }
            let live = guard.as_mut().unwrap();
            live.pending.lock().await.insert(id, tx);
            let req = BridgeRequest {
                id,
                method,
                path,
                body,
                timeout_ms: timeout.as_millis().clamp(500, 60_000) as u64,
            };
            let mut line = serde_json::to_string(&req)?;
            line.push('\n');
            if let Err(e) = live.stdin.write_all(line.as_bytes()).await {
                live.pending.lock().await.remove(&id);
                *guard = None;
                Err(e.into())
            } else if let Err(e) = live.stdin.flush().await {
                live.pending.lock().await.remove(&id);
                *guard = None;
                Err(e.into())
            } else {
                Ok(())
            }
        };
        write_res.context("failed to write request to poe-overlay-web")?;

        // Allow extra margin on cold bridge startup for initial https://www.pathofexile.com/trade2 load.
        let wait_limit = timeout.saturating_add(Duration::from_secs(8));
        match tokio::time::timeout(wait_limit, rx).await {
            Ok(Ok(Ok(resp))) => {
                if resp.status == 403 {
                    // Drop the live bridge so the next check after `poe-overlay auth` reloads cookies.
                    warn!("poe-overlay-web received HTTP 403; resetting bridge session");
                    self.reset().await;
                }
                Ok(resp)
            }
            Ok(Ok(Err(e))) => {
                self.reset().await;
                Err(e)
            }
            Ok(Err(_)) => {
                self.reset().await;
                Err(anyhow!("poe-overlay-web bridge channel closed"))
            }
            Err(_) => {
                self.reset().await;
                Err(anyhow!("poe-overlay-web request timed out"))
            }
        }
    }
}

/// Locate the `poe-overlay-web` helper binary (sibling of current executable first, then `PATH`).
/// Disabled in unit tests so tests using offline mock HTTP clients never spawn an installed helper.
pub fn find_web_bridge_binary() -> Option<PathBuf> {
    if cfg!(test) {
        return None;
    }
    if let Ok(exe) = std::env::current_exe()
        && let Some(dir) = exe.parent()
    {
        let sibling = dir.join("poe-overlay-web");
        if sibling.is_file() {
            return Some(sibling);
        }
    }
    if let Some(path_var) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&path_var) {
            let candidate = dir.join("poe-overlay-web");
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    None
}

/// True when a graphical Wayland/X11 session is available for WebKitGTK.
pub fn has_graphical_session() -> bool {
    std::env::var_os("WAYLAND_DISPLAY").is_some_and(|v| !v.is_empty())
        || std::env::var_os("DISPLAY").is_some_and(|v| !v.is_empty())
}
