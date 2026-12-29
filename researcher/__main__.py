"""Command line. `python3 -m researcher run` makes the Hot now page and verifies it."""
import argparse, json, os, sys, time, traceback, urllib.parse
from . import account, account_diff, business_brief, collect, db as D, describe, evaluate, formats, group, llm, measure, niche, pack, page, recency, report, util, verify, why_viral
from .util import ROOT, log, now


def _lock():
    try:
        return util.run_lock().__enter__()
    except BlockingIOError:
        sys.exit("A run is in progress. Wait until it ends.")


def run():
    account.gate()  # Sign in with publik, unless the person gave a key of their own
    lock = _lock()
    db = D.connect()
    run_id = db.execute("INSERT INTO runs(started_at,status) VALUES(?,?)", (now(), "running")).lastrowid
    db.commit()
    log(f"run {run_id} started")
    result, stats = None, {}
    try:
        for name, fn in (("collect", lambda: collect.run(db, run_id)),
                         ("measure", lambda: (measure.videos(db, run_id), measure.stories(db, run_id))),
                         ("describe", lambda: stats.__setitem__("picked", describe.run(db, run_id))),
                         ("evaluate videos", lambda: evaluate.videos(db, run_id)),
                         ("group", lambda: (group.run(db, run_id, group.pool(db, run_id)), group.assign(db, run_id, group.pool(db, run_id)))),
                         ("evaluate", lambda: evaluate.run(db, run_id)),
                         ("report", lambda: report.build(db, run_id)),
                         ("page", page.build)):
            t = time.time()
            log(f"stage {name}")
            fn()
            stats[name + "_seconds"] = round(time.time() - t)
        stats.pop("picked", None)
        log("stage verify")
        result = verify.run(db, run_id)
    except KeyboardInterrupt:
        stats["error"] = "KeyboardInterrupt"
        llm.flush_usage(db, run_id)
        db.execute("UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?", (now(), "fail", json.dumps(stats), run_id))
        db.commit()
        db.close()
        lock.close()
        raise
    except Exception as ex:
        traceback.print_exc()
        stats["error"] = f"{type(ex).__name__}: {ex}"
    llm.flush_usage(db, run_id)
    status = "pass" if result and result["pass"] else "fail"
    stats["checks"] = result["checks"] if result else []
    db.execute("UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?", (now(), status, json.dumps(stats), run_id))
    db.commit()
    for c in stats["checks"]:
        log(("PASS  " if c["pass"] else "FAIL  ") + c["check"] + ": " + c["detail"][:230])
    log(f"run {run_id}: {status.upper()}  page: {os.path.join(ROOT, 'out', 'hot-now.html')}")
    db.close()
    lock.close()
    return 0 if status == "pass" else 1


def status():
    db = D.connect()
    rows = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 10").fetchall()
    streak = 0
    for r in db.execute("SELECT status, stats FROM runs ORDER BY id DESC"):
        try:
            if (json.loads(r["stats"] or "{}") or {}).get("kind") == "niche":
                continue
        except Exception:
            pass
        if r["status"] != "pass":
            break
        streak += 1
    for r in reversed(rows):
        dur = (r["finished_at"] - r["started_at"]) if r["finished_at"] else None
        print(f"run {r['id']}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['started_at']))}  {r['status']}"
              + (f"  {dur}s" if dur else ""))
    print(f"passes in a row: {streak}")
    return 0


def serve(port=8765):
    from . import app
    if os.environ.get("PUBLIK_SELF_TEST"):
        account.gate()  # prints the self-test line and exits
    app.serve(port)


def apps_cmd(args):
    """apps | apps sync | apps add owner/repo | apps on SLUG | apps off SLUG | apps remove SLUG"""
    from .collectors import apps as A
    if args[:1] == ["sync"]:
        new, fails = account.sync_publik_apps()
        print(f"new publik apps in the list: {new or 'none'}" + (f"; problems: {fails}" if fails else ""))
    elif args[:1] == ["add"] and len(args) == 2:
        account.gate()
        print("added:", account.import_repo(args[1]))
    elif args[:1] in (["on"], ["off"]) and len(args) == 2:
        account.set_enabled(args[1], args[0] == "on")
    elif args[:1] == ["remove"] and len(args) == 2:
        account.remove(args[1])
    elif args:
        print(apps_cmd.__doc__)
        return 2
    db = D.connect()
    on = {r["slug"] for r in A.evaluated_apps(db)}
    from .util import config
    for slug, p in sorted(config()["apps"].items(), key=lambda kv: (kv[0] not in on, kv[0])):
        print(f"{'on ' if slug in on else 'off'}  {slug:34} {p.get('source') or 'built in':9} {p.get('label') or ''}")
    return 0


def _fmt_views(n):
    if n is None:
        return "0"
    val = float(n)
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M".replace(".0M", "M")
    if val >= 10_000:
        return f"{int(round(val / 1_000))}K"
    if val >= 1_000:
        return f"{val / 1_000:.1f}K".replace(".0K", "K")
    return str(int(round(val)))


def _write_json(path, payload):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)


def formats_cmd(args):
    parser = argparse.ArgumentParser(prog="python3 -m researcher formats")
    parser.add_argument("--days", type=float, default=formats.DEFAULT_MAX_AGE_DAYS,
                        help=f"Max video age in days (default: {recency.DEFAULT_MAX_AGE_DAYS}, hard cap {recency.HARD_MAX_AGE_DAYS})")
    parser.add_argument("--min-views", dest="min_views", type=int, default=formats.FORMAT_MIN_VIEWS,
                        help="Minimum views threshold for a hit (default: 50000)")
    parser.add_argument("--out", default=os.path.join("out", "formats.json"),
                        help="Output JSON path (default: out/formats.json)")
    parser.add_argument("--no-diff", dest="no_diff", action="store_true",
                        help="Skip attaching within-account differential analysis")
    try:
        ns = parser.parse_args(args)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2

    db = D.connect()
    try:
        doc = formats.discover_formats_from_db(
            db,
            max_age_days=ns.days,
            min_views=ns.min_views,
            include_account_diff=not ns.no_diff,
        )
    except ValueError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    finally:
        db.close()

    out_path = ns.out
    _write_json(out_path, doc)

    clusters = doc.get("formats") or []
    print(f"Discovered {len(clusters)} format(s) (<= {doc.get('max_age_days')}d, >= {doc.get('min_views'):,} views) -> {out_path}")
    if not clusters:
        stats = doc.get("stats") or {}
        print(
            f"No repeatable formats cleared the consistency gate "
            f"(input={stats.get('input_items', 0)}, stale={stats.get('rejected_stale', 0)}, "
            f"below_50k={stats.get('rejected_below_50k', 0)}, slop={stats.get('rejected_slop', 0)})."
        )
        return 0

    print(f"{'RANK':>6}  {'STEADY':>6}  {'SATURATION':<14}  {'HITS':>11}  {'MEDIAN':>7}  {'MODE':<23}  {'PLATFORMS':<16}  FORMAT")
    print("-" * 122)
    for c in clusters:
        score = float(c.get("consistency_score") or 0.0)
        wins = int(c.get("winning_episodes_50k") or 0)
        eps = int(c.get("episode_count") or 0)
        hr_pct = int(round(float(c.get("hit_rate_50k") or 0.0) * 100))
        hits_str = f"{wins}/{eps} ({hr_pct}%)"
        med_str = _fmt_views(c.get("median_views"))
        mode = str(c.get("repeatability_mode") or "")[:23]
        plats = ",".join(c.get("platforms") or [])[:16]
        label = str(c.get("format_label") or c.get("format_key") or "")
        sat = c.get("saturation") or {}
        rank = c.get("opportunity_score")
        rank_str = "-" if rank is None else f"{float(rank):.1f}"  # an unproven format has no rank and no crowding score
        sat_str = str(sat.get("level", "")) if rank is None else f"{sat.get('level', '')} {float(sat.get('score') or 0):.0f}"
        print(f"{rank_str:>6}  {score:6.1f}  {sat_str:<14}  {hits_str:>11}  {med_str:>7}  {mode:<23}  {plats:<16}  {label}")
    return 0


def account_diff_cmd(args):
    parser = argparse.ArgumentParser(prog="python3 -m researcher account-diff")
    parser.add_argument("platform", help="Platform name (e.g. instagram, tiktok, youtube)")
    parser.add_argument("author", help="Creator handle or username")
    parser.add_argument("--format", dest="format_key", default=None,
                        help="Optional target format key to isolate")
    parser.add_argument("--min-views", dest="min_views", type=int, default=account_diff.DEFAULT_MIN_VIRAL_VIEWS,
                        help="Minimum viral views threshold (default: 50000)")
    parser.add_argument("--json", dest="as_json", action="store_true",
                        help="Print raw JSON output")
    try:
        ns = parser.parse_args(args)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2

    db = D.connect()
    try:
        result = account_diff.analyze_account_from_db(
            db,
            ns.platform,
            ns.author,
            target_format_key=ns.format_key,
            min_viral_views=ns.min_views,
        )
    finally:
        db.close()

    if ns.as_json:
        print(json.dumps(result, indent=2))
        return 0

    summary = result.get("summary") or {}
    author = result.get("author") or ns.author.lstrip("@")
    platform = result.get("platform") or ns.platform
    target = result.get("target_format_key") or "auto"
    print(f"Account diff: @{author} ({platform}) [target={target}]")
    print(f"Verdict: {result.get('one_line_verdict') or 'No verdict available.'}")

    buckets = result.get("bucket_contrasts") or []
    if buckets:
        print("Bucket contrasts:")
        for b in buckets:
            tag = "TARGET" if b.get("is_target") else ("DEAD" if b.get("is_dead_bucket") else "OTHER")
            ratio = b.get("ratio_text") or f"{b.get('hits_50k', 0)}/{b.get('total_reels', 0)}"
            med = _fmt_views(b.get("median_views"))
            label = b.get("format_label") or b.get("format_key") or ""
            print(f"  [{tag:<6}] {ratio:>6} >= {ns.min_views:,}  (median {med:>5})  {label}")
    else:
        print(
            f"Bucket contrasts: {summary.get('viral_count', 0)} viral / "
            f"{summary.get('other_count', 0)} other (total {summary.get('total_reels', 0)})"
        )

    takeaways = result.get("takeaways") or []
    if takeaways:
        print("Takeaways:")
        for idx, line in enumerate(takeaways, 1):
            print(f"  {idx}. {line}")
    return 0


def _load_formats_doc(formats_path):
    empty = {"schema": formats.SCHEMA, "formats": []}
    candidates = []
    if formats_path:
        candidates.append(formats_path)
        if not os.path.isabs(formats_path):
            candidates.append(os.path.join(ROOT, formats_path))
    else:
        candidates.append(os.path.join("out", "formats.json"))
        candidates.append(os.path.join(ROOT, "out", "formats.json"))
    for cand in candidates:
        if os.path.isfile(cand):
            try:
                with open(cand, encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                pass
    return empty


def brief_cmd(args):
    parser = argparse.ArgumentParser(prog="python3 -m researcher brief")
    parser.add_argument("url", help="Business website URL (http:// or https://)")
    parser.add_argument("--platform", default="instagram",
                        help="Preferred platform for format matching (default: instagram)")
    parser.add_argument("--formats", dest="formats_path", default=os.path.join("out", "formats.json"),
                        help="Path to formats/1 JSON file (default: out/formats.json)")
    parser.add_argument("--out", default=None,
                        help="Optional output path to write JSON brief and format matches")
    try:
        ns = parser.parse_args(args)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2

    raw_url = (ns.url or "").strip()
    parsed_url = urllib.parse.urlsplit(raw_url if "://" in raw_url else f"https://{raw_url}")
    if parsed_url.scheme.lower() not in ("http", "https") or not parsed_url.netloc:
        print(f"error: invalid URL: {ns.url}", file=sys.stderr)
        return 2

    brief_doc = business_brief.extract_business_brief(raw_url)
    formats_doc = _load_formats_doc(ns.formats_path)
    matched_doc = business_brief.match_formats_for_business(
        brief_doc,
        formats_doc,
        prefer_platform=ns.platform,
    )

    if ns.out:
        _write_json(ns.out, matched_doc)

    print(f"Brand: {brief_doc.get('brand_name') or brief_doc.get('domain')} ({brief_doc.get('url')})")
    print(f"Category: {brief_doc.get('category')}")
    if brief_doc.get("tagline"):
        print(f"Tagline: {brief_doc.get('tagline')}")

    pains = brief_doc.get("pain_points") or []
    print("Pain points:")
    for p in pains[:5]:
        print(f"  - {p}")

    hashtags = brief_doc.get("instagram_hashtags") or []
    print("IG hashtags: " + (" ".join(hashtags) if hashtags else "(none)"))

    angles = brief_doc.get("ugc_seed_angles") or []
    print("UGC seed angles:")
    for ang in angles[:5]:
        if isinstance(ang, dict):
            name = ang.get("angle_name") or "angle"
            hook = ang.get("hook_template") or ""
            arch = ang.get("target_archetype") or "ugc"
            print(f"  - [{arch}] {name}: {hook}")
        else:
            print(f"  - {ang}")

    matched = matched_doc.get("matched_formats") or []
    rejected = matched_doc.get("rejected_off_niche") or []
    print(f"Matched formats ({len(matched)} matched, {len(rejected)} off-niche rejected, platform={ns.platform}):")
    if matched:
        for mf in matched[:10]:
            fit = float(mf.get("brand_fit_score") or 0.0)
            tier = mf.get("accuracy_tier") or ""
            src = mf.get("platform_source") or ""
            label = mf.get("format_label") or mf.get("format_key") or ""
            adapt = mf.get("brand_adaptation") or {}
            print(f"  - {fit:5.1f} [{tier} | {src}] {label}")
            if adapt.get("adapted_hook"):
                print(f"      Hook: {adapt['adapted_hook']}")
    else:
        print("  (no matching formats in formats doc)")

    if ns.out:
        print(f"Saved JSON -> {ns.out}")
    return 0


def ig_ingest_cmd(args):
    """ig-ingest URL [URL ...] [--days 14] [--json]"""
    from .providers import instagram_public as IGP

    parser = argparse.ArgumentParser(prog="python3 -m researcher ig-ingest")
    parser.add_argument("urls", nargs="+", help="Public Instagram Reel URLs to ingest via yt-dlp")
    parser.add_argument("--days", dest="days", type=int, default=recency.DEFAULT_MAX_AGE_DAYS,
                        help=f"Maximum reel age in days (default: {recency.DEFAULT_MAX_AGE_DAYS}; 0 disables recency gate)")
    parser.add_argument("--json", dest="as_json", action="store_true",
                        help="Print raw JSON output")
    try:
        ns = parser.parse_args(args)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2

    db = D.connect()
    try:
        report = IGP.ingest_instagram_reel_urls(
            db,
            ns.urls,
            max_age_days=ns.days if ns.days > 0 else None,
        )
    finally:
        db.close()

    if ns.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"Instagram public ingest: ingested={report['ingested']} "
            f"rejected_stale={report['rejected_stale']} failed={report['failed']}"
        )
        for it in report.get("items") or []:
            views = (it.get("metrics") or {}).get("views")
            print(f"  {it.get('id')}  @{it.get('author')}  views={views}  {it.get('url')}")
    return 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        return run()
    if cmd == "niche":
        return niche.cli(sys.argv[2:])
    if cmd == "why-viral":
        return why_viral.cli(sys.argv[2:])
    if cmd == "pack":
        return pack.cli(sys.argv[2:])
    if cmd == "discover":
        from . import discover
        return discover.cli(sys.argv[2:])
    if cmd == "instagram":
        from . import instagram_feed
        return instagram_feed.cli(sys.argv[2:])
    if cmd in ("pick", "talk-types"):
        from . import talk_types
        return (talk_types.pick_cli if cmd == "pick" else talk_types.label_cli)(sys.argv[2:])
    if cmd == "sounds":
        from . import sound_habits
        return sound_habits.cli(sys.argv[2:])
    if cmd == "diary":
        from . import diary
        return diary.cli(sys.argv[2:])
    if cmd == "edit-probe":
        from . import edit_probe
        return edit_probe.cli(sys.argv[2:])
    if cmd in ("edit-styles", "match-edit"):
        from . import edit_cli
        return (edit_cli.styles_cli if cmd == "edit-styles" else edit_cli.match_cli)(sys.argv[2:])
    if cmd == "read-formats":
        from . import format_reader
        return format_reader.cli(sys.argv[2:])
    if cmd == "format-library":
        from . import format_library
        return format_library.cli(sys.argv[2:])
    if cmd == "mcp":
        from . import mcp_server
        return mcp_server.cli(sys.argv[2:])
    if cmd == "improve":
        from . import loop
        return loop.cli(sys.argv[2:])
    if cmd == "refresh":
        from . import refresh
        return refresh.cli(sys.argv[2:])
    if cmd == "formats":
        return formats_cmd(sys.argv[2:])
    if cmd == "account-diff":
        return account_diff_cmd(sys.argv[2:])
    if cmd == "contrast":
        from . import format_contrast
        return format_contrast.cli(sys.argv[2:])
    if cmd == "brief":
        return brief_cmd(sys.argv[2:])
    if cmd == "ig-ingest":
        return ig_ingest_cmd(sys.argv[2:])
    if cmd == "status":
        return status()
    if cmd == "serve":
        return serve(int(sys.argv[2]) if len(sys.argv) > 2 else 8765)
    if cmd == "signin":
        from . import publik
        g = publik.ensure_signed_in()
        print("You are signed in to publik.")
        return 0
    if cmd == "apps":
        try:
            return apps_cmd(sys.argv[2:])
        except ValueError as ex:
            print(ex)
            return 1
    if cmd == "verify":
        db = D.connect()
        rid = db.execute("SELECT MAX(id) FROM runs").fetchone()[0]
        res = verify.run(db, rid)
        for c in res["checks"]:
            print(("PASS  " if c["pass"] else "FAIL  ") + c["check"] + ": " + c["detail"][:300])
        return 0 if res["pass"] else 1
    print("usage: python3 -m researcher [run|niche|discover|instagram|talk-types|pick|diary|sounds|why-viral|pack|formats|read-formats|format-library|edit-probe|edit-styles|match-edit|refresh|mcp|improve|account-diff|brief|ig-ingest|serve|signin|apps|status|verify]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
