"""Command line. `python3 -m researcher run` makes the Hot now page and verifies it."""
import fcntl, json, os, sys, time, traceback
from . import collect, db as D, describe, evaluate, group, llm, measure, page, report, verify
from .util import ROOT, log, now


def _lock():
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    f = open(os.path.join(ROOT, "data", "run.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("A run is in progress. Wait until it ends.")
    return f


def run():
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
    except Exception as ex:
        traceback.print_exc()
        stats["error"] = f"{type(ex).__name__}: {ex}"
    finally:
        llm.flush_usage(db, run_id)
    status = "pass" if result and result["pass"] else "fail"
    stats["checks"] = result["checks"] if result else []
    db.execute("UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?", (now(), status, json.dumps(stats), run_id))
    db.commit()
    for c in stats["checks"]:
        log(("PASS  " if c["pass"] else "FAIL  ") + c["check"] + " — " + c["detail"][:230])
    log(f"run {run_id}: {status.upper()}  page: {os.path.join(ROOT, 'out', 'hot-now.html')}")
    lock.close()
    return 0 if status == "pass" else 1


def status():
    db = D.connect()
    rows = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 10").fetchall()
    streak = 0
    for r in rows:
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
    import functools, http.server
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=os.path.join(ROOT, "out"))
    print(f"Open http://localhost:{port}/hot-now.html   (Ctrl+C stops the server)")
    http.server.ThreadingHTTPServer(("127.0.0.1", port), h).serve_forever()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        return run()
    if cmd == "status":
        return status()
    if cmd == "serve":
        return serve(int(sys.argv[2]) if len(sys.argv) > 2 else 8765)
    if cmd == "verify":
        db = D.connect()
        rid = db.execute("SELECT MAX(id) FROM runs").fetchone()[0]
        res = verify.run(db, rid)
        for c in res["checks"]:
            print(("PASS  " if c["pass"] else "FAIL  ") + c["check"] + " — " + c["detail"][:300])
        return 0 if res["pass"] else 1
    print("usage: python3 -m researcher [run|status|serve|verify]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
