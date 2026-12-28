//! Independent break tests for organic-core, written from RULES.md and CONTRACT.md.
//! Each test states something a user of the app can rely on, with input that real sites, feeds or models send.
//! Expected values are written out by hand. None are computed with the code under test.

use organic_core::{
    compose_business_context, extract_social_context, extract_website_context, link_allowed,
    looks_like_empty_spa, may_use_publik, normalize_handle, normalize_website, parse_ideas,
    replaces, BusinessProfile, Feed, Gate, May, SiteContext, SocialContext,
};
use serde_json::{json, Value};
use std::io::{Cursor, Write};
use std::sync::{mpsc, Arc, Barrier};
use zip::write::SimpleFileOptions;
use zip::{CompressionMethod, ZipWriter};

const DAY: i64 = 86_400;
const NOW: i64 = 1_798_300_000;
const SITE: &str = "https://studio.example";

// ---------- helpers ----------

fn site(html: &str) -> SiteContext {
    extract_website_context(SITE, html)
}

fn chars(s: &str) -> usize {
    s.chars().count()
}

fn ig(html: &str) -> Option<String> {
    site(html).discovered.instagram
}

fn handle(platform: &str, raw: &str) -> Option<String> {
    normalize_handle(platform, raw).ok().flatten()
}

fn instagram_page(og_title: &str, description: &str) -> SocialContext {
    let html = format!(
        r#"<head><meta property="og:title" content="{og_title}"><meta name="description" content="{description}"></head>"#
    );
    extract_social_context("instagram", "teahouse", &html, None)
}

fn tiktok_page(stats: Value) -> SocialContext {
    let data = json!({"__DEFAULT_SCOPE__": {"webapp.user-detail": {"userInfo": {
        "user": {"nickname": "Tea House", "signature": "Brewing tips"}, "stats": stats
    }}}});
    let html = format!(
        r#"<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{data}</script>"#
    );
    extract_social_context("tiktok", "teahouse", &html, None)
}

fn rss(titles: &[&str]) -> Vec<String> {
    let entries: String = titles.iter().map(|t| format!("<entry><title>{t}</title></entry>")).collect();
    let xml = format!("<?xml version=\"1.0\"?><feed><title>Channel</title>{entries}</feed>");
    extract_social_context("youtube", "teahouse", "", Some(&xml)).recent_posts
}

fn zip_of(entries: &[(&str, &[u8])]) -> Vec<u8> {
    let mut cur = Cursor::new(Vec::new());
    let mut w = ZipWriter::new(&mut cur);
    for (name, data) in entries {
        w.start_file(*name, SimpleFileOptions::default().compression_method(CompressionMethod::Deflated)).unwrap();
        w.write_all(data).unwrap();
    }
    w.finish().unwrap();
    cur.into_inner()
}

fn feed(mut body: Value) -> Feed {
    body["schema"] = json!("app-feed/1");
    body["generated_at"] = json!(NOW);
    Feed::open(&zip_of(&[("feed.json", body.to_string().as_bytes())])).expect("a valid feed must open")
}

fn video(id: &str, published_at: Value) -> Value {
    json!({"id": id, "platform": "instagram", "url": format!("https://www.instagram.com/reel/{id}/"),
           "author": "maker", "title": id, "thumb": null, "published_at": published_at, "views": 60_000, "topic": "food"})
}

fn ids(list: &[Value], key: &str) -> Vec<String> {
    list.iter().map(|v| v[key].as_str().unwrap().to_string()).collect()
}

fn known_formats() -> Vec<Value> {
    ["fmt_1", "fmt_2", "fmt_3", "fmt_4"].iter().map(|id| json!({"format_id": id, "format_label": id})).collect()
}

fn idea(id: &str, title: &str) -> Value {
    json!({"format_id": id, "title": title, "hook": "Watch this pour", "shots": ["Film the cup"]})
}

// ---------- context: page title, description, headings ----------

#[test]
fn title_ignores_an_icon_title_that_comes_before_the_page_title() {
    let s = site("<body><svg><title>Cart icon</title><path d='M0 0'/></svg></body><title>Cedar Ceramics</title>");
    assert_eq!(s.title, "Cedar Ceramics");
}

#[test]
fn title_falls_back_to_og_title_when_the_only_title_tag_is_inside_an_icon() {
    let s = site(r#"<meta property="og:title" content="Cedar Ceramics"><body><svg><title>Menu</title></svg><p>Hi</p>"#);
    assert_eq!(s.title, "Cedar Ceramics");
}

#[test]
fn title_and_description_ignore_commented_out_markup() {
    let s = site(
        r#"<head><!-- <title>Theme Demo</title><meta name="description" content="Demo shop text"> -->
           <title>Cedar Ceramics</title><meta name="description" content="Handmade bowls"></head>"#,
    );
    assert_eq!((s.title.as_str(), s.description.as_str()), ("Cedar Ceramics", "Handmade bowls"));
}

#[test]
fn title_keeps_a_heart_written_as_less_than_three() {
    // Inside <title> a "<" that starts no tag is plain text in every browser.
    assert_eq!(site("<title>We <3 Coffee | Roast Bar</title>").title, "We <3 Coffee | Roast Bar");
}

#[test]
fn excerpt_keeps_text_after_a_less_than_sign_that_starts_no_tag() {
    let s = site("<body><p>Lunch < 10 dollars every weekday</p><p>Open late</p></body>");
    assert!(s.excerpt.contains("10 dollars every weekday"), "{:?}", s.excerpt);
    assert!(s.excerpt.contains("Open late"), "{:?}", s.excerpt);
}

#[test]
fn description_may_contain_a_greater_than_sign() {
    let s = site(r#"<meta name="description" content="Fresh > frozen. Pasta made daily in Leeds.">"#);
    assert_eq!(s.description, "Fresh > frozen. Pasta made daily in Leeds.");
}

#[test]
fn attribute_text_never_leaks_into_the_excerpt_or_headings() {
    let s = site(r#"<body><h1 data-anim="x>leakone">Cedar</h1><a title="next > leaktwo" href="/s">Shop</a></body>"#);
    assert_eq!(s.headings, vec!["Cedar"]);
    assert!(!s.excerpt.contains("leak"), "{:?}", s.excerpt);
}

#[test]
fn description_is_read_when_the_tag_also_has_data_attributes() {
    let s = site(r#"<meta data-name="seo" name="description" data-content="0" content="Handmade bowls">"#);
    assert_eq!(s.description, "Handmade bowls");
}

#[test]
fn description_survives_attribute_order_single_quotes_and_mixed_case() {
    let s = site(r#"<META CONTENT='Bowls &amp; "big" mugs' NAME='Description'>"#);
    assert_eq!(s.description, r#"Bowls & "big" mugs"#);
}

#[test]
fn one_unclosed_heading_does_not_lose_every_later_heading() {
    let s = site("<h1>Cedar Studio<p>Welcome</p><h2>Pottery classes</h2><h2>Gift cards</h2>");
    for want in ["Pottery classes", "Gift cards"] {
        assert!(s.headings.iter().any(|h| h == want), "{want} missing from {:?}", s.headings);
    }
}

#[test]
fn repeated_carousel_headings_do_not_push_out_the_real_ones() {
    let html = format!("{}<h2>Opening hours</h2>", "<h2>Sale</h2>".repeat(20));
    assert_eq!(site(&html).headings, vec!["Sale", "Opening hours"]);
}

#[test]
fn uppercase_and_mixed_case_tags_are_handled_like_lowercase() {
    let s = site(
        "<TITLE>Cedar</TITLE><SCRIPT>hiddenA</SCRIPT><Style>hiddenB</sTYLE><NoScript>hiddenC</NOSCRIPT>\
         <H1 CLASS=\"x\">Bowls</H1><P>Visible words</P>",
    );
    assert_eq!(s.title, "Cedar");
    assert_eq!(s.headings, vec!["Bowls"]);
    assert!(s.excerpt.contains("Visible words") && !s.excerpt.contains("hidden"), "{:?}", s.excerpt);
}

// ---------- context: hidden blocks ----------

#[test]
fn a_self_closed_svg_does_not_swallow_the_rest_of_the_page() {
    let s = site(r#"<body><svg class="logo"/><h1>Cedar Studio</h1><p>Pottery classes in Leeds</p></body>"#);
    assert_eq!(s.headings, vec!["Cedar Studio"]);
    assert!(s.excerpt.contains("Pottery classes in Leeds"), "{:?}", s.excerpt);
}

#[test]
fn text_inside_a_nested_svg_stays_hidden() {
    let s = site("<p>Before</p><svg><svg><text>artA</text></svg><text>artB</text></svg><p>After</p>");
    assert!(s.excerpt.contains("Before") && s.excerpt.contains("After"), "{:?}", s.excerpt);
    assert!(!s.excerpt.contains("art"), "{:?}", s.excerpt);
}

#[test]
fn unclosed_comment_or_script_hides_its_text_but_keeps_what_came_before() {
    for tail in ["<!-- todo secret", "<script>var secret = 1;", "<style>.secret{", "<SVG><text>secret"] {
        let s = site(&format!("<h1>Cedar</h1><p>Bowls 🍵</p>{tail}"));
        assert_eq!(s.headings, vec!["Cedar"], "{tail}");
        assert!(s.excerpt.contains("Bowls 🍵") && !s.excerpt.contains("secret"), "{tail}: {:?}", s.excerpt);
    }
}

#[test]
fn a_script_that_builds_markup_does_not_make_headings() {
    let s = site("<script>el.innerHTML = '<h1>Loading</h1>';</script><h1>Cedar</h1><!-- <h2>Old</h2> -->");
    assert_eq!(s.headings, vec!["Cedar"]);
}

// ---------- context: entities ----------

#[test]
fn numeric_entities_decode_and_broken_ones_stay_as_written() {
    for (raw, want) in [
        ("Tea &#x1F375; time", "Tea 🍵 time"),
        ("Tea &#127861; time", "Tea 🍵 time"),
        ("Joe&#x27;s &#39;best&#39;", "Joe's 'best'"),
        ("Bed & Breakfast", "Bed & Breakfast"),
        ("R&B; soul &foo; more", "R&B; soul &foo; more"),
        ("Bad &#xD800; and &#99999999; end", "Bad &#xD800; and &#99999999; end"),
        ("ends with &", "ends with &"),
        ("茶&茶茶茶茶茶;", "茶&茶茶茶茶茶;"),
    ] {
        assert_eq!(site(&format!("<title>{raw}</title>")).title, want, "{raw}");
    }
}

#[test]
fn double_encoded_entities_are_decoded_once_only() {
    // A page that teaches HTML shows the characters &quot; to its reader.
    let html = r#"<title>Use &amp;quot; here</title><meta name="description" content="Use &amp;lt;b&amp;gt; here"><p>Use &amp;amp; here</p>"#;
    let s = site(html);
    assert_eq!(s.title, "Use &quot; here");
    assert_eq!(s.description, "Use &lt;b&gt; here");
    assert!(s.excerpt.contains("Use &amp; here"), "{:?}", s.excerpt);
}

#[test]
fn everyday_named_entities_do_not_reach_the_prompt_as_code() {
    let s = site("<title>Joe&rsquo;s Caf&eacute;</title>");
    assert_eq!(s.title.replace('\u{2019}', "'"), "Joe's Café");
}

// ---------- context: limits with multi-byte text ----------

#[test]
fn limits_count_characters_and_never_cut_text_that_fits() {
    for unit in ["🍵", "茶", "é", "\u{0915}\u{093F}"] {
        let per = chars(unit);
        let fits = unit.repeat(160 / per);
        assert_eq!(site(&format!("<title>{fits}</title>")).title, fits, "exactly 160 must stay whole");
        let over = unit.repeat(200);
        let cut = site(&format!("<title>{over}</title>")).title;
        assert_eq!(chars(&cut), 160, "{unit}");
        assert!(over.starts_with(&cut), "a cut title must be the start of the real one");
    }
}

#[test]
fn excerpt_limit_is_exact_at_every_byte_alignment() {
    for shift in 0..8 {
        let words = format!("{}{}", "a".repeat(shift), "🍵茶é".repeat(700));
        let s = site(&format!("<p>{words}</p>"));
        assert_eq!(chars(&s.excerpt), 1_800, "shift {shift}");
        assert!(words.starts_with(&s.excerpt), "shift {shift}");
    }
}

// ---------- context: discovery of social links ----------

#[test]
fn lookalike_domains_are_not_the_brands_instagram() {
    for host in ["notinstagram.com", "myinstagram.com", "www.fake-instagram.com"] {
        assert_eq!(ig(&format!(r#"<a href="https://{host}/foo">x</a>"#)), None, "{host}");
    }
}

#[test]
fn a_lookalike_link_does_not_hide_the_real_profile() {
    let html = r#"<a href="https://notinstagram.com/foo">x</a><a href="https://instagram.com/realbrand">IG</a>"#;
    assert_eq!(ig(html).as_deref(), Some("realbrand"));
}

#[test]
fn an_embedded_instagram_post_does_not_become_the_handle_embed_js() {
    // The official embed snippet, followed by the footer link of the brand.
    let html = r#"<blockquote class="instagram-media" data-instgrm-permalink="https://www.instagram.com/p/C1abcDEf/"></blockquote>
        <script async src="//www.instagram.com/embed.js"></script>
        <footer><a href="https://www.instagram.com/cedarstudio/">Follow us</a></footer>"#;
    assert_eq!(ig(html).as_deref(), Some("cedarstudio"));
}

#[test]
fn instagram_image_and_help_hosts_are_not_profiles() {
    for url in [
        "https://scontent-lax3-1.cdninstagram.com/v/t51.2885-15/photo.jpg",
        "https://help.instagram.com/519522125107875",
    ] {
        let html = format!(r#"<img src="{url}"><a href="https://instagram.com/cedarstudio">IG</a>"#);
        assert_eq!(ig(&html).as_deref(), Some("cedarstudio"), "{url}");
    }
}

#[test]
fn story_and_tv_links_are_not_profiles() {
    for path in ["stories/highlights/1789/", "tv/C1abcDEf/"] {
        let html = format!(r#"<a href="https://instagram.com/{path}">x</a><a href="https://instagram.com/cedarstudio">IG</a>"#);
        assert_eq!(ig(&html).as_deref(), Some("cedarstudio"), "{path}");
    }
}

#[test]
fn a_handle_at_the_end_of_a_sentence_has_no_full_stop() {
    assert_eq!(ig("<p>Find us at instagram.com/cedarstudio.</p>").as_deref(), Some("cedarstudio"));
}

#[test]
fn a_commented_out_theme_link_is_not_the_brand() {
    let html = r#"<!-- <a href="https://instagram.com/themeforest">IG</a> --><a href="https://instagram.com/cedarstudio">IG</a>"#;
    assert_eq!(ig(html).as_deref(), Some("cedarstudio"));
}

#[test]
fn discovery_reads_mixed_case_hosts_and_passes_over_posts() {
    let d = site(
        r#"<a href="https://www.instagram.com/p/123">post</a><a href="HTTPS://WWW.INSTAGRAM.COM/Real.Brand/?hl=en">IG</a>
           <a href='https://www.tiktok.com/@brand/'>TT</a><a href="https://youtube.com/watch?v=1">v</a>
           <a href="https://m.youtube.com/@BrandTV/videos">YT</a>"#,
    )
    .discovered;
    assert_eq!(d.instagram.as_deref(), Some("Real.Brand"));
    assert_eq!(d.tiktok.as_deref(), Some("brand"));
    assert_eq!(d.youtube.as_deref(), Some("BrandTV"));
}

// ---------- context: addresses and handles typed by a person ----------

#[test]
fn website_keeps_path_case_and_lowercases_only_the_host() {
    assert_eq!(
        normalize_website("HTTPS://Studio.Example/Shop/Tea?Size=XL#Top").unwrap().as_deref(),
        Some("https://studio.example/Shop/Tea?Size=XL#Top")
    );
}

#[test]
fn website_without_scheme_may_carry_a_link_in_its_query() {
    assert_eq!(
        normalize_website("studio.example/go?next=https://shop.example/a").unwrap().as_deref(),
        Some("https://studio.example/go?next=https://shop.example/a")
    );
}

#[test]
fn short_forms_of_loopback_and_private_addresses_are_refused() {
    // curl and browsers read 127.1 as 127.0.0.1. APP11 refuses 127.* and 10.*.
    for raw in ["127.1", "http://127.0.1/", "10.1", "0x7f.0.0.1", "0177.0.0.1"] {
        assert!(normalize_website(raw).is_err(), "{raw} was accepted as a public website");
    }
}

#[test]
fn ipv4_range_edges_are_exact() {
    for bad in ["172.16.0.1", "172.31.255.254", "100.64.0.1", "255.255.255.255", "224.0.0.1"] {
        assert!(normalize_website(bad).is_err(), "{bad}");
    }
    for good in ["172.15.0.1", "172.32.0.1", "11.0.0.1", "126.255.255.255", "128.0.0.1", "8.8.8.8"] {
        assert!(normalize_website(good).unwrap().is_some(), "{good}");
    }
}

#[test]
fn handle_from_mobile_link_with_tracking_keeps_its_case() {
    assert_eq!(handle("instagram", "https://m.instagram.com/Cedar.Studio?igsh=MzRl&utm=qr#x").as_deref(), Some("Cedar.Studio"));
    assert_eq!(handle("tiktok", "HTTPS://M.TikTok.com/@CedarTok/video/7300?lang=en").as_deref(), Some("CedarTok"));
    assert!(normalize_handle("instagram", "https://notinstagram.com/cedar").is_err());
}

#[test]
fn tiktok_share_links_are_not_taken_for_a_handle() {
    // The app's Share button gives these. The path is a random code, so pulling it reads a stranger or nobody.
    for raw in ["https://vm.tiktok.com/ZMhAbCdEf/", "https://www.tiktok.com/t/ZT8abcdEF/", "https://www.tiktok.com/tag/coffee"] {
        assert!(normalize_handle("tiktok", raw).is_err(), "{raw} gave {:?}", normalize_handle("tiktok", raw));
    }
}

#[test]
fn system_pages_are_not_taken_for_a_handle() {
    for (platform, raw, wrong) in [
        ("instagram", "https://www.instagram.com/stories/cedarstudio/3141/", "stories"),
        ("instagram", "https://www.instagram.com/tv/C1abcDEf/", "tv"),
        ("youtube", "https://www.youtube.com/playlist?list=PL123", "playlist"),
        ("youtube", "https://www.youtube.com/results?search_query=tea", "results"),
    ] {
        assert_ne!(handle(platform, raw).as_deref(), Some(wrong), "{raw}");
    }
}

#[test]
fn the_platform_address_alone_is_not_a_handle() {
    for (platform, raw) in [("instagram", "instagram.com"), ("tiktok", "tiktok.com"), ("youtube", "youtube.com")] {
        assert!(normalize_handle(platform, &format!("https://{raw}")).is_err(), "https form of {raw}");
        assert!(normalize_handle(platform, raw).is_err(), "{raw} was saved as a handle");
    }
}

// ---------- context: social profiles ----------

#[test]
fn instagram_bio_keeps_dashes_quotes_and_emoji() {
    let s = instagram_page(
        "Tea House 🍵 (@teahouse) &#x2022; Instagram photos and videos",
        "1,234 Followers, 45 Following, 67 Posts - Tea House 🍵 (@teahouse) on Instagram: &quot;Leeds - loose leaf 🍃 - &quot;slow&quot; tea bar&quot;",
    );
    assert_eq!(s.display_name, "Tea House 🍵");
    assert_eq!(s.stats, "1,234 Followers, 45 Following, 67 Posts");
    assert_eq!(s.bio, "Leeds - loose leaf 🍃 - \"slow\" tea bar");
}

#[test]
fn instagram_bio_that_ends_with_a_quoted_word_keeps_its_quote() {
    let s = instagram_page(
        "Tea House (@teahouse)",
        "12 Followers, 4 Following, 6 Posts - Tea House (@teahouse) on Instagram: &quot;Home of the &quot;big cup&quot;&quot;",
    );
    assert_eq!(s.bio, "Home of the \"big cup\"");
}

#[test]
fn instagram_description_without_counts_keeps_its_first_half() {
    let s = instagram_page("Tea House", "Loose leaf tea bar in Leeds - open daily");
    assert!(s.bio.contains("Loose leaf tea bar in Leeds"), "{:?}", s.bio);
}

#[test]
fn instagram_login_page_is_not_read_as_the_business() {
    let s = instagram_page(
        "Instagram",
        "Create an account or log in to Instagram - A simple, fun &amp; creative way to capture, edit &amp; share photos, videos &amp; messages with friends &amp; family.",
    );
    assert_eq!(s.bio, "", "the login text of Instagram became the bio of the business");
}

#[test]
fn tiktok_counts_round_up_to_the_next_unit() {
    let s = tiktok_page(json!({"followerCount": 999_999, "heartCount": 1_500_000, "videoCount": 12}));
    assert!(!s.stats.contains("1000.0K"), "{}", s.stats);
    assert!(s.stats.contains("1.5M Likes") && s.stats.contains("12 Videos"), "{}", s.stats);
}

#[test]
fn tiktok_never_reports_negative_likes() {
    // TikTok's 32-bit like count wraps below zero for the largest accounts.
    let s = tiktok_page(json!({"followerCount": 5_000, "heartCount": -1_794_967_296i64, "videoCount": 10}));
    assert!(s.stats.contains("5.0K Followers"), "{}", s.stats);
    assert!(!s.stats.contains('-'), "{}", s.stats);
}

#[test]
fn tiktok_with_broken_or_odd_json_falls_back_to_the_page_tags() {
    let head = r#"<meta property="og:title" content="Tea House on TikTok"><meta name="description" content="Brewing 茶 tips">"#;
    for data in ["{\"__DEFAULT_SCOPE__\": {", "", "null", "[]", r#"{"__DEFAULT_SCOPE__":{"webapp.user-detail":{"userInfo":[1]}}}"#] {
        let html = format!(r#"{head}<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{data}</script>"#);
        let s = extract_social_context("tiktok", "teahouse", &html, None);
        assert_eq!((s.display_name.as_str(), s.bio.as_str(), s.stats.as_str()), ("Tea House on TikTok", "Brewing 茶 tips", ""), "{data}");
    }
}

#[test]
fn youtube_feed_titles_keep_entities_and_unicode() {
    assert_eq!(rss(&["Tea &amp; cake &#39;24", "I &lt;3 matcha 🍵", "茶の淹れ方"]), vec!["Tea & cake '24", "I <3 matcha 🍵", "茶の淹れ方"]);
}

#[test]
fn feed_titles_in_cdata_are_read() {
    assert_eq!(rss(&["<![CDATA[Cold brew & \"slow\" tea]]>", "Matcha basics"]), vec!["Cold brew & \"slow\" tea", "Matcha basics"]);
}

fn youtube_item(title_json: &str) -> String {
    format!(r#"{{"title":{{"runs":[{{"text":"{title_json}"}}]}},"navigationEndpoint":{{"watchEndpoint":{{"videoId":"a"}}}}}}"#)
}

#[test]
fn youtube_page_titles_decode_json_escapes_when_the_feed_is_missing_or_empty() {
    let html = format!(
        r#"<script>var ytInitialData = [{},{},{{"title":{{"runs":[{{"text":"Playlists"}}]}}}}]</script>"#,
        youtube_item(r#"The \"slow\" pour \u0026 why"#),
        youtube_item(r#"\ud83c\udf75 茶 C:\\brew"#)
    );
    for xml in [None, Some(""), Some("<html><title>503</title></html>")] {
        let posts = extract_social_context("youtube", "teahouse", &html, xml).recent_posts;
        assert_eq!(posts, vec!["The \"slow\" pour & why", "🍵 茶 C:\\brew"], "{xml:?}");
    }
}

#[test]
fn youtube_uses_the_channels_own_id_and_not_a_featured_channel() {
    let own = "UCownownownownownownown0";
    let other = "UCotherotherotherother00";
    let html = format!(r#"<script>{{"featured":{{"browseId":"{other}"}},"metadata":{{"externalId":"{own}"}}}}</script>"#);
    assert_eq!(extract_social_context("youtube", "teahouse", &html, None).channel_id.as_deref(), Some(own));
}

// ---------- context: the text that goes to the AI ----------

fn cedar_profile() -> BusinessProfile {
    BusinessProfile {
        site: Some(SiteContext { url: SITE.into(), title: "Cedar Studio".into(), ..Default::default() }),
        ..Default::default()
    }
}

#[test]
fn the_users_note_is_never_cut_by_a_huge_website() {
    let mut p = cedar_profile();
    let s = p.site.as_mut().unwrap();
    s.description = "説明".repeat(200);
    s.headings = (0..8).map(|i| format!("{i}{}", "見".repeat(139))).collect();
    s.excerpt = "🍵 ".repeat(900);
    for n in [1usize, 9, 10, 1_999, 2_000] {
        let note = format!("{}Ω", "🎯".repeat(n - 1));
        let out = compose_business_context(&p, &note).unwrap();
        assert!(chars(&out) <= 4_000, "{n}: {}", chars(&out));
        assert!(out.ends_with(&note), "note of {n} was cut");
        assert!(out.contains("Cedar Studio"), "note of {n} pushed the business out");
    }
    assert!(compose_business_context(&p, &"🎯".repeat(2_001)).is_err());
}

#[test]
fn nothing_is_cut_until_the_text_really_reaches_4000_characters() {
    // The last character of the last fact marks the point where cutting starts.
    let (mut whole, mut cut) = (0, 0);
    for n in 3_800..4_100 {
        let mut p = cedar_profile();
        p.socials.push(SocialContext {
            platform: "instagram".into(), handle: "cedar".into(),
            bio: format!("{}Ω", "茶".repeat(n)), ..Default::default()
        });
        let out = compose_business_context(&p, "").unwrap();
        assert!(chars(&out) <= 4_000);
        if out.contains('Ω') { whole += 1 } else { cut += 1; assert_eq!(chars(&out), 4_000, "cut too early at {n}") }
    }
    assert!(whole > 0 && cut > 0, "the loop must cross the limit: {whole} whole, {cut} cut");
}

#[test]
fn a_profile_with_only_blank_fields_still_needs_a_real_brief() {
    let blank_site = BusinessProfile {
        site: Some(SiteContext { url: SITE.into(), title: " \t".into(), description: "\n".into(), excerpt: "\u{2003}".into(), ..Default::default() }),
        socials: vec![SocialContext { platform: "tiktok".into(), handle: "cedar".into(), bio: "  ".into(), ..Default::default() }],
        ..Default::default()
    };
    assert!(compose_business_context(&blank_site, "").is_err());
    assert_eq!(compose_business_context(&blank_site, "  mobile dog   grooming ").unwrap(), "mobile dog grooming");
}

#[test]
fn blank_headings_or_posts_do_not_count_as_business_facts() {
    let heading = BusinessProfile {
        site: Some(SiteContext { url: SITE.into(), headings: vec!["  ".into(), "\n".into()], ..Default::default() }),
        ..Default::default()
    };
    let post = BusinessProfile {
        socials: vec![SocialContext { platform: "youtube".into(), handle: "cedar".into(), recent_posts: vec![" ".into()], ..Default::default() }],
        ..Default::default()
    };
    for p in [heading, post] {
        let out = compose_business_context(&p, "");
        assert!(out.is_err(), "an AI call would be paid for with no facts: {out:?}");
    }
}

// ---------- context: single page apps ----------

#[test]
fn a_default_react_shell_with_a_description_is_still_an_empty_shell() {
    let html = r#"<!doctype html><html><head><title>Roast &amp; Co</title>
        <meta name="description" content="Web site created using create-react-app"/></head>
        <body><noscript>You need to enable JavaScript to run this app.</noscript><div id="root"></div>
        <script src="/static/js/main.js"></script></body></html>"#;
    assert!(looks_like_empty_spa(&site(html), html), "no visible text at all, so the page needs rendering");
}

#[test]
fn real_pages_are_not_sent_to_the_renderer_and_bare_shells_are() {
    let shell = r#"<title>App</title><div id="root"></div><SCRIPT type="module" src="/a.js"></SCRIPT>"#;
    assert!(looks_like_empty_spa(&site(shell), shell));
    let script_free = "<title>Bakery</title><p>Open 9 to 5</p>";
    assert!(!looks_like_empty_spa(&site(script_free), script_free));
    let small = "<title>Bakery</title><h1>Leeds Bakery</h1><p>Open 9 to 5</p><script src='/stats.js'></script>";
    assert!(!looks_like_empty_spa(&site(small), small));
}

// ---------- feed ----------

#[test]
fn feed_lists_of_the_wrong_type_give_empty_pages_and_no_crash() {
    for wrong in [json!(null), json!({}), json!("x"), json!(7), json!(true), json!([1, "x", null, [], {}])] {
        let f = feed(json!({"formats": wrong, "edits": wrong, "videos": wrong, "footage_types": wrong}));
        assert!(f.formats(NOW, 21, None).is_empty(), "{wrong}");
        assert!(f.edits(NOW, "talking_head_selfie").is_empty(), "{wrong}");
        assert!(f.videos(NOW, 21, None, None).is_empty(), "{wrong}");
    }
}

#[test]
fn one_damaged_card_does_not_hide_its_neighbours() {
    let good = |id: &str| json!({"format_id": id, "evidence": {"status": "early"}, "examples": [video("v", json!(NOW - DAY))]});
    let f = feed(json!({"formats": [
        good("a"), {"format_id": "no_examples"}, {"format_id": "text", "examples": "v"},
        {"format_id": "object", "examples": {"0": video("v", json!(NOW))}}, "junk",
        {"format_id": "bad_videos", "examples": [null, 3, "v", {}]}, good("b")
    ]}));
    assert_eq!(ids(&f.formats(NOW, 21, None), "format_id"), ["a", "b"]);
}

#[test]
fn extreme_or_odd_dates_are_never_shown_and_never_crash() {
    let odd = [json!(i64::MIN), json!(i64::MAX), json!(u64::MAX), json!(-1), json!(0), json!(1.5), json!("1798300000"), json!(null), json!([NOW]), json!(NOW + 1)];
    let mut list: Vec<Value> = odd.iter().enumerate().map(|(i, d)| video(&format!("odd{i}"), d.clone())).collect();
    list.push(video("fresh", json!(NOW)));
    let f = feed(json!({"videos": list, "formats": [{"format_id": "f", "examples": list}]}));
    assert_eq!(ids(&f.videos(NOW, u32::MAX, None, None), "id"), ["fresh"]);
    assert_eq!(ids(f.formats(NOW, u32::MAX, None)[0]["examples"].as_array().unwrap(), "id"), ["fresh"]);
    // By hand: only the videos dated 0 to 21 days before each clock.
    let at_clock: [(i64, &[&str]); 4] = [(i64::MIN, &["odd0"]), (-1, &["odd3"]), (0, &["odd3", "odd4"]), (i64::MAX, &["odd1"])];
    for (clock, want) in at_clock {
        assert_eq!(ids(&f.videos(clock, 21, None, None), "id"), want, "clock {clock}");
    }
}

#[test]
fn zero_days_means_this_second_and_huge_days_means_three_weeks() {
    let f = feed(json!({"videos": [
        video("now", json!(NOW)), video("second_ago", json!(NOW - 1)),
        video("edge", json!(NOW - 21 * DAY)), video("too_old", json!(NOW - 21 * DAY - 1))
    ]}));
    assert_eq!(ids(&f.videos(NOW, 0, None, None), "id"), ["now"]);
    for days in [21, 22, u32::MAX] {
        assert_eq!(ids(&f.videos(NOW, days, None, None), "id"), ["now", "second_ago", "edge"], "{days}");
    }
}

#[test]
fn platform_filter_looks_past_six_examples_of_another_platform() {
    let mut examples: Vec<Value> = (0..7).map(|i| video(&format!("ig{i}"), json!(NOW))).collect();
    let mut tt = video("tt", json!(NOW));
    tt["platform"] = json!("tiktok");
    examples.push(tt);
    let f = feed(json!({"formats": [{"format_id": "f", "examples": examples}]}));
    let cards = f.formats(NOW, 21, Some("tiktok"));
    assert_eq!(ids(cards[0]["examples"].as_array().unwrap(), "id"), ["tt"]);
    assert!(f.formats(NOW, 21, Some("TikTok")).is_empty(), "the platform is an exact match");
}

#[test]
fn unrelated_files_count_towards_the_unpacked_limit_wherever_they_are() {
    let doc = json!({"schema": "app-feed/1", "generated_at": NOW}).to_string();
    let part = vec![0u8; 32_000_000];
    let last = vec![0u8; 32_000_000 - doc.len()];
    let mut entries: Vec<(&str, &[u8])> = vec![("a.bin", &part), ("feed.json", doc.as_bytes()), ("notes/b.bin", &part), ("c.bin", &last)];
    assert!(Feed::open(&zip_of(&entries)).is_ok(), "exactly 96,000,000 bytes is allowed");
    entries.push(("d.bin", b"x"));
    assert!(Feed::open(&zip_of(&entries)).is_err(), "one byte more is not");
}

#[test]
fn replaces_holds_at_the_ends_of_the_clock() {
    assert!(replaces(5, i64::MAX, i64::MAX - DAY), "exactly one day ahead");
    assert!(!replaces(5, i64::MAX, i64::MAX - DAY - 1), "one second over a day ahead");
    assert!(replaces(5, i64::MAX, i64::MAX));
    assert!(!replaces(i64::MAX, i64::MAX, i64::MAX));
    assert!(replaces(i64::MIN, 1, 0));
}

// ---------- ideas ----------

#[test]
fn braces_in_the_words_before_the_answer_do_no_harm() {
    let reply = format!("I filled {{brand}} and {{\"a\": {{\"b\": 1}}}} first.\n```json\n{}\n```\nDone {{ok}}", json!({"ideas": [idea("fmt_1", "Pour")]}));
    assert_eq!(parse_ideas(&reply, &known_formats()).unwrap()[0].title, "Pour");
}

#[test]
fn an_empty_or_example_block_before_the_real_answer_is_passed_over() {
    let real = json!({"ideas": [idea("fmt_1", "First pour"), idea("fmt_2", "Closing time")]});
    for first in [
        r#"{"ideas":[]}"#,
        r#"{"ideas":[{"format_id":"...","title":"...","hook":"...","shots":["..."]}]}"#,
    ] {
        let reply = format!("The shape is {first}\n\nMy answer:\n{real}");
        let got = parse_ideas(&reply, &known_formats());
        assert!(got.as_ref().is_ok_and(|i| i.len() == 2), "after {first}: {got:?}");
    }
}

#[test]
fn a_long_preamble_with_many_braces_does_not_lose_the_answer() {
    let reply = format!("{}\n{}", "Try {brand} here. ".repeat(60), json!({"ideas": [idea("fmt_1", "Pour")]}));
    assert!(parse_ideas(&reply, &known_formats()).is_ok(), "APP7 allows text around the JSON");
}

#[test]
fn unusable_ideas_are_dropped_and_the_good_ones_kept_in_order() {
    let mut no_shots = idea("fmt_1", "a"); no_shots["shots"] = json!([]);
    let mut odd_shots = idea("fmt_2", "b"); odd_shots["shots"] = json!([1, null, {"t": "x"}, "  ", "Real shot"]);
    let mut text_shots = idea("fmt_3", "c"); text_shots["shots"] = json!("Film it");
    let reply = json!({"ideas": [
        no_shots, "junk", null, {"title": "no id"}, idea("invented", "x"), odd_shots, text_shots,
        idea("fmt_2", "second fmt_2"), idea("fmt_4", "\u{0}\n "), idea("fmt_1", "good after bad")
    ]}).to_string();
    let got = parse_ideas(&reply, &known_formats()).unwrap();
    let seen: Vec<(&str, &str)> = got.iter().map(|i| (i.format_id.as_str(), i.title.as_str())).collect();
    assert_eq!(seen, [("fmt_2", "b"), ("fmt_1", "good after bad")]);
    assert_eq!(got[0].shots, ["Real shot"]);
}

#[test]
fn long_unicode_ideas_are_cut_by_character_and_stay_the_same_text() {
    let long = "👩‍🍳é茶".repeat(200);
    let reply = json!({"ideas": [{"format_id": "fmt_1", "title": long, "hook": long, "shots": vec![long.clone(); 9]}]}).to_string();
    let got = parse_ideas(&reply, &known_formats()).unwrap().remove(0);
    assert_eq!((chars(&got.title), chars(&got.hook), got.shots.len()), (120, 300, 6));
    for part in [&got.title, &got.hook, &got.shots[5]] {
        assert!(long.starts_with(part.as_str()));
    }
}

#[test]
fn a_reply_that_stops_halfway_is_an_error_and_not_a_crash() {
    let full = json!({"ideas": [idea("fmt_1", "Première 🍵")]}).to_string();
    for (cut, _) in full.char_indices() {
        assert!(parse_ideas(&full[..cut], &known_formats()).is_err(), "cut at {cut}");
    }
    assert!(parse_ideas(&"{\"a\":".repeat(20_000), &known_formats()).is_err());
}

// ---------- access ----------

#[test]
fn the_gate_shows_other_threads_the_last_press() {
    let gate = Arc::new(Gate::new());
    let barrier = Arc::new(Barrier::new(8));
    let workers: Vec<_> = (0..8).map(|n| {
        let (g, b) = (gate.clone(), barrier.clone());
        std::thread::spawn(move || {
            b.wait();
            for i in 0..5_000 { if (i + n) % 2 == 0 { g.open() } else { g.close() } let _ = g.check(); }
        })
    }).collect();
    for w in workers { w.join().unwrap(); }
    let (to_reader, inbox) = mpsc::channel::<bool>();
    let (answer, answers) = mpsc::channel::<bool>();
    let g = gate.clone();
    let reader = std::thread::spawn(move || for _ in inbox { answer.send(g.check().is_ok()).unwrap(); });
    for i in 0..2_000 {
        let open = i % 3 != 0;
        if open { gate.open() } else { gate.close() }
        to_reader.send(open).unwrap();
        assert_eq!(answers.recv().unwrap(), open, "press {i}");
    }
    drop(to_reader);
    reader.join().unwrap();
}

#[test]
fn only_a_plain_zero_grant_lets_publik_pay() {
    let wallet = |grant: &str| serde_json::from_str::<Value>(&format!(r#"{{"claim_state":"claimed","balance_micros":900,{grant}}}"#)).unwrap();
    assert_eq!(may_use_publik(&wallet(r#""grant":{"remaining_micros":0}"#)), May::Yes);
    for more in ["1", "9223372036854775807", "9223372036854775808", "18446744073709551615"] {
        assert_eq!(may_use_publik(&wallet(&format!(r#""grant":{{"remaining_micros":{more}}}"#))), May::Fellowship, "{more}");
    }
    for odd in [
        r#""x":1"#, r#""grant":null"#, r#""grant":0"#, r#""grant":[0]"#, r#""grant":{}"#, r#""grant":{"remaining_micros":null}"#,
        r#""grant":{"remaining_micros":"0"}"#, r#""grant":{"remaining_micros":0.5}"#, r#""grant":{"remaining_micros":-1}"#,
        r#""grant":{"remaining_micros":false}"#, r#""grant":{"remaining_micros":1e30}"#,
    ] {
        assert_eq!(may_use_publik(&wallet(odd)), May::Unknown, "{odd}");
    }
    for state in [json!("Claimed"), json!("unclaimed"), json!(true), json!(null)] {
        assert_eq!(may_use_publik(&json!({"claim_state": state, "grant": {"remaining_micros": 0}})), May::Unknown, "{state}");
    }
}

#[test]
fn links_from_the_feed_open_and_odd_hosts_do_not() {
    for good in [
        "https://www.tiktok.com/@brand/video/73?lang=en", "HTTPS://WWW.INSTAGRAM.COM/reel/C1/", "https://youtu.be?v=1",
        "https://youtube.com#top", "https://m.youtube.com/shorts/x?u=a@b:9", "https://instagram.com/reel/茶/",
    ] {
        assert!(link_allowed(good), "{good}");
    }
    for bad in [
        "https://instagram.com./reel/1", "https://.instagram.com/", "https://www..instagram.com/", "https://me@instagram.com/",
        "https://instagram.com:443/", "https://notinstagram.com/", "https://instagram.com.evil.example/", "https://evil.example/?instagram.com",
        "https://evil.example#instagram.com", "http://instagram.com/", "https:/instagram.com/", " https://instagram.com/", "https://", "",
        "https:/🍵/instagram.com",
    ] {
        assert!(!link_allowed(bad), "{bad}");
    }
}
