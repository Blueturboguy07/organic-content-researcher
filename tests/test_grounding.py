"""The grounding checks reject what the LLM invents. No network. Run: python3 -m unittest discover tests"""
import json, os, sys, tempfile, unittest

os.environ["OCR_DB"] = os.path.join(tempfile.mkdtemp(), "t.sqlite")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from researcher import db as D, describe, evaluate, group, llm  # noqa: E402


def seed(db):
    db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,0,'running')")
    db.execute("INSERT INTO apps VALUES('cue','Cue','t','Cluely','AI',10,1.0,1.0,1,0,?,0,'u')",
               (json.dumps({"what": "w", "audience": "a"}),))
    for n in range(6):
        iid = f"tt:{n}"
        D.upsert_item(db, 1, {"id": iid, "kind": "video", "platform": "tiktok", "url": f"https://x/{n}",
                              "title": f"real caption {n}", "text": f"real caption {n}", "author": f"acc{n % 3}",
                              "published_at": 1, "niches": ["cue"], "metrics": {"views": 100 + n}})
        db.execute("INSERT INTO scores VALUES(1,?,?,?)", (iid, 0.5, "{}"))
        db.execute("INSERT INTO descriptions VALUES(?,?,?,?,?)", (iid, json.dumps({"what_happens": "x", "structure": []}), "m", 0, 0))
        db.execute("INSERT INTO evals VALUES(1,?,?,?,?,?)", (iid, "cue", 4, "r", ""))
    db.commit()


class Grounding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._prev_db = os.environ.get("OCR_DB")
        cls._prev_db_path = D.DB_PATH
        fresh_path = os.path.join(tempfile.mkdtemp(), "grounding.sqlite")
        os.environ["OCR_DB"] = fresh_path
        D.DB_PATH = fresh_path
        cls.db = D.connect()
        seed(cls.db)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.db.close()
        except Exception:
            pass
        D.DB_PATH = cls._prev_db_path
        if cls._prev_db is None:
            os.environ.pop("OCR_DB", None)
        else:
            os.environ["OCR_DB"] = cls._prev_db

    def test_group_rejects_invented_ids_and_thin_formats(self):
        reply = json.dumps([
            {"name": "Good format", "definition": "d", "steps": ["a"], "example_ids": ["tt:0", "tt:1", "tt:2", "tt:999"]},
            {"name": "Invented format", "definition": "d", "steps": ["a"], "example_ids": ["tt:777", "tt:888", "tt:3"]},
            {"name": "One account only", "definition": "d", "steps": ["a"], "example_ids": ["tt:3"]}])
        llm.chat = lambda *a, **k: reply
        kept = group.run(self.db, 1, [f"tt:{n}" for n in range(6)])
        rows = self.db.execute("SELECT * FROM formats WHERE run_id=1").fetchall()
        self.assertEqual(kept, 1)
        self.assertEqual(json.loads(rows[0]["example_ids"]), ["tt:0", "tt:1", "tt:2"])
        problems = [r["problem"] for r in self.db.execute("SELECT problem FROM grounding_log WHERE stage='group'")]
        self.assertIn("example id is not in the store", problems)
        self.assertIn("format dropped: too few real examples or accounts", problems)

    def test_evaluate_rejects_ids_outside_the_batch(self):
        llm.chat = lambda *a, **k: json.dumps([{"id": "T01", "relevance": 9, "reason": "r", "angle": ""},
                                                {"id": "T99", "relevance": 5, "reason": "invented", "angle": ""},
                                                {"id": "story:made-up", "relevance": 5, "reason": "invented", "angle": ""}])
        self.db.execute("INSERT OR REPLACE INTO formats VALUES(1,'fmt:a','A','d','[]',?,0.5)", (json.dumps(["tt:0", "tt:1", "tt:2"]),))
        evaluate.run(self.db, 1)
        got = self.db.execute("SELECT * FROM evals WHERE run_id=1 AND app='cue' AND target_id LIKE 'fmt:%'").fetchall()
        self.assertEqual([(g["target_id"], g["relevance"]) for g in got], [("fmt:a", 5)])  # 9 is cut to 5
        self.assertFalse(self.db.execute("SELECT 1 FROM evals WHERE target_id LIKE '%made-up%' OR target_id LIKE 'unknown%'").fetchone())

    def test_describe_removes_a_quote_that_is_not_in_the_source(self):
        item = self.db.execute("SELECT * FROM items WHERE id='tt:0'").fetchone()
        d = {"hook_quote": "words nobody wrote", "hook_source": "caption", "cta": "real caption 0", "_frames": 0}
        fixed = describe._check(self.db, 1, item, d)
        self.assertEqual((fixed, d["hook_quote"], d["cta"]), (1, "", "real caption 0"))
        d = {"hook_quote": "text on screen", "hook_source": "frame", "onscreen_text": ["text on screen"], "_frames": 3}
        self.assertEqual(describe._check(self.db, 1, item, d), 0)  # read from a real frame: kept and labelled


if __name__ == "__main__":
    unittest.main()
