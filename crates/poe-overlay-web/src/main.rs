//! Native WebKit2GTK (`webkit2gtk-4.1`) session helper for official `pathofexile.com/api/trade2`.
//!
//! Operates in two modes sharing the same persistent `WebKitWebsiteDataManager` (`0700` dir,
//! `0600` SQLite cookie store under `cache_dir/webkit-data`):
//! - `--auth`: opens a normal visible GTK window at `https://www.pathofexile.com/trade2` so the
//!   user can sign in or complete any Cloudflare verification directly in the UI.
//! - `--bridge`: runs an unmapped `WebKitWebView` on `https://www.pathofexile.com/trade2` that
//!   executes same-origin `/api/trade2/*` `fetch()` calls requested over stdin JSON lines and
//!   returns `{id, status, headers, body, error}` JSON lines on stdout.

use anyhow::{Context, Result, bail};
use clap::Parser;
use poe_core::config::Config;
use serde::{Deserialize, Serialize};
use std::cell::RefCell;
use std::collections::VecDeque;
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::fs;
use std::io::{BufRead, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::ptr;

const TRADE2_ORIGIN_URL: &str = "https://www.pathofexile.com/trade2";
const WEBKIT_COOKIE_PERSISTENT_STORAGE_SQLITE: c_int = 1;
const WEBKIT_LOAD_COMMITTED: c_int = 2;
const WEBKIT_LOAD_FINISHED: c_int = 3;
const GTK_WINDOW_TOPLEVEL: c_int = 0;

#[derive(Parser)]
#[command(name = "poe-overlay-web", about = "WebKitGTK trade2 session helper")]
struct Cli {
    /// Open a visible browser window at https://www.pathofexile.com/trade2 for user sign-in / verification
    #[arg(long, conflicts_with = "bridge")]
    auth: bool,
    /// Run background stdin/stdout JSON bridge for same-origin /api/trade2/* requests
    #[arg(long, conflicts_with = "auth")]
    bridge: bool,
    /// Optional data directory override (defaults to cache_dir/webkit-data)
    #[arg(long)]
    data_dir: Option<PathBuf>,
    /// Parent daemon PID (exits via PR_SET_PDEATHSIG if parent dies)
    #[arg(long)]
    parent_pid: Option<u32>,
}

#[derive(Debug, Deserialize)]
struct BridgeRequest {
    id: u64,
    method: String,
    path: String,
    #[serde(default)]
    body: Option<String>,
    #[serde(default = "default_timeout_ms")]
    timeout_ms: u64,
}

fn default_timeout_ms() -> u64 {
    10_000
}

#[derive(Debug, Serialize)]
struct BridgeResponse {
    id: u64,
    status: u16,
    headers: Vec<(String, String)>,
    body: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

unsafe extern "C" {
    fn gtk_init(argc: *mut c_int, argv: *mut *mut *mut c_char);
    fn gtk_main();
    fn gtk_main_quit();
    fn gtk_window_new(window_type: c_int) -> *mut c_void;
    fn gtk_window_set_title(window: *mut c_void, title: *const c_char);
    fn gtk_window_set_default_size(window: *mut c_void, width: c_int, height: c_int);
    fn gtk_container_add(container: *mut c_void, widget: *mut c_void);
    fn gtk_widget_show_all(widget: *mut c_void);

    fn g_object_new(object_type: usize, first_property_name: *const c_char, ...) -> *mut c_void;
    fn g_object_ref_sink(object: *mut c_void) -> *mut c_void;
    fn g_signal_connect_data(
        instance: *mut c_void,
        detailed_signal: *const c_char,
        c_handler: *const c_void,
        data: *mut c_void,
        destroy_data: *const c_void,
        connect_flags: c_int,
    ) -> u64;
    fn g_idle_add(function: extern "C" fn(*mut c_void) -> c_int, data: *mut c_void) -> u32;
    fn g_free(mem: *mut c_void);

    fn webkit_website_data_manager_new(first_option_name: *const c_char, ...) -> *mut c_void;
    fn webkit_web_context_new_with_website_data_manager(manager: *mut c_void) -> *mut c_void;
    fn webkit_web_context_get_cookie_manager(context: *mut c_void) -> *mut c_void;
    fn webkit_cookie_manager_set_persistent_storage(
        cookie_manager: *mut c_void,
        filename: *const c_char,
        storage: c_int,
    );
    fn webkit_user_content_manager_new() -> *mut c_void;
    fn webkit_user_content_manager_register_script_message_handler(
        manager: *mut c_void,
        name: *const c_char,
    ) -> c_int;
    fn webkit_web_view_get_type() -> usize;
    fn webkit_web_view_load_uri(web_view: *mut c_void, uri: *const c_char);
    fn webkit_web_view_get_uri(web_view: *mut c_void) -> *const c_char;
    fn webkit_web_view_evaluate_javascript(
        web_view: *mut c_void,
        script: *const c_char,
        length: isize,
        world_name: *const c_char,
        source_uri: *const c_char,
        cancellable: *mut c_void,
        callback: *const c_void,
        user_data: *mut c_void,
    );
    fn webkit_javascript_result_get_js_value(js_result: *mut c_void) -> *mut c_void;
    fn jsc_value_to_string(value: *mut c_void) -> *mut c_char;
}

struct BridgeState {
    web_view: *mut c_void,
    page_ready: bool,
    pending: VecDeque<BridgeRequest>,
}

thread_local! {
    static BRIDGE: RefCell<Option<BridgeState>> = const { RefCell::new(None) };
}

fn ensure_private_dir(path: &PathBuf) -> Result<()> {
    fs::create_dir_all(path)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
    Ok(())
}

fn validate_trade2_path(path: &str) -> bool {
    path.starts_with("/api/trade2/")
        && !path.contains("..")
        && !path.contains("://")
        && !path.chars().any(|c| c.is_control() || c == '\n' || c == '\r')
}

fn write_stdout_line(line: &str) {
    let stdout = std::io::stdout();
    let mut handle = stdout.lock();
    let _ = handle.write_all(line.as_bytes());
    let _ = handle.write_all(b"\n");
    let _ = handle.flush();
}

fn emit_error(id: u64, msg: &str) {
    let resp = BridgeResponse {
        id,
        status: 0,
        headers: Vec::new(),
        body: String::new(),
        error: Some(msg.to_string()),
    };
    if let Ok(json) = serde_json::to_string(&resp) {
        write_stdout_line(&json);
    }
}

fn dispatch_fetch_js(web_view: *mut c_void, req: &BridgeRequest) {
    if !validate_trade2_path(&req.path) {
        emit_error(req.id, "invalid trade2 API path");
        return;
    }
    let method = match req.method.to_ascii_uppercase().as_str() {
        "GET" => "GET",
        "POST" => "POST",
        _ => {
            emit_error(req.id, "unsupported HTTP method");
            return;
        }
    };
    let path_json = match serde_json::to_string(&req.path) {
        Ok(s) => s,
        Err(e) => {
            emit_error(req.id, &format!("path encode failed: {e}"));
            return;
        }
    };
    let body_json = match &req.body {
        Some(b) => match serde_json::to_string(b) {
            Ok(s) => s,
            Err(e) => {
                emit_error(req.id, &format!("body encode failed: {e}"));
                return;
            }
        },
        None => "null".to_string(),
    };
    let timeout_ms = req.timeout_ms.clamp(500, 60_000);
    let script = format!(
        r#"(async () => {{
  const id = {id};
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), {timeout_ms});
  try {{
    const body = {body_json};
    const opts = {{
      method: "{method}",
      credentials: "include",
      headers: {{ "Accept": "application/json" }},
      signal: controller.signal,
    }};
    if (body !== null) {{
      opts.headers["Content-Type"] = "application/json";
      opts.body = body;
    }}
    const res = await fetch({path_json}, opts);
    const text = await res.text();
    const headers = [];
    res.headers.forEach((v, k) => headers.push([k, v]));
    window.webkit.messageHandlers.poeBridge.postMessage(JSON.stringify({{
      id,
      status: res.status,
      headers,
      body: text,
    }}));
  }} catch (err) {{
    window.webkit.messageHandlers.poeBridge.postMessage(JSON.stringify({{
      id,
      status: 0,
      headers: [],
      body: "",
      error: String(err),
    }}));
  }} finally {{
    clearTimeout(timer);
  }}
}})();"#,
        id = req.id
    );
    if let Ok(c_script) = CString::new(script) {
        unsafe {
            webkit_web_view_evaluate_javascript(
                web_view,
                c_script.as_ptr(),
                -1,
                ptr::null(),
                ptr::null(),
                ptr::null_mut(),
                ptr::null(),
                ptr::null_mut(),
            );
        }
    } else {
        emit_error(req.id, "script contained NUL byte");
    }
}

extern "C" fn on_window_destroy(_widget: *mut c_void, _data: *mut c_void) {
    unsafe {
        gtk_main_quit();
    }
}

extern "C" fn on_script_message(
    _manager: *mut c_void,
    js_result: *mut c_void,
    _data: *mut c_void,
) {
    unsafe {
        let val = webkit_javascript_result_get_js_value(js_result);
        if val.is_null() {
            return;
        }
        let s_ptr = jsc_value_to_string(val);
        if s_ptr.is_null() {
            return;
        }
        if let Ok(text) = CStr::from_ptr(s_ptr).to_str() {
            write_stdout_line(text);
        }
        g_free(s_ptr.cast::<c_void>());
    }
}

extern "C" fn on_load_failed(
    _web_view: *mut c_void,
    _load_event: c_int,
    _failing_uri: *const c_char,
    _error: *mut c_void,
    _data: *mut c_void,
) -> c_int {
    BRIDGE.with(|cell| {
        if let Some(ref mut st) = *cell.borrow_mut() {
            while let Some(req) = st.pending.pop_front() {
                emit_error(req.id, "failed to load https://www.pathofexile.com/trade2");
            }
        }
    });
    0 // FALSE: allow default error handling
}

extern "C" fn on_load_changed(web_view: *mut c_void, load_event: c_int, _data: *mut c_void) {
    if load_event != WEBKIT_LOAD_COMMITTED && load_event != WEBKIT_LOAD_FINISHED {
        return;
    }
    let on_poe_origin = unsafe {
        let uri_ptr = webkit_web_view_get_uri(web_view);
        !uri_ptr.is_null()
            && CStr::from_ptr(uri_ptr)
                .to_str()
                .is_ok_and(|u| u.starts_with("https://www.pathofexile.com/"))
    };
    if !on_poe_origin {
        return;
    }
    BRIDGE.with(|cell| {
        if let Some(ref mut st) = *cell.borrow_mut() {
            if load_event == WEBKIT_LOAD_FINISHED || !st.page_ready {
                st.page_ready = true;
                while let Some(req) = st.pending.pop_front() {
                    dispatch_fetch_js(st.web_view, &req);
                }
            }
        }
    });
}

extern "C" fn on_idle_request(data: *mut c_void) -> c_int {
    let req = unsafe { Box::from_raw(data.cast::<BridgeRequest>()) };
    BRIDGE.with(|cell| {
        if let Some(ref mut st) = *cell.borrow_mut() {
            if st.page_ready {
                dispatch_fetch_js(st.web_view, &req);
            } else {
                st.pending.push_back(*req);
            }
        }
    });
    0 // G_SOURCE_REMOVE
}

extern "C" fn on_idle_quit(_data: *mut c_void) -> c_int {
    unsafe {
        gtk_main_quit();
    }
    0
}

fn create_persistent_webview(
    data_root: &PathBuf,
    with_bridge_handler: bool,
) -> Result<*mut c_void> {
    let base_data = data_root.join("data");
    let base_cache = data_root.join("cache");
    ensure_private_dir(data_root)?;
    ensure_private_dir(&base_data)?;
    ensure_private_dir(&base_cache)?;
    let cookies_path = data_root.join("cookies.sqlite");

    let c_data_prop = CString::new("base-data-directory")?;
    let c_cache_prop = CString::new("base-cache-directory")?;
    let c_data_dir = CString::new(base_data.to_string_lossy().as_ref())?;
    let c_cache_dir = CString::new(base_cache.to_string_lossy().as_ref())?;
    let c_cookies = CString::new(cookies_path.to_string_lossy().as_ref())?;
    let c_ctx_prop = CString::new("web-context")?;
    let c_ucm_prop = CString::new("user-content-manager")?;

    unsafe {
        let mgr = webkit_website_data_manager_new(
            c_data_prop.as_ptr(),
            c_data_dir.as_ptr(),
            c_cache_prop.as_ptr(),
            c_cache_dir.as_ptr(),
            ptr::null::<c_char>(),
        );
        if mgr.is_null() {
            bail!("webkit_website_data_manager_new returned null");
        }
        let ctx = webkit_web_context_new_with_website_data_manager(mgr);
        if ctx.is_null() {
            bail!("webkit_web_context_new_with_website_data_manager returned null");
        }
        let cookie_mgr = webkit_web_context_get_cookie_manager(ctx);
        if !cookie_mgr.is_null() {
            webkit_cookie_manager_set_persistent_storage(
                cookie_mgr,
                c_cookies.as_ptr(),
                WEBKIT_COOKIE_PERSISTENT_STORAGE_SQLITE,
            );
        }
        let ucm = webkit_user_content_manager_new();
        if with_bridge_handler {
            let c_name = CString::new("poeBridge")?;
            webkit_user_content_manager_register_script_message_handler(ucm, c_name.as_ptr());
            let c_sig = CString::new("script-message-received::poeBridge")?;
            g_signal_connect_data(
                ucm,
                c_sig.as_ptr(),
                on_script_message as *const c_void,
                ptr::null_mut(),
                ptr::null(),
                0,
            );
        }
        let wv = g_object_new(
            webkit_web_view_get_type(),
            c_ctx_prop.as_ptr(),
            ctx,
            c_ucm_prop.as_ptr(),
            ucm,
            ptr::null::<c_char>(),
        );
        if wv.is_null() {
            bail!("failed to construct WebKitWebView");
        }
        // Keep cookies file owner-only if it already exists.
        if cookies_path.exists() {
            let _ = fs::set_permissions(&cookies_path, fs::Permissions::from_mode(0o600));
        }
        Ok(wv)
    }
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    if !cli.auth && !cli.bridge {
        bail!("specify either --auth or --bridge");
    }
    if let Some(expected_ppid) = cli.parent_pid {
        unsafe {
            libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM);
            if libc::getppid() as u32 != expected_ppid {
                return Ok(());
            }
        }
    }

    let data_root = match cli.data_dir {
        Some(d) => d,
        None => Config::cache_dir()
            .context("failed to resolve cache dir")?
            .join("webkit-data"),
    };

    unsafe {
        gtk_init(ptr::null_mut(), ptr::null_mut());
    }

    let c_url = CString::new(TRADE2_ORIGIN_URL)?;

    if cli.auth {
        let wv = create_persistent_webview(&data_root, false)?;
        let c_title = CString::new("Path of Exile 2 Trade — poe-overlay auth")?;
        let c_destroy = CString::new("destroy")?;
        unsafe {
            let win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
            gtk_window_set_title(win, c_title.as_ptr());
            gtk_window_set_default_size(win, 1100, 760);
            g_signal_connect_data(
                win,
                c_destroy.as_ptr(),
                on_window_destroy as *const c_void,
                ptr::null_mut(),
                ptr::null(),
                0,
            );
            gtk_container_add(win, wv);
            webkit_web_view_load_uri(wv, c_url.as_ptr());
            gtk_widget_show_all(win);
            gtk_main();
        }
        let cookies_path = data_root.join("cookies.sqlite");
        if cookies_path.exists() {
            let _ = fs::set_permissions(&cookies_path, fs::Permissions::from_mode(0o600));
        }
        return Ok(());
    }

    // --bridge mode: unmapped WebKitWebView executing same-origin /api/trade2/* fetches.
    let wv = create_persistent_webview(&data_root, true)?;
    let c_load_sig = CString::new("load-changed")?;
    let c_fail_sig = CString::new("load-failed")?;
    unsafe {
        g_object_ref_sink(wv);
        g_signal_connect_data(
            wv,
            c_load_sig.as_ptr(),
            on_load_changed as *const c_void,
            ptr::null_mut(),
            ptr::null(),
            0,
        );
        g_signal_connect_data(
            wv,
            c_fail_sig.as_ptr(),
            on_load_failed as *const c_void,
            ptr::null_mut(),
            ptr::null(),
            0,
        );
    }
    BRIDGE.with(|cell| {
        *cell.borrow_mut() = Some(BridgeState {
            web_view: wv,
            page_ready: false,
            pending: VecDeque::new(),
        });
    });

    // Stdin reader thread forwards newline-delimited JSON requests onto the GTK/GLib main loop.
    std::thread::Builder::new()
        .name("poe-web-stdin".into())
        .spawn(|| {
            let stdin = std::io::stdin();
            for line in stdin.lock().lines() {
                let Ok(line) = line else {
                    break;
                };
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                match serde_json::from_str::<BridgeRequest>(trimmed) {
                    Ok(req) => {
                        let raw = Box::into_raw(Box::new(req)).cast::<c_void>();
                        unsafe {
                            g_idle_add(on_idle_request, raw);
                        }
                    }
                    Err(e) => {
                        emit_error(0, &format!("malformed bridge request: {e}"));
                    }
                }
            }
            unsafe {
                g_idle_add(on_idle_quit, ptr::null_mut());
            }
        })
        .context("failed to spawn stdin reader thread")?;

    unsafe {
        webkit_web_view_load_uri(wv, c_url.as_ptr());
        gtk_main();
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bridge_path_validator_allows_only_trade2_api() {
        assert!(validate_trade2_path("/api/trade2/data/stats"));
        assert!(validate_trade2_path("/api/trade2/search/poe2/Runes%20of%20Aldur"));
        assert!(!validate_trade2_path("https://evil.example/api/trade2/data/stats"));
        assert!(!validate_trade2_path("/api/trade2/../other"));
        assert!(!validate_trade2_path("/account/view-profile"));
    }
}
