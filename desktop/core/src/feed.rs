//! The research file: one zip with feed.json and small covers. Everything shown passes through here (APP2, 3, 4, 9, 10).
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{Cursor, Read};

pub const DAY: i64 = 86_400;
pub const MAX_DAYS: u32 = 21;
const MAX_ZIP: usize = 32_000_000;
const MAX_UNPACKED: u64 = 96_000_000;
const MAX_ENTRIES: usize = 3_000;
const MAX_EXAMPLES: usize = 6;

pub struct Feed { made_at: i64, doc: Value, thumbs: HashMap<String, Vec<u8>> }

/// APP10. A feed from the future (a wrong clock at the maker) would block every later one.
pub fn replaces(old_made_at: i64, new_made_at: i64, now: i64) -> bool {
    new_made_at > old_made_at && new_made_at <= now.saturating_add(DAY)
}

fn thumb_name(name: &str) -> bool {
    let Some(stem) = name.strip_prefix("thumbs/").and_then(|n| n.strip_suffix(".jpg")) else { return false };
    (1..=160).contains(&stem.len()) && !name.contains("..") && stem.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
}

fn recent(v: &Value, now: i64, days: u32) -> bool {
    let Some(at) = v["published_at"].as_i64() else { return false };
    now.checked_sub(at).is_some_and(|age| (0..=i64::from(days.min(MAX_DAYS)) * DAY).contains(&age))
}

fn on(v: &Value, platform: Option<&str>) -> bool { platform.is_none_or(|p| v["platform"] == p) }

impl Feed {
    pub fn open(bytes: &[u8]) -> Result<Feed, String> {
        let bad = |why: &str| format!("The research file is not usable: {why}.");
        if bytes.len() > MAX_ZIP { return Err(bad("it is too large")); }
        let mut zip = zip::ZipArchive::new(Cursor::new(bytes)).map_err(|_| bad("it is not a zip"))?;
        if zip.len() > MAX_ENTRIES { return Err(bad("it has too many files")); }
        let (mut left, mut doc, mut thumbs) = (MAX_UNPACKED, None, HashMap::new());
        for i in 0..zip.len() {
            let entry = zip.by_index(i).map_err(|_| bad("a file in it is broken"))?;
            let name = entry.name().to_string();
            // Count the bytes that really come out. The size written in the zip can lie.
            let mut data = Vec::new();
            entry.take(left + 1).read_to_end(&mut data).map_err(|_| bad("a file in it is broken"))?;
            left = left.checked_sub(data.len() as u64).ok_or_else(|| bad("it unpacks to too much"))?;
            if name == "feed.json" {
                doc = Some(serde_json::from_slice::<Value>(&data).map_err(|_| bad("feed.json is not JSON"))?);
            } else if thumb_name(&name) {
                thumbs.insert(name, data);
            }
        }
        let doc = doc.ok_or_else(|| bad("feed.json is missing"))?;
        if doc["schema"] != "app-feed/1" { return Err(bad("this app does not know its version")); }
        let made_at = doc["generated_at"].as_i64().filter(|t| *t > 0).ok_or_else(|| bad("it has no date"))?;
        Ok(Feed { made_at, doc, thumbs })
    }

    pub fn made_at(&self) -> i64 { self.made_at }

    pub fn thumb(&self, name: &str) -> Option<&[u8]> {
        if thumb_name(name) { self.thumbs.get(name).map(Vec::as_slice) } else { None }
    }

    fn list(&self, key: &str) -> impl Iterator<Item = &Value> { self.doc[key].as_array().into_iter().flatten() }

    /// The card with fresh examples only, or None when none is left.
    fn card(v: &Value, proven: bool, now: i64, days: u32, platform: Option<&str>) -> Option<Value> {
        let fresh: Vec<&Value> = v["examples"].as_array()?.iter().filter(|e| recent(e, now, days) && on(e, platform)).take(MAX_EXAMPLES).collect();
        if fresh.is_empty() { return None; }
        let mut card = v.clone();
        card["examples"] = json!(fresh);
        card["proven"] = json!(proven);
        Some(card)
    }

    fn proven_first(mut cards: Vec<Value>) -> Vec<Value> {
        cards.sort_by_key(|c| c["proven"] != true); // stable: the order of the feed stays
        cards
    }

    pub fn formats(&self, now: i64, days: u32, platform: Option<&str>) -> Vec<Value> {
        Self::proven_first(self.list("formats").filter_map(|f| Self::card(f, f["evidence"]["status"] == "proven", now, days, platform)).collect())
    }

    pub fn edits(&self, now: i64, footage: &str) -> Vec<Value> {
        Self::proven_first(self.list("edits").filter(|e| e["footage"] == footage).filter_map(|e| Self::card(e, e["proven"] == true, now, MAX_DAYS, None)).collect())
    }

    pub fn videos(&self, now: i64, days: u32, platform: Option<&str>, topic: Option<&str>) -> Vec<Value> {
        self.list("videos").filter(|v| recent(v, now, days) && on(v, platform) && topic.is_none_or(|t| v["topic"] == t)).cloned().collect()
    }

    pub fn footage_types(&self) -> Value { self.doc["footage_types"].clone() }
}
