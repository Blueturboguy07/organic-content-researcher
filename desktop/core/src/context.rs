//! Business context from website URLs and Instagram/TikTok/YouTube handles (APP11, APP12).
use crate::clean_brief;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::net::Ipv4Addr;

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiscoveredSocials {
    pub instagram: Option<String>,
    pub tiktok: Option<String>,
    pub youtube: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct SiteContext {
    pub url: String,
    pub title: String,
    pub description: String,
    pub headings: Vec<String>,
    pub excerpt: String,
    pub discovered: DiscoveredSocials,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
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

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct BusinessProfile {
    pub website: Option<String>,
    pub instagram: Option<String>,
    pub tiktok: Option<String>,
    pub youtube: Option<String>,
    pub site: Option<SiteContext>,
    pub socials: Vec<SocialContext>,
    pub updated_at: i64,
}

const RESERVED_PATHS: &[&str] = &[
    "p", "reel", "reels", "explore", "share", "sharer", "watch", "intent",
    "channel", "accounts", "about", "privacy", "terms", "shorts", "embed",
    "login", "signup", "static", "assets", "cdn", "c", "user", "feed",
];

fn tidy(text: &str) -> String {
    let kept: String = text.chars().filter(|c| c.is_whitespace() || !c.is_control()).collect();
    kept.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn cap_chars(text: &str, max: usize) -> String {
    tidy(text).chars().take(max).collect::<String>().trim_end().to_string()
}

fn is_forbidden_host(host: &str) -> bool {
    if host.is_empty() || !host.contains('.') || host.starts_with('.') || host.ends_with('.') || host.contains("..") {
        return true;
    }
    if host == "localhost"
        || host.ends_with(".localhost")
        || host.ends_with(".local")
        || host.ends_with(".internal")
        || host.ends_with(".home.arpa")
    {
        return true;
    }
    if let Ok(ip) = host.parse::<Ipv4Addr>() {
        let [a, b, _, _] = ip.octets();
        return a == 0
            || ip.is_loopback()
            || ip.is_private()
            || ip.is_link_local()
            || ip.is_unspecified()
            || ip.is_broadcast()
            || ip.is_multicast()
            || (a == 100 && (64..=127).contains(&b));
    }
    false
}

/// APP11. SSRF-safe website URL normalizer.
pub fn normalize_website(raw: &str) -> Result<Option<String>, String> {
    let s = raw.trim();
    if s.is_empty() {
        return Ok(None);
    }
    if s.chars().any(|c| c.is_whitespace() || c.is_control() || c == '\\') {
        return Err("Enter a valid website address without spaces.".into());
    }
    let (scheme, after) = if s.len() >= 8 && s.is_char_boundary(8) && s[..8].eq_ignore_ascii_case("https://") {
        ("https://", &s[8..])
    } else if s.len() >= 7 && s.is_char_boundary(7) && s[..7].eq_ignore_ascii_case("http://") {
        ("http://", &s[7..])
    } else if s.contains("://") {
        return Err("Website must start with http:// or https://.".into());
    } else {
        // Reject scheme-like prefixes such as javascript:, file:, data:, mailto:
        let first_seg = s.split(['/', '?', '#']).next().unwrap_or("");
        if first_seg.contains(':') {
            return Err("Website must be a standard web address without a port or custom scheme.".into());
        }
        ("https://", s)
    };

    let split_at = after.find(['/', '?', '#']).unwrap_or(after.len());
    let authority = &after[..split_at];
    let rest = &after[split_at..];
    if authority.is_empty() || authority.contains('@') || authority.contains(':') || authority.contains('[') || authority.contains(']') {
        return Err("Website address cannot include a login, port, or IPv6 literal.".into());
    }
    let host = authority.to_ascii_lowercase();
    let valid_labels = host.split('.').all(|l| {
        !l.is_empty()
            && !l.starts_with('-')
            && !l.ends_with('-')
            && l.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
    });
    if !valid_labels || is_forbidden_host(&host) {
        return Err("Enter a public website address like example.com.".into());
    }
    Ok(Some(format!("{scheme}{host}{rest}")))
}

fn valid_handle_str(h: &str) -> bool {
    (1..=60).contains(&h.len())
        && !h.contains("..")
        && h.bytes().all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}

fn host_matches_platform(host: &str, platform: &str) -> bool {
    let base = match platform {
        "instagram" => "instagram.com",
        "tiktok" => "tiktok.com",
        "youtube" => "youtube.com",
        _ => return false,
    };
    host == base || host.strip_suffix(base).is_some_and(|p| p.ends_with('.'))
}

/// APP11. Social handle or profile URL normalizer for instagram, tiktok, youtube.
pub fn normalize_handle(platform: &str, raw: &str) -> Result<Option<String>, String> {
    if !matches!(platform, "instagram" | "tiktok" | "youtube") {
        return Err("Unknown social platform.".into());
    }
    let s = raw.trim();
    if s.is_empty() {
        return Ok(None);
    }
    if s.chars().any(|c| c.is_whitespace() || c.is_control() || c == '\\') {
        return Err(format!("Enter a valid {platform} handle without spaces."));
    }

    let lower = s.to_ascii_lowercase();
    let looks_like_url = lower.starts_with("https://")
        || lower.starts_with("http://")
        || lower.contains("://")
        || lower.starts_with("www.")
        || lower.contains(".com/")
        || lower.contains(".be/");

    let candidate = if looks_like_url {
        let after_scheme = if lower.starts_with("https://") {
            &s[8..]
        } else if lower.starts_with("http://") {
            &s[7..]
        } else if s.contains("://") {
            return Err(format!("Enter a valid {platform} URL or @handle."));
        } else {
            s
        };
        let slash = after_scheme.find('/').ok_or_else(|| format!("Include the {platform} handle in the URL."))?;
        let authority = &after_scheme[..slash];
        if authority.contains('@') || authority.contains(':') {
            return Err(format!("Enter a standard {platform} profile link."));
        }
        let host = authority.to_ascii_lowercase();
        if !host_matches_platform(&host, platform) {
            return Err(format!("That link is not a {platform} profile."));
        }
        let path = after_scheme[slash + 1..].split(['?', '#']).next().unwrap_or("");
        let first = path.split('/').find(|seg| !seg.is_empty()).unwrap_or("");
        let stripped = first.strip_prefix('@').unwrap_or(first);
        if RESERVED_PATHS.contains(&stripped.to_ascii_lowercase().as_str()) {
            return Err(format!("Link directly to a {platform} profile, not a post or system page."));
        }
        stripped
    } else {
        let no_query = s.split(['?', '#']).next().unwrap_or("");
        let no_slash = no_query.trim_end_matches('/');
        if no_slash.contains('/') {
            return Err(format!("Enter a {platform} handle like @yourbrand."));
        }
        no_slash.strip_prefix('@').unwrap_or(no_slash)
    };

    if !valid_handle_str(candidate) {
        return Err(format!("That does not look like a valid {platform} handle."));
    }
    Ok(Some(candidate.to_string()))
}

fn decode_entities(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(amp) = rest.find('&') {
        out.push_str(&rest[..amp]);
        rest = &rest[amp + 1..];
        let Some(semi) = rest.find(';') else {
            out.push('&');
            break;
        };
        if semi > 12 {
            out.push('&');
            continue;
        }
        let code = &rest[..semi];
        let decoded = match code {
            "amp" => Some('&'),
            "lt" => Some('<'),
            "gt" => Some('>'),
            "quot" => Some('"'),
            "apos" | "#39" | "#039" => Some('\''),
            "nbsp" => Some(' '),
            "bull" | "#8226" => Some('\u{2022}'),
            "mdash" | "#8212" => Some('-'),
            "ndash" | "#8211" => Some('-'),
            _ if code.starts_with("#x") || code.starts_with("#X") => {
                u32::from_str_radix(&code[2..], 16).ok().and_then(char::from_u32)
            }
            _ if code.starts_with('#') => code[1..].parse::<u32>().ok().and_then(char::from_u32),
            _ => None,
        };
        if let Some(ch) = decoded {
            out.push(ch);
            rest = &rest[semi + 1..];
        } else {
            out.push('&');
        }
    }
    out.push_str(rest);
    out
}

/// ASCII case-insensitive substring search returning byte offsets into `haystack`.
/// Works safely on arbitrary UTF-8 because ASCII bytes never appear inside multi-byte sequences.
fn find_ascii_ci(haystack: &str, needle_lower: &str, from: usize) -> Option<usize> {
    let hb = haystack.as_bytes();
    let nb = needle_lower.as_bytes();
    if nb.is_empty() || from > hb.len() || nb.len() > hb.len() - from {
        return None;
    }
    for i in from..=(hb.len() - nb.len()) {
        if hb[i..i + nb.len()].iter().zip(nb.iter()).all(|(a, b)| a.to_ascii_lowercase() == *b) {
            return Some(i);
        }
    }
    None
}

fn strip_block_tags(html: &str) -> String {
    // Remove HTML comments and script/style/noscript/svg blocks.
    let mut s = String::with_capacity(html.len());
    let mut pos = 0;
    while pos < html.len() {
        let Some(lt) = html[pos..].find('<').map(|o| pos + o) else {
            s.push_str(&html[pos..]);
            break;
        };
        s.push_str(&html[pos..lt]);
        if html[lt..].starts_with("<!--") {
            pos = html[lt + 4..].find("-->").map_or(html.len(), |o| lt + 4 + o + 3);
            continue;
        }
        let mut matched_block = None;
        for tag in ["script", "style", "noscript", "svg"] {
            let prefix_len = 1 + tag.len();
            if lt + prefix_len <= html.len()
                && html.as_bytes()[lt + 1..lt + prefix_len]
                    .iter()
                    .zip(tag.as_bytes())
                    .all(|(a, b)| a.to_ascii_lowercase() == *b)
            {
                let next = html.as_bytes().get(lt + prefix_len).copied();
                if matches!(next, Some(b'>' | b' ' | b'\t' | b'\n' | b'\r' | b'/')) {
                    matched_block = Some(tag);
                    break;
                }
            }
        }
        if let Some(tag) = matched_block {
            let close = format!("</{tag}");
            if let Some(close_at) = find_ascii_ci(html, &close, lt + 1) {
                pos = html[close_at..].find('>').map_or(html.len(), |o| close_at + o + 1);
            } else {
                pos = html.len();
            }
            s.push(' ');
            continue;
        }
        // Regular tag: skip to '>'
        pos = html[lt..].find('>').map_or(html.len(), |o| lt + o + 1);
        s.push(' ');
    }
    s
}

fn extract_tag_contents(html: &str, tag: &str, max_items: usize) -> Vec<String> {
    let mut results = Vec::new();
    let open = format!("<{tag}");
    let close = format!("</{tag}");
    let mut pos = 0;
    while results.len() < max_items {
        let Some(start) = find_ascii_ci(html, &open, pos) else { break };
        let after_name = start + open.len();
        let next = html.as_bytes().get(after_name).copied();
        if !matches!(next, Some(b'>' | b' ' | b'\t' | b'\n' | b'\r')) {
            pos = after_name;
            continue;
        }
        let Some(gt) = html[after_name..].find('>').map(|o| after_name + o) else { break };
        let Some(end) = find_ascii_ci(html, &close, gt + 1) else { break };
        results.push(html[gt + 1..end].to_string());
        pos = end + close.len();
    }
    results
}

fn parse_attr(tag: &str, attr_lower: &str) -> Option<String> {
    let mut pos = 0;
    while let Some(idx) = find_ascii_ci(tag, attr_lower, pos) {
        let before_ok = idx == 0 || !tag.as_bytes()[idx - 1].is_ascii_alphanumeric();
        let after = idx + attr_lower.len();
        if !before_ok {
            pos = after;
            continue;
        }
        let rest = tag[after..].trim_start();
        if let Some(after_eq) = rest.strip_prefix('=') {
            let val = after_eq.trim_start();
            if let Some(q) = val.as_bytes().first().copied().filter(|b| *b == b'"' || *b == b'\'') {
                let inner = &val[1..];
                if let Some(end) = inner.find(q as char) {
                    return Some(inner[..end].to_string());
                }
            } else {
                let end = val.find(|c: char| c.is_whitespace() || c == '>' || c == '/').unwrap_or(val.len());
                if end > 0 {
                    return Some(val[..end].to_string());
                }
            }
        }
        pos = after;
    }
    None
}

fn extract_meta(html: &str, key_attr: &str, key_value: &str) -> Option<String> {
    let mut pos = 0;
    while let Some(start) = find_ascii_ci(html, "<meta", pos) {
        let Some(end) = html[start..].find('>').map(|o| start + o + 1) else { break };
        let tag = &html[start..end];
        if let Some(v) = parse_attr(tag, key_attr) {
            if v.eq_ignore_ascii_case(key_value) {
                if let Some(content) = parse_attr(tag, "content") {
                    let clean = tidy(&decode_entities(&content));
                    if !clean.is_empty() {
                        return Some(clean);
                    }
                }
            }
        }
        pos = end;
    }
    None
}

fn discover_social_in_html(html: &str, platform: &str, domain: &str) -> Option<String> {
    let mut pos = 0;
    while let Some(idx) = find_ascii_ci(html, domain, pos) {
        pos = idx + domain.len();
        let tail = &html[pos..];
        if !tail.starts_with('/') {
            continue;
        }
        let seg_raw = &tail[1..];
        let end = seg_raw
            .find(|c: char| c.is_whitespace() || matches!(c, '"' | '\'' | '<' | '>' | '?' | '#' | ')' | ']' | ',' | ';'))
            .unwrap_or(seg_raw.len());
        let path = &seg_raw[..end];
        let first = path.split('/').next().unwrap_or("");
        if first.is_empty() {
            continue;
        }
        // For YouTube and TikTok inside arbitrary website HTML, require `@handle` to avoid random links.
        if matches!(platform, "tiktok" | "youtube") && !first.starts_with('@') {
            continue;
        }
        let url_candidate = format!("https://{domain}/{first}");
        if let Ok(Some(handle)) = normalize_handle(platform, &url_candidate) {
            return Some(handle);
        }
    }
    None
}

/// APP12. Panic-free website HTML context extractor.
pub fn extract_website_context(url: &str, html: &str) -> SiteContext {
    let title_raw = extract_tag_contents(html, "title", 1)
        .into_iter()
        .next()
        .or_else(|| extract_meta(html, "property", "og:title"))
        .unwrap_or_default();
    let title = cap_chars(&decode_entities(&strip_block_tags(&title_raw)), 160);

    let desc_raw = extract_meta(html, "name", "description")
        .or_else(|| extract_meta(html, "property", "og:description"))
        .unwrap_or_default();
    let description = cap_chars(&desc_raw, 400);

    let mut headings = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for tag in ["h1", "h2"] {
        for raw in extract_tag_contents(html, tag, 16) {
            if headings.len() >= 8 {
                break;
            }
            let clean = cap_chars(&decode_entities(&strip_block_tags(&raw)), 140);
            if !clean.is_empty() && seen.insert(clean.to_ascii_lowercase()) {
                headings.push(clean);
            }
        }
    }

    let discovered = DiscoveredSocials {
        instagram: discover_social_in_html(html, "instagram", "instagram.com"),
        tiktok: discover_social_in_html(html, "tiktok", "tiktok.com"),
        youtube: discover_social_in_html(html, "youtube", "youtube.com"),
    };

    let body_text = decode_entities(&strip_block_tags(html));
    let excerpt = cap_chars(&body_text, 1_800);

    SiteContext {
        url: cap_chars(url, 300),
        title,
        description,
        headings,
        excerpt,
        discovered,
    }
}

fn fmt_count(n: i64) -> String {
    if n >= 1_000_000 {
        format!("{:.1}M", n as f64 / 1_000_000.0)
    } else if n >= 1_000 {
        format!("{:.1}K", n as f64 / 1_000.0)
    } else {
        n.to_string()
    }
}

fn extract_youtube_channel_id(html: &str) -> Option<String> {
    for marker in ["channel_id=", "\"browseId\":\"", "\"externalId\":\""] {
        let mut pos = 0;
        while let Some(idx) = html[pos..].find(marker).map(|o| pos + o + marker.len()) {
            let tail = &html[idx..];
            if tail.starts_with("UC") {
                let len = tail.bytes().take_while(|b| b.is_ascii_alphanumeric() || *b == b'_' || *b == b'-').count();
                if (20..=28).contains(&len) {
                    return Some(tail[..len].to_string());
                }
            }
            pos = idx;
        }
    }
    None
}

fn extract_script_by_id<'a>(html: &'a str, id: &str) -> Option<&'a str> {
    let needle = format!("id=\"{id}\"");
    let start = html.find(&needle)?;
    let gt = html[start..].find('>')? + start;
    let end = find_ascii_ci(html, "</script", gt + 1)?;
    Some(&html[gt + 1..end])
}

/// APP12. Panic-free social profile context extractor for instagram, tiktok, youtube.
pub fn extract_social_context(platform: &str, handle: &str, html: &str, feed_xml: Option<&str>) -> SocialContext {
    let clean_handle = handle.trim().trim_start_matches('@').to_string();
    let url = match platform {
        "instagram" => format!("https://www.instagram.com/{clean_handle}/"),
        "tiktok" => format!("https://www.tiktok.com/@{clean_handle}"),
        "youtube" => format!("https://www.youtube.com/@{clean_handle}"),
        _ => String::new(),
    };

    let mut ctx = SocialContext {
        platform: platform.to_string(),
        handle: clean_handle,
        url,
        ..Default::default()
    };

    let og_title = extract_meta(html, "property", "og:title").unwrap_or_default();
    let og_desc = extract_meta(html, "property", "og:description").unwrap_or_default();
    let meta_desc = extract_meta(html, "name", "description").unwrap_or_default();

    match platform {
        "instagram" => {
            if !og_title.is_empty() {
                let name = og_title
                    .split(" (@")
                    .next()
                    .unwrap_or(&og_title)
                    .split(" \u{2022} ")
                    .next()
                    .unwrap_or(&og_title);
                ctx.display_name = cap_chars(name, 120);
            }
            let desc = if !meta_desc.is_empty() { &meta_desc } else { &og_desc };
            if let Some((left, right)) = desc.split_once(" - ") {
                if left.contains("Follower") || left.contains("Post") {
                    ctx.stats = cap_chars(left, 160);
                }
                if let Some((_, quoted)) = right.split_once("on Instagram:") {
                    let bio = quoted.trim().trim_matches('"');
                    ctx.bio = cap_chars(bio, 400);
                } else if !right.starts_with("See Instagram photos") {
                    ctx.bio = cap_chars(right, 400);
                }
            } else if !desc.is_empty() {
                ctx.bio = cap_chars(desc, 400);
            }
        }
        "tiktok" => {
            if let Some(raw_json) = extract_script_by_id(html, "__UNIVERSAL_DATA_FOR_REHYDRATION__") {
                if let Ok(v) = serde_json::from_str::<Value>(raw_json) {
                    let info = &v["__DEFAULT_SCOPE__"]["webapp.user-detail"]["userInfo"];
                    if let Some(nick) = info["user"]["nickname"].as_str() {
                        ctx.display_name = cap_chars(nick, 120);
                    }
                    if let Some(sig) = info["user"]["signature"].as_str() {
                        ctx.bio = cap_chars(sig, 400);
                    }
                    let mut parts = Vec::new();
                    if let Some(n) = info["stats"]["followerCount"].as_i64() {
                        parts.push(format!("{} Followers", fmt_count(n)));
                    }
                    if let Some(n) = info["stats"]["heartCount"].as_i64().or_else(|| info["stats"]["heart"].as_i64()) {
                        parts.push(format!("{} Likes", fmt_count(n)));
                    }
                    if let Some(n) = info["stats"]["videoCount"].as_i64() {
                        parts.push(format!("{n} Videos"));
                    }
                    if !parts.is_empty() {
                        ctx.stats = cap_chars(&parts.join(", "), 160);
                    }
                }
            }
            if ctx.display_name.is_empty() && !og_title.is_empty() {
                ctx.display_name = cap_chars(&og_title, 120);
            }
            if ctx.bio.is_empty() {
                let d = if !meta_desc.is_empty() { &meta_desc } else { &og_desc };
                ctx.bio = cap_chars(d, 400);
            }
        }
        "youtube" => {
            let title_fallback = extract_tag_contents(html, "title", 1).into_iter().next().unwrap_or_default();
            let raw_name = if !og_title.is_empty() { og_title } else { decode_entities(&strip_block_tags(&title_fallback)) };
            let name = raw_name.strip_suffix(" - YouTube").unwrap_or(&raw_name);
            ctx.display_name = cap_chars(name, 120);
            let bio = if !og_desc.is_empty() { &og_desc } else { &meta_desc };
            ctx.bio = cap_chars(bio, 400);
            ctx.channel_id = extract_youtube_channel_id(html);
            if let Some(xml) = feed_xml {
                let mut seen = std::collections::HashSet::new();
                for entry in extract_tag_contents(xml, "entry", 12) {
                    if ctx.recent_posts.len() >= 8 {
                        break;
                    }
                    if let Some(t) = extract_tag_contents(&entry, "title", 1).into_iter().next() {
                        let clean = cap_chars(&decode_entities(&strip_block_tags(&t)), 180);
                        if !clean.is_empty() && seen.insert(clean.to_ascii_lowercase()) {
                            ctx.recent_posts.push(clean);
                        }
                    }
                }
            }
        }
        _ => {
            if !og_title.is_empty() {
                ctx.display_name = cap_chars(&og_title, 120);
            }
            let d = if !meta_desc.is_empty() { &meta_desc } else { &og_desc };
            ctx.bio = cap_chars(d, 400);
        }
    }

    ctx
}

fn has_site_info(site: &SiteContext) -> bool {
    !site.title.trim().is_empty()
        || !site.description.trim().is_empty()
        || !site.headings.is_empty()
        || !site.excerpt.trim().is_empty()
}

fn has_social_info(s: &SocialContext) -> bool {
    !s.display_name.trim().is_empty()
        || !s.stats.trim().is_empty()
        || !s.bio.trim().is_empty()
        || !s.recent_posts.is_empty()
}

/// APP12. Combine saved website/social context and user chat brief for idea generation (max 4,000 chars).
pub fn compose_business_context(profile: &BusinessProfile, brief: &str) -> Result<String, String> {
    let site_present = profile.site.as_ref().is_some_and(has_site_info);
    let socials_present = profile.socials.iter().any(has_social_info);

    if !site_present && !socials_present {
        return clean_brief(brief);
    }

    let user_note = tidy(brief);
    if user_note.chars().count() > 2_000 {
        return Err("Keep it under 2,000 characters.".into());
    }

    let mut sections: Vec<String> = Vec::new();
    if let Some(site) = profile.site.as_ref().filter(|s| has_site_info(s)) {
        let mut parts = Vec::new();
        if !site.title.trim().is_empty() {
            parts.push(format!("Title: {}", tidy(&site.title)));
        }
        if !site.description.trim().is_empty() {
            parts.push(format!("Summary: {}", tidy(&site.description)));
        }
        if !site.headings.is_empty() {
            let hs: Vec<String> = site.headings.iter().take(8).map(|h| tidy(h)).filter(|h| !h.is_empty()).collect();
            if !hs.is_empty() {
                parts.push(format!("Headings: {}", hs.join(" | ")));
            }
        }
        if !site.excerpt.trim().is_empty() {
            parts.push(format!("Page copy: {}", cap_chars(&site.excerpt, 1_400)));
        }
        let header = if site.url.trim().is_empty() {
            "Website".to_string()
        } else {
            format!("Website ({})", tidy(&site.url))
        };
        sections.push(format!("{header}: {}", parts.join(". ")));
    }

    for s in profile.socials.iter().filter(|s| has_social_info(s)) {
        let mut parts = Vec::new();
        if !s.display_name.trim().is_empty() {
            parts.push(tidy(&s.display_name));
        }
        if !s.stats.trim().is_empty() {
            parts.push(tidy(&s.stats));
        }
        if !s.bio.trim().is_empty() {
            parts.push(format!("Bio: {}", tidy(&s.bio)));
        }
        if !s.recent_posts.is_empty() {
            let posts: Vec<String> = s.recent_posts.iter().take(8).map(|p| cap_chars(p, 180)).filter(|p| !p.is_empty()).collect();
            if !posts.is_empty() {
                parts.push(format!("Existing content: {}", posts.join(" | ")));
            }
        }
        let label = match s.platform.as_str() {
            "instagram" => "Instagram",
            "tiktok" => "TikTok",
            "youtube" => "YouTube",
            other => other,
        };
        sections.push(format!("{label} (@{}): {}", tidy(&s.handle), parts.join(". ")));
    }

    let request_block = if user_note.is_empty() {
        String::new()
    } else {
        format!("User note: {user_note}")
    };

    const LIMIT: usize = 4_000;
    let body = sections.join("\n");
    if request_block.is_empty() {
        return Ok(body.chars().take(LIMIT).collect::<String>().trim_end().to_string());
    }
    let sep = "\n";
    let reserve = request_block.chars().count() + sep.len();
    let max_body = LIMIT.saturating_sub(reserve);
    let trimmed_body: String = body.chars().take(max_body).collect::<String>().trim_end().to_string();
    Ok(format!("{trimmed_body}{sep}{request_block}"))
}
