//! The rules of the Organic Research app. RULES.md has them in words, each with an id.
mod access;
mod context;
mod feed;
mod ideas;

pub use access::{link_allowed, may_use_publik, Gate, May};
pub use context::{
    compose_business_context, extract_social_context, extract_website_context, looks_like_empty_spa,
    normalize_handle, normalize_website, BusinessProfile, DiscoveredSocials, SiteContext,
    SocialContext,
};
pub use feed::{replaces, Feed, DAY, MAX_DAYS};
pub use ideas::{clean_brief, ideas_prompt, parse_ideas, Idea};
