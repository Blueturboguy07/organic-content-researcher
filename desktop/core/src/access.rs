//! Who may see the research (APP1), whose money may pay for AI (APP5) and which links may open (APP8).
use serde_json::Value;
use std::sync::atomic::{AtomicBool, Ordering};

/// APP1. Shut until publik says that the person is signed in.
#[derive(Default)]
pub struct Gate(AtomicBool);

impl Gate {
    pub fn new() -> Gate { Gate::default() }
    pub fn open(&self) { self.0.store(true, Ordering::SeqCst) }
    pub fn close(&self) { self.0.store(false, Ordering::SeqCst) }
    pub fn check(&self) -> Result<(), String> {
        if self.0.load(Ordering::SeqCst) { Ok(()) } else { Err("Sign in with publik first.".into()) }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum May { Yes, Fellowship, Unknown }

/// APP5. publik spends grant money before a top-up, so any grant money left means that the grant could pay for the call.
pub fn may_use_publik(wallet: &Value) -> May {
    if wallet["claim_state"] != "claimed" { return May::Unknown; }
    match wallet["grant"]["remaining_micros"].as_i64() {
        Some(0) => May::Yes,
        Some(n) if n > 0 => May::Fellowship,
        // Larger than i64 is still a whole number above 0.
        None if wallet["grant"]["remaining_micros"].is_u64() => May::Fellowship,
        _ => May::Unknown,
    }
}

const HOSTS: [&str; 5] = ["instagram.com", "tiktok.com", "youtube.com", "youtu.be", "publikhq.com"];

/// APP8. The host is read strictly: anything unusual in it is refused, so no other parser can read it differently.
pub fn link_allowed(url: &str) -> bool {
    if url.chars().any(|c| c.is_whitespace() || c.is_control() || c == '\\') { return false; }
    let Some(rest) = url.get(..8).filter(|s| s.eq_ignore_ascii_case("https://")).map(|_| &url[8..]) else { return false };
    let host = rest.split(['/', '?', '#']).next().unwrap_or("").to_ascii_lowercase();
    let plain = host.split('.').all(|l| !l.is_empty() && l.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-'));
    plain && HOSTS.iter().any(|h| host == *h || host.strip_suffix(h).is_some_and(|p| p.ends_with('.')))
}
