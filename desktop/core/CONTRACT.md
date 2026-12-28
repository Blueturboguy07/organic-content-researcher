# Public contract of `organic-core` (crate name in code: organic_core)

```rust
pub struct Gate;                    // Gate::new(), Default
impl Gate { pub fn new() -> Gate; pub fn open(&self); pub fn close(&self); pub fn check(&self) -> Result<(), String>; }

pub struct Feed;
impl Feed {
    pub fn open(zip: &[u8]) -> Result<Feed, String>;
    pub fn made_at(&self) -> i64;                                                   // generated_at
    pub fn formats(&self, now: i64, days: u32, platform: Option<&str>) -> Vec<serde_json::Value>;
    pub fn edits(&self, now: i64, footage: &str) -> Vec<serde_json::Value>;          // days = 21
    pub fn videos(&self, now: i64, days: u32, platform: Option<&str>, topic: Option<&str>) -> Vec<serde_json::Value>;
    pub fn thumb(&self, name: &str) -> Option<&[u8]>;
}
pub fn replaces(old_made_at: i64, new_made_at: i64, now: i64) -> bool;

#[derive(Debug, Clone, Copy, PartialEq, Eq)] pub enum May { Yes, Fellowship, Unknown }
pub fn may_use_publik(wallet: &serde_json::Value) -> May;

pub fn clean_brief(text: &str) -> Result<String, String>;
#[derive(Debug, Clone, PartialEq, serde::Serialize)]
pub struct Idea { pub format_id: String, pub title: String, pub hook: String, pub shots: Vec<String> }
pub fn ideas_prompt(brief: &str, formats: &[serde_json::Value]) -> String;            // names every format_id given
pub fn parse_ideas(reply: &str, formats: &[serde_json::Value]) -> Result<Vec<Idea>, String>;

pub fn link_allowed(url: &str) -> bool;

#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct DiscoveredSocials {
    pub instagram: Option<String>,
    pub tiktok: Option<String>,
    pub youtube: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct SiteContext {
    pub url: String,
    pub title: String,
    pub description: String,
    pub headings: Vec<String>,
    pub excerpt: String,
    pub discovered: DiscoveredSocials,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct SocialContext {
    pub platform: String,
    pub handle: String,
    pub url: String,
    pub display_name: String,
    pub stats: String,
    pub bio: String,
    pub recent_posts: Vec<String>,
    pub channel_id: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct BusinessProfile {
    pub website: Option<String>,
    pub instagram: Option<String>,
    pub tiktok: Option<String>,
    pub youtube: Option<String>,
    pub site: Option<SiteContext>,
    pub socials: Vec<SocialContext>,
    pub updated_at: i64,
}

pub fn normalize_website(raw: &str) -> Result<Option<String>, String>;
pub fn normalize_handle(platform: &str, raw: &str) -> Result<Option<String>, String>;
pub fn extract_website_context(url: &str, html: &str) -> SiteContext;
pub fn extract_social_context(platform: &str, handle: &str, html: &str, feed_xml: Option<&str>) -> SocialContext;
pub fn compose_business_context(profile: &BusinessProfile, brief: &str) -> Result<String, String>;
```

`feed.json` in the zip:

```json
{"schema": "app-feed/1", "generated_at": 1798207297,
 "formats": [{"format_id": "fmt_1", "format_label": "...", "evidence": {"status": "proven", "checked": 20, "hits": 12, "creators": 6},
              "blueprint": {"hook_template": "...", "visual_structure": "...", "beats": ["..."], "payoff": "..."},
              "examples": [VIDEO, ...]}],
 "footage_types": [{"key": "talking_head_selfie", "label": "...", "hint": "..."}],
 "edits": [{"style_id": "edit_1", "footage": "talking_head_selfie", "label": "...", "proven": true,
            "mechanics": [{"key": "hook", "label": "...", "step": "..."}], "examples": [VIDEO, ...]}],
 "videos": [VIDEO, ...]}
```

VIDEO: `{"id", "platform": "instagram"|"tiktok"|"youtube", "url", "author", "title", "thumb": "thumbs/x.jpg" or null, "published_at": whole seconds, "views", "topic"}`.

Lists return the same objects as the feed, with `proven` set to a boolean on formats and edits, and with `examples` cut by APP2 and APP4.
`videos` keeps the order of the feed. `topic` and `platform` are exact matches; None means all.
AI reply that parse_ideas reads: `{"ideas": [{"format_id": "...", "title": "...", "hook": "...", "shots": ["..."]}]}`.
The rules are in `desktop/RULES.md`.
