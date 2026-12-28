//! Business context from website URLs and Instagram/TikTok/YouTube handles (APP11, APP12).
use crate::clean_brief;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;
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
    "embed.js", "stories", "tv", "playlist", "results", "t", "tag", "discover",
    "music", "live", "v", "login", "signup", "static", "assets", "cdn",
    "c", "user", "feed",
];

fn tidy(text: &str) -> String {
    let mut out = String::with_capacity(text.len().min(4096));
    let mut prev_space = true;
    for c in text.chars() {
        if c.is_whitespace() {
            if !prev_space {
                out.push(' ');
                prev_space = true;
            }
        } else if !c.is_control() {
            out.push(c);
            prev_space = false;
        }
    }
    if out.ends_with(' ') {
        out.pop();
    }
    out
}

fn cap_chars(text: &str, max: usize) -> String {
    if max == 0 {
        return String::new();
    }
    let mut out = String::with_capacity(text.len().min(max * 2));
    let mut count = 0;
    let mut prev_space = true;
    for c in text.chars() {
        if c.is_whitespace() {
            if !prev_space {
                if count + 1 >= max {
                    break;
                }
                out.push(' ');
                count += 1;
                prev_space = true;
            }
        } else if !c.is_control() {
            if count >= max {
                break;
            }
            out.push(c);
            count += 1;
            prev_space = false;
        }
    }
    while out.ends_with(' ') {
        out.pop();
    }
    out
}

fn is_numeric_ipv4_label(label: &str) -> bool {
    if let Some(hex) = label.strip_prefix("0x").or_else(|| label.strip_prefix("0X")) {
        !hex.is_empty() && hex.bytes().all(|b| b.is_ascii_hexdigit())
    } else {
        !label.is_empty() && label.bytes().all(|b| b.is_ascii_digit())
    }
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
    // Reject shorthand/octal/hex numeric IPv4 encodings (e.g. 127.1, 10.1, 0x7f.0.0.1, 0177.0.0.1).
    let labels: Vec<&str> = host.split('.').collect();
    if labels.iter().all(|l| is_numeric_ipv4_label(l)) {
        if labels.len() != 4 || labels.iter().any(|l| (l.len() > 1 && l.starts_with('0')) || l.starts_with("0x") || l.starts_with("0X")) {
            return true;
        }
        let Ok(ip) = host.parse::<Ipv4Addr>() else { return true };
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
    let first_delim = s.find(['/', '?', '#']).unwrap_or(s.len());
    let has_scheme_prefix = s[..first_delim].contains(':');
    let (scheme, after) = if s.len() >= 8 && s.is_char_boundary(8) && s[..8].eq_ignore_ascii_case("https://") {
        ("https://", &s[8..])
    } else if s.len() >= 7 && s.is_char_boundary(7) && s[..7].eq_ignore_ascii_case("http://") {
        ("http://", &s[7..])
    } else if has_scheme_prefix {
        return Err("Website must start with http:// or https:// without a custom port or scheme.".into());
    } else {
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
        && !h.starts_with('.')
        && !h.ends_with('.')
        && h.bytes().all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}

fn is_profile_host(host: &str, platform: &str) -> bool {
    match platform {
        "instagram" => matches!(host, "instagram.com" | "www.instagram.com" | "m.instagram.com"),
        "tiktok" => matches!(host, "tiktok.com" | "www.tiktok.com" | "m.tiktok.com"),
        "youtube" => matches!(host, "youtube.com" | "www.youtube.com" | "m.youtube.com"),
        _ => false,
    }
}

fn is_reserved_segment(seg: &str) -> bool {
    let lower = seg.to_ascii_lowercase();
    RESERVED_PATHS.contains(&lower.as_str())
        || lower.ends_with(".js")
        || lower.ends_with(".css")
        || lower.ends_with(".png")
        || lower.ends_with(".jpg")
        || lower.ends_with(".jpeg")
        || lower.ends_with(".svg")
        || lower.ends_with(".ico")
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
    if is_profile_host(lower.trim_end_matches('/'), platform)
        || matches!(lower.trim_end_matches('/'), "vm.tiktok.com" | "vt.tiktok.com" | "youtu.be")
    {
        return Err(format!("Include your {platform} handle after the site address."));
    }

    let first_delim = s.find(['/', '?', '#']).unwrap_or(s.len());
    let looks_like_url = lower.starts_with("https://")
        || lower.starts_with("http://")
        || s[..first_delim].contains(':')
        || lower.starts_with("www.")
        || lower.contains(".com/")
        || lower.contains(".be/");

    let candidate = if looks_like_url {
        let after_scheme = if lower.starts_with("https://") {
            &s[8..]
        } else if lower.starts_with("http://") {
            &s[7..]
        } else if s[..first_delim].contains(':') {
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
        if !is_profile_host(&host, platform) {
            return Err(format!("That link is not a {platform} profile."));
        }
        let path = after_scheme[slash + 1..].split(['?', '#']).next().unwrap_or("");
        let first = path.split('/').find(|seg| !seg.is_empty()).unwrap_or("");
        let stripped = first.strip_prefix('@').unwrap_or(first);
        if is_reserved_segment(stripped) {
            return Err(format!("Link directly to a {platform} profile, not a post or system page."));
        }
        stripped
    } else {
        let no_query = s.split(['?', '#']).next().unwrap_or("");
        let no_slash = no_query.trim_end_matches('/');
        if no_slash.contains('/') {
            return Err(format!("Enter a {platform} handle like @yourbrand."));
        }
        let stripped = no_slash.strip_prefix('@').unwrap_or(no_slash);
        if is_reserved_segment(stripped) {
            return Err(format!("Enter your {platform} profile handle."));
        }
        stripped
    };

    if !valid_handle_str(candidate) {
        return Err(format!("That does not look like a valid {platform} handle."));
    }
    Ok(Some(candidate.to_string()))
}

fn decode_entity_code(code: &str) -> Option<char> {
    match code {
        "amp" => Some('&'),
        "lt" => Some('<'),
        "gt" => Some('>'),
        "quot" => Some('"'),
        "apos" | "#39" | "#039" => Some('\''),
        "nbsp" => Some(' '),
        "bull" | "#8226" => Some('\u{2022}'),
        "mdash" | "#8212" | "ndash" | "#8211" => Some('-'),
        "rsquo" => Some('\u{2019}'),
        "lsquo" => Some('\u{2018}'),
        "rdquo" => Some('\u{201D}'),
        "ldquo" => Some('\u{201C}'),
        "hellip" => Some('\u{2026}'),
        "middot" => Some('\u{00B7}'),
        "copy" => Some('\u{00A9}'),
        "reg" => Some('\u{00AE}'),
        "trade" => Some('\u{2122}'),
        "eacute" => Some('\u{00E9}'),
        "Eacute" => Some('\u{00C9}'),
        "egrave" => Some('\u{00E8}'),
        "aacute" => Some('\u{00E1}'),
        "agrave" => Some('\u{00E0}'),
        "iacute" => Some('\u{00ED}'),
        "oacute" => Some('\u{00F3}'),
        "uacute" => Some('\u{00FA}'),
        "ntilde" => Some('\u{00F1}'),
        "uuml" => Some('\u{00FC}'),
        "ouml" => Some('\u{00F6}'),
        "auml" => Some('\u{00E4}'),
        "ccedil" => Some('\u{00E7}'),
        _ if code.starts_with("#x") || code.starts_with("#X") => {
            u32::from_str_radix(&code[2..], 16).ok().and_then(char::from_u32)
        }
        _ if code.starts_with('#') => code[1..].parse::<u32>().ok().and_then(char::from_u32),
        _ => None,
    }
}

fn decode_entities(s: &str) -> String {
    if !s.as_bytes().contains(&b'&') {
        return s.to_string();
    }
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(amp) = rest.find('&') {
        out.push_str(&rest[..amp]);
        rest = &rest[amp + 1..];
        let Some(semi) = rest.as_bytes().iter().take(13).position(|&b| b == b';') else {
            out.push('&');
            continue;
        };
        if let Some(ch) = decode_entity_code(&rest[..semi]) {
            out.push(ch);
            rest = &rest[semi + 1..];
        } else {
            out.push('&');
        }
    }
    out.push_str(rest);
    out
}

/// Fast ASCII case-insensitive substring search returning byte offsets into `haystack`.
#[inline]
fn find_ascii_ci(haystack: &str, needle_lower: &str, from: usize) -> Option<usize> {
    let hb = haystack.as_bytes();
    let nb = needle_lower.as_bytes();
    let nlen = nb.len();
    if nlen == 0 || from > hb.len() || nlen > hb.len() - from {
        return None;
    }
    let first_lo = nb[0];
    let first_hi = first_lo.to_ascii_uppercase();
    let limit = hb.len() - nlen;
    let mut i = from;
    if first_lo == first_hi {
        while i <= limit {
            if hb[i] == first_lo && hb[i + 1..i + nlen].eq_ignore_ascii_case(&nb[1..]) {
                return Some(i);
            }
            i += 1;
        }
    } else {
        while i <= limit {
            let b = hb[i];
            if (b == first_lo || b == first_hi)
                && hb[i + 1..i + nlen].eq_ignore_ascii_case(&nb[1..])
            {
                return Some(i);
            }
            i += 1;
        }
    }
    None
}

/// Quote-aware scan for the closing `>` of an HTML tag starting at `lt`.
/// Returns byte index of `>` inside `html`.
#[inline]
fn find_tag_end(html: &str, lt: usize) -> Option<usize> {
    let bytes = html.as_bytes();
    let mut i = lt + 1;
    let mut quote: u8 = 0;
    while i < bytes.len() {
        let b = bytes[i];
        if quote != 0 {
            if b == quote {
                quote = 0;
            }
        } else if b == b'"' || b == b'\'' {
            quote = b;
        } else if b == b'>' {
            return Some(i);
        }
        i += 1;
    }
    None
}

#[inline]
fn is_self_closing(html: &str, lt: usize, gt: usize) -> bool {
    let inner = html[lt + 1..gt].trim_end();
    inner.ends_with('/')
}

#[inline]
fn match_block_tag(html: &str, lt: usize) -> Option<&'static str> {
    let bytes = html.as_bytes();
    let tag = match bytes.get(lt + 1).copied()? {
        b's' | b'S' => match bytes.get(lt + 2).copied()? {
            b'c' | b'C' => "script",
            b't' | b'T' => "style",
            b'v' | b'V' => "svg",
            _ => return None,
        },
        b'n' | b'N' => "noscript",
        _ => return None,
    };
    let end = lt + 1 + tag.len();
    if end <= bytes.len() && bytes[lt + 1..end].eq_ignore_ascii_case(tag.as_bytes()) {
        let next = bytes.get(end).copied();
        if matches!(next, Some(b'>' | b' ' | b'\t' | b'\n' | b'\r' | b'/')) {
            return Some(tag);
        }
    }
    None
}

/// Skip past a hidden block (`<!--...-->`, `<script>`, `<style>`, `<noscript>`, `<svg>`)
/// starting at `lt`, handling self-closing `<svg .../>` and nested `<svg>` elements.
#[inline]
fn skip_hidden_block(html: &str, lt: usize) -> Option<usize> {
    match html.as_bytes().get(lt + 1).copied()? {
        b'!' => {
            if html[lt..].starts_with("<!--") {
                return Some(html[lt + 4..].find("-->").map_or(html.len(), |o| lt + 4 + o + 3));
            }
            return None;
        }
        b's' | b'S' | b'n' | b'N' => {}
        _ => return None,
    }
    let tag = match_block_tag(html, lt)?;
    let Some(open_gt) = find_tag_end(html, lt) else {
        return Some(html.len());
    };
    if tag == "svg" {
        if is_self_closing(html, lt, open_gt) {
            return Some(open_gt + 1);
        }
        let mut depth = 1usize;
        let mut cur = open_gt + 1;
        while depth > 0 && cur < html.len() {
            let next_open = find_ascii_ci(html, "<svg", cur).filter(|&i| {
                matches!(html.as_bytes().get(i + 4).copied(), Some(b'>' | b' ' | b'\t' | b'\n' | b'\r' | b'/'))
            });
            let next_close = find_ascii_ci(html, "</svg", cur);
            match (next_open, next_close) {
                (Some(o), Some(c)) if o < c => {
                    let Some(ogt) = find_tag_end(html, o) else { return Some(html.len()) };
                    if !is_self_closing(html, o, ogt) {
                        depth += 1;
                    }
                    cur = ogt + 1;
                }
                (_, Some(c)) => {
                    depth -= 1;
                    cur = html[c..].find('>').map_or(html.len(), |o| c + o + 1);
                }
                _ => return Some(html.len()),
            }
        }
        return Some(cur);
    }
    let close = match tag {
        "script" => "</script",
        "style" => "</style",
        _ => "</noscript",
    };
    if let Some(close_at) = find_ascii_ci(html, close, open_gt + 1) {
        Some(html[close_at..].find('>').map_or(html.len(), |o| close_at + o + 1))
    } else {
        Some(html.len())
    }
}

#[inline]
fn starts_html_tag(html: &str, lt: usize) -> bool {
    match html.as_bytes().get(lt + 1).copied() {
        Some(b) if b.is_ascii_alphabetic() => true,
        Some(b'/' | b'!' | b'?') => true,
        _ => false,
    }
}

/// Streaming, early-exit visible text extractor: skips comments, script/style/noscript/svg,
/// preserves CDATA and literal `<` (like `We <3 Coffee`), decodes entities once, collapses whitespace,
/// and stops at `max_chars`.
fn extract_visible_capped(html: &str, max_chars: usize) -> String {
    if max_chars == 0 {
        return String::new();
    }
    let mut out = String::with_capacity(max_chars.min(2048) + 64);
    let mut count = 0usize;
    let mut prev_space = true;
    let mut pos = 0usize;

    let push_text = |chunk: &str, decode: bool, out: &mut String, count: &mut usize, prev_space: &mut bool| -> bool {
        let decoded_buf;
        let text = if decode && chunk.as_bytes().contains(&b'&') {
            decoded_buf = decode_entities(chunk);
            decoded_buf.as_str()
        } else {
            chunk
        };
        for c in text.chars() {
            if c.is_whitespace() {
                if !*prev_space {
                    if *count + 1 >= max_chars {
                        return true;
                    }
                    out.push(' ');
                    *count += 1;
                    *prev_space = true;
                }
            } else if !c.is_control() {
                if *count >= max_chars {
                    return true;
                }
                out.push(c);
                *count += 1;
                *prev_space = false;
            }
        }
        false
    };

    while pos < html.len() && count < max_chars {
        let Some(lt) = html[pos..].find('<').map(|o| pos + o) else {
            push_text(&html[pos..], true, &mut out, &mut count, &mut prev_space);
            break;
        };
        if lt > pos && push_text(&html[pos..lt], true, &mut out, &mut count, &mut prev_space) {
            break;
        }
        if html[lt..].starts_with("<![CDATA[") {
            let body_start = lt + 9;
            let (cdata, next_pos) = match html[body_start..].find("]]>") {
                Some(o) => (&html[body_start..body_start + o], body_start + o + 3),
                None => (&html[body_start..], html.len()),
            };
            if push_text(cdata, false, &mut out, &mut count, &mut prev_space) {
                break;
            }
            pos = next_pos;
            continue;
        }
        if let Some(after_hidden) = skip_hidden_block(html, lt) {
            pos = after_hidden;
            if !prev_space && count + 1 < max_chars {
                out.push(' ');
                count += 1;
                prev_space = true;
            }
            continue;
        }
        if !starts_html_tag(html, lt) {
            if push_text("<", false, &mut out, &mut count, &mut prev_space) {
                break;
            }
            pos = lt + 1;
            continue;
        }
        pos = find_tag_end(html, lt).map_or(html.len(), |gt| gt + 1);
        if !prev_space && count + 1 < max_chars {
            out.push(' ');
            count += 1;
            prev_space = true;
        }
    }

    while out.ends_with(' ') {
        out.pop();
    }
    out
}

fn extract_tag_contents<'a>(html: &'a str, tag: &str, max_items: usize) -> Vec<&'a str> {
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
        let Some(gt) = find_tag_end(html, start) else { break };
        let Some(end) = find_ascii_ci(html, &close, gt + 1) else { break };
        results.push(&html[gt + 1..end]);
        pos = end + close.len();
    }
    results
}

fn parse_attr<'a>(tag: &'a str, attr_lower: &str) -> Option<&'a str> {
    let bytes = tag.as_bytes();
    let mut i = 1; // skip '<'
    // Skip tag name
    while i < bytes.len() && !bytes[i].is_ascii_whitespace() && bytes[i] != b'>' && bytes[i] != b'/' {
        i += 1;
    }
    while i < bytes.len() {
        while i < bytes.len() && bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        if i >= bytes.len() || bytes[i] == b'>' || bytes[i] == b'/' {
            break;
        }
        let name_start = i;
        while i < bytes.len() && !bytes[i].is_ascii_whitespace() && bytes[i] != b'=' && bytes[i] != b'>' && bytes[i] != b'/' {
            i += 1;
        }
        let name = &tag[name_start..i];
        while i < bytes.len() && bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        if i < bytes.len() && bytes[i] == b'=' {
            i += 1;
            while i < bytes.len() && bytes[i].is_ascii_whitespace() {
                i += 1;
            }
            if i >= bytes.len() {
                break;
            }
            let val = if bytes[i] == b'"' || bytes[i] == b'\'' {
                let q = bytes[i];
                let start = i + 1;
                let end = tag[start..].find(q as char).map_or(tag.len(), |o| start + o);
                i = (end + 1).min(tag.len());
                &tag[start..end]
            } else {
                let start = i;
                while i < bytes.len() && !bytes[i].is_ascii_whitespace() && bytes[i] != b'>' {
                    i += 1;
                }
                &tag[start..i]
            };
            if name.eq_ignore_ascii_case(attr_lower) {
                return Some(val);
            }
        }
    }
    None
}

#[derive(Default)]
struct HeadMeta {
    title: Option<String>,
    og_title: Option<String>,
    meta_desc: Option<String>,
    og_desc: Option<String>,
}

/// Single-pass scanner for document `<title>` and `<meta>` tags, skipping comments and `<svg>`/`<script>`/`<style>`.
fn extract_head_meta(html: &str, want_title: bool) -> HeadMeta {
    let mut m = HeadMeta::default();
    let bytes = html.as_bytes();
    let mut pos = 0;
    while let Some(lt) = html[pos..].find('<').map(|o| pos + o) {
        if let Some(after) = skip_hidden_block(html, lt) {
            pos = after;
            continue;
        }
        if want_title
            && m.title.is_none()
            && lt + 6 <= bytes.len()
            && bytes[lt + 1..lt + 6].eq_ignore_ascii_case(b"title")
            && matches!(bytes.get(lt + 6).copied(), Some(b'>' | b' ' | b'\t' | b'\n' | b'\r'))
        {
            if let Some(gt) = find_tag_end(html, lt) {
                if let Some(end) = find_ascii_ci(html, "</title", gt + 1) {
                    // <title> is RCDATA: '<' inside <title> is literal text (e.g. "We <3 Coffee"), entities decode once.
                    let decoded = decode_entities(&html[gt + 1..end]);
                    let clean = cap_chars(&decoded, 160);
                    if !clean.is_empty() {
                        m.title = Some(clean);
                    }
                    pos = html[end..].find('>').map_or(html.len(), |o| end + o + 1);
                    if (!want_title || m.title.is_some())
                        && m.meta_desc.is_some()
                        && m.og_title.is_some()
                        && m.og_desc.is_some()
                    {
                        break;
                    }
                    continue;
                }
            }
        }
        if lt + 5 <= bytes.len()
            && bytes[lt + 1..lt + 5].eq_ignore_ascii_case(b"meta")
            && matches!(bytes.get(lt + 5).copied(), Some(b'>' | b' ' | b'\t' | b'\n' | b'\r' | b'/'))
        {
            let Some(gt) = find_tag_end(html, lt) else { break };
            let tag = &html[lt..=gt];
            if let Some(content) = parse_attr(tag, "content") {
                let clean_content = || {
                    let c = tidy(&decode_entities(content));
                    if c.is_empty() { None } else { Some(c) }
                };
                if m.meta_desc.is_none()
                    && parse_attr(tag, "name").is_some_and(|v| v.eq_ignore_ascii_case("description"))
                {
                    m.meta_desc = clean_content();
                } else if let Some(prop) = parse_attr(tag, "property") {
                    if m.og_title.is_none() && prop.eq_ignore_ascii_case("og:title") {
                        m.og_title = clean_content();
                    } else if m.og_desc.is_none() && prop.eq_ignore_ascii_case("og:description") {
                        m.og_desc = clean_content();
                    }
                }
            }
            pos = gt + 1;
            if (!want_title || m.title.is_some())
                && m.meta_desc.is_some()
                && m.og_title.is_some()
                && m.og_desc.is_some()
            {
                break;
            }
            continue;
        }
        pos = lt + 1;
    }
    m
}

/// Extract the full host token immediately before `.com/` (letters, digits, `-`, `.`) and verify it is an exact profile host.
fn match_social_host_before(html: &str, dot_com: usize) -> Option<(&'static str, String)> {
    let hb = html.as_bytes();
    let mut start = dot_com;
    while start > 0 {
        let b = hb[start - 1];
        if b.is_ascii_alphanumeric() || b == b'-' || b == b'.' {
            start -= 1;
        } else {
            break;
        }
    }
    let host = html[start..dot_com + 4].to_ascii_lowercase();
    for platform in ["instagram", "tiktok", "youtube"] {
        if is_profile_host(&host, platform) {
            return Some((platform, host));
        }
    }
    None
}

/// Single-pass discovery of linked instagram.com, tiktok.com, and youtube.com profiles outside HTML comments.
fn discover_socials_in_html(html: &str) -> DiscoveredSocials {
    let mut out = DiscoveredSocials::default();
    let mut pos = 0;
    while pos < html.len() {
        let Some(dot_com) = find_ascii_ci(html, ".com/", pos) else { break };
        // Skip HTML comments that start before `dot_com` and enclose it.
        if let Some(comment_open) = html[pos..dot_com].find("<!--").map(|o| pos + o) {
            let comment_end = html[comment_open + 4..]
                .find("-->")
                .map_or(html.len(), |o| comment_open + 4 + o + 3);
            if comment_end > dot_com {
                pos = comment_end;
                continue;
            }
            pos = comment_end;
            continue;
        }
        pos = dot_com + 5;
        let Some((platform, host)) = match_social_host_before(html, dot_com) else { continue };
        let slot = match platform {
            "instagram" => &mut out.instagram,
            "tiktok" => &mut out.tiktok,
            _ => &mut out.youtube,
        };
        if slot.is_some() {
            continue;
        }
        let seg_raw = &html[pos..];
        let end = seg_raw
            .find(|c: char| c.is_whitespace() || matches!(c, '"' | '\'' | '<' | '>' | '?' | '#' | ')' | ']' | ',' | ';'))
            .unwrap_or(seg_raw.len());
        let first_raw = seg_raw[..end].split('/').next().unwrap_or("");
        let first = first_raw.trim_end_matches(['.', '!', ':', ')']);
        if first.is_empty() || (matches!(platform, "tiktok" | "youtube") && !first.starts_with('@')) {
            continue;
        }
        let url_candidate = format!("https://{host}/{first}");
        if let Ok(Some(handle)) = normalize_handle(platform, &url_candidate) {
            *slot = Some(handle);
            if out.instagram.is_some() && out.tiktok.is_some() && out.youtube.is_some() {
                break;
            }
        }
    }
    out
}

/// Heuristic: true when static HTML returned a near-empty JS shell (React/Vite/Vue SPA)
/// that benefits from headless JS rendering via Blood Browser.
pub fn looks_like_empty_spa(site: &SiteContext, html: &str) -> bool {
    if !site.headings.is_empty() || find_ascii_ci(html, "<script", 0).is_none() {
        return false;
    }
    let body_slice = find_ascii_ci(html, "<body", 0)
        .and_then(|i| find_tag_end(html, i).map(|gt| &html[gt + 1..]))
        .unwrap_or(html);
    let body_visible = extract_visible_capped(body_slice, 120);
    // If there was no <body> tag, remove title text contribution.
    let effective = if body_slice.len() == html.len() && !site.title.is_empty() {
        body_visible.strip_prefix(&site.title).unwrap_or(&body_visible).trim()
    } else {
        body_visible.as_str()
    };
    effective.chars().count() < 60
}

/// APP12. Panic-free website HTML context extractor.
pub fn extract_website_context(url: &str, html: &str) -> SiteContext {
    let meta = extract_head_meta(html, true);
    let title = meta
        .title
        .or_else(|| meta.og_title.map(|t| cap_chars(&t, 160)))
        .unwrap_or_default();

    let description = meta
        .meta_desc
        .or(meta.og_desc)
        .map(|d| cap_chars(&d, 400))
        .unwrap_or_default();

    // Collect deduplicated unique h1s first, then unique h2s, skipping comments/script/style/noscript/svg.
    let mut h1s = Vec::new();
    let mut h1_seen = HashSet::new();
    let mut h2s = Vec::new();
    let mut h2_seen = HashSet::new();
    let bytes = html.as_bytes();
    let mut pos = 0;
    while let Some(lt) = html[pos..].find('<').map(|o| pos + o) {
        if let Some(after) = skip_hidden_block(html, lt) {
            pos = after;
            continue;
        }
        let b1 = bytes.get(lt + 1).copied();
        let b2 = bytes.get(lt + 2).copied();
        let b3 = bytes.get(lt + 3).copied();
        if matches!(b1, Some(b'h' | b'H'))
            && matches!(b2, Some(b'1' | b'2'))
            && matches!(b3, Some(b'>' | b' ' | b'\t' | b'\n' | b'\r'))
        {
            let Some(gt) = find_tag_end(html, lt) else { break };
            let close = if b2 == Some(b'1') { "</h1" } else { "</h2" };
            let close_at = find_ascii_ci(html, close, gt + 1);
            // If an unclosed heading is followed by another <h1/<h2 before its own close tag, stop cleanly at the next heading.
            let next_h = {
                let mut scan = gt + 1;
                let mut found = None;
                while let Some(nh) = find_ascii_ci(html, "<h", scan) {
                    if matches!(bytes.get(nh + 2).copied(), Some(b'1' | b'2'))
                        && matches!(bytes.get(nh + 3).copied(), Some(b'>' | b' ' | b'\t' | b'\n' | b'\r'))
                    {
                        found = Some(nh);
                        break;
                    }
                    scan = nh + 2;
                }
                found
            };
            let (raw, next_pos) = match (close_at, next_h) {
                (Some(c), Some(nh)) if nh < c => (&html[gt + 1..nh], nh),
                (Some(c), _) => (&html[gt + 1..c], html[c..].find('>').map_or(html.len(), |o| c + o + 1)),
                (None, Some(nh)) => (&html[gt + 1..nh], nh),
                (None, None) => (&html[gt + 1..], html.len()),
            };
            let clean = extract_visible_capped(raw, 140);
            if !clean.is_empty() {
                let key = clean.to_ascii_lowercase();
                if b2 == Some(b'1') {
                    if h1s.len() < 8 && h1_seen.insert(key) {
                        h1s.push(clean);
                    }
                } else if h2s.len() < 8 && h2_seen.insert(key) {
                    h2s.push(clean);
                }
            }
            pos = next_pos;
            if h1s.len() >= 8 && h2s.len() >= 8 {
                break;
            }
            continue;
        }
        pos = lt + 1;
    }

    let mut headings = Vec::new();
    let mut seen = HashSet::new();
    for clean in h1s.into_iter().chain(h2s) {
        if headings.len() >= 8 {
            break;
        }
        if seen.insert(clean.to_ascii_lowercase()) {
            headings.push(clean);
        }
    }

    let discovered = discover_socials_in_html(html);
    let excerpt = extract_visible_capped(html, 1_800);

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
    if n >= 999_950 {
        format!("{:.1}M", n as f64 / 1_000_000.0)
    } else if n >= 1_000 {
        format!("{:.1}K", n as f64 / 1_000.0)
    } else {
        n.to_string()
    }
}

fn extract_youtube_channel_id(html: &str) -> Option<String> {
    // Prefer canonical channel's own IDs (`externalId` / `channel_id=`) before generic `browseId` (which can belong to a featured channel).
    for marker in ["\"externalId\":\"", "channel_id=", "\"browseId\":\""] {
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

/// Fallback: extract recent YouTube video titles from embedded JSON in channel HTML
/// when RSS XML is absent or rate-limited (HTTP 503).
fn extract_youtube_html_titles(html: &str) -> Vec<String> {
    const NEEDLE: &str = "\"title\":{\"runs\":[{\"text\":\"";
    let mut titles = Vec::new();
    let mut seen = HashSet::new();
    let mut pos = 0;
    while titles.len() < 8 {
        let Some(t_idx) = html[pos..].find(NEEDLE).map(|o| pos + o + NEEDLE.len()) else { break };
        pos = t_idx;
        let rest = &html[t_idx..];
        let mut esc = false;
        let mut quote_end = None;
        for (i, &b) in rest.as_bytes().iter().enumerate().take(400) {
            if esc { esc = false; continue; }
            if b == b'\\' { esc = true; continue; }
            if b == b'"' { quote_end = Some(i); break; }
        }
        let Some(qe) = quote_end else { continue };
        let look_end = html.len().min(t_idx + qe + 700);
        let mut end = look_end;
        while end > t_idx + qe && !html.is_char_boundary(end) {
            end -= 1;
        }
        if !html[t_idx + qe..end].contains("\"watchEndpoint\"") {
            continue;
        }
        let quoted = format!("\"{}\"", &rest[..qe]);
        if let Ok(decoded) = serde_json::from_str::<String>(&quoted) {
            let clean = cap_chars(&decoded, 180);
            if !clean.is_empty() && seen.insert(clean.to_ascii_lowercase()) {
                titles.push(clean);
            }
        }
    }
    titles
}

fn extract_script_by_id<'a>(html: &'a str, id: &str) -> Option<&'a str> {
    let needle = format!("id=\"{id}\"");
    let start = html.find(&needle)?;
    let gt = find_tag_end(html, start)?;
    let end = find_ascii_ci(html, "</script", gt + 1)?;
    Some(&html[gt + 1..end])
}

fn strip_one_quote_pair(s: &str) -> &str {
    let t = s.trim();
    t.strip_prefix('"').and_then(|x| x.strip_suffix('"')).unwrap_or(t)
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

    match platform {
        "instagram" => {
            let meta = extract_head_meta(html, false);
            let og_title = meta.og_title.unwrap_or_default();
            let desc = meta.meta_desc.or(meta.og_desc).unwrap_or_default();
            let is_login_wall = desc.starts_with("Create an account or log in to Instagram")
                || desc.starts_with("Welcome back to Instagram")
                || (og_title.eq_ignore_ascii_case("Instagram") && desc.contains("log in to Instagram"));
            if !is_login_wall {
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
                if let Some((left, right)) = desc.split_once(" - ") {
                    if left.contains("Follower") || left.contains("Post") {
                        ctx.stats = cap_chars(left, 160);
                        if let Some((_, quoted)) = right.split_once("on Instagram:") {
                            ctx.bio = cap_chars(strip_one_quote_pair(quoted), 400);
                        } else if !right.starts_with("See Instagram photos") {
                            ctx.bio = cap_chars(right, 400);
                        }
                    } else {
                        ctx.bio = cap_chars(&desc, 400);
                    }
                } else if !desc.is_empty() {
                    ctx.bio = cap_chars(&desc, 400);
                }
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
                    if let Some(n) = info["stats"]["followerCount"].as_i64().filter(|&n| n >= 0) {
                        parts.push(format!("{} Followers", fmt_count(n)));
                    }
                    if let Some(n) = info["stats"]["heartCount"]
                        .as_i64()
                        .or_else(|| info["stats"]["heart"].as_i64())
                        .filter(|&n| n >= 0)
                    {
                        parts.push(format!("{} Likes", fmt_count(n)));
                    }
                    if let Some(n) = info["stats"]["videoCount"].as_i64().filter(|&n| n >= 0) {
                        parts.push(format!("{n} Videos"));
                    }
                    if !parts.is_empty() {
                        ctx.stats = cap_chars(&parts.join(", "), 160);
                    }
                }
            }
            if ctx.display_name.is_empty() || ctx.bio.is_empty() {
                let meta = extract_head_meta(html, false);
                if ctx.display_name.is_empty() {
                    if let Some(t) = meta.og_title {
                        ctx.display_name = cap_chars(&t, 120);
                    }
                }
                if ctx.bio.is_empty() {
                    if let Some(d) = meta.meta_desc.or(meta.og_desc) {
                        ctx.bio = cap_chars(&d, 400);
                    }
                }
            }
        }
        "youtube" => {
            let meta = extract_head_meta(html, true);
            let raw_name = meta.og_title.or(meta.title).unwrap_or_default();
            let name = raw_name.strip_suffix(" - YouTube").unwrap_or(&raw_name);
            ctx.display_name = cap_chars(name, 120);
            if let Some(bio) = meta.og_desc.or(meta.meta_desc) {
                ctx.bio = cap_chars(&bio, 400);
            }
            ctx.channel_id = extract_youtube_channel_id(html);
            if let Some(xml) = feed_xml {
                let mut seen = HashSet::new();
                for entry in extract_tag_contents(xml, "entry", 12) {
                    if ctx.recent_posts.len() >= 8 {
                        break;
                    }
                    if let Some(t) = extract_tag_contents(entry, "title", 1).into_iter().next() {
                        let clean = extract_visible_capped(t, 180);
                        if !clean.is_empty() && seen.insert(clean.to_ascii_lowercase()) {
                            ctx.recent_posts.push(clean);
                        }
                    }
                }
            }
            if ctx.recent_posts.is_empty() {
                ctx.recent_posts = extract_youtube_html_titles(html);
            }
        }
        _ => {
            let meta = extract_head_meta(html, false);
            if let Some(t) = meta.og_title {
                ctx.display_name = cap_chars(&t, 120);
            }
            if let Some(d) = meta.meta_desc.or(meta.og_desc) {
                ctx.bio = cap_chars(&d, 400);
            }
        }
    }

    ctx
}

fn has_site_info(site: &SiteContext) -> bool {
    !site.title.trim().is_empty()
        || !site.description.trim().is_empty()
        || site.headings.iter().any(|h| !h.trim().is_empty())
        || !site.excerpt.trim().is_empty()
}

fn has_social_info(s: &SocialContext) -> bool {
    !s.display_name.trim().is_empty()
        || !s.stats.trim().is_empty()
        || !s.bio.trim().is_empty()
        || s.recent_posts.iter().any(|p| !p.trim().is_empty())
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
