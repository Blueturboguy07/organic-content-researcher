//! The research file: one zip with feed.json and small covers. Everything shown passes through here (APP2, 3, 4, 9, 10).
use serde_json::Value;
use std::collections::HashMap;
use std::io::{Cursor, Read};

pub const DAY: i64 = 86_400;
pub const MAX_DAYS: u32 = 21;
const MAX_ZIP: usize = 32_000_000;
const MAX_UNPACKED: u64 = 96_000_000;
const MAX_ENTRIES: usize = 3_000;
const MAX_EXAMPLES: usize = 6;

struct IndexedVideo {
    published_at: Option<i64>,
    platform: Option<String>,
    topic: Option<String>,
    value: Value,
}

impl IndexedVideo {
    fn from_value(value: Value) -> Self {
        let published_at = value["published_at"].as_i64();
        let platform = value["platform"].as_str().map(String::from);
        let topic = value["topic"].as_str().map(String::from);
        Self { published_at, platform, topic, value }
    }

    #[inline]
    fn is_recent(&self, now: i64, max_age: i64) -> bool {
        self.published_at
            .and_then(|at| now.checked_sub(at))
            .is_some_and(|age| (0..=max_age).contains(&age))
    }

    #[inline]
    fn on_platform(&self, platform: Option<&str>) -> bool {
        platform.is_none_or(|p| self.platform.as_deref() == Some(p))
    }
}

struct IndexedCard {
    base: Value,
    proven: bool,
    footage: Option<String>,
    examples: Vec<IndexedVideo>,
}

impl IndexedCard {
    fn from_value(mut value: Value, proven: bool) -> Option<Self> {
        let raw_examples = value.as_object_mut()?.remove("examples")?;
        let Value::Array(arr) = raw_examples else { return None };
        let footage = value["footage"].as_str().map(String::from);
        let examples = arr.into_iter().map(IndexedVideo::from_value).collect();
        value["proven"] = Value::Bool(proven);
        Some(Self { base: value, proven, footage, examples })
    }

    fn materialize(&self, now: i64, max_age: i64, platform: Option<&str>) -> Option<Value> {
        let mut fresh = Vec::with_capacity(MAX_EXAMPLES);
        for e in &self.examples {
            if e.is_recent(now, max_age) && e.on_platform(platform) {
                fresh.push(e.value.clone());
                if fresh.len() == MAX_EXAMPLES {
                    break;
                }
            }
        }
        if fresh.is_empty() {
            return None;
        }
        let mut card = self.base.clone();
        card["examples"] = Value::Array(fresh);
        Some(card)
    }
}

pub struct Feed {
    made_at: i64,
    formats: Vec<IndexedCard>,
    edits: Vec<IndexedCard>,
    videos: Vec<IndexedVideo>,
    footage_types: Value,
    thumbs: HashMap<String, Vec<u8>>,
}

/// APP10. A feed from the future (a wrong clock at the maker) would block every later one.
pub fn replaces(old_made_at: i64, new_made_at: i64, now: i64) -> bool {
    new_made_at > old_made_at && new_made_at <= now.saturating_add(DAY)
}

fn thumb_name(name: &str) -> bool {
    let Some(stem) = name.strip_prefix("thumbs/").and_then(|n| n.strip_suffix(".jpg")) else { return false };
    (1..=160).contains(&stem.len()) && !name.contains("..") && stem.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
}

impl Feed {
    pub fn open(bytes: &[u8]) -> Result<Feed, String> {
        let bad = |why: &str| format!("The research file is not usable: {why}.");
        if bytes.len() > MAX_ZIP { return Err(bad("it is too large")); }
        let mut zip = zip::ZipArchive::new(Cursor::new(bytes)).map_err(|_| bad("it is not a zip"))?;
        if zip.len() > MAX_ENTRIES { return Err(bad("it has too many files")); }
        let mut left = MAX_UNPACKED;
        let mut doc = None;
        let mut thumbs = HashMap::with_capacity(zip.len());
        let mut scratch = [0u8; 8192];

        for i in 0..zip.len() {
            let entry = zip.by_index(i).map_err(|_| bad("a file in it is broken"))?;
            let is_feed = entry.name() == "feed.json";
            let is_thumb = !is_feed && thumb_name(entry.name());
            if is_feed || is_thumb {
                let name = if is_thumb { Some(entry.name().to_string()) } else { None };
                let hint = (entry.size().min(left) as usize).min(1_048_576);
                let mut data = Vec::with_capacity(hint);
                // Count the bytes that really come out. The size written in the zip can lie.
                entry.take(left + 1).read_to_end(&mut data).map_err(|_| bad("a file in it is broken"))?;
                left = left.checked_sub(data.len() as u64).ok_or_else(|| bad("it unpacks to too much"))?;
                if is_feed {
                    doc = Some(serde_json::from_slice::<Value>(&data).map_err(|_| bad("feed.json is not JSON"))?);
                } else if let Some(n) = name {
                    thumbs.insert(n, data);
                }
            } else {
                // Unrelated entry: still count exact unpacked bytes against MAX_UNPACKED without retaining memory.
                let mut limited = entry.take(left + 1);
                let mut count: u64 = 0;
                loop {
                    let n = limited.read(&mut scratch).map_err(|_| bad("a file in it is broken"))?;
                    if n == 0 { break; }
                    count += n as u64;
                }
                left = left.checked_sub(count).ok_or_else(|| bad("it unpacks to too much"))?;
            }
        }

        let mut doc = doc.ok_or_else(|| bad("feed.json is missing"))?;
        if doc["schema"] != "app-feed/1" { return Err(bad("this app does not know its version")); }
        let made_at = doc["generated_at"].as_i64().filter(|t| *t > 0).ok_or_else(|| bad("it has no date"))?;

        let footage_types = doc.as_object_mut().and_then(|o| o.remove("footage_types")).unwrap_or(Value::Null);

        let mut formats: Vec<IndexedCard> = doc
            .as_object_mut()
            .and_then(|o| o.remove("formats"))
            .and_then(|v| match v { Value::Array(a) => Some(a), _ => None })
            .unwrap_or_default()
            .into_iter()
            .filter_map(|f| {
                let proven = f["evidence"]["status"] == "proven";
                IndexedCard::from_value(f, proven)
            })
            .collect();
        formats.sort_by_key(|c| !c.proven); // stable: feed order preserved within proven and non-proven

        let mut edits: Vec<IndexedCard> = doc
            .as_object_mut()
            .and_then(|o| o.remove("edits"))
            .and_then(|v| match v { Value::Array(a) => Some(a), _ => None })
            .unwrap_or_default()
            .into_iter()
            .filter_map(|e| {
                let proven = e["proven"] == true;
                IndexedCard::from_value(e, proven)
            })
            .collect();
        edits.sort_by_key(|c| !c.proven);

        let videos: Vec<IndexedVideo> = doc
            .as_object_mut()
            .and_then(|o| o.remove("videos"))
            .and_then(|v| match v { Value::Array(a) => Some(a), _ => None })
            .unwrap_or_default()
            .into_iter()
            .map(IndexedVideo::from_value)
            .collect();

        Ok(Feed { made_at, formats, edits, videos, footage_types, thumbs })
    }

    pub fn made_at(&self) -> i64 { self.made_at }

    pub fn thumb(&self, name: &str) -> Option<&[u8]> {
        if thumb_name(name) { self.thumbs.get(name).map(Vec::as_slice) } else { None }
    }

    pub fn formats(&self, now: i64, days: u32, platform: Option<&str>) -> Vec<Value> {
        let max_age = i64::from(days.min(MAX_DAYS)) * DAY;
        let mut out = Vec::with_capacity(self.formats.len());
        for f in &self.formats {
            if let Some(card) = f.materialize(now, max_age, platform) {
                out.push(card);
            }
        }
        out
    }

    pub fn edits(&self, now: i64, footage: &str) -> Vec<Value> {
        let max_age = i64::from(MAX_DAYS) * DAY;
        let mut out = Vec::new();
        for e in &self.edits {
            if e.footage.as_deref() == Some(footage) {
                if let Some(card) = e.materialize(now, max_age, None) {
                    out.push(card);
                }
            }
        }
        out
    }

    pub fn videos(&self, now: i64, days: u32, platform: Option<&str>, topic: Option<&str>) -> Vec<Value> {
        let max_age = i64::from(days.min(MAX_DAYS)) * DAY;
        let mut out = Vec::with_capacity(self.videos.len());
        for v in &self.videos {
            if v.is_recent(now, max_age)
                && v.on_platform(platform)
                && topic.is_none_or(|t| v.topic.as_deref() == Some(t))
            {
                out.push(v.value.clone());
            }
        }
        out
    }

    pub fn footage_types(&self) -> Value { self.footage_types.clone() }
}
