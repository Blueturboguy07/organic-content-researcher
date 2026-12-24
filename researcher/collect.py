"""Stage 1 and 2. Run each collector. One failed source does not stop the run."""
import json
from .collectors import apps, news, social, video
from .db import upsert_item
from . import util
from .util import log, now



def _status(db, run_id, source, ok, count, error=""):
    db.execute("INSERT OR REPLACE INTO source_status VALUES(?,?,?,?,?)", (run_id, source, int(ok), count, error[:600]))
    db.commit()
    log(f"  {source}: {'ok' if ok else 'FAILED'} {count} {error[:120]}")


def run(db, run_id):
    try:
        n = apps.collect(db, run_id)
        _status(db, run_id, "publik feed", True, n)
    except Exception as ex:
        _status(db, run_id, "publik feed", False, 0, str(ex))
        raise  # no app context means no run

    slugs = [r["slug"] for r in apps.evaluated_apps(db)]
    util.ACTIVE = set(slugs)  # collectors search only for the apps that are on
    for name, fn in news.SOURCES.items():
        try:
            items = fn()
            for it in items:
                upsert_item(db, run_id, it)
            _status(db, run_id, name, True, len(items))
        except Exception as ex:
            _status(db, run_id, name, False, 0, str(ex))

    video_sources = [("youtube", lambda: video.youtube(db))]
    if any(str(a).strip().lstrip("@") for p in util.active_config()["apps"].values() for a in p.get("tiktok_accounts", [])):
        video_sources.append(("tiktok", video.tiktok))
    video_sources += [("instagram seeds", video.instagram_seeds),
                      ("publik social (paid)", lambda: social.collect(slugs))]
    for name, fn in video_sources:
        try:
            items, fails = fn()
            for it in items:
                upsert_item(db, run_id, it)
            _status(db, run_id, name, True, len(items), ("partial: " + "; ".join(fails)) if fails else "")
        except Exception as ex:
            _status(db, run_id, name, False, 0, str(ex))

    db.commit()
