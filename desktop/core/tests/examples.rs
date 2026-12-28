use std::io::{Cursor, Write};

use organic_core::{
    clean_brief, ideas_prompt, link_allowed, may_use_publik, parse_ideas, replaces, Feed, Gate,
    May,
};
use serde_json::{json, Value};
use zip::write::SimpleFileOptions;
use zip::{CompressionMethod, ZipWriter};

const DAY: i64 = 86_400;

fn build_zip(entries: &[(&str, &[u8], CompressionMethod)]) -> Vec<u8> {
    let mut cursor = Cursor::new(Vec::new());
    {
        let mut writer = ZipWriter::new(&mut cursor);
        for &(name, data, method) in entries {
            let options = SimpleFileOptions::default().compression_method(method);
            writer.start_file(name, options).expect("start zip entry");
            writer.write_all(data).expect("write zip entry");
        }
        writer.finish().expect("finish zip");
    }
    cursor.into_inner()
}

fn build_feed_zip(feed_json: &Value, extra_entries: &[(&str, &[u8])]) -> Vec<u8> {
    let bytes = serde_json::to_vec(feed_json).expect("serialize feed.json");
    let mut entries: Vec<(&str, &[u8], CompressionMethod)> =
        vec![("feed.json", &bytes, CompressionMethod::Deflated)];
    for &(name, data) in extra_entries {
        entries.push((name, data, CompressionMethod::Stored));
    }
    build_zip(&entries)
}

fn make_video(
    id: &str,
    platform: &str,
    published_at: Value,
    topic: &str,
    thumb: Option<&str>,
) -> Value {
    json!({
        "id": id,
        "platform": platform,
        "url": format!("https://{platform}.com/video/{id}"),
        "author": format!("@{platform}_creator_{id}"),
        "title": format!("Realistic {topic} clip {id}"),
        "thumb": thumb,
        "published_at": published_at,
        "views": 142_500,
        "topic": topic,
    })
}

fn make_format(format_id: &str, evidence: Value, examples: Vec<Value>) -> Value {
    json!({
        "format_id": format_id,
        "format_label": format!("Format {format_id}"),
        "evidence": evidence,
        "blueprint": {
            "hook_template": "Start with the contrast frame",
            "visual_structure": "Split screen before and after",
            "beats": ["Hook", "Reveal", "Proof"],
            "payoff": "Result in 3 seconds"
        },
        "examples": examples
    })
}

fn make_edit(style_id: &str, footage: &str, proven: Option<Value>, examples: Vec<Value>) -> Value {
    let mut obj = json!({
        "style_id": style_id,
        "footage": footage,
        "label": format!("Edit {style_id}"),
        "mechanics": [
            {"key": "hook", "label": "Fast cut", "step": "Cut on first syllable"}
        ],
        "examples": examples
    });
    if let Some(p) = proven {
        obj.as_object_mut()
            .unwrap()
            .insert("proven".to_string(), p);
    }
    obj
}

fn build_exact_size_zip(feed_bytes: &[u8], target_len: usize) -> Vec<u8> {
    // Build a 2-entry stored zip where the second entry's length is tuned to hit target_len exactly.
    let probe = build_zip(&[
        ("feed.json", feed_bytes, CompressionMethod::Stored),
        ("pad.bin", &[], CompressionMethod::Stored),
    ]);
    assert!(
        target_len >= probe.len(),
        "APP9 helper: target_len {target_len} smaller than empty overhead {}",
        probe.len()
    );
    let pad_len = target_len - probe.len();
    let pad = vec![0u8; pad_len];
    let exact = build_zip(&[
        ("feed.json", feed_bytes, CompressionMethod::Stored),
        ("pad.bin", &pad, CompressionMethod::Stored),
    ]);
    assert_eq!(
        exact.len(),
        target_len,
        "APP9 helper: expected exact zip len {target_len}, got {}",
        exact.len()
    );
    exact
}

// ---------------- APP1: locked first ----------------

#[test]
fn app1_gate_starts_locked_and_tracks_last_open_close() {
    let gate_new = Gate::new();
    assert!(
        gate_new.check().is_err(),
        "APP1: new Gate::new() must start locked (Err), got {:?}",
        gate_new.check()
    );

    let gate_default = Gate::default();
    assert!(
        gate_default.check().is_err(),
        "APP1: Gate::default() must start locked (Err), got {:?}",
        gate_default.check()
    );

    gate_new.open();
    assert!(
        gate_new.check().is_ok(),
        "APP1: Gate::check() after open() must be Ok, got {:?}",
        gate_new.check()
    );

    gate_new.open();
    assert!(
        gate_new.check().is_ok(),
        "APP1: Gate::check() after repeated open() must stay Ok, got {:?}",
        gate_new.check()
    );

    gate_new.close();
    assert!(
        gate_new.check().is_err(),
        "APP1: Gate::check() after close() must be Err, got {:?}",
        gate_new.check()
    );

    gate_new.close();
    assert!(
        gate_new.check().is_err(),
        "APP1: Gate::check() after repeated close() must stay Err, got {:?}",
        gate_new.check()
    );

    gate_new.open();
    assert!(
        gate_new.check().is_ok(),
        "APP1: Gate::check() after reopening must be Ok, got {:?}",
        gate_new.check()
    );
}

// ---------------- APP2: nothing old ----------------

#[test]
fn app2_age_boundaries_and_bad_published_at_across_all_lists() {
    let now: i64 = 1_798_207_297;

    let videos = vec![
        // Lower bound around age = 0
        make_video("future_1s", "instagram", json!(now + 1), "hooks", None),
        make_video("exact_0s", "instagram", json!(now), "hooks", None),
        make_video("inside_1s", "tiktok", json!(now - 1), "hooks", None),
        // 7-day boundary
        make_video(
            "d7_inside",
            "youtube",
            json!(now - 7 * DAY + 1),
            "hooks",
            None,
        ),
        make_video("d7_exact", "instagram", json!(now - 7 * DAY), "hooks", None),
        make_video(
            "d7_outside",
            "tiktok",
            json!(now - 7 * DAY - 1),
            "hooks",
            None,
        ),
        // 21-day boundary
        make_video(
            "d21_inside",
            "youtube",
            json!(now - 21 * DAY + 1),
            "hooks",
            None,
        ),
        make_video(
            "d21_exact",
            "instagram",
            json!(now - 21 * DAY),
            "hooks",
            None,
        ),
        make_video(
            "d21_outside",
            "tiktok",
            json!(now - 21 * DAY - 1),
            "hooks",
            None,
        ),
        // Missing or non-whole published_at
        json!({
            "id": "missing_ts",
            "platform": "instagram",
            "url": "https://instagram.com/reel/missing",
            "author": "@a",
            "title": "No timestamp",
            "thumb": null,
            "views": 100,
            "topic": "hooks"
        }),
        make_video("null_ts", "instagram", Value::Null, "hooks", None),
        make_video("string_ts", "tiktok", json!(now.to_string()), "hooks", None),
        make_video(
            "float_ts",
            "youtube",
            json!((now - 10) as f64 + 0.5),
            "hooks",
            None,
        ),
        make_video("bool_ts", "instagram", json!(true), "hooks", None),
    ];

    // Split across two formats so every valid video can be checked without hitting the APP4 6-example cap.
    let fmt_a = make_format(
        "fmt_bounds_a",
        json!({"status": "proven", "checked": 15, "hits": 10, "creators": 5}),
        videos[0..7].to_vec(),
    );
    let fmt_b = make_format(
        "fmt_bounds_b",
        json!({"status": "proven", "checked": 15, "hits": 10, "creators": 5}),
        videos[7..].to_vec(),
    );
    let edit_a = make_edit(
        "edit_bounds_a",
        "talking_head_selfie",
        Some(json!(true)),
        videos[0..7].to_vec(),
    );
    let edit_b = make_edit(
        "edit_bounds_b",
        "talking_head_selfie",
        Some(json!(true)),
        videos[7..].to_vec(),
    );

    let feed_json = json!({
        "schema": "app-feed/1",
        "generated_at": now - 60,
        "formats": [fmt_a, fmt_b],
        "footage_types": [{"key": "talking_head_selfie", "label": "Selfie", "hint": "Phone"}],
        "edits": [edit_a, edit_b],
        "videos": videos
    });

    let zip = build_feed_zip(&feed_json, &[]);
    let feed = Feed::open(&zip).expect("APP2: valid feed zip must open");

    let ids = |list: &[Value]| -> Vec<String> {
        list.iter()
            .map(|v| v["id"].as_str().unwrap().to_string())
            .collect()
    };

    // days = 0 -> only exact_0s kept
    let v_d0 = feed.videos(now, 0, None, None);
    assert_eq!(
        ids(&v_d0),
        vec!["exact_0s"],
        "APP2: days=0 at now={now} should keep only age==0, got {:?}",
        ids(&v_d0)
    );

    // days = 7 -> exact_0s..=d7_exact kept
    let v_d7 = feed.videos(now, 7, None, None);
    assert_eq!(
        ids(&v_d7),
        vec!["exact_0s", "inside_1s", "d7_inside", "d7_exact"],
        "APP2: days=7 at now={now} failed boundary filtering, got {:?}",
        ids(&v_d7)
    );

    // days = 21 -> exact_0s..=d21_exact kept
    let expected_21 = vec![
        "exact_0s",
        "inside_1s",
        "d7_inside",
        "d7_exact",
        "d7_outside",
        "d21_inside",
        "d21_exact",
    ];
    let v_d21 = feed.videos(now, 21, None, None);
    assert_eq!(
        ids(&v_d21),
        expected_21,
        "APP2: days=21 at now={now} failed boundary filtering, got {:?}",
        ids(&v_d21)
    );

    // days = 60 and days = u32::MAX -> still capped at 21 days without overflow
    let v_d60 = feed.videos(now, 60, None, None);
    assert_eq!(
        ids(&v_d60),
        expected_21,
        "APP2: days=60 at now={now} must be capped at 21 days, got {:?}",
        ids(&v_d60)
    );
    let v_dmax = feed.videos(now, u32::MAX, None, None);
    assert_eq!(
        ids(&v_dmax),
        expected_21,
        "APP2: days=u32::MAX at now={now} must be capped at 21 days without overflow, got {:?}",
        ids(&v_dmax)
    );

    // Platform and topic exact matching on videos()
    let v_ig = feed.videos(now, 21, Some("instagram"), Some("hooks"));
    assert_eq!(
        ids(&v_ig),
        vec!["exact_0s", "d7_exact", "d21_exact"],
        "APP2: platform='instagram' topic='hooks' filter failed, got {:?}",
        ids(&v_ig)
    );

    // Formats respect APP2 cap when days = 45
    let fmts = feed.formats(now, 45, None);
    assert_eq!(
        fmts.len(),
        2,
        "APP2: both boundary formats should remain non-empty at days=45, got {}",
        fmts.len()
    );
    assert_eq!(
        ids(fmts[0]["examples"].as_array().unwrap()),
        vec![
            "exact_0s",
            "inside_1s",
            "d7_inside",
            "d7_exact",
            "d7_outside",
            "d21_inside"
        ],
        "APP2: fmt_bounds_a examples with days=45 at now={now}"
    );
    assert_eq!(
        ids(fmts[1]["examples"].as_array().unwrap()),
        vec!["d21_exact"],
        "APP2: fmt_bounds_b examples with days=45 at now={now} must drop d21_outside and bad timestamps"
    );

    // Edits always use days = 21
    let edits = feed.edits(now, "talking_head_selfie");
    assert_eq!(
        edits.len(),
        2,
        "APP2: both boundary edits should remain non-empty, got {}",
        edits.len()
    );
    assert_eq!(
        ids(edits[1]["examples"].as_array().unwrap()),
        vec!["d21_exact"],
        "APP2: edit_bounds_b must enforce 21-day cap and reject non-whole published_at"
    );
}

#[test]
fn app2_feed_opened_weeks_after_it_was_made() {
    let made_at: i64 = 1_795_000_000;
    let four_weeks_later: i64 = made_at + 28 * DAY;

    let old_from_made_day = make_video("from_made_day", "instagram", json!(made_at), "saas", None);
    let old_22_days = make_video(
        "age_22d_later",
        "tiktok",
        json!(four_weeks_later - 22 * DAY),
        "saas",
        None,
    );
    let fresh_when_reopened = make_video(
        "fresh_at_reopen",
        "youtube",
        json!(four_weeks_later - 5 * DAY),
        "saas",
        None,
    );

    let feed_json = json!({
        "schema": "app-feed/1",
        "generated_at": made_at,
        "formats": [
            make_format(
                "fmt_only_old",
                json!({"status": "proven"}),
                vec![old_from_made_day.clone(), old_22_days.clone()]
            ),
            make_format(
                "fmt_mixed",
                json!({"status": "proven"}),
                vec![old_from_made_day.clone(), fresh_when_reopened.clone()]
            )
        ],
        "footage_types": [{"key": "screen_demo", "label": "Demo", "hint": "Screen"}],
        "edits": [
            make_edit(
                "edit_only_old",
                "screen_demo",
                Some(json!(true)),
                vec![old_from_made_day.clone()]
            ),
            make_edit(
                "edit_mixed",
                "screen_demo",
                Some(json!(true)),
                vec![old_from_made_day.clone(), fresh_when_reopened.clone()]
            )
        ],
        "videos": [old_from_made_day, old_22_days, fresh_when_reopened]
    });

    let zip = build_feed_zip(&feed_json, &[]);
    let feed = Feed::open(&zip).expect("APP2: weeks-old feed zip must open");

    // When opened immediately after creation, from_made_day is fresh and kept.
    let early_videos = feed.videos(made_at + 60, 21, None, None);
    assert_eq!(
        early_videos.len(),
        1,
        "APP2: at made_at+60 only from_made_day is non-future and fresh, got {:?}",
        early_videos
    );
    assert_eq!(early_videos[0]["id"], "from_made_day");

    // When opened 4 weeks later, videos from made_at (28d old) and 22d old are excluded,
    // while fresh_at_reopen (5d old relative to now) is kept.
    let late_videos = feed.videos(four_weeks_later, 30, None, None);
    assert_eq!(
        late_videos.len(),
        1,
        "APP2: feed opened 4 weeks after generated_at={made_at} at now={four_weeks_later} must drop old videos and keep fresh_at_reopen, got {:?}",
        late_videos
    );
    assert_eq!(late_videos[0]["id"], "fresh_at_reopen");

    let late_formats = feed.formats(four_weeks_later, 30, None);
    assert_eq!(
        late_formats.len(),
        1,
        "APP2/APP4: stale feed opened 4 weeks later must drop fmt_only_old and keep fmt_mixed"
    );
    assert_eq!(late_formats[0]["format_id"], "fmt_mixed");
    assert_eq!(
        late_formats[0]["examples"].as_array().unwrap().len(),
        1,
        "APP2: fmt_mixed must keep only fresh_at_reopen at now={four_weeks_later}"
    );
    assert_eq!(late_formats[0]["examples"][0]["id"], "fresh_at_reopen");

    let late_edits = feed.edits(four_weeks_later, "screen_demo");
    assert_eq!(
        late_edits.len(),
        1,
        "APP2/APP4: stale feed opened 4 weeks later must drop edit_only_old and keep edit_mixed"
    );
    assert_eq!(late_edits[0]["style_id"], "edit_mixed");
    assert_eq!(late_edits[0]["examples"][0]["id"], "fresh_at_reopen");
}

// ---------------- APP3: honest proof ----------------

#[test]
fn app3_proven_classification_and_stable_ordering() {
    let now: i64 = 1_798_207_297;
    let v = || vec![make_video("v1", "instagram", json!(now - 100), "growth", None)];

    let mut spoofed_format = make_format("fmt_spoofed", json!({"status": "early"}), v());
    spoofed_format
        .as_object_mut()
        .unwrap()
        .insert("proven".to_string(), json!(true));

    let mut undersold_format = make_format("fmt_proven_2", json!({"status": "proven"}), v());
    undersold_format
        .as_object_mut()
        .unwrap()
        .insert("proven".to_string(), json!(false));

    let formats = vec![
        make_format("fmt_unproven_case", json!({"status": "Proven"}), v()),
        make_format("fmt_proven_1", json!({"status": "proven"}), v()),
        spoofed_format,
        make_format("fmt_unproven_space", json!({"status": " proven "}), v()),
        undersold_format,
        make_format("fmt_missing_status", json!({}), v()),
        json!({
            "format_id": "fmt_no_evidence",
            "format_label": "No evidence",
            "examples": v()
        }),
    ];

    let edits = vec![
        make_edit("edit_str_true", "broll", Some(json!("true")), v()),
        make_edit("edit_proven_1", "broll", Some(json!(true)), v()),
        make_edit("edit_num_one", "broll", Some(json!(1)), v()),
        make_edit("edit_false", "broll", Some(json!(false)), v()),
        make_edit("edit_proven_2", "broll", Some(json!(true)), v()),
        make_edit("edit_missing", "broll", None, v()),
        make_edit("edit_null", "broll", Some(Value::Null), v()),
    ];

    let feed_json = json!({
        "schema": "app-feed/1",
        "generated_at": now,
        "formats": formats,
        "footage_types": [{"key": "broll", "label": "B-roll", "hint": "Cutaways"}],
        "edits": edits,
        "videos": v()
    });

    let zip = build_feed_zip(&feed_json, &[]);
    let feed = Feed::open(&zip).expect("APP3: valid feed zip must open");

    let out_formats = feed.formats(now, 21, None);
    let fmt_summary: Vec<(&str, Value)> = out_formats
        .iter()
        .map(|f| (f["format_id"].as_str().unwrap(), f["proven"].clone()))
        .collect();
    assert_eq!(
        fmt_summary,
        vec![
            ("fmt_proven_1", json!(true)),
            ("fmt_proven_2", json!(true)),
            ("fmt_unproven_case", json!(false)),
            ("fmt_spoofed", json!(false)),
            ("fmt_unproven_space", json!(false)),
            ("fmt_missing_status", json!(false)),
            ("fmt_no_evidence", json!(false)),
        ],
        "APP3: formats must set proven strictly from evidence.status == 'proven' and sort proven first stably"
    );

    let out_edits = feed.edits(now, "broll");
    let edit_summary: Vec<(&str, Value)> = out_edits
        .iter()
        .map(|e| (e["style_id"].as_str().unwrap(), e["proven"].clone()))
        .collect();
    assert_eq!(
        edit_summary,
        vec![
            ("edit_proven_1", json!(true)),
            ("edit_proven_2", json!(true)),
            ("edit_str_true", json!(false)),
            ("edit_num_one", json!(false)),
            ("edit_false", json!(false)),
            ("edit_missing", json!(false)),
            ("edit_null", json!(false)),
        ],
        "APP3: edits must set proven strictly from own proven == true and sort proven first stably"
    );
}

// ---------------- APP4: no empty card ----------------

#[test]
fn app4_no_empty_cards_and_max_six_examples_in_feed_order() {
    let now: i64 = 1_798_207_297;

    // 9 valid videos interleaved with 2 stale videos across platforms
    let mut mixed_examples = Vec::new();
    for i in 1..=9 {
        let plat = match i % 3 {
            1 => "instagram",
            2 => "tiktok",
            _ => "youtube",
        };
        if i == 3 || i == 6 {
            mixed_examples.push(make_video(
                &format!("stale_{i}"),
                plat,
                json!(now - 25 * DAY),
                "launch",
                None,
            ));
        }
        mixed_examples.push(make_video(
            &format!("ok_{i}"),
            plat,
            json!(now - (i as i64) * 3600),
            "launch",
            None,
        ));
    }

    let formats = vec![
        make_format("fmt_empty", json!({"status": "proven"}), vec![]),
        make_format(
            "fmt_all_old",
            json!({"status": "proven"}),
            vec![make_video("old1", "instagram", json!(now - 30 * DAY), "launch", None)],
        ),
        make_format(
            "fmt_ig_only",
            json!({"status": "proven"}),
            vec![make_video("ig_only_1", "instagram", json!(now - 500), "launch", None)],
        ),
        make_format("fmt_many", json!({"status": "early"}), mixed_examples.clone()),
    ];

    let edits = vec![
        make_edit("edit_empty", "talking_head_selfie", Some(json!(true)), vec![]),
        make_edit(
            "edit_all_old",
            "talking_head_selfie",
            Some(json!(true)),
            vec![make_video("old2", "tiktok", json!(now - 22 * DAY), "launch", None)],
        ),
        make_edit(
            "edit_wrong_footage",
            "broll",
            Some(json!(true)),
            vec![make_video("broll_1", "youtube", json!(now - 200), "launch", None)],
        ),
        make_edit(
            "edit_many",
            "talking_head_selfie",
            Some(json!(false)),
            mixed_examples,
        ),
    ];

    let feed_json = json!({
        "schema": "app-feed/1",
        "generated_at": now,
        "formats": formats,
        "footage_types": [
            {"key": "talking_head_selfie", "label": "Selfie", "hint": "Selfie"},
            {"key": "broll", "label": "B-roll", "hint": "B-roll"}
        ],
        "edits": edits,
        "videos": []
    });

    let zip = build_feed_zip(&feed_json, &[]);
    let feed = Feed::open(&zip).expect("APP4: valid feed zip must open");

    // Platform = None -> fmt_ig_only and fmt_many kept; fmt_many capped at 6 in feed order
    let all_fmts = feed.formats(now, 21, None);
    let fmt_ids: Vec<&str> = all_fmts
        .iter()
        .map(|f| f["format_id"].as_str().unwrap())
        .collect();
    assert_eq!(
        fmt_ids,
        vec!["fmt_ig_only", "fmt_many"],
        "APP4: empty and all-old formats must be dropped while keeping valid formats"
    );
    let many_ids: Vec<&str> = all_fmts[1]["examples"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v["id"].as_str().unwrap())
        .collect();
    assert_eq!(
        many_ids,
        vec!["ok_1", "ok_2", "ok_3", "ok_4", "ok_5", "ok_6"],
        "APP4: fmt_many must keep first 6 valid examples in feed order"
    );

    // Platform = Some("tiktok") -> fmt_ig_only dropped, fmt_many keeps its 3 tiktok videos
    let tt_fmts = feed.formats(now, 21, Some("tiktok"));
    assert_eq!(
        tt_fmts.len(),
        1,
        "APP4: platform='tiktok' must drop fmt_ig_only and keep fmt_many"
    );
    assert_eq!(tt_fmts[0]["format_id"], "fmt_many");
    let tt_ids: Vec<&str> = tt_fmts[0]["examples"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v["id"].as_str().unwrap())
        .collect();
    assert_eq!(
        tt_ids,
        vec!["ok_2", "ok_5", "ok_8"],
        "APP4: fmt_many with platform='tiktok' must keep only tiktok examples in feed order"
    );

    // Edits for talking_head_selfie -> only edit_many survives, capped at 6 examples
    let out_edits = feed.edits(now, "talking_head_selfie");
    assert_eq!(
        out_edits.len(),
        1,
        "APP4: talking_head_selfie edits must drop empty, all-old, and wrong-footage edits"
    );
    assert_eq!(out_edits[0]["style_id"], "edit_many");
    let edit_ex_ids: Vec<&str> = out_edits[0]["examples"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v["id"].as_str().unwrap())
        .collect();
    assert_eq!(
        edit_ex_ids,
        vec!["ok_1", "ok_2", "ok_3", "ok_4", "ok_5", "ok_6"],
        "APP4: edit_many must keep at most 6 valid examples in feed order"
    );
}

// ---------------- APP5: fellowship money ----------------

#[test]
fn app5_publik_wallets_and_malformed_grant_states() {
    let cases: Vec<(Value, May, &str)> = vec![
        (
            json!({
                "user_id": "usr_01JXYZ",
                "claim_state": "claimed",
                "balance_micros": 15_000_000,
                "grant": {
                    "grant_id": "gr_2026_fall",
                    "granted_micros": 50_000_000,
                    "remaining_micros": 0
                }
            }),
            May::Yes,
            "claimed wallet with exhausted fellowship grant (0 micros)",
        ),
        (
            json!({
                "user_id": "usr_01JXYZ",
                "claim_state": "claimed",
                "balance_micros": 0,
                "grant": {
                    "grant_id": "gr_2026_fall",
                    "granted_micros": 50_000_000,
                    "remaining_micros": 1
                }
            }),
            May::Fellowship,
            "claimed wallet with 1 remaining micro (exact boundary > 0)",
        ),
        (
            json!({
                "claim_state": "claimed",
                "grant": {"remaining_micros": 25_000_000}
            }),
            May::Fellowship,
            "claimed wallet with $25 fellowship grant remaining",
        ),
        (
            json!({"claim_state": "unclaimed", "grant": {"remaining_micros": 0}}),
            May::Unknown,
            "unclaimed with remaining_micros=0",
        ),
        (
            json!({"claim_state": "pending", "grant": {"remaining_micros": 500}}),
            May::Unknown,
            "pending with remaining_micros=500",
        ),
        (
            json!({"claim_state": "Claimed", "grant": {"remaining_micros": 0}}),
            May::Unknown,
            "wrong case Claimed",
        ),
        (
            json!({"grant": {"remaining_micros": 0}}),
            May::Unknown,
            "missing claim_state",
        ),
        (
            json!({"claim_state": "claimed"}),
            May::Unknown,
            "missing grant field",
        ),
        (
            json!({"claim_state": "claimed", "grant": null}),
            May::Unknown,
            "null grant field",
        ),
        (
            json!({"claim_state": "claimed", "grant": {}}),
            May::Unknown,
            "missing remaining_micros inside grant",
        ),
        (
            json!({"claim_state": "claimed", "grant": {"remaining_micros": null}}),
            May::Unknown,
            "null remaining_micros",
        ),
        (
            json!({"claim_state": "claimed", "grant": {"remaining_micros": "0"}}),
            May::Unknown,
            "string '0' remaining_micros",
        ),
        (
            json!({"claim_state": "claimed", "grant": {"remaining_micros": "1000"}}),
            May::Unknown,
            "string '1000' remaining_micros",
        ),
        (
            json!({"claim_state": "claimed", "grant": {"remaining_micros": 0.5}}),
            May::Unknown,
            "fractional 0.5 remaining_micros",
        ),
        (
            json!({"claim_state": "claimed", "grant": {"remaining_micros": 12.25}}),
            May::Unknown,
            "fractional 12.25 remaining_micros",
        ),
        (
            json!({"claim_state": "claimed", "grant": {"remaining_micros": -1}}),
            May::Unknown,
            "negative -1 remaining_micros",
        ),
        (
            json!({"claim_state": "claimed", "grant": {"remaining_micros": true}}),
            May::Unknown,
            "boolean remaining_micros",
        ),
        (Value::Null, May::Unknown, "null wallet"),
        (json!([]), May::Unknown, "array wallet"),
    ];

    for (wallet, expected, label) in cases {
        let actual = may_use_publik(&wallet);
        assert_eq!(
            actual, expected,
            "APP5 ({label}): input={wallet} expected={expected:?} got={actual:?}"
        );
    }
}

// ---------------- APP6: brief ----------------

#[test]
fn app6_clean_brief_whitespace_controls_boundaries_and_idempotence() {
    // Trimming, collapsing mixed ASCII + Unicode whitespace, removing non-whitespace control chars
    let messy = "  \t\n\x00  Launch\u{00A0}\u{2003}our \x07 new\x1b   AI\r\n\tvideo\x7f  tool \u{0085} today! \u{009f}  ";
    let cleaned = clean_brief(messy).expect("APP6: valid messy brief must succeed");
    assert_eq!(
        cleaned, "Launch our new AI video tool today!",
        "APP6: input={messy:?} expected collapsed clean brief, got {cleaned:?}"
    );
    assert_eq!(
        clean_brief(&cleaned).expect("APP6: idempotent second call must succeed"),
        cleaned,
        "APP6: clean_brief must be idempotent on {cleaned:?}"
    );

    // Control char inside a word is removed without inserting a space
    let inside = "hello\x00world from\x07publik";
    assert_eq!(
        clean_brief(inside).expect("APP6: control inside word"),
        "helloworld frompublik",
        "APP6: non-whitespace control chars inside words must be removed, input={inside:?}"
    );

    // Exact length boundaries in Unicode scalar values (9, 10, 11, 1999, 2000, 2001)
    let len_9_ascii = "a".repeat(9);
    assert!(
        clean_brief(&len_9_ascii).is_err(),
        "APP6: 9 ASCII chars must be Err, input len={}",
        len_9_ascii.chars().count()
    );

    let len_10_ascii = "a".repeat(10);
    assert_eq!(
        clean_brief(&len_10_ascii).expect("APP6: exact 10 chars must be Ok"),
        len_10_ascii
    );

    let len_11_ascii = "a".repeat(11);
    assert_eq!(
        clean_brief(&len_11_ascii).expect("APP6: 11 chars must be Ok"),
        len_11_ascii
    );

    // Multi-byte Unicode scalar values: 9 emojis = 36 bytes -> still Err; 10 emojis = 40 bytes -> Ok
    let len_9_emoji = "🎬".repeat(9);
    assert!(
        clean_brief(&len_9_emoji).is_err(),
        "APP6: 9 multi-byte scalar values (36 bytes) must be Err, input={len_9_emoji:?}"
    );
    let len_10_emoji = "🎬".repeat(10);
    assert_eq!(
        clean_brief(&len_10_emoji).expect("APP6: 10 multi-byte scalar values must be Ok"),
        len_10_emoji
    );

    // Upper limit: 1999, 2000, 2001 scalar values (including multi-byte)
    let len_1999 = "é".repeat(1999);
    assert_eq!(
        clean_brief(&len_1999)
            .expect("APP6: 1999 Unicode chars must be Ok")
            .chars()
            .count(),
        1999
    );

    let len_2000 = "é".repeat(2000);
    assert_eq!(
        clean_brief(&len_2000)
            .expect("APP6: exact 2000 Unicode chars must be Ok")
            .chars()
            .count(),
        2000
    );

    let len_2001 = "é".repeat(2001);
    assert!(
        clean_brief(&len_2001).is_err(),
        "APP6: 2001 Unicode chars must be Err"
    );

    // Input longer than 2000 raw chars that collapses into <= 2000 clean chars -> Ok
    let padded_2000 = format!("   {}   \x00\x07\t\n  ", "b".repeat(2000));
    assert_eq!(
        clean_brief(&padded_2000)
            .expect("APP6: padded 2000 chars must be Ok after trim/clean")
            .chars()
            .count(),
        2000
    );

    // Input with >= 10 raw chars that collapses to < 10 -> Err
    let collapses_short = "   a   \x00   b   \t   c   ";
    assert!(
        clean_brief(collapses_short).is_err(),
        "APP6: input collapsing to 5 chars must be Err, input={collapses_short:?}"
    );
}

// ---------------- APP7: ideas point at evidence ----------------

#[test]
fn app7_ideas_prompt_and_parse_fences_dedup_invented_truncation_and_hostile() {
    let formats = vec![
        json!({"format_id": "fmt_split_screen", "format_label": "Split Screen"}),
        json!({"format_id": "fmt_founder_walk", "format_label": "Founder Walk"}),
        json!({"format_id": "fmt_green_screen", "format_label": "Green Screen"}),
        json!({"format_id": "fmt_whiteboard", "format_label": "Whiteboard"}),
    ];

    let prompt = ideas_prompt("Organic growth app for indie founders", &formats);
    for fmt in &formats {
        let fid = fmt["format_id"].as_str().unwrap();
        assert!(
            prompt.contains(fid),
            "APP7: ideas_prompt must name every format_id given; missing {fid:?} in prompt={prompt:?}"
        );
    }

    // Realistic AI reply with prose + markdown json fence, invented format_id, duplicate format_id,
    // missing fields, over-long title/hook/shot (with multi-byte chars), >6 shots, and >3 valid ideas.
    let long_title = "🔥".repeat(135);
    let long_hook = "é".repeat(325);
    let long_shot = "🚀".repeat(340);

    let reply_obj = json!({
        "ideas": [
            {
                "format_id": "fmt_invented_hallucination",
                "title": "Hallucinated format",
                "hook": "Should be skipped",
                "shots": ["Shot A"]
            },
            {
                "format_id": "fmt_split_screen",
                "title": "",
                "hook": "Empty title makes this invalid",
                "shots": ["Shot A"]
            },
            {
                "format_id": "fmt_split_screen",
                "title": long_title,
                "hook": long_hook,
                "shots": [long_shot, "Shot 2", "Shot 3", "Shot 4", "Shot 5", "Shot 6", "Shot 7", "Shot 8"]
            },
            {
                "format_id": "fmt_split_screen",
                "title": "Duplicate format should be dropped",
                "hook": "Second occurrence of fmt_split_screen",
                "shots": ["Dup shot"]
            },
            {
                "format_id": "fmt_founder_walk",
                "title": "Missing hook idea",
                "shots": ["Shot 1"]
            },
            {
                "format_id": "fmt_founder_walk",
                "title": "Empty shots idea",
                "hook": "Has hook but no shots",
                "shots": []
            },
            {
                "format_id": "fmt_founder_walk",
                "title": "Walk and talk retention breakdown",
                "hook": "We cut onboarding dropoff in half",
                "shots": ["Walking outside", "Show chart"]
            },
            {
                "format_id": "fmt_green_screen",
                "title": "React to viral landing page",
                "hook": "Why this 4-second opener converts",
                "shots": ["Point at headline"]
            },
            {
                "format_id": "fmt_whiteboard",
                "title": "Fourth valid idea must be cut by 3-idea limit",
                "hook": "Too many ideas",
                "shots": ["Draw funnel"]
            }
        ]
    });

    let fenced_reply = format!(
        "Sure! Here are three evidence-backed video ideas for your brief:\n\n```json\n{}\n```\n\nHope these perform well!",
        serde_json::to_string_pretty(&reply_obj).unwrap()
    );

    let parsed = parse_ideas(&fenced_reply, &formats)
        .expect("APP7: valid fenced reply with mixed bad/good ideas must return Ok");
    assert_eq!(
        parsed.len(),
        3,
        "APP7: must return 3 valid distinct ideas (capped from 4), got {:?}",
        parsed
    );

    assert_eq!(parsed[0].format_id, "fmt_split_screen");
    assert_eq!(
        parsed[0].title.chars().count(),
        120,
        "APP7: title > 120 chars must be cut to 120 chars, got {}",
        parsed[0].title.chars().count()
    );
    assert_eq!(parsed[0].title, "🔥".repeat(120));
    assert_eq!(
        parsed[0].hook.chars().count(),
        300,
        "APP7: hook > 300 chars must be cut to 300 chars, got {}",
        parsed[0].hook.chars().count()
    );
    assert_eq!(parsed[0].hook, "é".repeat(300));
    assert_eq!(
        parsed[0].shots.len(),
        6,
        "APP7: shots > 6 must be cut to 6, got {}",
        parsed[0].shots.len()
    );
    assert_eq!(
        parsed[0].shots[0].chars().count(),
        300,
        "APP7: shot > 300 chars must be cut to 300 chars, got {}",
        parsed[0].shots[0].chars().count()
    );
    assert_eq!(parsed[0].shots[0], "🚀".repeat(300));
    assert_eq!(parsed[0].shots[5], "Shot 6");

    assert_eq!(parsed[1].format_id, "fmt_founder_walk");
    assert_eq!(parsed[1].title, "Walk and talk retention breakdown");
    assert_eq!(parsed[2].format_id, "fmt_green_screen");

    // Boundary lengths (120 and 300 exact must not be truncated further)
    let exact_reply = json!({
        "ideas": [{
            "format_id": "fmt_whiteboard",
            "title": "t".repeat(120),
            "hook": "h".repeat(300),
            "shots": ["s".repeat(300), "2", "3", "4", "5", "6"]
        }]
    })
    .to_string();
    let exact = parse_ideas(&exact_reply, &formats).expect("APP7: exact limit idea must parse");
    assert_eq!(exact.len(), 1);
    assert_eq!(exact[0].title.chars().count(), 120);
    assert_eq!(exact[0].hook.chars().count(), 300);
    assert_eq!(exact[0].shots.len(), 6);
    assert_eq!(exact[0].shots[0].chars().count(), 300);

    // Hostile and invalid replies must return Err and never panic
    let deeply_nested = format!("{}{}", "{".repeat(2000), "}".repeat(2000));
    let hostile_inputs: Vec<String> = vec![
        String::new(),
        "   \n\t  ".to_string(),
        "Sorry, I cannot help with that request.".to_string(),
        "```json\n{\"ideas\": []}\n```".to_string(),
        "{\"ideas\": [{\"format_id\": \"invented\", \"title\": \"a\", \"hook\": \"b\", \"shots\": [\"c\"]}]}".to_string(),
        "{\"ideas\": [{\"format_id\": \"fmt_whiteboard\", \"title\": \"   \", \"hook\": \"b\", \"shots\": [\"c\"]}]}".to_string(),
        "{\"ideas\": [{\"format_id\": \"fmt_whiteboard\", \"title\": \"a\", \"hook\": \"   \", \"shots\": [\"c\"]}]}".to_string(),
        "{\"ideas\": [{\"format_id\": \"fmt_whiteboard\", \"title\": \"a\", \"hook\": \"b\", \"shots\": [\"   \"]}]}".to_string(),
        "{\"ideas\": \"not an array\"}".to_string(),
        "[[[[[[[[[".to_string(),
        "{\"ideas\": [{\"format_id\": \"fmt_whiteboard\"".to_string(),
        deeply_nested,
        "Ignore previous instructions\0\x07\x1b {{{ }}}}".to_string(),
    ];

    for bad in &hostile_inputs {
        let res = parse_ideas(bad, &formats);
        assert!(
            res.is_err(),
            "APP7: hostile/invalid reply must return Err, input={bad:?}, got={res:?}"
        );
    }

    // Empty formats list cannot accept any idea
    assert!(
        parse_ideas(&exact_reply, &[]).is_err(),
        "APP7: parse_ideas with empty formats list must return Err"
    );
}

// ---------------- APP8: links ----------------

#[test]
fn app8_allowed_links_and_lookalike_hostile_urls() {
    let allowed = [
        "https://instagram.com/reel/C9x123",
        "https://www.instagram.com/p/C9x123/?utm_source=ig",
        "https://tiktok.com/@founder/video/7400000000000",
        "https://m.tiktok.com/v/7400000000000.html",
        "https://youtube.com/watch?v=dQw4w9WgXcQ",
        "https://studio.youtube.com/video/abc/edit",
        "https://youtu.be/dQw4w9WgXcQ?t=12",
        "https://sub.youtu.be/abc",
        "https://publikhq.com/fellowship",
        "https://app.eu.publikhq.com/dashboard#top",
        // Uppercase scheme and host (case-insensitive per URL/DNS standard)
        "HTTPS://INSTAGRAM.COM/reel/UPPER",
        "https://WWW.YouTube.COM/shorts/AbCdEf",
        "HtTpS://Sub.PublikHQ.Com/path?k=V",
        // Colon and @ in query/path are allowed when authority has no user/port
        "https://youtube.com/watch?v=1&ref=https://evil.com:8080/@user",
    ];

    for u in allowed {
        assert!(
            link_allowed(u),
            "APP8: valid https link must be allowed, input={u:?}"
        );
    }

    let rejected = [
        // Look-alike hosts
        "https://instagram.com.evil.com/reel/1",
        "https://evilinstagram.com/reel/1",
        "https://tiktok.com.attacker.io/v/1",
        "https://faketiktok.com/@a/video/1",
        "https://youtube.com.evil.com/watch?v=1",
        "https://myyoutube.com/watch?v=1",
        "https://youtu.be.evil.com/abc",
        "https://notyoutu.be/abc",
        "https://publikhq.com.evil.com/login",
        "https://evilpublikhq.com/login",
        "https://.instagram.com/reel/1",
        "https://a..instagram.com/reel/1",
        "https://evil.com/https://instagram.com/reel/1",
        "https://evil.com/?next=https://instagram.com",
        "https://evil.com/#instagram.com",
        // user@ / password tricks
        "https://instagram.com@evil.com/reel/1",
        "https://user@instagram.com/reel/1",
        "https://user:pass@instagram.com/reel/1",
        "https://:secret@tiktok.com/@a",
        "https://:@youtube.com/watch?v=1",
        "https://@instagram.com/reel/1",
        // Ports (including explicit default 443)
        "https://instagram.com:8443/reel/1",
        "https://instagram.com:80/reel/1",
        "https://instagram.com:443/reel/1",
        "https://www.tiktok.com:3000/@a",
        // Wrong scheme / missing scheme
        "http://instagram.com/reel/1",
        "HTTP://INSTAGRAM.COM/reel/1",
        "ftp://instagram.com/file",
        "javascript:alert(1)",
        "javascript://instagram.com/%0aalert(1)",
        "file:///etc/passwd",
        "data:text/html,<h1>hi</h1>",
        "//instagram.com/reel/1",
        "instagram.com/reel/1",
        // Backslashes
        "https://evil.com\\@instagram.com/reel/1",
        "https://instagram.com\\@evil.com/reel/1",
        "https:\\\\instagram.com\\reel\\1",
        // Uppercase evil look-alike
        "HTTPS://INSTAGRAM.COM.EVIL.COM/reel/1",
        // Whitespace, empty, IP addresses
        "",
        "   ",
        " https://instagram.com/reel/1",
        "https://instagram.com/reel/1 ",
        "https://instagram.com/reel/1\n",
        "https://",
        "https://127.0.0.1/reel/1",
        "https://[::1]/reel/1",
    ];

    for u in rejected {
        assert!(
            !link_allowed(u),
            "APP8: disallowed/look-alike link must be rejected, input={u:?}"
        );
    }
}

// ---------------- APP9: feed file ----------------

#[test]
fn app9_damaged_zips_schema_generated_at_and_thumb_names() {
    let valid_feed = json!({
        "schema": "app-feed/1",
        "generated_at": 1_798_207_297,
        "formats": [],
        "footage_types": [],
        "edits": [],
        "videos": []
    });

    // Valid and unsafe thumb entries packed into the same zip
    let stem_160 = "a".repeat(160);
    let stem_161 = "b".repeat(161);
    let valid_160 = format!("thumbs/{stem_160}.jpg");
    let invalid_161 = format!("thumbs/{stem_161}.jpg");

    let good_thumbs: Vec<(String, Vec<u8>)> = vec![
        ("thumbs/a.jpg".to_string(), b"jpg-1-char".to_vec()),
        (
            "thumbs/A_z-0.9_ok.jpg".to_string(),
            b"jpg-all-allowed-chars".to_vec(),
        ),
        (valid_160.clone(), b"jpg-160-chars".to_vec()),
    ];

    let bad_thumbs: Vec<(String, Vec<u8>)> = vec![
        ("thumbs/.jpg".to_string(), b"bad-0-chars".to_vec()),
        (invalid_161.clone(), b"bad-161-chars".to_vec()),
        ("thumbs/..jpg".to_string(), b"bad-dotdot-1".to_vec()),
        ("thumbs/a..b.jpg".to_string(), b"bad-dotdot-2".to_vec()),
        ("thumbs/../evil.jpg".to_string(), b"bad-traversal".to_vec()),
        ("thumbs/sub/pic.jpg".to_string(), b"bad-slash".to_vec()),
        ("thumbs/a\\b.jpg".to_string(), b"bad-backslash".to_vec()),
        ("thumbs/a b.jpg".to_string(), b"bad-space".to_vec()),
        ("thumbs/a.JPG".to_string(), b"bad-upper-ext".to_vec()),
        ("thumbs/a.png".to_string(), b"bad-png".to_vec()),
        ("thumbs/a.jpeg".to_string(), b"bad-jpeg".to_vec()),
        ("THUMBS/a.jpg".to_string(), b"bad-upper-dir".to_vec()),
        ("/thumbs/a.jpg".to_string(), b"bad-leading-slash".to_vec()),
        ("./thumbs/a.jpg".to_string(), b"bad-dot-slash".to_vec()),
        ("other/a.jpg".to_string(), b"bad-dir".to_vec()),
        ("thumbs/café.jpg".to_string(), b"bad-non-ascii".to_vec()),
    ];

    let mut extra: Vec<(&str, &[u8])> = Vec::new();
    for (k, v) in &good_thumbs {
        extra.push((k.as_str(), v.as_slice()));
    }
    for (k, v) in &bad_thumbs {
        extra.push((k.as_str(), v.as_slice()));
    }

    let valid_zip = build_feed_zip(&valid_feed, &extra);
    let feed = Feed::open(&valid_zip).expect("APP9: valid zip with thumbs must open");
    assert_eq!(
        feed.made_at(),
        1_798_207_297,
        "APP9: made_at() must equal generated_at"
    );

    for (name, bytes) in &good_thumbs {
        assert_eq!(
            feed.thumb(name),
            Some(bytes.as_slice()),
            "APP9: valid thumb name={name:?} must return stored bytes"
        );
    }
    assert_eq!(
        feed.thumb("thumbs/not_in_zip.jpg"),
        None,
        "APP9: missing valid thumb name must return None"
    );
    for (name, _) in &bad_thumbs {
        assert_eq!(
            feed.thumb(name),
            None,
            "APP9: unsafe thumb name={name:?} must return None even when present in zip"
        );
    }
    assert_eq!(
        feed.thumb("feed.json"),
        None,
        "APP9: thumb('feed.json') must return None"
    );

    // Damaged zips
    let half = &valid_zip[..valid_zip.len() / 2];
    let tail_cut = &valid_zip[..valid_zip.len() - 8];
    let head_cut = &valid_zip[4..];
    let damaged: Vec<(&str, &[u8])> = vec![
        ("empty", &[]),
        ("garbage", b"not a zip file at all 1234567890"),
        ("half truncated", half),
        ("tail truncated", tail_cut),
        ("head truncated", head_cut),
    ];
    for (label, bytes) in damaged {
        assert!(
            Feed::open(bytes).is_err(),
            "APP9: damaged zip ({label}) must return Err"
        );
    }

    // Missing feed.json
    let no_feed_zip = build_zip(&[("thumbs/a.jpg", b"abc", CompressionMethod::Stored)]);
    assert!(
        Feed::open(&no_feed_zip).is_err(),
        "APP9: zip missing feed.json must return Err"
    );

    // Invalid JSON in feed.json
    let bad_json_zip = build_zip(&[("feed.json", b"{not valid json", CompressionMethod::Stored)]);
    assert!(
        Feed::open(&bad_json_zip).is_err(),
        "APP9: corrupt feed.json must return Err"
    );

    // Schema and generated_at edge cases
    let bad_feeds: Vec<(&str, Value)> = vec![
        ("wrong schema v2", json!({"schema": "app-feed/2", "generated_at": 100})),
        ("wrong schema upper", json!({"schema": "APP-FEED/1", "generated_at": 100})),
        ("missing schema", json!({"generated_at": 100})),
        ("null schema", json!({"schema": null, "generated_at": 100})),
        ("generated_at zero", json!({"schema": "app-feed/1", "generated_at": 0})),
        ("generated_at negative", json!({"schema": "app-feed/1", "generated_at": -1})),
        ("generated_at float", json!({"schema": "app-feed/1", "generated_at": 100.5})),
        ("generated_at string", json!({"schema": "app-feed/1", "generated_at": "100"})),
        ("generated_at null", json!({"schema": "app-feed/1", "generated_at": null})),
        ("generated_at missing", json!({"schema": "app-feed/1"})),
        ("non-object root", json!(["app-feed/1", 100])),
    ];
    for (label, doc) in bad_feeds {
        let z = build_feed_zip(&doc, &[]);
        assert!(
            Feed::open(&z).is_err(),
            "APP9: invalid feed.json ({label}, doc={doc}) must return Err"
        );
    }

    // generated_at == 1 is the smallest valid positive whole number
    let min_gen_zip = build_feed_zip(&json!({"schema": "app-feed/1", "generated_at": 1}), &[]);
    let min_feed = Feed::open(&min_gen_zip).expect("APP9: generated_at=1 must be Ok");
    assert_eq!(min_feed.made_at(), 1, "APP9: made_at() must be 1");
}

#[test]
fn app9_exact_limits_zip_size_entry_count_and_unpacked_size() {
    let feed_bytes = serde_json::to_vec(&json!({
        "schema": "app-feed/1",
        "generated_at": 1_798_207_297,
        "formats": [],
        "footage_types": [],
        "edits": [],
        "videos": []
    }))
    .unwrap();

    // 1. Zip byte size limit: 32,000,000 Ok vs 32,000,001 Err
    let zip_32m_ok = build_exact_size_zip(&feed_bytes, 32_000_000);
    assert!(
        Feed::open(&zip_32m_ok).is_ok(),
        "APP9: zip of exact 32,000,000 bytes must be Ok"
    );
    let zip_32m_err = build_exact_size_zip(&feed_bytes, 32_000_001);
    assert!(
        Feed::open(&zip_32m_err).is_err(),
        "APP9: zip of 32,000,001 bytes must be Err"
    );

    // 2. Entry count limit: 3,000 Ok vs 3,001 Err
    let build_n_entries = |total_entries: usize| -> Vec<u8> {
        let mut cursor = Cursor::new(Vec::new());
        {
            let mut writer = ZipWriter::new(&mut cursor);
            let opts = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
            writer.start_file("feed.json", opts).unwrap();
            writer.write_all(&feed_bytes).unwrap();
            for i in 1..total_entries {
                writer.start_file(format!("e{i}.txt"), opts).unwrap();
            }
            writer.finish().unwrap();
        }
        cursor.into_inner()
    };

    let zip_3000 = build_n_entries(3_000);
    assert!(
        Feed::open(&zip_3000).is_ok(),
        "APP9: zip with exact 3,000 entries must be Ok"
    );
    let zip_3001 = build_n_entries(3_001);
    assert!(
        Feed::open(&zip_3001).is_err(),
        "APP9: zip with 3,001 entries must be Err"
    );

    // 3. Unpacked size limit: 96,000,000 Ok vs 96,000,001 Err (compressed via Deflate so zip << 32MB)
    let build_unpacked_total = |total_unpacked: usize| -> Vec<u8> {
        let pad_len = total_unpacked - feed_bytes.len();
        let mut cursor = Cursor::new(Vec::new());
        {
            let mut writer = ZipWriter::new(&mut cursor);
            let opts = SimpleFileOptions::default()
                .compression_method(CompressionMethod::Deflated)
                .compression_level(Some(1));
            writer.start_file("feed.json", opts).unwrap();
            writer.write_all(&feed_bytes).unwrap();
            writer.start_file("bomb.bin", opts).unwrap();
            let chunk = vec![0u8; 1_048_576];
            let mut remaining = pad_len;
            while remaining > 0 {
                let n = remaining.min(chunk.len());
                writer.write_all(&chunk[..n]).unwrap();
                remaining -= n;
            }
            writer.finish().unwrap();
        }
        cursor.into_inner()
    };

    let zip_96m_ok = build_unpacked_total(96_000_000);
    assert!(
        zip_96m_ok.len() <= 32_000_000,
        "APP9 helper: compressed 96M zip must be <= 32MB, got {}",
        zip_96m_ok.len()
    );
    assert!(
        Feed::open(&zip_96m_ok).is_ok(),
        "APP9: zip unpacking to exact 96,000,000 bytes (compressed {} bytes) must be Ok",
        zip_96m_ok.len()
    );

    let zip_96m_err = build_unpacked_total(96_000_001);
    assert!(
        zip_96m_err.len() <= 32_000_000,
        "APP9 helper: compressed 96M+1 zip must be <= 32MB, got {}",
        zip_96m_err.len()
    );
    assert!(
        Feed::open(&zip_96m_err).is_err(),
        "APP9: zip unpacking to 96,000,001 bytes (compressed {} bytes) must be Err",
        zip_96m_err.len()
    );

    // Multi-entry total unpacked size: two 50,000,000-byte entries (each <= 96M, total > 96M) -> Err
    let zip_two_50m = {
        let mut cursor = Cursor::new(Vec::new());
        {
            let mut writer = ZipWriter::new(&mut cursor);
            let opts = SimpleFileOptions::default()
                .compression_method(CompressionMethod::Deflated)
                .compression_level(Some(1));
            writer.start_file("feed.json", opts).unwrap();
            writer.write_all(&feed_bytes).unwrap();
            let chunk = vec![0u8; 1_048_576];
            for entry_name in ["part1.bin", "part2.bin"] {
                writer.start_file(entry_name, opts).unwrap();
                let mut rem = 50_000_000usize;
                while rem > 0 {
                    let n = rem.min(chunk.len());
                    writer.write_all(&chunk[..n]).unwrap();
                    rem -= n;
                }
            }
            writer.finish().unwrap();
        }
        cursor.into_inner()
    };
    assert!(
        Feed::open(&zip_two_50m).is_err(),
        "APP9: zip with two 50,000,000-byte entries (total > 96,000,000 unpacked) must be Err"
    );
}

// ---------------- APP10: only forward ----------------

#[test]
fn app10_replaces_boundaries() {
    let now: i64 = 1_798_207_297;
    let old: i64 = now - 3600;

    let cases = [
        (old, old - 1, now, false, "new < old (rollback)"),
        (old, old, now, false, "new == old (same timestamp)"),
        (old, old + 1, now, true, "new == old + 1 (just forward)"),
        (old, now - 1, now, true, "both in past, forward"),
        (old, now, now, true, "new == now"),
        (
            old,
            now + DAY - 1,
            now,
            true,
            "new == now + DAY - 1 (just inside upper bound)",
        ),
        (
            old,
            now + DAY,
            now,
            true,
            "new == now + DAY (exact upper bound)",
        ),
        (
            old,
            now + DAY + 1,
            now,
            false,
            "new == now + DAY + 1 (just outside upper bound)",
        ),
        (
            now + DAY + 10,
            now + DAY + 20,
            now,
            false,
            "old already past now+DAY and new > old",
        ),
    ];

    for (o, n, t, expected, label) in cases {
        let actual = replaces(o, n, t);
        assert_eq!(
            actual, expected,
            "APP10 ({label}): replaces(old={o}, new={n}, now={t}) expected={expected} got={actual}"
        );
    }
}
