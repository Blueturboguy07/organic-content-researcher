//! Calls go through the system curl, as in publik.rs. A key goes in on standard input, never as an argument.
//! For JS-rendered SPA websites where static HTML returns an empty shell, falls back to Blood Browser if installed.
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const FEED_URL: &str = "https://github.com/akritagrawal-stack/organic-content-researcher/releases/download/feed/feed.zip";
const BROWSER_UA: &str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

fn curl() -> Command {
    #[cfg_attr(not(windows), allow(unused_mut))]
    let mut c = Command::new("curl");
    #[cfg(windows)]
    { use std::os::windows::process::CommandExt; c.creation_flags(0x08000000); }
    c
}

/// Download the research file to a temporary file, read it, and remove the temporary file.
pub fn download_feed(tmp: &Path) -> Result<Vec<u8>, String> {
    let url = std::env::var("CONTENT_FEED_URL").unwrap_or_else(|_| FEED_URL.into());
    let run = |extra: &[&str]| {
        curl()
            .args(["-fsSL", "--globoff", "--connect-timeout", "8", "-m", "60", "--max-filesize", "32000000"])
            .args(extra)
            .arg("-o").arg(tmp).arg(&url)
            .stdout(Stdio::null()).stderr(Stdio::null()).status()
    };
    let ok = match run(&["--http2"]).map_err(|e| format!("curl: {e}"))? {
        s if s.success() => true,
        _ => run(&[]).map_err(|e| format!("curl: {e}"))?.success(),
    };
    let bytes = if ok { std::fs::read(tmp).map_err(|e| e.to_string()) } else { Err("Could not reach the research file.".into()) };
    let _ = std::fs::remove_file(tmp);
    bytes
}

/// One chat call. Returns (http_code, body). The key goes in through curl's standard input, never as an argument.
pub fn chat(base_url: &str, key: &str, model: &str, prompt: &str) -> Result<(u16, Value), String> {
    if key.chars().any(|c| c.is_control() || c == '"' || c == '\\') { return Err("The key has a sign that no key has.".into()); }
    let body = json!({ "model": model, "max_tokens": 1500, "messages": [{ "role": "user", "content": prompt }] });
    let url = format!("{}/chat/completions", base_url.trim_end_matches('/'));
    let data = body.to_string().replace('\\', "\\\\").replace('"', "\\\"");
    let config = format!("header = \"Authorization: Bearer {key}\"\nheader = \"content-type: application/json\"\ndata-raw = \"{data}\"\n");
    let run = |extra: &[&str]| -> Result<std::process::Output, String> {
        let mut child = curl()
            .args(["-sS", "--globoff", "--connect-timeout", "10", "-m", "120", "-w", "\n%{http_code}", "-K", "-"])
            .args(extra)
            .arg(&url)
            .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn()
            .map_err(|e| format!("curl: {e}"))?;
        child.stdin.take().unwrap().write_all(config.as_bytes()).map_err(|e| e.to_string())?;
        child.wait_with_output().map_err(|e| e.to_string())
    };
    let mut out = run(&["--compressed", "--http2"])?;
    // Exit 2 = unknown option on minimal curl builds (e.g. old Windows curl without zlib/http2). Retry plain.
    if out.status.code() == Some(2) {
        out = run(&[])?;
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let (payload, code) = text.rsplit_once('\n').unwrap_or(("", ""));
    match code.trim().parse::<u16>().unwrap_or(0) {
        0 => Err("The AI did not answer. Check your connection.".into()),
        code => Ok((code, serde_json::from_str(payload).unwrap_or(Value::Null))),
    }
}

/// Fetch a public web page safely (http/https only, globoff, HTTP/2 + compression, rejects 4xx/5xx).
pub fn fetch_page(url: &str, user_agent: Option<&str>) -> Result<String, String> {
    let ua = user_agent.unwrap_or(BROWSER_UA);
    let run = |extra: &[&str]| {
        curl()
            .args([
                "-sSL",
                "--globoff",
                "--connect-timeout", "6",
                "-m", "15",
                "--max-redirs", "5",
                "--max-filesize", "4000000",
                "--proto", "=http,https",
                "--proto-redir", "=http,https",
                "-A", ua,
                "-H", "Accept-Language: en-US,en;q=0.9",
                "-w", "\n%{http_code}",
            ])
            .args(extra)
            .arg(url)
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .output()
    };
    let mut out = run(&["--compressed", "--http2"]).map_err(|e| format!("curl: {e}"))?;
    if out.status.code() == Some(2) {
        out = run(&[]).map_err(|e| format!("curl: {e}"))?;
    }
    let raw = &out.stdout;
    let Some(nl) = raw.iter().rposition(|&b| b == b'\n') else {
        return Err("Could not reach that page.".into());
    };
    let code = std::str::from_utf8(&raw[nl + 1..]).ok().and_then(|s| s.trim().parse::<u16>().ok()).unwrap_or(0);
    if !(200..300).contains(&code) {
        return Err(if code == 0 { "Could not reach that page.".into() } else { format!("Page returned HTTP {code}.") });
    }
    let body = &raw[..nl];
    if body.is_empty() {
        return Err("That page returned no content.".into());
    }
    let slice = &body[..body.len().min(3_500_000)];
    Ok(String::from_utf8_lossy(slice).into_owned())
}

/// Locate an optional installed `blood-browser` binary for rendering JS-only SPA websites.
pub fn find_blood_browser() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("BLOOD_BROWSER_BIN") {
        let pb = PathBuf::from(p);
        if pb.is_file() { return Some(pb); }
    }
    if let Ok(home) = std::env::var("HOME") {
        let local = PathBuf::from(home).join(".local/bin/blood-browser");
        if local.is_file() { return Some(local); }
    }
    if let Ok(path_var) = std::env::var("PATH") {
        for dir in std::env::split_paths(&path_var) {
            let cand = dir.join(if cfg!(windows) { "blood-browser.exe" } else { "blood-browser" });
            if cand.is_file() { return Some(cand); }
        }
    }
    None
}

/// Render a JS-heavy SPA page with Blood Browser, guarded by an outer 15s watchdog timeout.
pub fn fetch_page_rendered(url: &str) -> Option<String> {
    let bin = find_blood_browser()?;
    let mut cmd = Command::new(bin);
    #[cfg(windows)]
    { use std::os::windows::process::CommandExt; cmd.creation_flags(0x08000000); }
    let mut child = cmd
        .args(["html", "--timeout-ms", "12000", "--settle-ms", "2500", url])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;

    let mut stdout = child.stdout.take()?;
    let reader = std::thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = stdout.by_ref().take(3_500_000).read_to_end(&mut buf);
        buf
    });

    let deadline = Instant::now() + Duration::from_secs(15);
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break Some(s),
            Ok(None) if Instant::now() >= deadline => {
                let _ = child.kill();
                let _ = child.wait();
                break None;
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(40)),
            Err(_) => break None,
        }
    };
    let buf = reader.join().ok()?;
    if !status.is_some_and(|s| s.success()) || buf.is_empty() {
        return None;
    }
    Some(String::from_utf8_lossy(&buf).into_owned())
}

pub fn fetch_social(platform: &str, handle: &str) -> Result<(String, Option<String>), String> {
    match platform {
        "instagram" => {
            let url = format!("https://www.instagram.com/{handle}/");
            let html = fetch_page(&url, Some("curl/8.7.1"))?;
            Ok((html, None))
        }
        "tiktok" => {
            let url = format!("https://www.tiktok.com/@{handle}");
            let html = fetch_page(&url, None)?;
            Ok((html, None))
        }
        "youtube" => {
            let url = format!("https://www.youtube.com/@{handle}");
            let html = fetch_page(&url, None)?;
            Ok((html, None))
        }
        _ => Err("Unknown social platform.".into()),
    }
}

pub fn fetch_youtube_rss(channel_id: &str) -> Option<String> {
    if !channel_id.starts_with("UC") || !channel_id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-') {
        return None;
    }
    let url = format!("https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}");
    fetch_page(&url, None).ok()
}
