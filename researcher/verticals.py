"""Topic verticals: the search words that make discovery broad, and the classifier that labels what came back.

A vertical is a topic (fitness, food, money). It is separate from an archetype (how the video is filmed).
Search words only steer where the collectors look. They never create a video or a number.
"""
from __future__ import annotations

import re

VERTICALS: dict[str, dict] = {
    "fitness": {
        "label": "Fitness",
        "queries": ["home workout for beginners", "gym mistakes to stop", "what i eat to lose fat", "mobility routine for desk workers"],
        "hashtags": ["homeworkout", "gymtips"],
        "words": ("workout", "gym", "fitness", "exercise", "exercises", "abs", "squat", "protein", "cardio", "pilates", "yoga",
                  "calisthenics", "muscle", "fat loss", "weight loss", "mobility", "reps", "pushup", "pushups", "glutes"),
    },
    "food": {
        "label": "Food",
        "queries": ["easy high protein meal prep", "5 minute dinner recipe", "cooking mistakes to avoid", "holiday baking recipe", "homemade vs store bought taste test"],
        "hashtags": ["easyrecipe", "mealprep"],
        "words": ("recipe", "recipes", "cook", "cooking", "baking", "bake", "cookies", "meal prep", "dinner", "breakfast",
                  "lunch", "kitchen", "chef", "sauce", "chicken", "pasta", "bread", "dessert", "food"),
    },
    "beauty": {
        "label": "Beauty & Style",
        "queries": ["skincare routine that works", "makeup tutorial for beginners", "get ready with me holiday party", "outfit formula for winter"],
        "hashtags": ["skincareroutine", "grwm"],
        "words": ("skincare", "makeup", "skin", "serum", "spf", "hair", "hairstyle", "grwm", "outfit", "outfits", "fashion",
                  "lipstick", "nails", "blush", "style", "perfume", "eyeliner", "acne"),
    },
    "ai_tools": {
        "label": "AI & Tools",
        "queries": ["ai tools you need to know", "claude code tutorial", "chatgpt prompt trick", "i automated my work with ai", "hidden iphone features", "excel trick tutorial"],
        "hashtags": ["aitools", "aiautomation"],
        "words": ("ai", "chatgpt", "claude", "gemini", "prompt", "prompts", "automation", "automate", "automated", "agent",
                  "agents", "notion", "app", "software", "website", "coding", "code", "developer", "saas", "n8n", "tool", "tools"),
    },
    "money": {
        "label": "Money",
        "queries": ["how to budget your paycheck", "money mistakes in your 20s", "side hustle that actually works", "investing for beginners explained", "money podcast clip advice"],
        "hashtags": ["personalfinance", "sidehustle"],
        "words": ("money", "budget", "budgeting", "invest", "investing", "savings", "debt", "credit", "income", "side hustle",
                  "finance", "paycheck", "stocks", "roth", "tax", "taxes", "mortgage", "salary", "rich"),
    },
    "business": {
        "label": "Business & Founders",
        "queries": ["day in the life startup founder", "small business owner packing orders", "i built an app in public", "marketing tips for small business"],
        "hashtags": ["smallbusiness", "startupfounder"],
        "words": ("founder", "startup", "business", "entrepreneur", "marketing", "clients", "customers", "sales", "brand",
                  "revenue", "mrr", "launch", "launched", "small business", "orders", "agency", "ecommerce"),
    },
    "creator": {
        "label": "Creator & Editing",
        "queries": ["capcut editing tutorial", "how to film yourself with iphone", "video hook ideas that work", "premiere pro editing trick", "canva tutorial on screen", "iphone vs camera comparison"],
        "hashtags": ["capcuttutorial", "editingtips"],
        "words": ("capcut", "editing", "edit", "premiere", "davinci", "content creator", "creator", "reels", "filming",
                  "film", "camera", "lighting", "hook", "hooks", "video editor", "after effects", "transition"),
    },
    "education": {
        "label": "Study & Career",
        "queries": ["study tips for finals", "job interview answer example", "how to learn faster", "english speaking practice tips", "notion setup tutorial"],
        "hashtags": ["studytips", "interviewtips"],
        "words": ("study", "studying", "exam", "exams", "finals", "student", "students", "college", "school", "interview",
                  "resume", "career", "learn", "english", "grammar", "math", "job", "homework", "teacher"),
    },
    "home": {
        "label": "Home & DIY",
        "queries": ["diy home project before and after", "cleaning hacks that work", "organize small apartment", "woodworking tip for beginners", "cheap vs expensive tools test"],
        "hashtags": ["diyhome", "cleaninghacks"],
        "words": ("diy", "home", "cleaning", "clean", "organize", "organizing", "renovation", "apartment", "decor", "woodworking",
                  "furniture", "garden", "gardening", "plants", "paint", "tools", "repair", "plumbing", "laundry"),
    },
    "travel": {
        "label": "Travel",
        "queries": ["travel tips nobody tells you", "packing hack carry on", "hidden gem city guide", "cost of living abroad vlog"],
        "hashtags": ["traveltips", "travelhacks"],
        "words": ("travel", "trip", "flight", "airport", "hotel", "passport", "packing", "itinerary", "japan", "europe",
                  "airline", "luggage", "tourist", "vacation", "abroad", "city guide"),
    },
    "wellness": {
        "label": "Health & Mind",
        "queries": ["doctor explains symptom", "how to sleep better tonight", "therapist explains anxiety", "gut health tips"],
        "hashtags": ["sleeptips", "mentalhealthtips"],
        "words": ("doctor", "sleep", "anxiety", "therapist", "therapy", "health", "gut", "stress", "hormones", "vitamin",
                  "symptoms", "dentist", "dental", "teeth", "clinic", "brain", "adhd", "headache", "posture", "pain", "nervous system", "healing"),
    },
    "family": {
        "label": "Family & Pets",
        "queries": ["parenting tip for toddlers", "day in my life mom of two", "dog training tip", "newborn hacks for parents"],
        "hashtags": ["parentingtips", "dogtraining"],
        "words": ("mom", "dad", "baby", "toddler", "parenting", "kids", "newborn", "dog", "dogs", "puppy", "cat", "cats",
                  "pet", "pets", "family", "pregnancy", "parents"),
    },
}

GENERAL = "general"


def _word_re(words) -> re.Pattern:
    alts = "|".join(re.escape(w).replace(r"\ ", r"[\s_-]?") for w in sorted(words, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{alts})(?![a-z0-9])")


_WORD_RES = {key: _word_re(v["words"]) for key, v in VERTICALS.items()}
_TAG_WORDS = {key: {w.replace(" ", "") for w in v["words"]} for key, v in VERTICALS.items()}
_ALL_TAG_WORDS = sorted(set().union(*_TAG_WORDS.values()))
MIN_PART = 4  # a shorter word ("gym", "ai") inside a longer tag is too often a chance match
_HASHTAG_RE = re.compile(r"#(\w+)")


def label(key: str | None) -> str:
    return VERTICALS[key]["label"] if key in VERTICALS else "General"


# Words with many other meanings ("photo credit", "dress code", "paint a smile"). Without a stronger word they name no topic.
WEAK_WORDS = frozenset("""app code prompt prompts agent agents tool tools website credit rich income salary business brand sales launch
launched orders customers clients film camera hook hooks edit lighting transition learn job school math clean paint home plants repair
style bread sauce abs reps creator reels interview""".split())


def stem(word: str) -> str:
    """A word without its plural s: "apps" is "app". "news" is not "new"."""
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") and word != "news" else word


def tokens(text) -> set[str]:
    """The different whole words of a text. "app" is in "my apps", and not in "apply" or "appetizer"."""
    return {stem(w) for w in re.findall(r"[^\W_]+", str(text or "").lower())}


def _tag_words(tag: str) -> set[str]:
    """The topic words of one hashtag. "#paint" holds "pain", but only the longer word is meant."""
    if len(tag) < MIN_PART:
        return {tag} & set(_ALL_TAG_WORDS)
    spans = [(m.start(), m.start() + len(w), w) for w in _ALL_TAG_WORDS if len(w) >= MIN_PART and w in tag
             for m in re.finditer(f"(?={re.escape(w)})", tag)]
    return {w for i, j, w in spans if not any(a <= i and j <= b and b - a > j - i for a, b, _ in spans)}


def classify(text) -> str:
    """The vertical with the most distinct matching words. GENERAL when nothing matches or only weak words match.
    Ties go to list order."""
    low = str(text or "").lower()
    if not low.strip():
        return GENERAL
    tags = [_tag_words(t) for t in _HASHTAG_RE.findall(low)]
    prose = _HASHTAG_RE.sub(" ", low)
    best, best_n = GENERAL, 0
    for key in VERTICALS:
        hits = set(_WORD_RES[key].findall(prose))
        for tag in tags:
            found = tag & _TAG_WORDS[key]
            if found:
                hits.add("#" + min(found, key=lambda w: (w in WEAK_WORDS, w)))
        if all(h.lstrip("#") in WEAK_WORDS for h in hits):
            continue
        if len(hits) > best_n:
            best, best_n = key, len(hits)
    return best


def of_item(item: dict) -> str:
    """Vertical of one video: its own text first, then what its creator usually posts (`creator_vertical`, set by
    `mark_creators`). An item that was never compared with its creator's other videos falls back to the search that found it."""
    parts = [item.get(k) for k in ("title", "text", "what_happens")]
    desc = item.get("desc") if isinstance(item.get("desc"), dict) else {}
    parts.append(desc.get("topic"))
    found = classify(" ".join(p for p in parts if isinstance(p, str)))
    if found != GENERAL:
        return found
    if "creator_vertical" in item:
        return item["creator_vertical"] or GENERAL
    for n in item.get("niches") or []:
        key = str(n).removeprefix("v:")
        if key in VERTICALS:
            return key
    return GENERAL


def mark_creators(items: list[dict]) -> None:
    """Set `creator_vertical` on every item: the topic that leads the creator's stored titles, or None.
    A topic leads when it has at least 2 titles, at least a third of them all, and more than any other topic."""
    tally: dict[tuple[str, str], dict[str, int]] = {}
    who = lambda it: (str(it.get("platform") or ""), str(it.get("author") or it.get("id")).strip().lower())
    for it in items:
        counts = tally.setdefault(who(it), {})
        key = classify(it.get("title"))
        counts[key] = counts.get(key, 0) + 1
    for it in items:
        counts = tally[who(it)]
        named = sorted(((n, k) for k, n in counts.items() if k != GENERAL), reverse=True)
        clear = named and named[0][0] >= 2 and named[0][0] * 3 >= sum(counts.values()) and (len(named) == 1 or named[0][0] > named[1][0])
        it["creator_vertical"] = named[0][1] if clear else None


def profiles(keys=None) -> dict[str, dict]:
    """Collector profiles, one for each requested vertical. Unknown names raise ValueError."""
    chosen = list(VERTICALS) if not keys else [str(k).strip().lower() for k in keys if str(k).strip()]
    unknown = [k for k in chosen if k not in VERTICALS]
    if unknown:
        raise ValueError(f"unknown vertical(s): {', '.join(unknown)}; choose from {', '.join(VERTICALS)}")
    return {
        "v:" + k: {
            "label": VERTICALS[k]["label"],
            "youtube_queries": list(VERTICALS[k]["queries"]),
            "youtube_hashtags": list(VERTICALS[k]["hashtags"]),
            "tiktok_accounts": [],
        }
        for k in chosen
    }
