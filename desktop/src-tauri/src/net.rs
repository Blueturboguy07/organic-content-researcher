//! Calls go through the system curl, as in publik.rs. A key goes in on standard input, never as an argument.
use serde_json::{json, Value};
use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

const FEED_URL: &str = "https://github.com/akritagrawal-stack/organic-content-researcher/releases/download/feed/feed.zip";

fn curl() -> Command {
    #[allow(unused_mut)]
    let mut c = Command::new("curl");
    #[cfg(windows)]
    { use std::os::windows::process::CommandExt; c.creation_flags(0x0800_0000); } // no console window
    c
}

pub fn download_feed(to: &Path) -> Result<Vec<u8>, String> {
    let url = std::env::var("CONTENT_FEED_URL").unwrap_or_else(|_| FEED_URL.into()); // tests only
    let ok = curl().args(["-fsSL", "-m", "180", "--max-filesize", "32000000", "-o"]).arg(to).arg(&url).status().is_ok_and(|s| s.success());
    let bytes = if ok { std::fs::read(to).map_err(|e| e.to_string()) } else { Err("The research could not be downloaded. Check your connection.".into()) };
    let _ = std::fs::remove_file(to);
    bytes
}

/// One chat call: (status, body). Exactly one try, so one press never costs twice.
pub fn chat(base_url: &str, key: &str, model: &str, prompt: &str) -> Result<(u16, Value), String> {
    if key.chars().any(|c| c.is_control() || c == '"' || c == '\\') { return Err("The key has a sign that no key has.".into()); }
    let body = json!({ "model": model, "max_tokens": 1500, "messages": [{ "role": "user", "content": prompt }] });
    let url = format!("{}/chat/completions", base_url.trim_end_matches('/'));
    // In a quoted curl config value only the backslash and the quote need a backslash. The body is one line of JSON.
    let data = body.to_string().replace('\\', "\\\\").replace('"', "\\\"");
    let config = format!("header = \"Authorization: Bearer {key}\"\nheader = \"content-type: application/json\"\ndata-raw = \"{data}\"\n");
    let mut child = curl().args(["-sS", "-m", "120", "-w", "\n%{http_code}", "-K", "-", &url])
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().map_err(|e| format!("curl: {e}"))?;
    child.stdin.take().unwrap().write_all(config.as_bytes()).map_err(|e| e.to_string())?;
    let out = String::from_utf8_lossy(&child.wait_with_output().map_err(|e| e.to_string())?.stdout).to_string();
    let (payload, code) = out.rsplit_once('\n').unwrap_or(("", &out));
    match code.trim().parse::<u16>().unwrap_or(0) {
        0 => Err("The AI did not answer. Check your connection.".into()),
        code => Ok((code, serde_json::from_str(payload).unwrap_or(Value::Null))),
    }
}

const BROWSER_UA: &str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

/// Fetch a public web page safely (http/https only, bounded size & time).
pub fn fetch_page(url: &str, user_agent: Option<&str>) -> Result<String, String> {
    let ua = user_agent.unwrap_or(BROWSER_UA);
    let out = curl()
        .args([
            "-sSL",
            "-m", "15",
            "--max-redirs", "5",
            "--max-filesize", "4000000",
            "--proto", "=http,https",
            "--proto-redir", "=http,https",
            "-A", ua,
            "-H", "Accept-Language: en-US,en;q=0.9",
            url,
        ])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
        .map_err(|e| format!("curl: {e}"))?;
    if !out.status.success() && out.stdout.len() < 4096 {
        return Err("Could not reach that page.".into());
    }
    let slice = &out.stdout[..out.stdout.len().min(3_500_000)];
    Ok(String::from_utf8_lossy(slice).into_owned())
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
