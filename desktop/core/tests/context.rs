use organic_core::{
    clean_brief, compose_business_context, extract_social_context, extract_website_context,
    normalize_handle, normalize_website, BusinessProfile, DiscoveredSocials, SiteContext,
    SocialContext,
};
use proptest::prelude::*;
use serde_json::json;

const SITE: &str = "https://studio.example";
const PLATFORMS: [&str; 3] = ["instagram", "tiktok", "youtube"];
const RESERVED: [&str; 13] = [
    "p", "reel", "reels", "explore", "share", "sharer", "watch", "intent", "channel",
    "accounts", "about", "privacy", "terms",
];

#[test]
fn app11_optional_sources_and_web_schemes() {
    for blank in ["", "   ", "\t\n\u{2003}"] {
        assert_eq!(normalize_website(blank), Ok(None));
        for platform in PLATFORMS {
            assert_eq!(normalize_handle(platform, blank), Ok(None));
        }
    }
    for (raw, expected) in [
        ("  studio.example  ", SITE),
        ("http://studio.example", "http://studio.example"),
        ("https://studio.example/shop?q=tea#top", "https://studio.example/shop?q=tea#top"),
        ("studio.example/@shop", "https://studio.example/@shop"),
    ] {
        assert_eq!(normalize_website(raw), Ok(Some(expected.into())), "{raw}");
    }
}

#[test]
fn app11_rejects_unsafe_websites() {
    for host in [
        "localhost", "printer", "office.local", "a.b.internal", "OFFICE.LOCAL",
        "127.0.0.1", "127.255.0.9", "10.1.2.3", "192.168.1.4", "172.16.0.0",
        "172.31.255.255", "169.254.3.4", "0.0.0.0", "0.1.2.3", "[::1]",
        "[2001:db8::1]", "user:pass@studio.example", "studio.example:8080",
        "studio.example:443",
    ] {
        for prefix in ["", "http://", "https://"] {
            let raw = format!("{prefix}{host}/shop");
            assert!(normalize_website(&raw).is_err(), "{raw:?}");
        }
    }
    for raw in [
        "file:///tmp/site.html", "javascript:alert(document.domain)", "ftp://studio.example",
        "https://studio.example\\shop", "studio.example/two words", "stu\ndio.example",
        "studio.example/a\0b", "studio.example/a\u{7f}b", "studio.example/a\u{2003}b",
    ] {
        assert!(normalize_website(raw).is_err(), "{raw:?}");
    }
    for host in ["172.15.255.255", "172.32.0.0", "192.169.1.1", "169.253.1.1"] {
        assert_eq!(normalize_website(host), Ok(Some(format!("https://{host}"))));
    }
}

fn profile_url(platform: &str, handle: &str) -> String {
    let prefix = if platform == "instagram" { "" } else { "@" };
    format!("https://www.{platform}.com/{prefix}{handle}")
}

#[test]
fn app11_handle_forms_boundaries_and_platforms() {
    assert!(normalize_handle("unknown", "studio").is_err());
    for platform in PLATFORMS {
        for handle in ["x", "Studio_2.a-b", &"z".repeat(60)] {
            let url = profile_url(platform, handle);
            for raw in [
                handle.to_owned(), format!("@{handle}"), format!("{url}/"),
                format!("{url}?ref=shop"), format!("{url}#posts"), format!("{url}/?x=1#top"),
            ] {
                assert_eq!(normalize_handle(platform, &raw), Ok(Some(handle.into())), "{raw}");
            }
            for other in PLATFORMS {
                if other != platform {
                    assert!(normalize_handle(other, &url).is_err(), "{other} {url}");
                }
            }
        }
        for raw in [
            "@", "a..b", "../shop", "a\nb", "a\0b", "a\u{7f}b", "a b", "café",
            "a+b", &"x".repeat(61), &profile_url(platform, "a..b"),
        ] {
            assert!(normalize_handle(platform, raw).is_err(), "{platform} {raw:?}");
        }
        for path in RESERVED {
            let url = format!("https://www.{platform}.com/{path}/abc");
            assert!(normalize_handle(platform, &url).is_err(), "{url}");
        }
    }
}

fn bounded(text: &str, limit: usize) {
    assert!(text.chars().count() <= limit, "exceeded {limit} scalars");
}

fn check_site(site: &SiteContext) {
    bounded(&site.title, 160);
    bounded(&site.description, 400);
    bounded(&site.excerpt, 1800);
    assert!(site.headings.len() <= 8);
    for heading in &site.headings {
        bounded(heading, 140);
    }
}

fn check_social(social: &SocialContext) {
    bounded(&social.display_name, 120);
    bounded(&social.stats, 160);
    bounded(&social.bio, 400);
    assert!(social.recent_posts.len() <= 8);
    for post in &social.recent_posts {
        bounded(post, 180);
    }
}

#[test]
fn app12_visible_text_and_entities() {
    let site = extract_website_context(SITE, r#"
        <title>Tea &amp; Coffee</title>
        <meta name="description" content="A &quot;local&quot; shop">
        <body><script>secretJS</script><style>secretCSS</style>
        <noscript>secretFallback</noscript><svg><text>secretArt</text></svg>
        <h1>Fresh <b>tea</b></h1><p>Beans &amp; leaves</p></body>"#);
    assert_eq!(site.title, "Tea & Coffee");
    assert_eq!(site.description, "A \"local\" shop");
    assert!(site.headings.iter().any(|h| h == "Fresh tea"));
    assert!(site.excerpt.contains("Beans & leaves"));
    for hidden in ["secretJS", "secretCSS", "secretFallback", "secretArt", "<", ">"] {
        assert!(!site.excerpt.contains(hidden), "{:?}", site.excerpt);
    }
}

#[test]
fn app12_profile_discovery_skips_non_profiles() {
    let mut html = String::new();
    for platform in PLATFORMS {
        for path in RESERVED {
            html.push_str(&format!(r#"<a href="https://www.{platform}.com/{path}/123">x</a>"#));
        }
    }
    assert_eq!(extract_website_context(SITE, &html).discovered, DiscoveredSocials::default());
    for (platform, handle) in PLATFORMS.into_iter().zip(["tea.ig", "tea_tt", "tea-yt"]) {
        let url = profile_url(platform, handle);
        html.push_str(&format!(r#"<a href="{url}/?ref=home#top">Follow</a>"#));
    }
    assert_eq!(extract_website_context(SITE, &html).discovered, DiscoveredSocials {
        instagram: Some("tea.ig".into()),
        tiktok: Some("tea_tt".into()),
        youtube: Some("tea-yt".into()),
    });
}

#[test]
fn app12_website_unicode_limits() {
    let long = "茶🍵".repeat(1000);
    let headings = format!("<h2>{long}</h2>").repeat(12);
    let html = format!(r#"<title>{long}</title><meta name="description" content="{long}"><body>{headings}<p>{long}</p></body>"#);
    let site = extract_website_context(SITE, &html);
    check_site(&site);
    for field in [&site.title, &site.description, &site.excerpt] {
        assert!(field.contains("茶🍵"));
    }
    assert!(!site.headings.is_empty());
    assert!(site.headings.iter().all(|h| h.contains("茶🍵")));
}

#[test]
fn app12_instagram_metadata() {
    let html = r#"<meta property="og:title" content="Tea House (@teahouse) • Instagram photos and videos">
        <meta name="description" content="123 Followers, 45 Following, 67 Posts - Tea House (@teahouse) on Instagram: &quot;Loose leaf specialists&quot;">"#;
    let social = extract_social_context("instagram", "teahouse", html, None);
    check_social(&social);
    assert!(social.display_name.contains("Tea House"));
    assert!(social.stats.contains("123"));
    assert!(social.bio.contains("Loose leaf specialists"));
}

fn tiktok_html(name: &str, bio: &str) -> String {
    let data = json!({"__DEFAULT_SCOPE__": {"webapp.user-detail": {"userInfo": {
        "user": {"uniqueId": "teahouse", "nickname": name, "signature": bio},
        "stats": {"followerCount": 321, "followingCount": 12, "heartCount": 456, "videoCount": 78}
    }}}});
    format!(r#"<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{data}</script>"#)
}

#[test]
fn app12_tiktok_rehydration() {
    let html = tiktok_html("Tea House", "Brewing tips");
    let social = extract_social_context("tiktok", "teahouse", &html, None);
    check_social(&social);
    assert_eq!(social.display_name, "Tea House");
    assert_eq!(social.bio, "Brewing tips");
    assert!(social.stats.contains("321"));
}

#[test]
fn app12_youtube_metadata_and_entry_titles() {
    let html = r#"<meta property="og:title" content="Tea House">
        <meta name="description" content="Weekly brewing lessons">"#;
    let xml = "<feed><title>Channel header</title><entry><title>Cold brew</title></entry>\
               <entry><title>Matcha basics</title></entry></feed>";
    let social = extract_social_context("youtube", "teahouse", html, Some(xml));
    check_social(&social);
    assert!(social.display_name.contains("Tea House"));
    assert!(social.bio.contains("Weekly brewing lessons"));
    assert!(social.recent_posts.iter().any(|p| p == "Cold brew"));
    assert!(social.recent_posts.iter().any(|p| p == "Matcha basics"));
    assert!(!social.recent_posts.iter().any(|p| p == "Channel header"));
}

#[test]
fn app12_social_unicode_limits() {
    let long = "茶🍵".repeat(300);
    let tt = extract_social_context("tiktok", "teahouse", &tiktok_html(&long, &long), None);
    check_social(&tt);
    assert!(tt.display_name.contains("茶🍵") && tt.bio.contains("茶🍵"));
    let digits = "9".repeat(220);
    let html = format!(r#"<meta name="description" content="123 Followers, {digits} Following, 45 Posts - Tea House on Instagram: hello">"#);
    let ig = extract_social_context("instagram", "teahouse", &html, None);
    check_social(&ig);
    assert!(ig.stats.contains("123"));
    let mut xml = String::from("<feed>");
    for i in 0..12 {
        xml.push_str(&format!("<entry><title>{i} {long}</title></entry>"));
    }
    xml.push_str("</feed>");
    let yt = extract_social_context("youtube", "teahouse", "", Some(&xml));
    check_social(&yt);
    assert!(!yt.recent_posts.is_empty());
    assert!(yt.recent_posts.iter().all(|post| post.contains("茶🍵")));
}

fn business(site: bool, social: bool) -> BusinessProfile {
    let mut profile = BusinessProfile::default();
    if site {
        profile.site = Some(SiteContext {
            url: SITE.into(),
            title: "Cedar Studio".into(),
            description: "Handmade ceramics".into(),
            ..Default::default()
        });
    }
    if social {
        profile.socials.push(SocialContext {
            platform: "instagram".into(),
            handle: "cedar".into(),
            bio: "Weekend pottery classes".into(),
            ..Default::default()
        });
    }
    profile
}

#[test]
fn app12_no_context_uses_brief_rules() {
    let profile = BusinessProfile::default();
    for invalid in ["", "123456789", "  12345   678 ", &"茶".repeat(2001)] {
        assert!(compose_business_context(&profile, invalid).is_err());
    }
    for valid in ["1234567890", "  Fresh\t tea\n for \0everyone ", &"🍵".repeat(2000)] {
        assert_eq!(compose_business_context(&profile, valid), clean_brief(valid));
    }
}

#[test]
fn app12_saved_facts_allow_empty_or_short_briefs() {
    for (site, social) in [(true, false), (false, true), (true, true)] {
        for brief in ["", "gifts", "Promote gift cards"] {
            let prompt = compose_business_context(&business(site, social), brief).unwrap();
            bounded(&prompt, 4000);
            if site {
                assert!(prompt.contains("Handmade ceramics"));
            }
            if social {
                assert!(prompt.contains("Weekend pottery classes"));
            }
            if !brief.is_empty() {
                assert!(prompt.contains(brief));
            }
        }
    }
}

fn hostile_text() -> impl Strategy<Value = String> {
    prop_oneof![
        any::<String>(),
        prop::collection::vec(
            proptest::sample::select(vec![
                "<script", "</script>", "<style>", "<noscript>", "<svg>", "<title>",
                "<meta content=", "<entry>", "<a href=", "&amp;", "İ茶🍵", "\0", "[{",
                "\"", ">", "</", "ß",
            ]),
            0..60,
        ).prop_map(|parts| parts.concat()),
    ]
}

proptest! {
    #[test]
    fn app11_generated_websites(label in "[a-z]{1,24}", path in "[a-z0-9]{1,30}") {
        let raw = format!("{label}.example/{path}");
        let expected = format!("https://{raw}");
        prop_assert_eq!(normalize_website(&raw), Ok(Some(expected.clone())));
        prop_assert_eq!(normalize_website(&expected), Ok(Some(expected.clone())));
        for bad in [' ', '\n', '\0', '\\', '\u{2003}'] {
            let unsafe_url = format!("{expected}{bad}end");
            prop_assert!(normalize_website(&unsafe_url).is_err());
        }
    }

    #[test]
    fn app11_private_ranges(a in any::<u8>(), b in any::<u8>(), c in any::<u8>(), n in 16u8..=31) {
        for ip in [
            format!("127.{a}.{b}.{c}"), format!("10.{a}.{b}.{c}"),
            format!("0.{a}.{b}.{c}"), format!("172.{n}.{b}.{c}"),
            format!("192.168.{b}.{c}"), format!("169.254.{b}.{c}"),
        ] {
            let raw = format!("https://{ip}/shop");
            prop_assert!(normalize_website(&raw).is_err(), "{}", raw);
        }
    }

    #[test]
    fn app11_generated_handles(tail in "[A-Za-z0-9_-]{0,59}") {
        let handle = format!("9{tail}");
        for platform in PLATFORMS {
            for raw in [handle.clone(), format!("@{handle}"), profile_url(platform, &handle)] {
                prop_assert_eq!(normalize_handle(platform, &raw), Ok(Some(handle.clone())));
            }
            for bad in ["..", "\0", "\n", "+", "🍵", " "] {
                let raw = format!("{handle}{bad}x");
                prop_assert!(normalize_handle(platform, &raw).is_err());
            }
        }
    }

    #[test]
    fn app12_arbitrary_website_input(url in any::<String>(), html in hostile_text()) {
        check_site(&extract_website_context(&url, &html));
    }

    #[test]
    fn app12_arbitrary_social_input(
        platform in any::<String>(), handle in any::<String>(),
        html in hostile_text(), xml in prop::option::of(hostile_text()),
    ) {
        for kind in ["instagram", "tiktok", "youtube", platform.as_str()] {
            check_social(&extract_social_context(kind, &handle, &html, xml.as_deref()));
        }
    }

    #[test]
    fn app12_truncated_documents(cut in any::<usize>(), noise in hostile_text()) {
        let mut html = format!("<title>İ🍵</title><h1>茶</h1>{}{}", tiktok_html("茶", "Café"), noise);
        let end = html.char_indices().nth(cut % (html.chars().count() + 1))
            .map_or(html.len(), |(offset, _)| offset);
        html.truncate(end);
        check_site(&extract_website_context(SITE, &html));
        for platform in PLATFORMS {
            check_social(&extract_social_context(platform, "tea", &html, Some(&html)));
        }
    }

    #[test]
    fn app12_fallback_matches_app6(brief in any::<String>()) {
        let result = compose_business_context(&BusinessProfile::default(), &brief);
        match clean_brief(&brief) {
            Ok(expected) => prop_assert_eq!(result, Ok(expected)),
            Err(_) => prop_assert!(result.is_err()),
        }
    }

    #[test]
    fn app12_combined_unicode_budget(n in 1usize..=1800, brief_len in 0usize..=2000) {
        let mut profile = business(true, true);
        profile.site.as_mut().unwrap().excerpt = "🍵".repeat(n);
        profile.socials[0].recent_posts = (0..8)
            .map(|i| format!("{i}{}", "茶".repeat(178))).collect();
        let brief = "界".repeat(brief_len);
        let prompt = compose_business_context(&profile, &brief).unwrap();
        bounded(&prompt, 4000);
        prop_assert!(!prompt.trim().is_empty());
    }
}

