use std::cell::Cell;
use std::collections::HashSet;
use std::io::{Cursor, Write};

use organic_core::{
    clean_brief, ideas_prompt, link_allowed, may_use_publik, parse_ideas, replaces, Feed, Gate,
    Idea, May,
};
use proptest::prelude::*;
use proptest::test_runner::{Config, RngAlgorithm, TestRng, TestRunner};
use serde_json::{json, Value};
use zip::write::SimpleFileOptions;
use zip::{CompressionMethod, ZipWriter};

const DAY: i64 = 86_400;
const PLATFORMS: [&str; 3] = ["instagram", "tiktok", "youtube"];
const TOPICS: [&str; 3] = ["hooks", "growth", "saas"];
const FOOTAGES: [&str; 2] = ["talking_head_selfie", "screen_demo"];

fn seeded_runner() -> TestRunner {
    let config = Config {
        cases: 256,
        failure_persistence: None,
        ..Config::default()
    };
    let rng = TestRng::from_seed(RngAlgorithm::ChaCha, &[7; 32]);
    TestRunner::new_with_rng(config, rng)
}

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

fn build_feed_zip(feed_json: &Value) -> Vec<u8> {
    let bytes = serde_json::to_vec(feed_json).expect("serialize feed.json");
    build_zip(&[("feed.json", &bytes, CompressionMethod::Deflated)])
}

#[derive(Clone, Debug)]
enum TsSpec {
    AgeOffset(i64),
    ExactCapMinus1,
    ExactCap,
    ExactCapPlus1,
    Exact21Day,
    Exact21DayPlus1,
    Missing,
    Null,
    StringNum,
    Fraction,
    BoolVal,
}

fn ts_spec_strategy() -> impl Strategy<Value = TsSpec> {
    prop_oneof![
        3 => (-2i64..=30i64).prop_map(TsSpec::AgeOffset),
        3 => (-2 * DAY..=30 * DAY).prop_map(TsSpec::AgeOffset),
        2 => Just(TsSpec::AgeOffset(-1)),
        2 => Just(TsSpec::AgeOffset(0)),
        2 => Just(TsSpec::AgeOffset(1)),
        2 => Just(TsSpec::ExactCapMinus1),
        2 => Just(TsSpec::ExactCap),
        2 => Just(TsSpec::ExactCapPlus1),
        2 => Just(TsSpec::Exact21Day),
        2 => Just(TsSpec::Exact21DayPlus1),
        1 => Just(TsSpec::Missing),
        1 => Just(TsSpec::Null),
        1 => Just(TsSpec::StringNum),
        1 => Just(TsSpec::Fraction),
        1 => Just(TsSpec::BoolVal),
    ]
}

fn build_video_from_spec(
    id: &str,
    platform: &str,
    topic: &str,
    now: i64,
    cap_secs: i64,
    spec: &TsSpec,
) -> (Value, Option<i64>) {
    let mut obj = json!({
        "id": id,
        "platform": platform,
        "url": format!("https://{platform}.com/video/{id}"),
        "author": format!("@creator_{id}"),
        "title": format!("Title {id}"),
        "thumb": null,
        "views": 10_000,
        "topic": topic,
    });
    let whole_ts = match *spec {
        TsSpec::AgeOffset(age) => {
            let ts = now - age;
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!(ts));
            Some(ts)
        }
        TsSpec::ExactCapMinus1 => {
            let ts = now - cap_secs + 1;
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!(ts));
            Some(ts)
        }
        TsSpec::ExactCap => {
            let ts = now - cap_secs;
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!(ts));
            Some(ts)
        }
        TsSpec::ExactCapPlus1 => {
            let ts = now - cap_secs - 1;
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!(ts));
            Some(ts)
        }
        TsSpec::Exact21Day => {
            let ts = now - 21 * DAY;
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!(ts));
            Some(ts)
        }
        TsSpec::Exact21DayPlus1 => {
            let ts = now - 21 * DAY - 1;
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!(ts));
            Some(ts)
        }
        TsSpec::Missing => None,
        TsSpec::Null => {
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), Value::Null);
            None
        }
        TsSpec::StringNum => {
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!((now - 10).to_string()));
            None
        }
        TsSpec::Fraction => {
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!((now - 10) as f64 + 0.5));
            None
        }
        TsSpec::BoolVal => {
            obj.as_object_mut()
                .unwrap()
                .insert("published_at".to_string(), json!(true));
            None
        }
    };
    (obj, whole_ts)
}

fn model_passes_app2(published_at: Option<i64>, now: i64, days: u32) -> bool {
    let Some(ts) = published_at else {
        return false;
    };
    let age = (now as i128) - (ts as i128);
    let max_age = (days.min(21) as i128) * (DAY as i128);
    age >= 0 && age <= max_age
}

// ---------------- APP1 ----------------

#[test]
fn app1_locked_first() {
    #[derive(Clone, Debug)]
    enum GateOp {
        Open,
        Close,
        Check,
    }

    let op_strat = prop_oneof![
        Just(GateOp::Open),
        Just(GateOp::Close),
        Just(GateOp::Check),
    ];
    let strat = (any::<bool>(), prop::collection::vec(op_strat, 0..32));

    let saw_ok = Cell::new(false);
    let saw_closed_after_open = Cell::new(false);
    let saw_default = Cell::new(false);
    let saw_new = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(&strat, |(use_default, ops)| {
            let gate = if use_default {
                saw_default.set(true);
                Gate::default()
            } else {
                saw_new.set(true);
                Gate::new()
            };

            prop_assert!(
                gate.check().is_err(),
                "APP1: newly constructed gate (use_default={}) must be locked",
                use_default
            );

            let mut expected_open = false;
            let mut ever_opened = false;
            for (step, op) in ops.iter().enumerate() {
                match op {
                    GateOp::Open => {
                        gate.open();
                        expected_open = true;
                        ever_opened = true;
                    }
                    GateOp::Close => {
                        gate.close();
                        expected_open = false;
                    }
                    GateOp::Check => {}
                }
                let actual_open = gate.check().is_ok();
                if actual_open {
                    saw_ok.set(true);
                } else if ever_opened {
                    saw_closed_after_open.set(true);
                }
                prop_assert_eq!(
                    actual_open,
                    expected_open,
                    "APP1: step={} ops={:?} expected_open={} actual_open={}",
                    step,
                    ops,
                    expected_open,
                    actual_open
                );
            }
            Ok(())
        })
        .expect("APP1 property failed");

    assert!(saw_ok.get(), "APP1: property never reached open state");
    assert!(
        saw_closed_after_open.get(),
        "APP1: property never reached closed-after-open state"
    );
    assert!(
        saw_default.get() && saw_new.get(),
        "APP1: cover new and default"
    );
}

// ---------------- APP2 ----------------

#[test]
fn app2_nothing_old() {
    let days_strat = prop_oneof![
        1 => Just(0u32),
        3 => 1u32..=20u32,
        2 => Just(21u32),
        2 => 22u32..=90u32,
        1 => Just(u32::MAX),
    ];
    let vid_strat = (0usize..3, 0usize..3, ts_spec_strategy());
    let strat = (
        1_700_000_000i64..=1_900_000_000i64,
        0i64..=60i64,
        days_strat,
        prop::option::of(0usize..3),
        prop::option::of(0usize..3),
        prop::collection::vec(vid_strat, 6..16),
    );

    let saw_kept = Cell::new(false);
    let saw_dropped_future = Cell::new(false);
    let saw_dropped_old = Cell::new(false);
    let saw_dropped_over_21_cap = Cell::new(false);
    let saw_exact_zero_kept = Cell::new(false);
    let saw_exact_cap_kept = Cell::new(false);
    let saw_bad_ts = Cell::new(false);
    let saw_old_feed_with_kept = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(
            &strat,
            |(now, feed_age_days, days, plat_opt, topic_opt, specs)| {
                let cap_secs = (days.min(21) as i64) * DAY;
                let generated_at = now - feed_age_days * DAY;
                let platform_filter = plat_opt.map(|i| PLATFORMS[i]);
                let topic_filter = topic_opt.map(|i| TOPICS[i]);

                let mut videos = Vec::with_capacity(specs.len());
                let mut meta: Vec<(String, &'static str, &'static str, Option<i64>)> =
                    Vec::with_capacity(specs.len());

                for (idx, (pi, ti, ts_spec)) in specs.iter().enumerate() {
                    let id = format!("v_{idx}");
                    let plat = PLATFORMS[*pi];
                    let topic = TOPICS[*ti];
                    let (v, whole_ts) =
                        build_video_from_spec(&id, plat, topic, now, cap_secs, ts_spec);
                    if let Some(ts) = whole_ts {
                        let age = now - ts;
                        if age < 0 {
                            saw_dropped_future.set(true);
                        } else if age == 0 {
                            saw_exact_zero_kept.set(true);
                        } else if age == cap_secs {
                            saw_exact_cap_kept.set(true);
                        } else if age > cap_secs {
                            saw_dropped_old.set(true);
                            if days > 21 && age > 21 * DAY && age <= (days as i64) * DAY {
                                saw_dropped_over_21_cap.set(true);
                            }
                        }
                    } else {
                        saw_bad_ts.set(true);
                    }
                    videos.push(v);
                    meta.push((id, plat, topic, whole_ts));
                }

                let feed_json = json!({
                    "schema": "app-feed/1",
                    "generated_at": generated_at,
                    "formats": [
                        {
                            "format_id": "fmt_all",
                            "format_label": "All",
                            "evidence": {"status": "proven"},
                            "examples": videos
                        }
                    ],
                    "footage_types": [{"key": "talking_head_selfie", "label": "S", "hint": "H"}],
                    "edits": [
                        {
                            "style_id": "edit_all",
                            "footage": "talking_head_selfie",
                            "label": "All",
                            "proven": true,
                            "examples": videos
                        }
                    ],
                    "videos": videos
                });

                let zip = build_feed_zip(&feed_json);
                let feed = Feed::open(&zip).expect("APP2: generated valid feed zip must open");

                let expected_video_ids: Vec<String> = meta
                    .iter()
                    .filter(|(_, plat, topic, ts)| {
                        model_passes_app2(*ts, now, days)
                            && platform_filter.map_or(true, |p| p == *plat)
                            && topic_filter.map_or(true, |t| t == *topic)
                    })
                    .map(|(id, _, _, _)| id.clone())
                    .collect();

                let actual_videos = feed.videos(now, days, platform_filter, topic_filter);
                let actual_video_ids: Vec<String> = actual_videos
                    .iter()
                    .map(|v| v["id"].as_str().unwrap().to_string())
                    .collect();

                if !actual_video_ids.is_empty() {
                    saw_kept.set(true);
                    if feed_age_days >= 22 {
                        saw_old_feed_with_kept.set(true);
                    }
                }

                prop_assert_eq!(
                    &actual_video_ids,
                    &expected_video_ids,
                    "APP2: videos(now={}, days={}, plat={:?}, topic={:?}, feed_age_days={}) mismatch",
                    now,
                    days,
                    platform_filter,
                    topic_filter,
                    feed_age_days
                );

                let expected_fmt_ex: Vec<String> = meta
                    .iter()
                    .filter(|(_, plat, _, ts)| {
                        model_passes_app2(*ts, now, days)
                            && platform_filter.map_or(true, |p| p == *plat)
                    })
                    .take(6)
                    .map(|(id, _, _, _)| id.clone())
                    .collect();
                let actual_fmts = feed.formats(now, days, platform_filter);
                if expected_fmt_ex.is_empty() {
                    prop_assert!(
                        actual_fmts.is_empty(),
                        "APP2: formats(now={}, days={}, plat={:?}) must be empty when no video passes APP2",
                        now,
                        days,
                        platform_filter
                    );
                } else {
                    prop_assert_eq!(actual_fmts.len(), 1, "APP2: expected 1 format");
                    let actual_ex: Vec<String> = actual_fmts[0]["examples"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|v| v["id"].as_str().unwrap().to_string())
                        .collect();
                    prop_assert_eq!(
                        actual_ex,
                        expected_fmt_ex,
                        "APP2: format examples(now={}, days={}, plat={:?}) mismatch",
                        now,
                        days,
                        platform_filter
                    );
                }

                let expected_edit_ex: Vec<String> = meta
                    .iter()
                    .filter(|(_, _, _, ts)| model_passes_app2(*ts, now, 21))
                    .take(6)
                    .map(|(id, _, _, _)| id.clone())
                    .collect();
                let actual_edits = feed.edits(now, "talking_head_selfie");
                if expected_edit_ex.is_empty() {
                    prop_assert!(
                        actual_edits.is_empty(),
                        "APP2: edits(now={}) must be empty when no video passes 21-day APP2",
                        now
                    );
                } else {
                    prop_assert_eq!(actual_edits.len(), 1, "APP2: expected 1 edit");
                    let actual_ex: Vec<String> = actual_edits[0]["examples"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|v| v["id"].as_str().unwrap().to_string())
                        .collect();
                    prop_assert_eq!(
                        actual_ex,
                        expected_edit_ex,
                        "APP2: edit examples(now={}) mismatch",
                        now
                    );
                }

                Ok(())
            },
        )
        .expect("APP2 property failed");

    assert!(saw_kept.get(), "APP2: filter test never kept any video");
    assert!(saw_dropped_future.get(), "APP2: never hit age < 0");
    assert!(saw_dropped_old.get(), "APP2: never hit age > cap");
    assert!(
        saw_dropped_over_21_cap.get(),
        "APP2: never hit days > 21 cap boundary"
    );
    assert!(saw_exact_zero_kept.get(), "APP2: never hit age == 0");
    assert!(saw_exact_cap_kept.get(), "APP2: never hit age == cap");
    assert!(
        saw_bad_ts.get(),
        "APP2: never hit missing/non-whole published_at"
    );
    assert!(
        saw_old_feed_with_kept.get(),
        "APP2: never tested weeks-old feed keeping fresh video"
    );
}

// ---------------- APP3 ----------------

#[test]
fn app3_honest_proof() {
    #[derive(Clone, Debug)]
    enum EvSpec {
        Proven,
        ProvenUpper,
        ProvenSpaces,
        Early,
        NullStatus,
        MissingStatus,
        MissingEvidence,
    }
    #[derive(Clone, Debug)]
    enum EditProvenSpec {
        True,
        False,
        StringTrue,
        IntOne,
        NullVal,
        Missing,
    }

    let ev_strat = prop_oneof![
        3 => Just(EvSpec::Proven),
        1 => Just(EvSpec::ProvenUpper),
        1 => Just(EvSpec::ProvenSpaces),
        2 => Just(EvSpec::Early),
        1 => Just(EvSpec::NullStatus),
        1 => Just(EvSpec::MissingStatus),
        1 => Just(EvSpec::MissingEvidence),
    ];
    let ep_strat = prop_oneof![
        3 => Just(EditProvenSpec::True),
        2 => Just(EditProvenSpec::False),
        1 => Just(EditProvenSpec::StringTrue),
        1 => Just(EditProvenSpec::IntOne),
        1 => Just(EditProvenSpec::NullVal),
        1 => Just(EditProvenSpec::Missing),
    ];

    let fmt_strat = prop::collection::vec((ev_strat, prop::option::of(any::<bool>())), 2..12);
    let edit_strat = prop::collection::vec(ep_strat, 2..12);

    let saw_fmt_proven = Cell::new(false);
    let saw_fmt_unproven = Cell::new(false);
    let saw_fmt_reordered = Cell::new(false);
    let saw_edit_proven = Cell::new(false);
    let saw_edit_unproven = Cell::new(false);
    let saw_edit_reordered = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(&(fmt_strat, edit_strat), |(fmt_specs, edit_specs)| {
            let now: i64 = 1_798_207_297;
            let fresh_vid = json!({
                "id": "fresh_1",
                "platform": "instagram",
                "url": "https://instagram.com/reel/1",
                "author": "@a",
                "title": "Fresh",
                "thumb": null,
                "published_at": now - 60,
                "views": 1000,
                "topic": "hooks"
            });

            let mut formats = Vec::new();
            let mut fmt_model: Vec<(String, bool)> = Vec::new();
            for (idx, (ev, spoof_proven)) in fmt_specs.iter().enumerate() {
                let fid = format!("fmt_{idx}");
                let is_proven = matches!(ev, EvSpec::Proven);
                if is_proven {
                    saw_fmt_proven.set(true);
                } else {
                    saw_fmt_unproven.set(true);
                }
                let mut obj = json!({
                    "format_id": fid,
                    "format_label": format!("Label {idx}"),
                    "examples": [fresh_vid]
                });
                match ev {
                    EvSpec::Proven => {
                        obj["evidence"] = json!({"status": "proven"});
                    }
                    EvSpec::ProvenUpper => {
                        obj["evidence"] = json!({"status": "Proven"});
                    }
                    EvSpec::ProvenSpaces => {
                        obj["evidence"] = json!({"status": " proven "});
                    }
                    EvSpec::Early => {
                        obj["evidence"] = json!({"status": "early"});
                    }
                    EvSpec::NullStatus => {
                        obj["evidence"] = json!({"status": null});
                    }
                    EvSpec::MissingStatus => {
                        obj["evidence"] = json!({});
                    }
                    EvSpec::MissingEvidence => {}
                }
                if let Some(sp) = spoof_proven {
                    obj["proven"] = json!(*sp);
                }
                formats.push(obj);
                fmt_model.push((fid, is_proven));
            }

            let mut edits = Vec::new();
            let mut edit_model: Vec<(String, bool)> = Vec::new();
            for (idx, ep) in edit_specs.iter().enumerate() {
                let sid = format!("edit_{idx}");
                let is_proven = matches!(ep, EditProvenSpec::True);
                if is_proven {
                    saw_edit_proven.set(true);
                } else {
                    saw_edit_unproven.set(true);
                }
                let mut obj = json!({
                    "style_id": sid,
                    "footage": "talking_head_selfie",
                    "label": format!("Edit {idx}"),
                    "examples": [fresh_vid]
                });
                match ep {
                    EditProvenSpec::True => obj["proven"] = json!(true),
                    EditProvenSpec::False => obj["proven"] = json!(false),
                    EditProvenSpec::StringTrue => obj["proven"] = json!("true"),
                    EditProvenSpec::IntOne => obj["proven"] = json!(1),
                    EditProvenSpec::NullVal => obj["proven"] = Value::Null,
                    EditProvenSpec::Missing => {}
                }
                edits.push(obj);
                edit_model.push((sid, is_proven));
            }

            let expected_fmts: Vec<(String, bool)> = fmt_model
                .iter()
                .filter(|(_, p)| *p)
                .chain(fmt_model.iter().filter(|(_, p)| !*p))
                .cloned()
                .collect();
            if expected_fmts != fmt_model {
                saw_fmt_reordered.set(true);
            }

            let expected_edits: Vec<(String, bool)> = edit_model
                .iter()
                .filter(|(_, p)| *p)
                .chain(edit_model.iter().filter(|(_, p)| !*p))
                .cloned()
                .collect();
            if expected_edits != edit_model {
                saw_edit_reordered.set(true);
            }

            let feed_json = json!({
                "schema": "app-feed/1",
                "generated_at": now,
                "formats": formats,
                "footage_types": [{"key": "talking_head_selfie", "label": "S", "hint": "H"}],
                "edits": edits,
                "videos": []
            });
            let feed = Feed::open(&build_feed_zip(&feed_json)).expect("APP3: open feed");

            let out_fmts = feed.formats(now, 21, None);
            let actual_fmts: Vec<(String, Value)> = out_fmts
                .iter()
                .map(|f| {
                    (
                        f["format_id"].as_str().unwrap().to_string(),
                        f["proven"].clone(),
                    )
                })
                .collect();
            let expected_fmts_val: Vec<(String, Value)> = expected_fmts
                .iter()
                .map(|(id, p)| (id.clone(), json!(*p)))
                .collect();
            prop_assert_eq!(
                actual_fmts,
                expected_fmts_val,
                "APP3: formats proven/ordering mismatch for input={:?}",
                fmt_specs
            );

            let out_edits = feed.edits(now, "talking_head_selfie");
            let actual_edits: Vec<(String, Value)> = out_edits
                .iter()
                .map(|e| {
                    (
                        e["style_id"].as_str().unwrap().to_string(),
                        e["proven"].clone(),
                    )
                })
                .collect();
            let expected_edits_val: Vec<(String, Value)> = expected_edits
                .iter()
                .map(|(id, p)| (id.clone(), json!(*p)))
                .collect();
            prop_assert_eq!(
                actual_edits,
                expected_edits_val,
                "APP3: edits proven/ordering mismatch for input={:?}",
                edit_specs
            );

            Ok(())
        })
        .expect("APP3 property failed");

    assert!(
        saw_fmt_proven.get() && saw_fmt_unproven.get(),
        "APP3: formats both proven and unproven"
    );
    assert!(
        saw_fmt_reordered.get(),
        "APP3: formats reordering exercised"
    );
    assert!(
        saw_edit_proven.get() && saw_edit_unproven.get(),
        "APP3: edits both proven and unproven"
    );
    assert!(
        saw_edit_reordered.get(),
        "APP3: edits reordering exercised"
    );
}

// ---------------- APP4 ----------------

#[test]
fn app4_no_empty_card() {
    let vid_spec = (
        0usize..3,
        prop_oneof![
            3 => 0i64..=(21 * DAY),
            2 => (21 * DAY + 1)..=(40 * DAY),
            1 => (-5 * DAY)..=-1i64,
        ],
    );
    let fmt_card = (
        any::<bool>(),
        prop::collection::vec(vid_spec.clone(), 0..11),
    );
    let edit_card = (
        any::<bool>(),
        0usize..2,
        prop::collection::vec(vid_spec, 0..11),
    );
    let strat = (
        prop_oneof![Just(7u32), Just(21u32), Just(30u32)],
        prop::option::of(0usize..3),
        prop::collection::vec(fmt_card, 2..8),
        prop::collection::vec(edit_card, 2..8),
    );

    let saw_fmt_dropped = Cell::new(false);
    let saw_fmt_kept = Cell::new(false);
    let saw_fmt_capped_6 = Cell::new(false);
    let saw_edit_dropped = Cell::new(false);
    let saw_edit_kept = Cell::new(false);
    let saw_edit_capped_6 = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(&strat, |(days, plat_opt, fmt_cards, edit_cards)| {
            let now: i64 = 1_798_207_297;
            let plat_filter = plat_opt.map(|i| PLATFORMS[i]);

            let mut formats = Vec::new();
            let mut fmt_expected_raw: Vec<(String, bool, Vec<String>)> = Vec::new();
            for (ci, (is_proven, ex_specs)) in fmt_cards.iter().enumerate() {
                let fid = format!("fmt_{ci}");
                let mut examples = Vec::new();
                let mut valid_ids = Vec::new();
                for (vi, (pi, age)) in ex_specs.iter().enumerate() {
                    let vid = format!("f{ci}_v{vi}");
                    let plat = PLATFORMS[*pi];
                    let ts = now - *age;
                    examples.push(json!({
                        "id": vid,
                        "platform": plat,
                        "url": format!("https://{plat}.com/v/{vid}"),
                        "author": "@c",
                        "title": "T",
                        "thumb": null,
                        "published_at": ts,
                        "views": 100,
                        "topic": "hooks"
                    }));
                    if model_passes_app2(Some(ts), now, days)
                        && plat_filter.map_or(true, |p| p == plat)
                    {
                        valid_ids.push(vid);
                    }
                }
                if valid_ids.is_empty() {
                    saw_fmt_dropped.set(true);
                } else {
                    saw_fmt_kept.set(true);
                    if valid_ids.len() > 6 {
                        saw_fmt_capped_6.set(true);
                    }
                    valid_ids.truncate(6);
                    fmt_expected_raw.push((fid.clone(), *is_proven, valid_ids));
                }
                formats.push(json!({
                    "format_id": fid,
                    "format_label": "L",
                    "evidence": {"status": if *is_proven { "proven" } else { "early" }},
                    "examples": examples
                }));
            }

            let expected_fmts: Vec<(String, Vec<String>)> = fmt_expected_raw
                .iter()
                .filter(|(_, p, _)| *p)
                .chain(fmt_expected_raw.iter().filter(|(_, p, _)| !*p))
                .map(|(id, _, ex)| (id.clone(), ex.clone()))
                .collect();

            let target_footage = FOOTAGES[0];
            let mut edits = Vec::new();
            let mut edit_expected_raw: Vec<(String, bool, Vec<String>)> = Vec::new();
            for (ci, (is_proven, fi, ex_specs)) in edit_cards.iter().enumerate() {
                let sid = format!("edit_{ci}");
                let footage = FOOTAGES[*fi];
                let mut examples = Vec::new();
                let mut valid_ids = Vec::new();
                for (vi, (pi, age)) in ex_specs.iter().enumerate() {
                    let vid = format!("e{ci}_v{vi}");
                    let plat = PLATFORMS[*pi];
                    let ts = now - *age;
                    examples.push(json!({
                        "id": vid,
                        "platform": plat,
                        "url": format!("https://{plat}.com/v/{vid}"),
                        "author": "@c",
                        "title": "T",
                        "thumb": null,
                        "published_at": ts,
                        "views": 100,
                        "topic": "hooks"
                    }));
                    if model_passes_app2(Some(ts), now, 21) {
                        valid_ids.push(vid);
                    }
                }
                if footage == target_footage {
                    if valid_ids.is_empty() {
                        saw_edit_dropped.set(true);
                    } else {
                        saw_edit_kept.set(true);
                        if valid_ids.len() > 6 {
                            saw_edit_capped_6.set(true);
                        }
                        valid_ids.truncate(6);
                        edit_expected_raw.push((sid.clone(), *is_proven, valid_ids));
                    }
                }
                edits.push(json!({
                    "style_id": sid,
                    "footage": footage,
                    "label": "E",
                    "proven": *is_proven,
                    "examples": examples
                }));
            }

            let expected_edits: Vec<(String, Vec<String>)> = edit_expected_raw
                .iter()
                .filter(|(_, p, _)| *p)
                .chain(edit_expected_raw.iter().filter(|(_, p, _)| !*p))
                .map(|(id, _, ex)| (id.clone(), ex.clone()))
                .collect();

            let feed_json = json!({
                "schema": "app-feed/1",
                "generated_at": now,
                "formats": formats,
                "footage_types": [
                    {"key": FOOTAGES[0], "label": "0", "hint": "0"},
                    {"key": FOOTAGES[1], "label": "1", "hint": "1"}
                ],
                "edits": edits,
                "videos": []
            });
            let feed = Feed::open(&build_feed_zip(&feed_json)).expect("APP4: open feed");

            let actual_fmts: Vec<(String, Vec<String>)> = feed
                .formats(now, days, plat_filter)
                .iter()
                .map(|f| {
                    let id = f["format_id"].as_str().unwrap().to_string();
                    let ex = f["examples"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|v| v["id"].as_str().unwrap().to_string())
                        .collect();
                    (id, ex)
                })
                .collect();
            for (id, ex) in &actual_fmts {
                prop_assert!(
                    (1..=6).contains(&ex.len()),
                    "APP4: returned format {} has invalid example count {}",
                    id,
                    ex.len()
                );
            }
            prop_assert_eq!(
                actual_fmts,
                expected_fmts,
                "APP4: formats(days={}, plat={:?}) mismatch",
                days,
                plat_filter
            );

            let actual_edits: Vec<(String, Vec<String>)> = feed
                .edits(now, target_footage)
                .iter()
                .map(|e| {
                    let id = e["style_id"].as_str().unwrap().to_string();
                    let ex = e["examples"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|v| v["id"].as_str().unwrap().to_string())
                        .collect();
                    (id, ex)
                })
                .collect();
            for (id, ex) in &actual_edits {
                prop_assert!(
                    (1..=6).contains(&ex.len()),
                    "APP4: returned edit {} has invalid example count {}",
                    id,
                    ex.len()
                );
            }
            prop_assert_eq!(
                actual_edits,
                expected_edits,
                "APP4: edits(footage={}) mismatch",
                target_footage
            );

            Ok(())
        })
        .expect("APP4 property failed");

    assert!(
        saw_fmt_dropped.get(),
        "APP4: never dropped an empty format card"
    );
    assert!(saw_fmt_kept.get(), "APP4: never kept a format card");
    assert!(
        saw_fmt_capped_6.get(),
        "APP4: never capped format examples to 6"
    );
    assert!(
        saw_edit_dropped.get(),
        "APP4: never dropped an empty edit card"
    );
    assert!(saw_edit_kept.get(), "APP4: never kept an edit card");
    assert!(
        saw_edit_capped_6.get(),
        "APP4: never capped edit examples to 6"
    );
}

// ---------------- APP5 ----------------

#[test]
fn app5_fellowship_money() {
    #[derive(Clone, Debug)]
    enum ClaimSpec {
        Claimed,
        Unclaimed,
        Pending,
        WrongCase,
        Missing,
        NullVal,
        BoolVal,
    }
    #[derive(Clone, Debug)]
    enum GrantSpec {
        Missing,
        NullVal,
        NotObj,
        MissingRemaining,
        Zero,
        Pos(i64),
        Neg(i64),
        Frac(f64),
        TextZero,
        TextPos,
        NullRemaining,
        BoolRemaining,
    }
    #[derive(Clone, Debug)]
    enum WalletSpec {
        Object(ClaimSpec, GrantSpec),
        NonObject(Value),
    }

    let claim_strat = prop_oneof![
        6 => Just(ClaimSpec::Claimed),
        1 => Just(ClaimSpec::Unclaimed),
        1 => Just(ClaimSpec::Pending),
        1 => Just(ClaimSpec::WrongCase),
        1 => Just(ClaimSpec::Missing),
        1 => Just(ClaimSpec::NullVal),
        1 => Just(ClaimSpec::BoolVal),
    ];
    let grant_strat = prop_oneof![
        3 => Just(GrantSpec::Zero),
        2 => Just(GrantSpec::Pos(1)),
        2 => (2i64..=10_000_000_000i64).prop_map(GrantSpec::Pos),
        1 => Just(GrantSpec::Neg(-1)),
        1 => (-1_000_000i64..=-2i64).prop_map(GrantSpec::Neg),
        1 => Just(GrantSpec::Frac(0.5)),
        1 => Just(GrantSpec::Frac(12.75)),
        1 => Just(GrantSpec::TextZero),
        1 => Just(GrantSpec::TextPos),
        1 => Just(GrantSpec::Missing),
        1 => Just(GrantSpec::NullVal),
        1 => Just(GrantSpec::NotObj),
        1 => Just(GrantSpec::MissingRemaining),
        1 => Just(GrantSpec::NullRemaining),
        1 => Just(GrantSpec::BoolRemaining),
    ];
    let strat = prop_oneof![
        12 => (claim_strat, grant_strat).prop_map(|(c, g)| WalletSpec::Object(c, g)),
        1 => Just(WalletSpec::NonObject(Value::Null)),
        1 => Just(WalletSpec::NonObject(json!([]))),
    ];

    let saw_yes = Cell::new(false);
    let saw_fellowship = Cell::new(false);
    let saw_unknown = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(&strat, |spec| {
            let (wallet, expected) = match &spec {
                WalletSpec::NonObject(v) => (v.clone(), May::Unknown),
                WalletSpec::Object(claim, grant) => {
                    let mut obj = serde_json::Map::new();
                    let is_claimed = matches!(claim, ClaimSpec::Claimed);
                    match claim {
                        ClaimSpec::Claimed => {
                            obj.insert("claim_state".to_string(), json!("claimed"));
                        }
                        ClaimSpec::Unclaimed => {
                            obj.insert("claim_state".to_string(), json!("unclaimed"));
                        }
                        ClaimSpec::Pending => {
                            obj.insert("claim_state".to_string(), json!("pending"));
                        }
                        ClaimSpec::WrongCase => {
                            obj.insert("claim_state".to_string(), json!("Claimed"));
                        }
                        ClaimSpec::Missing => {}
                        ClaimSpec::NullVal => {
                            obj.insert("claim_state".to_string(), Value::Null);
                        }
                        ClaimSpec::BoolVal => {
                            obj.insert("claim_state".to_string(), json!(true));
                        }
                    }

                    let grant_outcome = match grant {
                        GrantSpec::Missing => May::Unknown,
                        GrantSpec::NullVal => {
                            obj.insert("grant".to_string(), Value::Null);
                            May::Unknown
                        }
                        GrantSpec::NotObj => {
                            obj.insert("grant".to_string(), json!("none"));
                            May::Unknown
                        }
                        GrantSpec::MissingRemaining => {
                            obj.insert("grant".to_string(), json!({}));
                            May::Unknown
                        }
                        GrantSpec::Zero => {
                            obj.insert("grant".to_string(), json!({"remaining_micros": 0}));
                            May::Yes
                        }
                        GrantSpec::Pos(n) => {
                            obj.insert("grant".to_string(), json!({"remaining_micros": *n}));
                            May::Fellowship
                        }
                        GrantSpec::Neg(n) => {
                            obj.insert("grant".to_string(), json!({"remaining_micros": *n}));
                            May::Unknown
                        }
                        GrantSpec::Frac(f) => {
                            obj.insert("grant".to_string(), json!({"remaining_micros": *f}));
                            May::Unknown
                        }
                        GrantSpec::TextZero => {
                            obj.insert("grant".to_string(), json!({"remaining_micros": "0"}));
                            May::Unknown
                        }
                        GrantSpec::TextPos => {
                            obj.insert("grant".to_string(), json!({"remaining_micros": "500"}));
                            May::Unknown
                        }
                        GrantSpec::NullRemaining => {
                            obj.insert("grant".to_string(), json!({"remaining_micros": null}));
                            May::Unknown
                        }
                        GrantSpec::BoolRemaining => {
                            obj.insert("grant".to_string(), json!({"remaining_micros": false}));
                            May::Unknown
                        }
                    };

                    let expected = if is_claimed {
                        grant_outcome
                    } else {
                        May::Unknown
                    };
                    (Value::Object(obj), expected)
                }
            };

            match expected {
                May::Yes => saw_yes.set(true),
                May::Fellowship => saw_fellowship.set(true),
                May::Unknown => saw_unknown.set(true),
            }

            let actual = may_use_publik(&wallet);
            prop_assert_eq!(
                actual,
                expected,
                "APP5: may_use_publik({}) expected={:?} got={:?}",
                wallet,
                expected,
                actual
            );
            Ok(())
        })
        .expect("APP5 property failed");

    assert!(saw_yes.get(), "APP5: never generated May::Yes");
    assert!(
        saw_fellowship.get(),
        "APP5: never generated May::Fellowship"
    );
    assert!(saw_unknown.get(), "APP5: never generated May::Unknown");
}

// ---------------- APP6 ----------------

#[test]
fn app6_brief() {
    fn model_clean_brief(input: &str) -> Result<String, ()> {
        let no_ctrl: String = input
            .chars()
            .filter(|c| !c.is_control() || c.is_whitespace())
            .collect();
        let collapsed = no_ctrl
            .split(char::is_whitespace)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(" ");
        let count = collapsed.chars().count();
        if (10..=2_000).contains(&count) {
            Ok(collapsed)
        } else {
            Err(())
        }
    }

    let atom_strat = prop_oneof![
        6 => prop::sample::select(vec!['a', 'Z', '0', 'é', '中', '🚀', ',', '.']),
        3 => prop::sample::select(vec![' ', '\t', '\n', '\r', '\u{00A0}', '\u{2003}', '\u{0085}']),
        2 => prop::sample::select(vec!['\0', '\x01', '\x07', '\x1b', '\x7f', '\u{0080}', '\u{009f}']),
    ];

    let strat = prop_oneof![
        2 => prop::collection::vec(atom_strat.clone(), 0..20).prop_map(|v| v.into_iter().collect::<String>()),
        2 => (prop::sample::select(vec!['a', 'é', '🚀']), prop::sample::select(vec![9usize, 10, 11]))
            .prop_map(|(ch, n)| format!(" \t\x00{}\x07\n ", std::iter::repeat(ch).take(n).collect::<String>())),
        2 => prop::collection::vec(atom_strat, 20..120).prop_map(|v| v.into_iter().collect::<String>()),
        2 => (prop::sample::select(vec!['x', 'é', '🚀']), prop::sample::select(vec![1999usize, 2000, 2001, 2010]))
            .prop_map(|(ch, n)| format!("  \x00{}\r\n\x1b  ", std::iter::repeat(ch).take(n).collect::<String>())),
    ];

    let saw_too_short = Cell::new(false);
    let saw_exact_10 = Cell::new(false);
    let saw_mid_ok = Cell::new(false);
    let saw_exact_2000 = Cell::new(false);
    let saw_too_long = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(&strat, |input| {
            let expected = model_clean_brief(&input);
            let actual = clean_brief(&input);

            match (&expected, &actual) {
                (Ok(exp), Ok(act)) => {
                    let len = exp.chars().count();
                    if len == 10 {
                        saw_exact_10.set(true);
                    } else if len == 2000 {
                        saw_exact_2000.set(true);
                    } else {
                        saw_mid_ok.set(true);
                    }
                    prop_assert_eq!(
                        act,
                        exp,
                        "APP6: clean_brief({:?}) mismatch",
                        input.chars().take(80).collect::<String>()
                    );
                    let second = clean_brief(act);
                    prop_assert_eq!(
                        second.as_deref(),
                        Ok(act.as_str()),
                        "APP6: idempotence violated for {:?}",
                        act.chars().take(80).collect::<String>()
                    );
                }
                (Err(()), Err(_)) => {
                    let no_ctrl: String = input
                        .chars()
                        .filter(|c| !c.is_control() || c.is_whitespace())
                        .collect();
                    let count = no_ctrl
                        .split(char::is_whitespace)
                        .filter(|s| !s.is_empty())
                        .collect::<Vec<_>>()
                        .join(" ")
                        .chars()
                        .count();
                    if count < 10 {
                        saw_too_short.set(true);
                    } else if count > 2000 {
                        saw_too_long.set(true);
                    }
                }
                (Ok(exp), Err(e)) => {
                    prop_assert!(
                        false,
                        "APP6: expected Ok (len={}) for input {:?}, got Err({:?})",
                        exp.chars().count(),
                        input.chars().take(80).collect::<String>(),
                        e
                    );
                }
                (Err(()), Ok(act)) => {
                    prop_assert!(
                        false,
                        "APP6: expected Err for input {:?}, got Ok(len={})",
                        input.chars().take(80).collect::<String>(),
                        act.chars().count()
                    );
                }
            }
            Ok(())
        })
        .expect("APP6 property failed");

    assert!(saw_too_short.get(), "APP6: never hit < 10 chars");
    assert!(saw_exact_10.get(), "APP6: never hit == 10 chars");
    assert!(saw_mid_ok.get(), "APP6: never hit 11..1999 chars");
    assert!(saw_exact_2000.get(), "APP6: never hit == 2000 chars");
    assert!(saw_too_long.get(), "APP6: never hit > 2000 chars");
}

// ---------------- APP7 ----------------

#[test]
fn app7_ideas_point_at_evidence() {
    #[derive(Clone, Debug)]
    enum TextChoice {
        Valid(char, usize),
        Empty,
        Spaces,
        Missing,
    }
    #[derive(Clone, Debug)]
    enum WrapMode {
        Raw,
        FenceJson,
        ProseAround,
    }
    #[derive(Clone, Debug)]
    struct CandSpec {
        fmt_choice: Option<usize>,
        title: TextChoice,
        hook: TextChoice,
        shots: Vec<TextChoice>,
    }
    #[derive(Clone, Debug)]
    enum ReplyMode {
        Structured(WrapMode, Vec<CandSpec>),
        Hostile(String),
    }

    let title_strat = prop_oneof![
        4 => (prop::sample::select(vec!['t', 'é', '🔥']), prop::sample::select(vec![1usize, 15, 119, 120, 121, 140]))
            .prop_map(|(c, n)| TextChoice::Valid(c, n)),
        1 => Just(TextChoice::Empty),
        1 => Just(TextChoice::Spaces),
        1 => Just(TextChoice::Missing),
    ];
    let hook_strat = prop_oneof![
        4 => (prop::sample::select(vec!['h', 'é', '🎬']), prop::sample::select(vec![1usize, 25, 299, 300, 301, 330]))
            .prop_map(|(c, n)| TextChoice::Valid(c, n)),
        1 => Just(TextChoice::Empty),
        1 => Just(TextChoice::Spaces),
        1 => Just(TextChoice::Missing),
    ];
    let shot_strat = prop_oneof![
        5 => (prop::sample::select(vec!['s', 'é', '🚀']), prop::sample::select(vec![1usize, 12, 299, 300, 301, 320]))
            .prop_map(|(c, n)| TextChoice::Valid(c, n)),
        1 => Just(TextChoice::Empty),
        1 => Just(TextChoice::Spaces),
    ];
    let cand_strat = (
        prop_oneof![
            6 => (0usize..6).prop_map(Some),
            2 => Just(Some(99usize)),
            1 => Just(None),
        ],
        title_strat,
        hook_strat,
        prop::collection::vec(shot_strat, 0..9),
    )
        .prop_map(|(fmt_choice, title, hook, shots)| CandSpec {
            fmt_choice,
            title,
            hook,
            shots,
        });

    let valid_cand_strat = (
        0usize..6,
        (prop::sample::select(vec!['t', 'é', '🔥']), prop::sample::select(vec![8usize, 120, 130])),
        (prop::sample::select(vec!['h', 'é', '🎬']), prop::sample::select(vec![12usize, 300, 315])),
        prop::collection::vec(
            (prop::sample::select(vec!['s', 'é', '🚀']), prop::sample::select(vec![10usize, 300, 310])),
            1..8,
        ),
    )
        .prop_map(|(fid, (tc, tn), (hc, hn), shs)| CandSpec {
            fmt_choice: Some(fid),
            title: TextChoice::Valid(tc, tn),
            hook: TextChoice::Valid(hc, hn),
            shots: shs
                .into_iter()
                .map(|(sc, sn)| TextChoice::Valid(sc, sn))
                .collect(),
        });

    let wrap_strat = prop_oneof![
        Just(WrapMode::Raw),
        Just(WrapMode::FenceJson),
        Just(WrapMode::ProseAround),
    ];
    let hostile_strat = prop::sample::select(vec![
        "".to_string(),
        "no json here at all".to_string(),
        "{{{broken".to_string(),
        "{\"ideas\": []}".to_string(),
        "{\"ideas\": null}".to_string(),
        "[\"not\", \"an\", \"object\"]".to_string(),
    ]);

    let strat = (
        1usize..=6usize,
        prop_oneof![
            6 => (wrap_strat.clone(), prop::collection::vec(cand_strat, 0..8))
                .prop_map(|(w, c)| ReplyMode::Structured(w, c)),
            3 => (wrap_strat, prop::collection::vec(valid_cand_strat, 4..9))
                .prop_map(|(w, c)| ReplyMode::Structured(w, c)),
            1 => hostile_strat.prop_map(ReplyMode::Hostile),
        ],
    );

    let saw_ok = Cell::new(false);
    let saw_err = Cell::new(false);
    let saw_capped_3 = Cell::new(false);
    let saw_deduped = Cell::new(false);
    let saw_invented_dropped = Cell::new(false);
    let saw_title_cut = Cell::new(false);
    let saw_hook_cut = Cell::new(false);
    let saw_shot_cut = Cell::new(false);
    let saw_shots_6_cut = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(&strat, |(num_formats, mode)| {
            let formats: Vec<Value> = (0..num_formats)
                .map(|i| json!({"format_id": format!("fmt_{i}"), "format_label": format!("F{i}")}))
                .collect();
            let allowed_ids: HashSet<String> =
                (0..num_formats).map(|i| format!("fmt_{i}")).collect();

            let prompt = ideas_prompt("Brief for testing prompt format ids", &formats);
            for fid in &allowed_ids {
                prop_assert!(
                    prompt.contains(fid),
                    "APP7: ideas_prompt missing format_id={:?}",
                    fid
                );
            }

            match mode {
                ReplyMode::Hostile(raw) => {
                    let res = parse_ideas(&raw, &formats);
                    saw_err.set(true);
                    prop_assert!(
                        res.is_err(),
                        "APP7: hostile input={:?} must return Err, got {:?}",
                        raw,
                        res
                    );
                }
                ReplyMode::Structured(wrap, cands) => {
                    let mut json_ideas = Vec::new();
                    let mut expected: Vec<Idea> = Vec::new();
                    let mut seen_ids: HashSet<String> = HashSet::new();
                    let mut valid_total = 0usize;

                    for c in &cands {
                        let mut obj = serde_json::Map::new();
                        let fid_opt = match c.fmt_choice {
                            Some(99) => {
                                obj.insert("format_id".to_string(), json!("fmt_invented"));
                                Some("fmt_invented".to_string())
                            }
                            Some(i) => {
                                let id = format!("fmt_{i}");
                                obj.insert("format_id".to_string(), json!(id));
                                Some(id)
                            }
                            None => None,
                        };

                        let title_opt = match c.title {
                            TextChoice::Valid(ch, n) => {
                                let s: String = std::iter::repeat(ch).take(n).collect();
                                obj.insert("title".to_string(), json!(s));
                                Some(s)
                            }
                            TextChoice::Empty => {
                                obj.insert("title".to_string(), json!(""));
                                None
                            }
                            TextChoice::Spaces => {
                                obj.insert("title".to_string(), json!("   "));
                                None
                            }
                            TextChoice::Missing => None,
                        };

                        let hook_opt = match c.hook {
                            TextChoice::Valid(ch, n) => {
                                let s: String = std::iter::repeat(ch).take(n).collect();
                                obj.insert("hook".to_string(), json!(s));
                                Some(s)
                            }
                            TextChoice::Empty => {
                                obj.insert("hook".to_string(), json!(""));
                                None
                            }
                            TextChoice::Spaces => {
                                obj.insert("hook".to_string(), json!("   "));
                                None
                            }
                            TextChoice::Missing => None,
                        };

                        let mut json_shots = Vec::new();
                        let mut clean_shots = Vec::new();
                        for sh in &c.shots {
                            match *sh {
                                TextChoice::Valid(ch, n) => {
                                    let s: String = std::iter::repeat(ch).take(n).collect();
                                    json_shots.push(json!(s));
                                    if n > 300 {
                                        saw_shot_cut.set(true);
                                    }
                                    clean_shots.push(s.chars().take(300).collect::<String>());
                                }
                                TextChoice::Empty => {
                                    json_shots.push(json!(""));
                                }
                                TextChoice::Spaces => {
                                    json_shots.push(json!("  "));
                                }
                                TextChoice::Missing => {}
                            }
                        }
                        obj.insert("shots".to_string(), Value::Array(json_shots));
                        json_ideas.push(Value::Object(obj));

                        if let (Some(fid), Some(title), Some(hook)) = (fid_opt, title_opt, hook_opt)
                        {
                            if !allowed_ids.contains(&fid) {
                                saw_invented_dropped.set(true);
                                continue;
                            }
                            if clean_shots.is_empty() {
                                continue;
                            }
                            if seen_ids.contains(&fid) {
                                saw_deduped.set(true);
                                continue;
                            }
                            seen_ids.insert(fid.clone());
                            valid_total += 1;
                            if expected.len() < 3 {
                                if title.chars().count() > 120 {
                                    saw_title_cut.set(true);
                                }
                                if hook.chars().count() > 300 {
                                    saw_hook_cut.set(true);
                                }
                                if clean_shots.len() > 6 {
                                    saw_shots_6_cut.set(true);
                                }
                                expected.push(Idea {
                                    format_id: fid,
                                    title: title.chars().take(120).collect(),
                                    hook: hook.chars().take(300).collect(),
                                    shots: clean_shots.into_iter().take(6).collect(),
                                });
                            }
                        }
                    }

                    if valid_total > 3 {
                        saw_capped_3.set(true);
                    }

                    let raw_json = json!({"ideas": json_ideas}).to_string();
                    let reply = match wrap {
                        WrapMode::Raw => raw_json,
                        WrapMode::FenceJson => {
                            format!("Here you go:\n```json\n{raw_json}\n```\nDone.")
                        }
                        WrapMode::ProseAround => {
                            format!("Top picks below:\n{raw_json}\nGood luck!")
                        }
                    };

                    let actual = parse_ideas(&reply, &formats);
                    if expected.is_empty() {
                        saw_err.set(true);
                        prop_assert!(
                            actual.is_err(),
                            "APP7: expected Err for reply={:?} allowed={:?}, got {:?}",
                            reply.chars().take(120).collect::<String>(),
                            allowed_ids,
                            actual
                        );
                    } else {
                        saw_ok.set(true);
                        let actual_ideas = actual.expect("APP7: expected Ok ideas");
                        prop_assert_eq!(
                            actual_ideas,
                            expected,
                            "APP7: parsed ideas mismatch for num_formats={}, wrap={:?}",
                            num_formats,
                            wrap
                        );
                    }
                }
            }
            Ok(())
        })
        .expect("APP7 property failed");

    assert!(
        saw_ok.get() && saw_err.get(),
        "APP7: must hit both Ok and Err"
    );
    assert!(saw_capped_3.get(), "APP7: never hit >3 valid ideas cap");
    assert!(saw_deduped.get(), "APP7: never hit duplicate format_id");
    assert!(
        saw_invented_dropped.get(),
        "APP7: never hit invented format_id"
    );
    assert!(
        saw_title_cut.get(),
        "APP7: never hit title > 120 truncation"
    );
    assert!(saw_hook_cut.get(), "APP7: never hit hook > 300 truncation");
    assert!(saw_shot_cut.get(), "APP7: never hit shot > 300 truncation");
    assert!(
        saw_shots_6_cut.get(),
        "APP7: never hit shots > 6 truncation"
    );
}

// ---------------- APP8 ----------------

#[test]
fn app8_links() {
    const ALLOWED_DOMAINS: [&str; 5] = [
        "instagram.com",
        "tiktok.com",
        "youtube.com",
        "youtu.be",
        "publikhq.com",
    ];

    #[derive(Clone, Debug)]
    enum LinkCase {
        ValidBase {
            upper_scheme: bool,
            upper_host: bool,
            domain_idx: usize,
            path: String,
        },
        ValidSub {
            upper_scheme: bool,
            upper_host: bool,
            sub: String,
            domain_idx: usize,
            path: String,
        },
        BadScheme(String, usize),
        LookalikeSuffix(usize),
        LookalikePrefix(usize),
        UnrelatedHost(String),
        EmptySubLabel(usize),
        WithUser(String, usize),
        WithUserPass(String, String, usize),
        UserAtEvil(usize),
        WithPort(u16, usize),
        BackslashHostEvil(usize),
        BackslashHostGood(usize),
    }

    let sub_strat = prop::sample::select(vec![
        "www".to_string(),
        "m".to_string(),
        "app.eu".to_string(),
        "studio".to_string(),
        "A1-b2.sub".to_string(),
    ]);
    let path_strat = prop::sample::select(vec![
        "".to_string(),
        "/".to_string(),
        "/reel/abc123".to_string(),
        "/watch?v=1&t=2#end".to_string(),
    ]);

    let strat = prop_oneof![
        4 => (any::<bool>(), any::<bool>(), 0usize..5, path_strat.clone())
            .prop_map(|(us, uh, d, p)| LinkCase::ValidBase { upper_scheme: us, upper_host: uh, domain_idx: d, path: p }),
        4 => (any::<bool>(), any::<bool>(), sub_strat, 0usize..5, path_strat)
            .prop_map(|(us, uh, s, d, p)| LinkCase::ValidSub { upper_scheme: us, upper_host: uh, sub: s, domain_idx: d, path: p }),
        2 => (prop::sample::select(vec!["http", "HTTP", "ftp", "javascript", "file"]), 0usize..5)
            .prop_map(|(s, d)| LinkCase::BadScheme(s.to_string(), d)),
        2 => (0usize..5).prop_map(LinkCase::LookalikeSuffix),
        2 => (0usize..5).prop_map(LinkCase::LookalikePrefix),
        1 => prop::sample::select(vec!["evil.com".to_string(), "127.0.0.1".to_string(), "example.org".to_string()])
            .prop_map(LinkCase::UnrelatedHost),
        1 => (0usize..5).prop_map(LinkCase::EmptySubLabel),
        1 => (prop::sample::select(vec!["user".to_string(), "".to_string()]), 0usize..5)
            .prop_map(|(u, d)| LinkCase::WithUser(u, d)),
        1 => (Just("user".to_string()), Just("pass".to_string()), 0usize..5)
            .prop_map(|(u, p, d)| LinkCase::WithUserPass(u, p, d)),
        1 => (0usize..5).prop_map(LinkCase::UserAtEvil),
        2 => (prop::sample::select(vec![80u16, 443, 8443, 3000]), 0usize..5)
            .prop_map(|(p, d)| LinkCase::WithPort(p, d)),
        1 => (0usize..5).prop_map(LinkCase::BackslashHostEvil),
        1 => (0usize..5).prop_map(LinkCase::BackslashHostGood),
    ];

    let saw_allowed = Cell::new(false);
    let saw_rejected = Cell::new(false);
    let saw_upper_allowed = Cell::new(false);
    let saw_port_443 = Cell::new(false);
    let saw_backslash = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(&strat, |case| {
            let (url, expected) = match &case {
                LinkCase::ValidBase {
                    upper_scheme,
                    upper_host,
                    domain_idx,
                    path,
                } => {
                    let scheme = if *upper_scheme { "HTTPS" } else { "https" };
                    let host = if *upper_host {
                        ALLOWED_DOMAINS[*domain_idx].to_uppercase()
                    } else {
                        ALLOWED_DOMAINS[*domain_idx].to_string()
                    };
                    if *upper_scheme || *upper_host {
                        saw_upper_allowed.set(true);
                    }
                    (format!("{scheme}://{host}{path}"), true)
                }
                LinkCase::ValidSub {
                    upper_scheme,
                    upper_host,
                    sub,
                    domain_idx,
                    path,
                } => {
                    let scheme = if *upper_scheme { "HTTPS" } else { "https" };
                    let raw_host = format!("{sub}.{}", ALLOWED_DOMAINS[*domain_idx]);
                    let host = if *upper_host {
                        raw_host.to_uppercase()
                    } else {
                        raw_host
                    };
                    if *upper_scheme || *upper_host {
                        saw_upper_allowed.set(true);
                    }
                    (format!("{scheme}://{host}{path}"), true)
                }
                LinkCase::BadScheme(scheme, d) => {
                    (format!("{scheme}://{}/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::LookalikeSuffix(d) => {
                    (format!("https://{}.evil.com/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::LookalikePrefix(d) => {
                    (format!("https://evil{}/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::UnrelatedHost(h) => (format!("https://{h}/x"), false),
                LinkCase::EmptySubLabel(d) => {
                    (format!("https://.{}/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::WithUser(u, d) => {
                    (format!("https://{u}@{}/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::WithUserPass(u, p, d) => {
                    (format!("https://{u}:{p}@{}/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::UserAtEvil(d) => {
                    (format!("https://{}@evil.com/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::WithPort(port, d) => {
                    if *port == 443 {
                        saw_port_443.set(true);
                    }
                    (format!("https://{}:{port}/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::BackslashHostEvil(d) => {
                    saw_backslash.set(true);
                    (format!("https://evil.com\\@{}/x", ALLOWED_DOMAINS[*d]), false)
                }
                LinkCase::BackslashHostGood(d) => {
                    saw_backslash.set(true);
                    (format!("https://{}\\@evil.com/x", ALLOWED_DOMAINS[*d]), false)
                }
            };

            if expected {
                saw_allowed.set(true);
            } else {
                saw_rejected.set(true);
            }

            let actual = link_allowed(&url);
            prop_assert_eq!(
                actual,
                expected,
                "APP8: link_allowed({:?}) expected={} got={} (case={:?})",
                url,
                expected,
                actual,
                case
            );
            Ok(())
        })
        .expect("APP8 property failed");

    assert!(
        saw_allowed.get() && saw_rejected.get(),
        "APP8: must cover allowed and rejected"
    );
    assert!(
        saw_upper_allowed.get(),
        "APP8: must cover uppercase valid URLs"
    );
    assert!(saw_port_443.get(), "APP8: must cover explicit :443 port");
    assert!(saw_backslash.get(), "APP8: must cover backslash URLs");
}

// ---------------- APP9 ----------------

#[test]
fn app9_feed_file() {
    fn model_thumb_valid(name: &str) -> bool {
        let Some(rest) = name.strip_prefix("thumbs/") else {
            return false;
        };
        let Some(stem) = rest.strip_suffix(".jpg") else {
            return false;
        };
        if stem.is_empty() || stem.len() > 160 || stem.contains("..") {
            return false;
        }
        stem.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'.' || b == b'-')
    }

    #[derive(Clone, Debug)]
    enum SchemaSpec {
        Valid,
        Wrong,
        Missing,
    }
    #[derive(Clone, Debug)]
    enum GenAtSpec {
        Valid(i64),
        Zero,
        Neg(i64),
        Float,
        StringVal,
        Missing,
    }
    #[derive(Clone, Debug)]
    enum ThumbNameSpec {
        ValidStem(usize),
        ValidSpecialChars,
        EmptyStem,
        TooLong161,
        DotDot,
        NestedSlash,
        WrongExt,
        WrongPrefix,
        NonAscii,
    }
    #[derive(Clone, Debug)]
    enum ZipCase {
        Standard(SchemaSpec, GenAtSpec, ThumbNameSpec),
        Damaged(Vec<u8>),
        EntryBoundary(usize),
        UnpackedBoundary(usize),
        ZipSizeBoundary(usize),
    }

    let schema_strat = prop_oneof![
        6 => Just(SchemaSpec::Valid),
        1 => Just(SchemaSpec::Wrong),
        1 => Just(SchemaSpec::Missing),
    ];
    let gen_strat = prop_oneof![
        4 => (1i64..=2_000_000_000i64).prop_map(GenAtSpec::Valid),
        1 => Just(GenAtSpec::Valid(1)),
        1 => Just(GenAtSpec::Zero),
        1 => (-1000i64..=-1i64).prop_map(GenAtSpec::Neg),
        1 => Just(GenAtSpec::Float),
        1 => Just(GenAtSpec::StringVal),
        1 => Just(GenAtSpec::Missing),
    ];
    let thumb_strat = prop_oneof![
        2 => prop::sample::select(vec![1usize, 12, 160]).prop_map(ThumbNameSpec::ValidStem),
        2 => Just(ThumbNameSpec::ValidSpecialChars),
        1 => Just(ThumbNameSpec::EmptyStem),
        1 => Just(ThumbNameSpec::TooLong161),
        1 => Just(ThumbNameSpec::DotDot),
        1 => Just(ThumbNameSpec::NestedSlash),
        1 => Just(ThumbNameSpec::WrongExt),
        1 => Just(ThumbNameSpec::WrongPrefix),
        1 => Just(ThumbNameSpec::NonAscii),
    ];

    let strat = prop_oneof![
        40 => (schema_strat, gen_strat, thumb_strat)
            .prop_map(|(s, g, t)| ZipCase::Standard(s, g, t)),
        4 => prop::collection::vec(any::<u8>(), 0..64).prop_map(ZipCase::Damaged),
        2 => prop::sample::select(vec![2_999usize, 3_000, 3_001]).prop_map(ZipCase::EntryBoundary),
        2 => prop::sample::select(vec![96_000_000usize, 96_000_001]).prop_map(ZipCase::UnpackedBoundary),
        2 => prop::sample::select(vec![32_000_000usize, 32_000_001]).prop_map(ZipCase::ZipSizeBoundary),
    ];

    let saw_open_ok = Cell::new(false);
    let saw_open_err = Cell::new(false);
    let saw_thumb_some = Cell::new(false);
    let saw_thumb_none_unsafe = Cell::new(false);
    let saw_entry_ok = Cell::new(false);
    let saw_entry_err = Cell::new(false);
    let saw_unpacked_ok = Cell::new(false);
    let saw_unpacked_err = Cell::new(false);
    let saw_zipsize_ok = Cell::new(false);
    let saw_zipsize_err = Cell::new(false);

    let base_feed_bytes = serde_json::to_vec(&json!({
        "schema": "app-feed/1",
        "generated_at": 1_798_207_297,
        "formats": [],
        "footage_types": [],
        "edits": [],
        "videos": []
    }))
    .unwrap();

    let mut runner = seeded_runner();
    runner
        .run(&strat, |case| {
            match case {
                ZipCase::Standard(schema_spec, gen_spec, thumb_spec) => {
                    let mut doc = serde_json::Map::new();
                    let schema_ok = match schema_spec {
                        SchemaSpec::Valid => {
                            doc.insert("schema".to_string(), json!("app-feed/1"));
                            true
                        }
                        SchemaSpec::Wrong => {
                            doc.insert("schema".to_string(), json!("app-feed/2"));
                            false
                        }
                        SchemaSpec::Missing => false,
                    };
                    let expected_gen = match gen_spec {
                        GenAtSpec::Valid(n) => {
                            doc.insert("generated_at".to_string(), json!(n));
                            Some(n)
                        }
                        GenAtSpec::Zero => {
                            doc.insert("generated_at".to_string(), json!(0));
                            None
                        }
                        GenAtSpec::Neg(n) => {
                            doc.insert("generated_at".to_string(), json!(n));
                            None
                        }
                        GenAtSpec::Float => {
                            doc.insert("generated_at".to_string(), json!(12345.5));
                            None
                        }
                        GenAtSpec::StringVal => {
                            doc.insert("generated_at".to_string(), json!("12345"));
                            None
                        }
                        GenAtSpec::Missing => None,
                    };

                    let thumb_name = match thumb_spec {
                        ThumbNameSpec::ValidStem(n) => format!("thumbs/{}.jpg", "a".repeat(n)),
                        ThumbNameSpec::ValidSpecialChars => "thumbs/A_b-9.x.jpg".to_string(),
                        ThumbNameSpec::EmptyStem => "thumbs/.jpg".to_string(),
                        ThumbNameSpec::TooLong161 => format!("thumbs/{}.jpg", "b".repeat(161)),
                        ThumbNameSpec::DotDot => "thumbs/a..b.jpg".to_string(),
                        ThumbNameSpec::NestedSlash => "thumbs/dir/a.jpg".to_string(),
                        ThumbNameSpec::WrongExt => "thumbs/a.png".to_string(),
                        ThumbNameSpec::WrongPrefix => "img/a.jpg".to_string(),
                        ThumbNameSpec::NonAscii => "thumbs/é.jpg".to_string(),
                    };
                    let thumb_payload = b"fake-jpeg-bytes";
                    let feed_bytes = serde_json::to_vec(&Value::Object(doc)).unwrap();
                    let zip = build_zip(&[
                        ("feed.json", &feed_bytes, CompressionMethod::Deflated),
                        (thumb_name.as_str(), thumb_payload, CompressionMethod::Stored),
                    ]);

                    let res = Feed::open(&zip);
                    if schema_ok && expected_gen.is_some() {
                        saw_open_ok.set(true);
                        let feed = res.expect("APP9: valid standard zip must open");
                        prop_assert_eq!(
                            feed.made_at(),
                            expected_gen.unwrap(),
                            "APP9: made_at mismatch for generated_at={:?}",
                            expected_gen
                        );
                        let expect_thumb = model_thumb_valid(&thumb_name);
                        let actual_thumb = feed.thumb(&thumb_name);
                        if expect_thumb {
                            saw_thumb_some.set(true);
                            prop_assert_eq!(
                                actual_thumb,
                                Some(thumb_payload.as_slice()),
                                "APP9: valid thumb {:?} must return bytes",
                                thumb_name
                            );
                        } else {
                            saw_thumb_none_unsafe.set(true);
                            prop_assert_eq!(
                                actual_thumb,
                                None,
                                "APP9: unsafe thumb {:?} must return None",
                                thumb_name
                            );
                        }
                    } else {
                        saw_open_err.set(true);
                        prop_assert!(
                            res.is_err(),
                            "APP9: invalid schema/generated_at ({:?}, {:?}) must return Err",
                            schema_spec,
                            gen_spec
                        );
                    }
                }
                ZipCase::Damaged(bytes) => {
                    saw_open_err.set(true);
                    prop_assert!(
                        Feed::open(&bytes).is_err(),
                        "APP9: damaged zip of {} bytes must return Err",
                        bytes.len()
                    );
                }
                ZipCase::EntryBoundary(total_entries) => {
                    let mut cursor = Cursor::new(Vec::new());
                    {
                        let mut writer = ZipWriter::new(&mut cursor);
                        let opts = SimpleFileOptions::default()
                            .compression_method(CompressionMethod::Stored);
                        writer.start_file("feed.json", opts).unwrap();
                        writer.write_all(&base_feed_bytes).unwrap();
                        for i in 1..total_entries {
                            writer.start_file(format!("f{i}.txt"), opts).unwrap();
                        }
                        writer.finish().unwrap();
                    }
                    let zip = cursor.into_inner();
                    let expected_ok = total_entries <= 3_000;
                    if expected_ok {
                        saw_entry_ok.set(true);
                    } else {
                        saw_entry_err.set(true);
                    }
                    prop_assert_eq!(
                        Feed::open(&zip).is_ok(),
                        expected_ok,
                        "APP9: entry count={} expected_ok={}",
                        total_entries,
                        expected_ok
                    );
                }
                ZipCase::UnpackedBoundary(total_unpacked) => {
                    let pad_len = total_unpacked - base_feed_bytes.len();
                    let mut cursor = Cursor::new(Vec::new());
                    {
                        let mut writer = ZipWriter::new(&mut cursor);
                        let opts = SimpleFileOptions::default()
                            .compression_method(CompressionMethod::Deflated)
                            .compression_level(Some(1));
                        writer.start_file("feed.json", opts).unwrap();
                        writer.write_all(&base_feed_bytes).unwrap();
                        writer.start_file("pad.bin", opts).unwrap();
                        let chunk = vec![0u8; 1_048_576];
                        let mut rem = pad_len;
                        while rem > 0 {
                            let n = rem.min(chunk.len());
                            writer.write_all(&chunk[..n]).unwrap();
                            rem -= n;
                        }
                        writer.finish().unwrap();
                    }
                    let zip = cursor.into_inner();
                    let expected_ok = total_unpacked <= 96_000_000;
                    if expected_ok {
                        saw_unpacked_ok.set(true);
                    } else {
                        saw_unpacked_err.set(true);
                    }
                    prop_assert_eq!(
                        Feed::open(&zip).is_ok(),
                        expected_ok,
                        "APP9: unpacked={} (zip_len={}) expected_ok={}",
                        total_unpacked,
                        zip.len(),
                        expected_ok
                    );
                }
                ZipCase::ZipSizeBoundary(target_len) => {
                    let probe = build_zip(&[
                        ("feed.json", &base_feed_bytes, CompressionMethod::Stored),
                        ("pad.bin", &[], CompressionMethod::Stored),
                    ]);
                    let pad = vec![0u8; target_len - probe.len()];
                    let zip = build_zip(&[
                        ("feed.json", &base_feed_bytes, CompressionMethod::Stored),
                        ("pad.bin", &pad, CompressionMethod::Stored),
                    ]);
                    prop_assert_eq!(zip.len(), target_len);
                    let expected_ok = target_len <= 32_000_000;
                    if expected_ok {
                        saw_zipsize_ok.set(true);
                    } else {
                        saw_zipsize_err.set(true);
                    }
                    prop_assert_eq!(
                        Feed::open(&zip).is_ok(),
                        expected_ok,
                        "APP9: zip_len={} expected_ok={}",
                        target_len,
                        expected_ok
                    );
                }
            }
            Ok(())
        })
        .expect("APP9 property failed");

    assert!(
        saw_open_ok.get() && saw_open_err.get(),
        "APP9: both Ok and Err opens"
    );
    assert!(
        saw_thumb_some.get() && saw_thumb_none_unsafe.get(),
        "APP9: both valid and unsafe thumbs"
    );
    assert!(
        saw_entry_ok.get() && saw_entry_err.get(),
        "APP9: both sides of 3,000 entries"
    );
    assert!(
        saw_unpacked_ok.get() && saw_unpacked_err.get(),
        "APP9: both sides of 96,000,000 unpacked bytes"
    );
    assert!(
        saw_zipsize_ok.get() && saw_zipsize_err.get(),
        "APP9: both sides of 32,000,000 zip bytes"
    );
}

// ---------------- APP10 ----------------

#[test]
fn app10_only_forward() {
    #[derive(Clone, Debug)]
    enum DeltaMode {
        BeforeOld(i64),
        SameAsOld,
        JustAfterOld,
        NearUpper(i64),
        Arbitrary(i64),
    }

    let delta_strat = prop_oneof![
        2 => (1i64..=10 * DAY).prop_map(DeltaMode::BeforeOld),
        2 => Just(DeltaMode::SameAsOld),
        2 => Just(DeltaMode::JustAfterOld),
        3 => prop::sample::select(vec![-2i64, -1, 0, 1, 2, DAY]).prop_map(DeltaMode::NearUpper),
        3 => (-5 * DAY..=5 * DAY).prop_map(DeltaMode::Arbitrary),
    ];

    let strat = (
        1_000_000i64..=4_000_000_000i64,
        -2 * DAY..=2 * DAY,
        delta_strat,
    );

    let saw_true = Cell::new(false);
    let saw_false_not_forward = Cell::new(false);
    let saw_false_too_future = Cell::new(false);
    let saw_exact_upper_true = Cell::new(false);
    let saw_exact_upper_false = Cell::new(false);

    let mut runner = seeded_runner();
    runner
        .run(&strat, |(now, old_offset, mode)| {
            let old = now + old_offset;
            let new = match mode {
                DeltaMode::BeforeOld(d) => old - d,
                DeltaMode::SameAsOld => old,
                DeltaMode::JustAfterOld => old + 1,
                DeltaMode::NearUpper(d) => now + DAY + d,
                DeltaMode::Arbitrary(d) => now + d,
            };

            let expected = (new as i128) > (old as i128)
                && (new as i128) <= (now as i128) + (DAY as i128);

            if expected {
                saw_true.set(true);
                if new == now + DAY {
                    saw_exact_upper_true.set(true);
                }
            } else {
                if new <= old {
                    saw_false_not_forward.set(true);
                }
                if new > now + DAY {
                    saw_false_too_future.set(true);
                    if new == now + DAY + 1 && new > old {
                        saw_exact_upper_false.set(true);
                    }
                }
            }

            let actual = replaces(old, new, now);
            prop_assert_eq!(
                actual,
                expected,
                "APP10: replaces(old={}, new={}, now={}) expected={} got={}",
                old,
                new,
                now,
                expected,
                actual
            );
            Ok(())
        })
        .expect("APP10 property failed");

    assert!(saw_true.get(), "APP10: never hit true");
    assert!(saw_false_not_forward.get(), "APP10: never hit new <= old");
    assert!(
        saw_false_too_future.get(),
        "APP10: never hit new > now + DAY"
    );
    assert!(
        saw_exact_upper_true.get(),
        "APP10: never hit new == now + DAY"
    );
    assert!(
        saw_exact_upper_false.get(),
        "APP10: never hit new == now + DAY + 1"
    );
}
