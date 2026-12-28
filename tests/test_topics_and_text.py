"""Topic rules TP1 to TP3 of docs/INVARIANTS.md, and captions that arrive with literal \\uXXXX codes."""
from __future__ import annotations

try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import os
import random
import tempfile
import unittest

from researcher import db as D, formats, verticals
from researcher.util import unescape_text

SEED = 20261222
GENERAL = "general"
SAID = {  # a title that a person would file under this topic, without looking at the word lists
    "fitness": ("10 minute home workout for abs", "Gym mistakes that kill your squat"),
    "food": ("Easy chicken dinner recipe", "Meal prep for the week"),
    "money": ("How to budget your first paycheck", "Pay off debt faster"),
    "travel": ("Carry on packing for a long flight", "Hotel tricks for your next trip"),
    "family": ("Toddler bedtime with a newborn", "Puppy training week one"),
    GENERAL: ("Wait for it", "This changed everything", ""),
}
NAMED = [k for k in SAID if k != GENERAL]


def clip(iid, title, author="nia", **kw):
    return {"id": iid, "platform": "tiktok", "author": author, "title": title, **kw}


def lead(topics):
    """TP2 from the text of the rule: topics of all stored titles of one creator -> creator_vertical."""
    n = {k: topics.count(k) for k in set(topics)}
    for k in n:
        if k != GENERAL and n[k] >= 2 and 3 * n[k] >= len(topics) and all(n[k] > n[j] for j in n if j not in (k, GENERAL)):
            return k
    return None


class TopicRules(unittest.TestCase):
    def test_titles_of_people(self):
        for topic, titles in SAID.items():
            for t in titles:
                self.assertEqual(verticals.classify(t), topic, t)

    def test_TP1_own_words_first(self):
        rng = random.Random(SEED + 1)
        for _ in range(400):
            own, other = rng.choice(NAMED), rng.choice(NAMED)
            field = rng.choice(("title", "text", "what_happens", "topic"))
            it = clip("v", rng.choice(SAID[GENERAL]), text="", what_happens="", desc={"topic": ""}, niches=["v:" + other])
            words = rng.choice(SAID[own])
            if field == "topic":
                it["desc"] = {"topic": words}
            else:
                it[field] = words
            self.assertEqual(verticals.of_item(it), own)
            it["creator_vertical"] = rng.choice((other, None))
            self.assertEqual(verticals.of_item(it), own, field)

    def test_TP2_creator_vote(self):
        rng = random.Random(SEED + 2)
        seen = {True: 0, False: 0}
        for _ in range(500):
            items, topics = [], {}
            for who in ("nia", "omar", "pia"):
                few = rng.sample(NAMED, 2) + [GENERAL]
                for k in rng.choices(few, weights=(rng.randint(1, 5), rng.randint(0, 4), rng.randint(0, 6)), k=rng.randint(1, 9)):
                    topics.setdefault(who, []).append(k)
                    items.append(clip(f"v{len(items)}", rng.choice(SAID[k]), rng.choice((who, who.title())), own=k, niches=["v:travel"]))
            rng.shuffle(items)
            verticals.mark_creators(items)
            for it in items:
                want = lead(topics[it["author"].lower()])
                seen[want is not None] += 1
                self.assertEqual(it["creator_vertical"], want, topics[it["author"].lower()])
                self.assertEqual(verticals.of_item(it), it["own"] if it["own"] != GENERAL else want or GENERAL)
        self.assertGreater(min(seen.values()), 500)

    def test_TP2_one_handle_on_two_platforms_is_two_creators(self):
        """@nia on TikTok talks about money. @nia on Instagram may be another person, who cooks."""
        items = [clip("a", SAID["money"][0]), clip("b", SAID["money"][1]), clip("c", "Wait for it"),
                 clip("d", SAID["food"][0], platform="instagram"), clip("e", SAID["food"][1], platform="instagram"), clip("f", "Wait for it", platform="instagram")]
        verticals.mark_creators(items)
        self.assertEqual([verticals.of_item(i) for i in items], ["money"] * 3 + ["food"] * 3)
        items = [clip("a", SAID["money"][0]), clip("b", SAID["money"][1], platform="instagram")]  # one title each is no vote
        verticals.mark_creators(items)
        self.assertEqual([i["creator_vertical"] for i in items], [None, None])

    def test_TP2_platforms_vote_apart_property(self):
        rng = random.Random(SEED + 6)
        for _ in range(500):
            items, topics = [], {}
            for platform in ("tiktok", "instagram", "youtube"):
                few = rng.sample(NAMED, 2) + [GENERAL]
                for k in rng.choices(few, k=rng.randint(1, 7)):
                    topics.setdefault(platform, []).append(k)
                    items.append(clip(f"v{len(items)}", rng.choice(SAID[k]), platform=platform))
            rng.shuffle(items)
            verticals.mark_creators(items)
            for it in items:
                self.assertEqual(it["creator_vertical"], lead(topics[it["platform"]]), topics)

    def test_TP2_edges(self):
        for topics, want in ((["money"], None), (["money"] * 2, "money"), (["money"] * 2 + [GENERAL] * 4, "money"), (["money"] * 2 + [GENERAL] * 5, None), (["money", "food"] * 2, None),
                             (["money"] * 3 + ["food"] * 2, "money"), ([GENERAL] * 5, None), (["money"] * 2 + ["food", "travel", "family", "fitness"], "money")):
            items = [clip(f"v{i}", SAID[k][0]) for i, k in enumerate(topics)]
            verticals.mark_creators(items)
            self.assertEqual({it["creator_vertical"] for it in items}, {want}, topics)

    def test_TP3_weak_words(self):
        rng = random.Random(SEED + 5)
        for w in sorted(verticals.WEAK_WORDS):
            for text in (w, w.upper(), f"wait for the {w} at the end"):
                self.assertEqual(verticals.classify(text), GENERAL, text)
            for v in verticals.WEAK_WORDS:
                self.assertEqual(verticals.classify(f"{w}, then {v}"), GENERAL, (w, v))
            own = rng.choice(NAMED)  # a weak word takes nothing away from a topic that is really named
            self.assertEqual(verticals.classify(f"{rng.choice(SAID[own])} {w}"), own, w)
        self.assertEqual(verticals.classify("Photo credit in the caption"), GENERAL)
        self.assertEqual(verticals.classify("Credit card debt payoff"), "money")

    def test_the_search_that_found_a_video_does_not_name_its_topic(self):
        """A money creator posts "Wait for it". A food search found it. It is a money video, not a food video."""
        items = [clip("a", SAID["money"][0]), clip("b", SAID["money"][1]), clip("c", "Wait for it", niches=["v:food"]), clip("d", "Wait for it", "stranger", niches=["v:food"])]
        verticals.mark_creators(items)
        self.assertEqual([verticals.of_item(i) for i in items], ["money", "money", "money", GENERAL])

    def test_two_nameless_videos_are_not_one_creator(self):
        items = [clip(f"v{i}", SAID["money"][0], author) for i, author in enumerate((None, None, "", ""))]
        verticals.mark_creators(items)
        self.assertEqual({i["creator_vertical"] for i in items}, {None})

    def test_the_store_votes_with_every_title_and_reads_escaped_ones(self):
        before = D.DB_PATH
        self.addCleanup(setattr, D, "DB_PATH", before)
        with tempfile.TemporaryDirectory() as tmp:
            D.DB_PATH = os.path.join(tmp, "store.sqlite")
            db = D.connect()
            try:
                for i, title in enumerate((SAID["money"][0], SAID["money"][1], r"Wait for it \ud83d\ude02")):
                    D.upsert_item(db, 1, {"id": f"tt:{i}", "kind": "video", "platform": "tiktok", "url": f"https://www.tiktok.com/@nia/video/{i}", "title": title, "text": "", "author": "nia",
                                          "published_at": 1797940800, "duration": 20, "extra": {}, "metrics": {"views": 100}, "fetched_at": 1797940800})
                db.commit()
                items = {i["id"]: i for i in formats.load_items_from_db(db)}
            finally:
                db.close()
        self.assertEqual(items["tt:2"]["title"], "Wait for it \U0001f602")
        self.assertEqual({i["creator_vertical"] for i in items.values()}, {"money"})
        self.assertEqual(verticals.of_item(items["tt:2"]), "money")


def codes(ch, rng=None):
    """One character as TikTok sends it: \\uXXXX for each UTF-16 unit."""
    raw = ch.encode("utf-16-be")
    out = "".join(f"\\u{raw[i]:02x}{raw[i + 1]:02x}" for i in range(0, len(raw), 2))
    return out.upper().replace("\\U", "\\u") if rng and rng.random() < 0.5 else out


class EscapedCaptions(unittest.TestCase):
    def test_unescape_text_property(self):
        """Any mix of plain and escaped characters reads as the original. Cut inside a code, it reads as the original up to there."""
        rng = random.Random(SEED + 3)
        alphabet = "ab Z9.,#@'\"\u00e9\u20ac\u4f60\u0627\U0001f600\U0001f525\U0001f468"
        for _ in range(1500):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 14)))
            sent, ends = "", [(0, 0)]
            for n, ch in enumerate(text, 1):
                sent += ch if rng.random() < 0.4 else codes(ch, rng)
                ends.append((len(sent), n))
            self.assertEqual(unescape_text(sent), text)
            cut = rng.randint(0, len(sent))
            if sent[:cut].endswith("\\"):
                continue  # a lone backslash at the end can be real text
            whole = max(n for end, n in ends if end <= cut)
            self.assertEqual(unescape_text(sent[:cut]), text[:whole], sent[:cut])

    def test_real_captions(self):
        for sent, want in ((r"Best pasta ever \ud83c\udf5d\ud83d\udd25 #food", "Best pasta ever \U0001f35d\U0001f525 #food"), (r"caf\u00e9 tour", "caf\u00e9 tour"), (r"so good \ud83d", "so good "),
                           (r"so good \ud83d\ude", "so good "), (r"so good \u", "so good "), (r"half \ud83d here", "half  here"), ("already fine \U0001f600", "already fine \U0001f600"),
                           ("\U0001f600 and " + r"\ud83d\ude00", "\U0001f600 and \U0001f600"), (r"C:\users\me", r"C:\users\me"), ("100% \\ real", "100% \\ real"), ("", ""), (None, "")):
            self.assertEqual(unescape_text(sent), want, sent)
            unescape_text(sent).encode("utf8")  # it can always be written to a file


if __name__ == "__main__":
    unittest.main()
