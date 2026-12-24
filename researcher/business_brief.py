"""Website Business Ingestion & Instagram-First UGC Format Matcher.

Given any business URL, ingests real website HTML/metadata using pure Python stdlib,
extracts a grounded ``business_brief/1`` document (brand claims, pricing signals,
customer pains, ICP, Instagram-first hashtags, UGC seed angles, and weighted
positive/negative niche keywords), and ranks ``formats/1`` clusters specifically for
brand relevance, UGC replicability, and Instagram-native proof.

Pure Python standard library only. Deterministic brief extraction and matching.
"""
from __future__ import annotations

import gzip
from html.parser import HTMLParser
import math
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib

SCHEMA_BRIEF = "business_brief/1"
SCHEMA_MATCHES = "business_format_matches/1"

DEFAULT_PLATFORM_PRIORITY = ["instagram", "tiktok", "youtube"]
VALID_ARCHETYPES = ("ugc", "product_demo", "talking_head", "viral_clip")
VALID_CATEGORIES = (
    "software_marketplace",
    "dating_social",
    "health_nutrition_app",
    "developer_ai_tool",
    "wearable_fitness",
    "ecommerce_consumer",
    "saas_productivity",
    "general",
)

OFF_NICHE_THRESHOLD = 20.0
HIGH_FIT_RELEVANCE_MIN = 55.0
HIGH_FIT_SCORE_MIN = 60.0

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_PRIORITY_SUBPATHS = (
    "/pricing",
    "/about",
    "/features",
    "/how-it-works",
    "/safety",
    "/product",
)

_SUBPATH_KEYWORDS = (
    "pricing",
    "plans",
    "about",
    "features",
    "how-it-works",
    "safety",
    "product",
    "membership",
    "why",
)

_IGNORED_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".pdf",
    ".css", ".js", ".mjs", ".json", ".xml", ".zip", ".mp4", ".mov",
    ".webm", ".mp3", ".wav", ".woff", ".woff2", ".ttf", ".eot",
)

_BANNED_SPAM_HASHTAGS = frozenset({
    "#fyp", "#foryou", "#foryoupage", "#viral", "#viralvideo", "#trending",
    "#explore", "#explorepage", "#reels", "#reelsinstagram", "#instagood",
    "#instagram", "#tiktok", "#shorts", "#youtubeshorts", "#video",
    "#content", "#contentcreator", "#follow", "#like", "#share", "#subscribe",
})

_NAV_NOISE_PHRASES = frozenset({
    "home", "login", "log in", "sign in", "sign up", "signup", "register",
    "menu", "close", "open menu", "search", "privacy", "privacy policy",
    "terms", "terms of service", "cookies", "cookie policy", "contact",
    "contact us", "support", "help", "faq", "blog", "careers", "press",
    "pricing", "about", "about us", "features", "product", "safety",
    "how it works", "download", "get started", "learn more", "book a demo",
    "skip to content", "toggle navigation", "copyright", "all rights reserved",
})

_STOPWORDS = frozenset({
    "the", "and", "for", "that", "with", "this", "from", "your", "you", "our",
    "are", "was", "were", "have", "has", "had", "not", "but", "all", "can",
    "will", "just", "more", "most", "into", "over", "only", "very", "than",
    "then", "them", "they", "their", "there", "what", "when", "where", "which",
    "who", "why", "how", "about", "after", "before", "every", "make", "made",
    "get", "gets", "got", "use", "using", "used", "one", "two", "new", "now",
    "best", "better", "free", "start", "started", "today", "here", "out",
    "off", "own", "way", "ways", "day", "days", "time", "without", "never",
    "always", "also", "like", "need", "want", "see", "look", "take", "keep",
    "let", "help", "helps", "built", "build", "work", "works", "even", "real",
    "first", "next", "much", "many", "some", "any", "each", "other", "such",
    "while", "been", "being", "does", "dont", "cant", "wont", "its", "it's",
    "you're", "we're", "that's", "com", "www", "http", "https", "app",
})

_PRICE_RE = re.compile(
    r"(?:[$€£]\s?\d+(?:,\d{3})*(?:\.\d{1,2})?(?:\s*(?:/|\bper\b)\s*(?:mo|month|yr|year|wk|week|day|seat|user|app))?)",
    re.IGNORECASE,
)

_PRICING_PHRASE_PATTERNS = (
    (re.compile(r"\b\d+-day\s+free\s+trial\b", re.IGNORECASE), None),
    (re.compile(r"\bfree\s+trial\b", re.IGNORECASE), "free trial"),
    (re.compile(r"\bfree\s+(?:tier|plan|forever|version|download)\b", re.IGNORECASE), None),
    (re.compile(r"\bfree\b", re.IGNORECASE), "free"),
    (re.compile(r"\bone[- ]time\s+(?:purchase|payment|price|fee)\b", re.IGNORECASE), "one-time purchase"),
    (re.compile(r"\bpay\s+once\b", re.IGNORECASE), "pay once"),
    (re.compile(r"\bno\s+subscriptions?\b", re.IGNORECASE), "no subscription"),
    (re.compile(r"\blifetime\s+(?:access|deal|license)\b", re.IGNORECASE), "lifetime access"),
    (re.compile(r"\bannual\s+(?:plan|membership|billing)\b", re.IGNORECASE), "annual plan"),
    (re.compile(r"\bmonthly\s+(?:plan|membership|subscription)\b", re.IGNORECASE), "monthly plan"),
    (re.compile(r"\bpro\s+plan\b", re.IGNORECASE), "pro plan"),
)

_PAIN_EXTRACTION_PATTERNS = (
    re.compile(
        r"\b(?:stop|ditch|skip|end|eliminate|avoid|escape|tired\s+of|sick\s+of|no\s+more|without|say\s+goodbye\s+to)\s+"
        r"([a-z0-9][a-z0-9\s\-/&']{3,48}?)(?:[.!?;,\n]|(?:\s+(?:and|or|while|when|with|so|that|for|to|in|on)\b))",
        re.IGNORECASE,
    ),
)

_SITE_PAIN_SIGNALS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:software\s+subscriptions?|subscription\s+fatigue|recurring\s+(?:fees?|subscriptions?)|monthly\s+rent|paid\s+software\s+subscriptions?)\b", re.I), "software subscriptions"),
    (re.compile(r"\b(?:bloated\s+(?:apps?|software)|overpriced\s+(?:saas|software|tools?))\b", re.I), "overpriced bloated software"),
    (re.compile(r"\b(?:swipe\s+fatigue|endless\s+swiping|swiping\s+left|no\s+swiping|no\s+feed)\b", re.I), "swipe fatigue"),
    (re.compile(r"\b(?:ghosting|pen\s+pals?|never\s+meet(?:ing)?|small\s+talk)\b", re.I), "ghosting and endless texting"),
    (re.compile(r"\b(?:catfish(?:ing)?|fake\s+profiles?|unsafe\s+dates?)\b", re.I), "unverified profiles and dating safety"),
    (re.compile(r"\b(?:manual\s+(?:calorie|food|macro)\s+(?:tracking|logging)|tedious\s+logging|searching\s+databases?)\b", re.I), "manual calorie tracking"),
    (re.compile(r"\b(?:guessing\s+(?:calories|macros|portions?)|inaccurate\s+tracking)\b", re.I), "guessing calories and macros"),
    (re.compile(r"\b(?:boilerplate|repetitive\s+code|context\s+switching|slow\s+debugging|legacy\s+codebase)\b", re.I), "boilerplate coding"),
    (re.compile(r"\b(?:merge\s+conflicts?|debugging\s+for\s+hours|slow\s+code\s+reviews?)\b", re.I), "slow debugging and code reviews"),
    (re.compile(r"\b(?:poor\s+recovery|under[- ]?recover(?:ed|y)|overtraining|burnout)\b", re.I), "poor recovery"),
    (re.compile(r"\b(?:bad\s+sleep|poor\s+sleep|sleep\s+debt|waking\s+up\s+tired|fatigue)\b", re.I), "inconsistent sleep and fatigue"),
    (re.compile(r"\b(?:scattered\s+tools?|tab\s+chaos|manual\s+workflows?|busywork)\b", re.I), "manual busywork and tool sprawl"),
)

# Vertical knowledge base: clean, domain-grounded taxonomy (no hardcoded domain lookups)
_CATEGORY_SPECS: dict[str, dict] = {
    "software_marketplace": {
        "detect": {
            "software marketplace": 6.0,
            "app marketplace": 6.0,
            "free software": 7.0,
            "free alternatives": 7.0,
            "free replacements": 7.0,
            "paid software": 6.0,
            "open source alternatives": 6.5,
            "one balance": 5.5,
            "own your software": 5.5,
            "own the software": 5.5,
            "own your apps": 5.5,
            "pay once": 4.5,
            "one-time purchase": 4.5,
            "no subscriptions": 4.5,
            "no subscription": 4.5,
            "indie apps": 4.5,
            "indie software": 4.5,
            "desktop apps": 3.5,
            "mac apps": 3.5,
            "buy once": 4.0,
            "software subscriptions": 6.0,
            "app store": 3.0,
            "marketplace": 2.5,
            "creator apps": 3.5,
            "own forever": 4.0,
            "software deals": 3.5,
            "download apps": 2.5,
        },
        "default_pains": [
            "software subscriptions",
            "paying monthly rent for simple utility apps",
            "overpriced bloated software suites",
        ],
        "default_audience": "Indie builders, creators, students, and Mac/PC power users tired of paying recurring software subscriptions",
        "hashtags": [
            "#indiesoftware", "#nosubscriptions", "#macapps", "#appfinds",
            "#productivityapps", "#softwaredeals", "#techfinds", "#digitaltools",
        ],
        "search_queries": [
            "apps without subscriptions",
            "one time purchase software finds",
            "underrated indie mac apps",
            "ditch monthly software subscriptions",
            "best productivity apps under 5 dollars",
        ],
        "positive_keywords": {
            "software": 3.0, "app": 2.0, "apps": 3.0, "subscription": 3.0,
            "subscriptions": 3.5, "indie": 2.5, "mac": 2.0, "desktop": 2.0,
            "marketplace": 3.0, "one-time": 3.0, "pay once": 3.5, "own": 1.8,
            "productivity": 2.5, "tool": 2.0, "tools": 2.5, "utility": 2.0,
            "saas": 2.0, "cheap": 1.5, "save money": 2.0, "workflow": 2.0,
            "creator tools": 2.5, "founder": 1.8, "downloads": 1.5,
            "replace": 1.8, "alternative": 2.0, "demo": 1.8,
        },
        "negative_keywords": {
            "workout": 4.5, "workouts": 4.5, "home workout": 5.0, "abs": 4.0,
            "pilates": 4.5, "hiit": 4.5, "cardio": 4.0, "dumbbell": 4.0,
            "squats": 4.0, "pushups": 4.0, "gym": 3.5, "fat loss": 4.0,
            "weight loss": 4.0, "calories": 3.5, "glutes": 4.0, "calisthenics": 4.0,
            "dating": 4.5, "hinge": 4.5, "tinder": 4.5, "bumble": 4.5,
            "first date": 4.5, "situationship": 4.5, "boyfriend": 3.5,
            "girlfriend": 3.5, "breakup": 4.0, "singles": 4.0, "skincare": 3.5,
            "makeup": 3.5, "recipe": 3.5,
        },
        "seed_angles": [
            ("Subscription Audit Reaction", "I canceled $120/mo in {pain} after finding {brand} ({price_hint})", "Handheld phone/laptop over-the-shoulder screen demo showing billing statements vs one-time app checkout", "ugc"),
            ("3 Underrated Apps Breakdown", "3 apps on {brand} that cost less than a coffee and replace overpriced tools", "Fast screen recording with talking-head picture-in-picture walking through 3 real apps", "product_demo"),
            ("Contrarian Subscription Callout", "Stop paying monthly rent for basic software: here is how {brand} works", "Direct-to-camera talking head with bold captions and quick B-roll of the marketplace", "talking_head"),
            ("Before vs After Desk Setup", "My old $90/mo software stack vs my {brand} one-time setup", "Split-screen before/after comparison showing monthly invoice vs owned apps launching cleanly", "ugc"),
        ],
    },
    "dating_social": {
        "detect": {
            "dating": 5.5,
            "dating app": 6.0,
            "swipe fatigue": 6.0,
            "swiping": 4.5,
            "singles": 5.0,
            "real-life dates": 5.5,
            "meet in person": 4.5,
            "irl": 3.5,
            "matchmaking": 5.0,
            "matches": 3.0,
            "first date": 4.5,
            "relationship": 4.0,
            "relationships": 4.0,
            "curated dates": 5.0,
            "intentional dating": 5.5,
            "verified profiles": 3.5,
            "blind date": 4.5,
            "social club": 3.5,
            "romance": 3.5,
            "ghosting": 4.5,
        },
        "default_pains": [
            "swipe fatigue",
            "ghosting and endless texting",
            "unverified profiles and awkward first dates",
        ],
        "default_audience": "Intentional young professionals and singles burned out on endless swiping who want real in-person dates",
        "hashtags": [
            "#moderndating", "#datingstories", "#swipefatigue", "#irldating",
            "#intentionaldating", "#firstdateideas", "#singlelife", "#datingadvice",
        ],
        "search_queries": [
            "dating app fatigue storytime",
            "irl dating experience review",
            "how to meet singles without swiping",
            "honest first date recap vlog",
            "green flags modern dating tips",
        ],
        "positive_keywords": {
            "dating": 4.0, "date": 3.0, "dates": 3.0, "first date": 3.5,
            "swipe": 3.5, "swiping": 3.5, "swipe fatigue": 4.0, "singles": 3.5,
            "single": 2.5, "relationship": 3.0, "relationships": 3.0,
            "hinge": 3.0, "tinder": 3.0, "bumble": 3.0, "irl": 2.5,
            "match": 2.5, "matches": 2.5, "matchmaking": 3.5, "ghosting": 3.5,
            "romance": 2.5, "red flags": 2.5, "green flags": 2.5,
            "situationship": 3.0, "meet in person": 3.0, "love": 1.8,
            "boyfriend": 2.0, "girlfriend": 2.0, "crush": 2.0, "safety": 1.8,
        },
        "negative_keywords": {
            "workout": 5.0, "workouts": 5.0, "home workout": 5.5, "abs": 4.5,
            "pilates": 5.0, "hiit": 5.0, "cardio": 4.5, "dumbbell": 4.5,
            "squats": 4.5, "pushups": 4.5, "gym": 3.5, "fat loss": 4.5,
            "weight loss": 4.5, "calories": 4.0, "macros": 4.5, "protein": 3.5,
            "calisthenics": 4.5, "mobility": 4.0, "stretch": 3.5,
            "code": 4.5, "coding": 5.0, "ide": 5.0, "codebase": 5.0,
            "refactor": 5.0, "typescript": 5.0, "python": 4.5, "git": 4.5,
            "compiler": 4.5, "autocomplete": 4.5, "developer": 4.0,
            "software engineer": 4.5, "kubernetes": 5.0, "api": 3.5,
            "hrv": 4.5, "vo2": 4.5, "recovery score": 4.5,
        },
        "seed_angles": [
            ("GRWM Real-Life Date Recap", "POV: I deleted the swipe apps and tried {brand} for an actual IRL date", "Handheld get-ready-with-me + quick cafe walk-in clip with natural voiceover storytime", "ugc"),
            ("Swipe Fatigue Callout", "Stop wasting 2 hours a night on {pain}: why singles are switching to {brand}", "Direct-to-camera walking talking head with relatable on-screen text receipts", "talking_head"),
            ("App Walkthrough to First Date", "Watch how {brand} gets you from signup to a verified real-life date in 60 seconds", "Over-the-shoulder phone screen demo paired with genuine creator reactions", "product_demo"),
            ("Old Dating Apps vs IRL", "Endless texting on swipe apps vs meeting verified people on {brand}", "Side-by-side skit comparing dead chat threads with an effortless in-person coffee date", "ugc"),
        ],
    },
    "health_nutrition_app": {
        "detect": {
            "calorie": 5.5,
            "calories": 5.5,
            "calorie tracker": 6.5,
            "calorie tracking": 6.0,
            "macros": 5.5,
            "macro": 4.5,
            "nutrition": 4.5,
            "food scanner": 6.0,
            "snap a photo": 5.0,
            "photo of your meal": 5.5,
            "meal": 3.0,
            "meals": 3.0,
            "protein": 3.5,
            "carbs": 3.5,
            "weight loss": 4.5,
            "fat loss": 4.5,
            "calorie deficit": 5.5,
            "food log": 5.0,
            "diet": 3.5,
            "barcode scanner": 5.0,
            "healthy eating": 4.0,
        },
        "default_pains": [
            "manual calorie tracking",
            "guessing portions and macros when eating out",
            "quitting food diaries after three days",
        ],
        "default_audience": "Fitness-minded adults and busy people pursuing fat loss, muscle gain, or healthier eating without tedious manual food logging",
        "hashtags": [
            "#calorietracking", "#macrotracking", "#whatieatinaday", "#highproteinmeals",
            "#caloriedeficit", "#fatlossjourney", "#nutritiontips", "#mealprepideas",
        ],
        "search_queries": [
            "what i eat in a day calorie deficit",
            "ai calorie tracker photo test",
            "high protein meal macro breakdown",
            "fat loss nutrition mistakes talking head",
            "easy healthy meal tracking routine",
        ],
        "positive_keywords": {
            "calorie": 4.0, "calories": 4.0, "macro": 3.5, "macros": 3.5,
            "protein": 3.0, "nutrition": 3.5, "meal": 3.0, "meals": 3.0,
            "food": 2.5, "diet": 2.5, "fat loss": 3.5, "weight loss": 3.5,
            "deficit": 3.0, "healthy": 2.5, "eating": 2.5, "scan": 2.0,
            "fitness": 2.8, "workout": 2.5, "workouts": 2.5, "home workout": 2.5,
            "gym": 2.2, "cardio": 2.2, "abs": 2.2, "body": 1.8, "routine": 1.8,
            "fit": 2.2, "health": 2.5, "lean": 2.0, "breakfast": 2.0,
            "lunch": 2.0, "dinner": 2.0, "weight": 2.0,
        },
        "negative_keywords": {
            "code": 4.5, "coding": 5.0, "ide": 5.0, "codebase": 5.0,
            "refactor": 5.0, "typescript": 5.0, "python": 4.5, "git": 4.5,
            "autocomplete": 4.5, "developer": 4.0, "software engineer": 4.5,
            "kubernetes": 5.0, "dating": 4.5, "hinge": 4.5, "tinder": 4.5,
            "bumble": 4.5, "first date": 4.5, "situationship": 4.5,
            "swipe fatigue": 4.5, "crypto": 4.0, "forex": 4.5,
        },
        "seed_angles": [
            ("Snap-to-Macro Accuracy Test", "Testing if {brand} can actually guess the calories in my Chipotle bowl in 3 seconds", "Overhead phone-camera POV snapping a real meal and revealing instant calorie/macro breakdown", "product_demo"),
            ("What I Eat In A Day UGC", "Full day of eating 160g protein without {pain} using {brand}", "Fast 2-second meal cuts with on-screen macro counters overlaid from the app", "ugc"),
            ("Manual Logging vs Photo Scan", "Why 90% of people quit tracking calories after day 4 (and how {brand} fixes it)", "Direct-to-camera talking head with split-screen old food search vs 1-tap photo scan", "talking_head"),
            ("Restaurant Hidden Calories Reveal", "3 healthy-looking meals that secretly wreck your deficit (scanned live on {brand})", "Handheld restaurant table reveal scanning plates live with surprised creator reaction", "ugc"),
        ],
    },
    "developer_ai_tool": {
        "detect": {
            "ai coding agent": 8.5,
            "coding agent": 7.5,
            "ai coding": 7.0,
            "cloud agents": 6.0,
            "code editor": 6.5,
            "ai code editor": 7.0,
            "ide": 5.5,
            "codebase": 6.0,
            "autocomplete": 5.0,
            "coding": 5.0,
            "developers": 4.5,
            "developer": 4.0,
            "software engineering": 5.5,
            "software engineers": 5.0,
            "refactor": 5.5,
            "pull request": 5.0,
            "git": 3.5,
            "typescript": 4.5,
            "python": 4.0,
            "terminal": 3.5,
            "programming": 4.5,
            "agentic coding": 6.0,
            "tab completion": 5.5,
            "debug": 4.0,
            "debugging": 4.5,
            "repository": 4.0,
            "repo": 3.5,
            "ship faster": 3.0,
        },
        "default_pains": [
            "boilerplate coding",
            "slow debugging across large codebases",
            "repetitive multi-file refactors",
        ],
        "default_audience": "Software engineers, full-stack developers, technical founders, and indie hackers building production apps faster with AI",
        "hashtags": [
            "#aicoding", "#softwareengineer", "#codinglife", "#devworkflow",
            "#buildinpublic", "#webdeveloper", "#programmingtips", "#indiehacker",
        ],
        "search_queries": [
            "ai code editor workflow demo",
            "software engineer coding setup tips",
            "build an app in 60 seconds ai coding",
            "developer productivity mistakes talking head",
            "refactoring codebase with ai demo",
        ],
        "positive_keywords": {
            "code": 4.0, "coding": 4.0, "ide": 4.0, "editor": 3.0,
            "codebase": 4.0, "developer": 3.5, "developers": 3.5, "dev": 2.5,
            "engineer": 3.0, "engineering": 3.0, "programming": 3.5,
            "refactor": 3.5, "debug": 3.0, "debugging": 3.0, "ai": 2.5,
            "autocomplete": 3.5, "boilerplate": 3.5, "typescript": 3.5,
            "python": 3.0, "javascript": 3.0, "react": 2.5, "git": 3.0,
            "github": 3.0, "pull request": 3.5, "terminal": 2.5,
            "ship": 2.0, "build in public": 2.8, "startup": 2.0,
            "app demo": 2.5, "software": 2.5, "workflow": 2.2, "agent": 2.5,
        },
        "negative_keywords": {
            "workout": 5.0, "workouts": 5.0, "home workout": 5.5, "abs": 4.5,
            "pilates": 5.0, "hiit": 5.0, "cardio": 4.5, "dumbbell": 4.5,
            "squats": 4.5, "pushups": 4.5, "gym": 4.0, "fat loss": 4.5,
            "weight loss": 4.5, "calories": 4.5, "macros": 4.5, "meal prep": 4.5,
            "calisthenics": 4.5, "mobility": 4.0, "stretch": 4.0,
            "dating": 5.0, "hinge": 5.0, "tinder": 5.0, "bumble": 5.0,
            "first date": 5.0, "situationship": 5.0, "swipe fatigue": 5.0,
            "singles": 4.5, "boyfriend": 4.0, "girlfriend": 4.0, "breakup": 4.5,
            "skincare": 4.0, "makeup": 4.5, "recipe": 4.0,
        },
        "seed_angles": [
            ("30-Second Real Refactor Demo", "Watch {brand} refactor 6 files in 25 seconds without {pain}", "Crisp zoomed-in IDE screen recording with voiceover and face cam in the corner", "product_demo"),
            ("Senior Dev Hot Take", "Stop writing {pain} by hand in 2026: 3 {brand} shortcuts every dev needs", "Desk talking head with quick keyboard-shortcut screen inserts and bold captions", "talking_head"),
            ("Build In Public Speedrun", "I built and shipped a full feature in 15 minutes using {brand}", "Fast-paced builder POV laptop clip with timer overlay and live working demo at the end", "ugc"),
            ("Old IDE vs AI-Native Workflow", "Debugging a nasty bug manually vs letting {brand} trace the whole repo", "Split-screen timer comparison showing manual grep vs instant codebase context fix", "product_demo"),
        ],
    },
    "wearable_fitness": {
        "detect": {
            "wearable": 5.5,
            "hrv": 6.5,
            "heart rate variability": 6.5,
            "recovery score": 6.5,
            "recovery": 4.5,
            "strain": 5.5,
            "sleep tracking": 5.5,
            "sleep coach": 6.0,
            "sleep performance": 5.5,
            "biometric": 5.5,
            "biometrics": 5.5,
            "resting heart rate": 5.5,
            "vo2 max": 5.5,
            "athlete": 4.0,
            "athletes": 4.0,
            "athletic performance": 5.0,
            "strap": 3.5,
            "screenless": 5.0,
            "24/7 health": 5.0,
            "human performance": 5.0,
            "fitness tracker": 5.5,
        },
        "default_pains": [
            "poor recovery",
            "overtraining without knowing readiness",
            "waking up tired with no visibility into sleep quality",
        ],
        "default_audience": "Dedicated athletes, runners, gym-goers, and health optimizers tracking sleep, HRV, strain, and daily recovery",
        "hashtags": [
            "#recoverytracking", "#hrvtraining", "#sleepscore", "#hybridathlete",
            "#fitnesstracker", "#athleticperformance", "#morningroutine", "#biohackingtips",
        ],
        "search_queries": [
            "morning recovery score check vlog",
            "how to improve hrv and sleep score",
            "hybrid athlete training and recovery routine",
            "fitness wearable 30 day honest review",
            "workout strain vs recovery breakdown",
        ],
        "positive_keywords": {
            "workout": 3.5, "workouts": 3.5, "home workout": 3.0, "fitness": 3.5,
            "recovery": 4.0, "sleep": 3.5, "hrv": 4.0, "strain": 3.5,
            "athlete": 3.5, "athletes": 3.5, "training": 3.5, "gym": 3.0,
            "cardio": 3.0, "running": 3.0, "run": 2.2, "wearable": 4.0,
            "heart rate": 3.5, "biometric": 3.5, "health": 2.8, "routine": 2.5,
            "pilates": 2.5, "hiit": 3.0, "abs": 2.5, "strength": 3.0,
            "mobility": 2.8, "fit": 2.5, "endurance": 3.0, "morning": 1.8,
            "performance": 2.5, "stamina": 2.5, "sweat": 2.0,
        },
        "negative_keywords": {
            "code": 4.5, "coding": 5.0, "ide": 5.0, "codebase": 5.0,
            "refactor": 5.0, "typescript": 5.0, "python": 4.5, "git": 4.5,
            "autocomplete": 4.5, "developer": 4.0, "software engineer": 4.5,
            "kubernetes": 5.0, "dating": 5.0, "hinge": 5.0, "tinder": 5.0,
            "bumble": 5.0, "first date": 5.0, "situationship": 5.0,
            "swipe fatigue": 5.0, "singles": 4.5, "makeup": 4.0,
            "crypto": 4.5, "forex": 4.5,
        },
        "seed_angles": [
            ("Morning Recovery Score Reveal", "Checking my {brand} recovery score after late-night takeout vs 8 hours of sleep", "Morning bedside POV showing wrist wearable + phone app recovery color reveal", "ugc"),
            ("3 Habits That Spiked My HRV", "3 simple evening habits that took my {brand} HRV from 48 to 82 in 14 days", "Talking head in athletic gear with real app trend screenshots popped on screen", "talking_head"),
            ("Hard Workout Strain Breakdown", "How much strain a 45-minute conditioning session actually puts on your body ({brand} data)", "Guided workout clips intercut with live heart-rate zone and strain app screenshots", "ugc"),
            ("30-Day Wearable Honest Test", "I wore {brand} 24/7 for 30 days to fix {pain}: here is what actually changed", "Montage of sleep, runs, and gym sessions narrated with concrete metric readouts", "product_demo"),
        ],
    },
    "ecommerce_consumer": {
        "detect": {
            "add to cart": 5.5,
            "free shipping": 5.0,
            "shop now": 4.5,
            "checkout": 3.5,
            "bestseller": 4.5,
            "bestsellers": 4.5,
            "skincare": 4.5,
            "apparel": 4.5,
            "supplement": 4.0,
            "supplements": 4.0,
            "unboxing": 4.0,
            "returns": 3.0,
            "order now": 3.5,
            "bundle and save": 4.5,
            "ingredients": 3.5,
            "shop all": 4.5,
        },
        "default_pains": [
            "overpaying for low-quality everyday products",
            "cluttered routines with too many products",
            "slow results from generic alternatives",
        ],
        "default_audience": "Everyday online shoppers looking for higher-quality consumer products they can trust after seeing real customer proof",
        "hashtags": [
            "#productreview", "#honestunboxing", "#everydayessentials", "#ugcfinds",
            "#shopsmall", "#routineupgrade", "#beforeandafter", "#consumerfinds",
        ],
        "search_queries": [
            "honest product unboxing and 14 day test",
            "everyday routine upgrade ugc review",
            "before and after consumer product demo",
            "is this viral product worth it review",
            "3 reasons i switched to this brand",
        ],
        "positive_keywords": {
            "unboxing": 3.5, "review": 3.0, "product": 3.0, "routine": 2.5,
            "shipping": 2.5, "shop": 2.5, "brand": 2.5, "quality": 2.5,
            "before and after": 3.0, "worth it": 3.0, "switch": 2.2,
            "essentials": 2.5, "gift": 2.0, "haul": 3.0, "packaging": 2.5,
            "skincare": 2.5, "daily": 1.8, "favorites": 2.5,
        },
        "negative_keywords": {
            "codebase": 5.0, "refactor": 5.0, "kubernetes": 5.0, "compiler": 5.0,
            "typescript": 4.5, "pull request": 4.5, "forex": 4.5, "crypto": 4.0,
        },
        "seed_angles": [
            ("First-Impression Unboxing", "I finally ordered {brand} to see if it actually beats my old routine", "Natural daylight kitchen-counter unboxing with close-up texture and first use", "ugc"),
            ("14-Day Honest Results", "Using {brand} every day for 2 weeks: the honest before and after", "Day 1 vs Day 14 handheld selfie clips with clear side-by-side comparison", "ugc"),
            ("3 Details Nobody Mentions", "3 reasons {brand} replaced 4 clutter products on my shelf", "Hands-on product close-up demo with crisp captions and price breakdown", "product_demo"),
            ("Myth-Busting Buyer Guide", "Stop buying overpriced alternatives before checking this about {brand}", "Direct-to-camera talking head holding the product with proof overlays", "talking_head"),
        ],
    },
    "saas_productivity": {
        "detect": {
            "workspace": 4.5,
            "team collaboration": 5.0,
            "workflow": 3.5,
            "workflows": 3.5,
            "project management": 5.5,
            "crm": 5.0,
            "dashboard": 3.5,
            "enterprise": 4.0,
            "b2b": 4.5,
            "integrations": 4.0,
            "soc 2": 4.5,
            "automation": 4.0,
            "productivity": 3.5,
            "analytics": 3.5,
            "book a demo": 4.0,
            "teams": 3.0,
            "automate": 3.5,
        },
        "default_pains": [
            "manual busywork and tool sprawl",
            "dropped tasks across disconnected team apps",
            "hours wasted updating spreadsheets and status reports",
        ],
        "default_audience": "Founders, operators, marketers, and remote teams streamlining daily workflows and cutting manual busywork",
        "hashtags": [
            "#productivitytips", "#workflowautomation", "#saasfounders", "#remoteworktips",
            "#operations", "#startupstack", "#worksmarter", "#aitoolsforwork",
        ],
        "search_queries": [
            "workflow automation demo for teams",
            "founder productivity stack breakdown",
            "how to save 5 hours a week with software",
            "saas tool walkthrough screen recording",
            "operations mistakes slowing down small teams",
        ],
        "positive_keywords": {
            "workflow": 3.5, "workflows": 3.5, "productivity": 3.5, "automation": 3.5,
            "automate": 3.0, "workspace": 3.0, "team": 2.5, "founder": 2.5,
            "saas": 3.5, "dashboard": 2.5, "crm": 3.0, "notion": 2.5,
            "spreadsheet": 2.5, "operations": 2.5, "business": 2.2, "tools": 2.5,
            "app demo": 2.5, "mrr": 2.2, "startup": 2.5, "save time": 2.5,
        },
        "negative_keywords": {
            "workout": 5.0, "workouts": 5.0, "home workout": 5.5, "abs": 4.5,
            "pilates": 5.0, "hiit": 5.0, "cardio": 4.5, "dumbbell": 4.5,
            "squats": 4.5, "gym": 4.0, "fat loss": 4.5, "weight loss": 4.5,
            "calories": 4.0, "dating": 5.0, "hinge": 5.0, "tinder": 5.0,
            "first date": 5.0, "situationship": 5.0, "swipe fatigue": 5.0,
            "singles": 4.5, "skincare": 4.0, "makeup": 4.5,
        },
        "seed_angles": [
            ("5-Hour Weekly Time-Saver", "How our small team cut 5 hours of {pain} every week using {brand}", "Clean screen recording with voiceover showing trigger-to-result automation in 30s", "product_demo"),
            ("Spreadsheet vs Workspace", "Stop running your team out of messy tabs: watch {brand} handle it in 1 click", "Before/after screen comparison contrasting chaos tabs with clean dashboard view", "ugc"),
            ("Founder Ops Playbook", "3 workflow bottlenecks silently killing your team output (and how {brand} fixes them)", "Direct-to-camera founder talking head with crisp numbered overlays", "talking_head"),
            ("Day-In-The-Life Operator POV", "POV: Running Monday ops in 10 minutes flat with {brand}", "Desk POV laptop clip with fast cuts and real metrics on screen", "ugc"),
        ],
    },
    "general": {
        "detect": {},
        "default_pains": [
            "wasting time on clunky alternatives",
            "unclear pricing and overcomplicated onboarding",
            "inconsistent results from legacy tools",
        ],
        "default_audience": "Everyday consumers and operators searching for a simpler, higher-value solution",
        "hashtags": [
            "#productdemo", "#honestreview", "#smartfinds", "#ugccreator",
            "#dailyroutine", "#beforeandafter", "#brandstory", "#helpfulfinds",
        ],
        "search_queries": [
            "honest product review ugc reels",
            "problem solution short demo video",
            "before and after workflow walkthrough",
            "creator storytime product discovery",
            "3 reasons i switched honest review",
        ],
        "positive_keywords": {
            "review": 2.0, "demo": 2.0, "routine": 1.8, "tips": 1.8,
            "switch": 1.8, "solution": 1.8, "guide": 1.8, "how to": 2.0,
        },
        "negative_keywords": {},
        "seed_angles": [
            ("Problem-to-Discovery Story", "I used to struggle with {pain} until I actually tried {brand}", "Handheld direct-to-camera storytime with quick cutaways of the product in action", "ugc"),
            ("60-Second Live Walkthrough", "Here is exactly how {brand} works from start to finish ({price_hint})", "Over-the-shoulder real-time demo highlighting the main aha moment in 0-5s", "product_demo"),
            ("3-Point Contrarian Breakdown", "3 mistakes people make before switching to {brand}", "Clean talking head with numbered captions and concrete visual proof", "talking_head"),
            ("Old Way vs New Way", "How I used to handle {pain} vs my new setup with {brand}", "Split-screen before/after comparison ending on the key measurable payoff", "ugc"),
        ],
    },
}

_AUDIENCE_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:developers?|engineers?|programmers?|coders?)\b", re.I), "developers and software engineers"),
    (re.compile(r"\b(?:indie\s+hackers?|solo\s+founders?|founders?|builders?)\b", re.I), "founders and indie builders"),
    (re.compile(r"\b(?:singles?|daters?)\b", re.I), "singles looking for real connections"),
    (re.compile(r"\b(?:athletes?|runners?|lifters?|gym[- ]?goers?)\b", re.I), "athletes and fitness enthusiasts"),
    (re.compile(r"\b(?:creators?|designers?|students?)\b", re.I), "creators, students, and everyday power users"),
    (re.compile(r"\b(?:teams?|operators?|marketers?|startups?)\b", re.I), "startup teams and operators"),
)


def _clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\u00a0", " ")).strip()


def _normalize_url(raw_url: str) -> str:
    u = (raw_url or "").strip()
    if not u:
        return ""
    if "://" not in u:
        u = "https://" + u
    parsed = urllib.parse.urlsplit(u)
    scheme = (parsed.scheme or "https").lower()
    if scheme not in ("http", "https"):
        return ""
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    return urllib.parse.urlunsplit((scheme, netloc, path, parsed.query, ""))


def _canonical_host(netloc: str) -> str:
    host = (netloc or "").split("@")[-1].split(":")[0].lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _canonical_page_key(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = _canonical_host(parsed.netloc)
    path = parsed.path.rstrip("/") or "/"
    return f"{host}{path.lower()}"


class _PageHTMLParser(HTMLParser):
    """Pure-stdlib HTML extractor that strips scripts/styles and captures metadata, headings, text, and links."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "iframe", "template"})
    _HEADING_TAGS = frozenset({"h1", "h2", "h3"})
    _BLOCK_BREAK_TAGS = frozenset({
        "p", "div", "section", "article", "li", "br", "tr", "h1", "h2", "h3", "h4", "header", "footer", "main",
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._meta_desc: dict[str, str] = {}
        self._og_title = ""
        self._og_site_name = ""
        self._current_heading_tag: str | None = None
        self._heading_buf: list[str] = []
        self._headings: list[str] = []
        self._body_parts: list[str] = []
        self._nav_depth = 0
        self._links: list[tuple[str, str, bool]] = []
        self._in_a = False
        self._a_href = ""
        self._a_text: list[str] = []
        self._a_in_nav = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}

        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return

        if t in ("nav", "header"):
            self._nav_depth += 1

        if t == "meta":
            name = attr_map.get("name", "").strip().lower()
            prop = attr_map.get("property", "").strip().lower()
            content = _clean_ws(attr_map.get("content", ""))
            if content:
                if name == "description" and "description" not in self._meta_desc:
                    self._meta_desc["description"] = content
                elif prop == "og:description" and "og:description" not in self._meta_desc:
                    self._meta_desc["og:description"] = content
                elif name == "twitter:description" and "twitter:description" not in self._meta_desc:
                    self._meta_desc["twitter:description"] = content
                elif prop == "og:title" and not self._og_title:
                    self._og_title = content
                elif prop == "og:site_name" and not self._og_site_name:
                    self._og_site_name = content
            return

        if self._skip_depth > 0:
            return

        if t == "title":
            self._in_title = True
        elif t in self._HEADING_TAGS:
            self._current_heading_tag = t
            self._heading_buf = []
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href:
                self._in_a = True
                self._a_href = href
                self._a_text = []
                self._a_in_nav = self._nav_depth > 0

        if t in self._BLOCK_BREAK_TAGS:
            self._body_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return

        if t in ("nav", "header"):
            self._nav_depth = max(0, self._nav_depth - 1)

        if t == "title":
            self._in_title = False
        elif t == self._current_heading_tag:
            heading = _clean_ws(" ".join(self._heading_buf))
            if heading and heading not in self._headings:
                self._headings.append(heading)
            self._current_heading_tag = None
            self._heading_buf = []
        elif t == "a" and self._in_a:
            anchor_text = _clean_ws(" ".join(self._a_text))
            self._links.append((self._a_href, anchor_text, self._a_in_nav))
            self._in_a = False
            self._a_href = ""
            self._a_text = []
            self._a_in_nav = False

        if t in self._BLOCK_BREAK_TAGS:
            self._body_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        text = _clean_ws(data)
        if not text:
            return
        if self._current_heading_tag is not None:
            self._heading_buf.append(text)
        if self._in_a:
            self._a_text.append(text)
        self._body_parts.append(text + " ")

    def result(self, url: str) -> tuple[dict, list[tuple[str, str, bool]]]:
        title = _clean_ws(" ".join(self._title_parts)) or self._og_title or self._og_site_name
        meta_description = (
            self._meta_desc.get("description")
            or self._meta_desc.get("og:description")
            or self._meta_desc.get("twitter:description")
            or ""
        )
        raw_body = "".join(self._body_parts)
        lines = [_clean_ws(line) for line in raw_body.splitlines()]
        lines = [ln for ln in lines if ln]
        body_text = "\n".join(lines)
        if len(body_text) > 16000:
            body_text = body_text[:16000]
        page = {
            "url": url,
            "title": title,
            "meta_description": meta_description,
            "headings": self._headings[:40],
            "body_text": body_text,
        }
        return page, self._links


def parse_html_page(html_text: str, url: str) -> dict:
    """Parse raw HTML into a normalized page dict using pure-stdlib HTMLParser."""
    parser = _PageHTMLParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        pass
    page, _ = parser.result(url)
    return page


def _parse_html_with_links(html_text: str, url: str) -> tuple[dict, list[tuple[str, str, bool]]]:
    parser = _PageHTMLParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        pass
    return parser.result(url)


def _decode_response_bytes(raw: bytes, headers) -> str:
    encoding = ""
    if headers is not None:
        ce = (headers.get("Content-Encoding") or "").lower().strip()
        if ce == "gzip":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        elif ce == "deflate":
            try:
                raw = zlib.decompress(raw)
            except Exception:
                try:
                    raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                except Exception:
                    pass
        if hasattr(headers, "get_content_charset"):
            encoding = headers.get_content_charset() or ""
        if not encoding:
            ct = headers.get("Content-Type") or ""
            m = re.search(r"charset=([a-zA-Z0-9_\-]+)", ct, re.IGNORECASE)
            if m:
                encoding = m.group(1)
    for enc in (encoding, "utf-8", "latin-1"):
        if not enc:
            continue
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            continue
    return raw.decode("utf-8", errors="replace")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to an address that `allow` accepts."""

    def __init__(self, allow) -> None:
        self.allow = allow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.allow(newurl):
            raise urllib.error.URLError("redirect to an address that is not allowed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _curl_get_html(url: str, *, timeout: int | float = 12, follow: bool = True) -> tuple[str, str] | None:
    import shutil
    import subprocess

    curl_bin = shutil.which("curl")
    if not curl_bin:
        return None
    try:
        res = subprocess.run(
            [
                curl_bin,
                "-fsSL" if follow else "-fsS",
                "--compressed",
                "--max-time",
                str(max(3, int(timeout))),
                "-A",
                DEFAULT_USER_AGENT,
                "-H",
                "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "-H",
                "Accept-Language: en-US,en;q=0.9",
                "-w",
                "\n__FINAL_URL__:%{url_effective}",
                url,
            ],
            capture_output=True,
            timeout=max(4, int(timeout) + 2),
        )
        if res.returncode != 0 or not res.stdout:
            return None
        raw = res.stdout[:1_500_000].decode("utf-8", errors="replace")
        marker = "\n__FINAL_URL__:"
        final_url = url
        if marker in raw:
            raw, tail = raw.rsplit(marker, 1)
            if tail.strip().startswith(("http://", "https://")):
                final_url = tail.strip()
        if "<html" not in raw.lower() and "<title" not in raw.lower() and "<body" not in raw.lower():
            return None
        return final_url, raw
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _http_get_html(url: str, *, timeout: int | float = 12, allow=None) -> tuple[str, str] | None:
    """One page. With `allow`, no address is asked, first or after a redirect, unless allow(url) is true."""
    if allow and not allow(url):
        return None
    fetch = urllib.request.build_opener(_CheckedRedirects(allow)).open if allow else urllib.request.urlopen
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Mode": "navigate",
        },
    )
    try:
        with fetch(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or getattr(resp, "code", 200)
            if status and int(status) >= 400:
                if int(status) in (403, 429):
                    return _curl_get_html(url, timeout=timeout, follow=allow is None)
                return None
            ct = ""
            if getattr(resp, "headers", None) is not None:
                ct = (resp.headers.get("Content-Type") or "").lower()
            if ct and ("html" not in ct and "xml" not in ct and "text/plain" not in ct):
                return None
            raw = resp.read(1_500_000)
            final_url = resp.geturl() if hasattr(resp, "geturl") else url
            html_text = _decode_response_bytes(raw, getattr(resp, "headers", None))
            return final_url or url, html_text
    except urllib.error.HTTPError as ex:
        if getattr(ex, "code", 0) in (403, 429):
            return _curl_get_html(url, timeout=timeout, follow=allow is None)
        return None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _select_candidate_subpages(
    base_url: str,
    links: list[tuple[str, str, bool]],
    *,
    limit: int,
) -> list[str]:
    if limit <= 0:
        return []
    base_parsed = urllib.parse.urlsplit(base_url)
    base_host = _canonical_host(base_parsed.netloc)
    base_key = _canonical_page_key(base_url)

    scored: dict[str, tuple[int, int, str]] = {}
    for href, anchor_text, in_nav in links:
        href_clean = (href or "").strip()
        if not href_clean or href_clean.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_url = urllib.parse.urljoin(base_url, href_clean)
        parsed = urllib.parse.urlsplit(abs_url)
        if parsed.scheme.lower() not in ("http", "https"):
            continue
        if _canonical_host(parsed.netloc) != base_host:
            continue
        clean_abs = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", "", ""))
        page_key = _canonical_page_key(clean_abs)
        if page_key == base_key:
            continue
        path_lower = (parsed.path or "/").rstrip("/").lower()
        if any(path_lower.endswith(ext) for ext in _IGNORED_EXTENSIONS):
            continue

        priority = 99
        matched = False
        for idx, target in enumerate(_PRIORITY_SUBPATHS):
            if path_lower == target or path_lower.startswith(target + "/") or path_lower.endswith(target):
                priority = idx
                matched = True
                break
        if not matched:
            anchor_lower = (anchor_text or "").lower()
            for idx, kw in enumerate(_SUBPATH_KEYWORDS):
                if kw in path_lower or kw.replace("-", " ") in anchor_lower:
                    priority = len(_PRIORITY_SUBPATHS) + idx
                    matched = True
                    break
        if not matched:
            continue

        nav_rank = 0 if in_nav else 1
        depth = len([seg for seg in path_lower.split("/") if seg])
        cand = (priority, nav_rank * 10 + depth, clean_abs)
        prev = scored.get(page_key)
        if prev is None or cand[:2] < prev[:2]:
            scored[page_key] = cand

    ranked = sorted(scored.values(), key=lambda item: (item[0], item[1], item[2]))
    return [url for _, _, url in ranked[:limit]]


def fetch_website_pages(base_url: str, *, max_pages: int = 4, timeout: int = 12, allow=None) -> list[dict]:
    """Fetch homepage plus up to ``max_pages - 1`` key same-origin subpages using stdlib only."""
    norm_url = _normalize_url(base_url)
    if not norm_url or max_pages <= 0:
        return []

    home_resp = _http_get_html(norm_url, timeout=timeout, allow=allow)
    if home_resp is None:
        return []

    final_home_url, home_html = home_resp
    home_page, links = _parse_html_with_links(home_html, final_home_url)
    pages = [home_page]
    seen_keys = {_canonical_page_key(final_home_url), _canonical_page_key(norm_url)}

    subpage_urls = _select_candidate_subpages(
        final_home_url,
        links,
        limit=max(0, max_pages - 1),
    )
    for sub_url in subpage_urls:
        if len(pages) >= max_pages:
            break
        key = _canonical_page_key(sub_url)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        resp = _http_get_html(sub_url, timeout=timeout, allow=allow)
        if resp is None:
            continue
        final_sub_url, sub_html = resp
        seen_keys.add(_canonical_page_key(final_sub_url))
        sub_page, _ = _parse_html_with_links(sub_html, final_sub_url)
        pages.append(sub_page)

    return pages


def _domain_stem(domain: str) -> str:
    if not domain:
        return ""
    stem = domain.split(".")[0].lower()
    for prefix in ("join", "get", "try", "use", "go", "my"):
        if stem.startswith(prefix) and len(stem) >= len(prefix) + 3:
            return stem[len(prefix):]
    for suffix in ("hq", "app", "io", "ai"):
        if stem.endswith(suffix) and len(stem) >= len(suffix) + 3:
            return stem[:-len(suffix)]
    return stem


def _extract_brand_and_tagline(domain: str, pages: list[dict]) -> tuple[str, str]:
    stem = _domain_stem(domain)
    raw_stem = domain.split(".")[0].lower() if domain else ""
    home = pages[0] if pages else {}
    title = _clean_ws(home.get("title", ""))
    meta = _clean_ws(home.get("meta_description", ""))
    headings = [_clean_ws(h) for h in (home.get("headings") or []) if _clean_ws(h)]

    brand_name = ""
    tagline = ""

    if title:
        segments = [seg.strip() for seg in re.split(r"\s*(?:\||\u2014|–| - |: )\s*", title) if seg.strip()]
        if len(segments) >= 2:
            best_idx = 0
            best_score = -1
            for idx, seg in enumerate(segments):
                seg_alnum = re.sub(r"[^a-z0-9]", "", seg.lower())
                score = 0
                if stem and stem in seg_alnum:
                    score += 10
                if raw_stem and raw_stem in seg_alnum:
                    score += 8
                if len(seg.split()) <= 3:
                    score += 4
                if idx == 0:
                    score += 1
                if score > best_score:
                    best_score = score
                    best_idx = idx
            brand_name = segments[best_idx]
            rest = [s for i, s in enumerate(segments) if i != best_idx]
            tagline = " - ".join(rest).strip()
        elif segments:
            seg = segments[0]
            if len(seg.split()) <= 3:
                brand_name = seg
            else:
                tagline = seg

    if not brand_name:
        if stem:
            brand_name = stem.upper() if len(stem) <= 5 and stem in ("whoop",) else stem.capitalize()
        elif raw_stem:
            brand_name = raw_stem.capitalize()
        else:
            brand_name = "Brand"

    if not tagline:
        for h in headings:
            if len(h) >= 12 and h.lower() != brand_name.lower() and h.lower() not in _NAV_NOISE_PHRASES:
                tagline = h
                break
    if not tagline and meta:
        first_sent = re.split(r"(?<=[.!?])\s+", meta)[0].strip()
        tagline = first_sent[:180]
    if not tagline:
        tagline = f"{brand_name} official offering"

    return brand_name[:60], tagline[:180]


def _keyword_present(text_lower: str, keyword: str) -> bool:
    kw = keyword.strip().lower()
    if not kw:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"
    return re.search(pattern, text_lower) is not None


def _count_keyword_matches(text_lower: str, keyword: str) -> int:
    kw = keyword.strip().lower()
    if not kw:
        return 0
    pattern = r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"
    return len(re.findall(pattern, text_lower))


def _infer_category(domain: str, pages: list[dict]) -> str:
    titles = " ".join(_clean_ws(p.get("title", "")) for p in pages).lower()
    metas = " ".join(_clean_ws(p.get("meta_description", "")) for p in pages).lower()
    headings = " ".join(_clean_ws(h) for p in pages for h in (p.get("headings") or [])).lower()
    bodies = " ".join(_clean_ws(p.get("body_text", "")) for p in pages).lower()
    domain_text = re.sub(r"[^a-z0-9]+", " ", domain.lower())

    best_cat = "general"
    best_score = 0.0

    for cat, spec in _CATEGORY_SPECS.items():
        if cat == "general":
            continue
        score = 0.0
        for phrase, weight in spec["detect"].items():
            if _keyword_present(titles, phrase):
                score += weight * 3.0
            if _keyword_present(metas, phrase):
                score += weight * 2.5
            if _keyword_present(headings, phrase):
                score += weight * 2.0
            if _keyword_present(domain_text, phrase):
                score += weight * 1.5
            body_hits = _count_keyword_matches(bodies, phrase)
            if body_hits > 0:
                score += weight * min(2.5, 1.0 + 0.35 * (body_hits - 1))
        if score > best_score:
            best_score = score
            best_cat = cat

    return best_cat if best_score >= 5.0 else "general"


def _extract_value_props(pages: list[dict], brand_name: str, tagline: str) -> list[str]:
    candidates: list[tuple[float, str]] = []
    seen_norm: set[str] = set()

    def _add(text: str, base_score: float) -> None:
        cleaned = _clean_ws(text).strip(" -|•·")
        if len(cleaned) < 16 or len(cleaned) > 160:
            return
        low = cleaned.lower()
        if low in _NAV_NOISE_PHRASES or low == brand_name.lower():
            return
        if re.match(r"^(?:cookie|©|copyright|all rights reserved)", low):
            return
        norm = re.sub(r"[^a-z0-9]+", " ", low).strip()
        if not norm or norm in seen_norm:
            return
        # Avoid near-duplicate substring clutter
        for existing in seen_norm:
            if norm in existing or existing in norm:
                return
        score = base_score
        if re.search(r"[$€£]\d|\d+%|\b\d+\s*(?:seconds?|mins?|minutes?|days?|hours?|x)\b", cleaned, re.I):
            score += 3.0
        if re.search(r"\b(?:without|no\s+more|never|instant|automatically|verified|one[- ]time|pay\s+once|real[- ]life|24/7)\b", low):
            score += 2.0
        if 28 <= len(cleaned) <= 115:
            score += 1.5
        seen_norm.add(norm)
        candidates.append((score, cleaned))

    if tagline and len(tagline) >= 16:
        _add(tagline, 8.0)

    for idx, page in enumerate(pages):
        home_bonus = 2.0 if idx == 0 else 0.5
        for h_idx, h in enumerate(page.get("headings") or []):
            _add(h, 6.5 + home_bonus - min(2.0, h_idx * 0.25))
        meta = page.get("meta_description") or ""
        for sent in re.split(r"(?<=[.!?])\s+", meta):
            _add(sent, 6.0 + home_bonus)
        body = page.get("body_text") or ""
        for line in body.splitlines()[:80]:
            for sent in re.split(r"(?<=[.!?])\s+", line):
                if any(tok in sent.lower() for tok in ("$", "free", "without", "instant", "verified", "track", "own", "build", "recovery", "sleep", "date", "code")):
                    _add(sent, 4.0)

    candidates.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    props = [text for _, text in candidates[:5]]
    if len(props) < 3 and tagline and tagline not in props:
        props.append(tagline)
    return props[:5]


def _extract_pricing_signals(pages: list[dict]) -> list[str]:
    full_text = "\n".join(
        " ".join([
            p.get("title") or "",
            p.get("meta_description") or "",
            " ".join(p.get("headings") or []),
            p.get("body_text") or "",
        ])
        for p in pages
    )
    signals: list[str] = []
    seen: set[str] = set()

    for m in _PRICE_RE.finditer(full_text):
        tok = re.sub(r"\$\s+", "$", _clean_ws(m.group(0)))
        norm = tok.lower()
        if norm not in seen:
            seen.add(norm)
            signals.append(tok)

    for pat, label in _PRICING_PHRASE_PATTERNS:
        m = pat.search(full_text)
        if m:
            tok = label if label is not None else _clean_ws(m.group(0)).lower()
            norm = tok.lower()
            if norm not in seen:
                seen.add(norm)
                signals.append(tok)

    # Keep free / low entry pricing signals ahead of high competitor comparison prices (e.g. "$149.99/mo")
    def _price_sort_key(tok: str) -> tuple[int, float, str]:
        low = tok.lower()
        if low in ("free", "free tier", "free trial", "free plan", "one-time purchase", "pay once"):
            return (0, 0.0, low)
        if "free" in low or "no subscription" in low:
            return (1, 0.0, low)
        m_num = re.search(r"(\d+(?:\.\d+)?)", low)
        val = float(m_num.group(1)) if m_num else 9999.0
        return (2, val, low)

    signals.sort(key=_price_sort_key)
    return signals[:10]


_PAIN_BOILERPLATE_RE = re.compile(
    r"^(?:to\s+(?:content|end|main|top|navigation|footer)|consent\b|additional\s+charges\b|private\s+homes\b|the\s+risks\s+of\b|cookies?\b|terms\b|privacy\b)",
    re.I,
)


def _extract_pain_points(pages: list[dict], category: str) -> list[str]:
    product_pages = [
        p for p in pages
        if not re.search(r"/(?:safety|legal|terms|privacy|security|cookies|policy)(?:/|$)", str(p.get("url") or ""), re.I)
    ] or pages
    full_text = "\n".join(
        " ".join([
            p.get("title") or "",
            p.get("meta_description") or "",
            " ".join(p.get("headings") or []),
            p.get("body_text") or "",
        ])
        for p in product_pages
    )
    pains: list[str] = []
    seen: set[str] = set()

    def _add_pain(p: str) -> None:
        cleaned = _clean_ws(p).strip(" .,:;-'\"")
        low = cleaned.lower()
        if len(low) < 4 or len(low) > 65:
            return
        if low in seen or low in _NAV_NOISE_PHRASES or _PAIN_BOILERPLATE_RE.search(low):
            return
        if re.search(r"\d$", low):
            return
        if any(low in s or s in low for s in seen):
            return
        seen.add(low)
        pains.append(cleaned)

    for pat, canonical_pain in _SITE_PAIN_SIGNALS:
        if pat.search(full_text):
            _add_pain(canonical_pain)

    spec = _CATEGORY_SPECS.get(category, _CATEGORY_SPECS["general"])
    for fallback in spec["default_pains"]:
        if len(pains) >= 3:
            break
        _add_pain(fallback)

    for pat in _PAIN_EXTRACTION_PATTERNS:
        for m in pat.finditer(full_text):
            phrase = _clean_ws(m.group(1)).lower()
            words = [w for w in phrase.split() if w]
            if 2 <= len(words) <= 6 and not any(w in ("us", "our", "your", "this", "that", "to") for w in words[:1]):
                _add_pain(phrase)
                if len(pains) >= 5:
                    break

    return pains[:5]


def _infer_target_audience(pages: list[dict], category: str) -> str:
    spec = _CATEGORY_SPECS.get(category, _CATEGORY_SPECS["general"])
    base = spec["default_audience"]
    full_text = " ".join(
        " ".join([p.get("title") or "", p.get("meta_description") or "", " ".join(p.get("headings") or [])])
        for p in pages
    )
    detected: list[str] = []
    for pat, desc in _AUDIENCE_HINTS:
        if pat.search(full_text) and desc.lower() not in base.lower():
            detected.append(desc)
    if detected and category == "general":
        return f"Specifically {detected[0].capitalize()}, alongside {base.lower()}"
    return base


def _build_instagram_hashtags(brand_name: str, category: str, pages: list[dict]) -> list[str]:
    spec = _CATEGORY_SPECS.get(category, _CATEGORY_SPECS["general"])
    tags: list[str] = []
    seen: set[str] = set()

    def _add_tag(raw: str) -> None:
        alnum = re.sub(r"[^a-z0-9]", "", raw.lower())
        if len(alnum) < 4 or len(alnum) > 28:
            return
        tag = f"#{alnum}"
        if tag in _BANNED_SPAM_HASHTAGS or tag in seen:
            return
        seen.add(tag)
        tags.append(tag)

    for tag in spec["hashtags"]:
        _add_tag(tag)

    # Add a grounded brand or topical tag if clean and non-spam
    brand_alnum = re.sub(r"[^a-z0-9]", "", brand_name.lower())
    if 3 <= len(brand_alnum) <= 18:
        _add_tag(f"{brand_alnum}review")

    # Add up to 1 extra topic tag grounded in site headings
    heading_words = re.findall(r"[a-zA-Z]{5,18}", " ".join(h for p in pages for h in (p.get("headings") or [])))
    freq: dict[str, int] = {}
    for w in heading_words:
        wl = w.lower()
        if wl not in _STOPWORDS and wl != brand_alnum:
            freq[wl] = freq.get(wl, 0) + 1
    for word, _ in sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))[:3]:
        if len(tags) >= 9:
            break
        _add_tag(f"{word}tips")

    return tags[:10]


def _build_ugc_seed_angles(
    brand_name: str,
    category: str,
    pain_points: list[str],
    pricing_signals: list[str],
    value_props: list[str],
) -> list[dict]:
    spec = _CATEGORY_SPECS.get(category, _CATEGORY_SPECS["general"])
    primary_pain = pain_points[0] if pain_points else "outdated alternatives"
    price_hint = pricing_signals[0] if pricing_signals else "zero friction to try"
    primary_vp = value_props[0] if value_props else f"what {brand_name} delivers"

    angles: list[dict] = []
    for angle_name, hook_tpl, visual_format, archetype in spec["seed_angles"]:
        hook = hook_tpl.format(
            brand=brand_name,
            pain=primary_pain,
            price_hint=price_hint,
            value_prop=primary_vp,
        )
        angles.append({
            "angle_name": angle_name,
            "hook_template": hook,
            "visual_format": visual_format,
            "target_archetype": archetype if archetype in VALID_ARCHETYPES else "ugc",
        })
    return angles[:5]


def _build_relevance_keywords(
    brand_name: str,
    domain: str,
    category: str,
    pages: list[dict],
    pain_points: list[str],
) -> tuple[dict[str, float], dict[str, float]]:
    spec = _CATEGORY_SPECS.get(category, _CATEGORY_SPECS["general"])
    positive: dict[str, float] = dict(spec["positive_keywords"])
    negative: dict[str, float] = dict(spec["negative_keywords"])

    brand_low = brand_name.strip().lower()
    if len(brand_low) >= 3:
        positive[brand_low] = max(positive.get(brand_low, 0.0), 4.5)
    stem = _domain_stem(domain)
    if len(stem) >= 3 and stem != brand_low:
        positive[stem] = max(positive.get(stem, 0.0), 3.5)

    for pain in pain_points[:4]:
        p_low = pain.lower().strip()
        if len(p_low) >= 4:
            positive[p_low] = max(positive.get(p_low, 0.0), 3.0)

    # Extract top distinctive domain tokens from title/meta/headings so unseen niches work accurately too
    weighted_text = " ".join(
        " ".join([
            p.get("title") or "",
            p.get("title") or "",
            p.get("meta_description") or "",
            " ".join(p.get("headings") or []),
        ])
        for p in pages
    )
    tok_counts: dict[str, int] = {}
    for tok in re.findall(r"[a-zA-Z][a-zA-Z0-9\-]{3,20}", weighted_text.lower()):
        if tok in _STOPWORDS or tok in negative:
            continue
        tok_counts[tok] = tok_counts.get(tok, 0) + 1

    for tok, cnt in sorted(tok_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:14]:
        if tok not in positive:
            positive[tok] = round(min(2.8, 1.4 + 0.3 * cnt), 2)

    # Never keep a term in both positive and negative; positive site terms win if explicitly on site
    for k in list(negative.keys()):
        if k in positive and positive[k] >= 2.5:
            del negative[k]

    return positive, negative


def extract_business_brief(
    url: str,
    pages: list[dict] | None = None,
    *,
    overrides: dict | None = None,
) -> dict:
    """Extract a grounded ``business_brief/1`` dict from a URL and its fetched HTML pages."""
    norm_url = _normalize_url(url) or (url or "").strip()
    parsed = urllib.parse.urlsplit(norm_url)
    domain = _canonical_host(parsed.netloc) if parsed.netloc else _canonical_host(norm_url)

    if pages is None:
        raw_pages = fetch_website_pages(norm_url)
    else:
        raw_pages = []
        for p in pages:
            if isinstance(p, str):
                raw_pages.append(parse_html_page(p, norm_url))
            elif isinstance(p, dict):
                if "html" in p and not p.get("body_text"):
                    parsed_p = parse_html_page(str(p.get("html") or ""), str(p.get("url") or norm_url))
                    raw_pages.append(parsed_p)
                else:
                    raw_pages.append({
                        "url": str(p.get("url") or norm_url),
                        "title": str(p.get("title") or ""),
                        "meta_description": str(p.get("meta_description") or ""),
                        "headings": list(p.get("headings") or []),
                        "body_text": str(p.get("body_text") or ""),
                    })

    ov = dict(overrides) if isinstance(overrides, dict) else {}

    brand_name, tagline = _extract_brand_and_tagline(domain, raw_pages)
    if ov.get("brand_name"):
        brand_name = str(ov["brand_name"]).strip()
    if ov.get("tagline"):
        tagline = str(ov["tagline"]).strip()

    category = str(ov.get("category") or _infer_category(domain, raw_pages)).strip().lower()
    if category not in VALID_CATEGORIES:
        category = "general"

    value_props = _extract_value_props(raw_pages, brand_name, tagline)
    pricing_signals = _extract_pricing_signals(raw_pages)
    pain_points = _extract_pain_points(raw_pages, category)
    target_audience = _infer_target_audience(raw_pages, category)
    instagram_hashtags = _build_instagram_hashtags(brand_name, category, raw_pages)
    ugc_seed_angles = _build_ugc_seed_angles(brand_name, category, pain_points, pricing_signals, value_props)
    relevance_keywords, negative_keywords = _build_relevance_keywords(
        brand_name, domain, category, raw_pages, pain_points
    )

    spec = _CATEGORY_SPECS.get(category, _CATEGORY_SPECS["general"])
    ugc_search_queries = [q for q in spec["search_queries"]]
    if brand_name and len(brand_name) >= 3:
        ugc_search_queries.append(f"{brand_name} honest review ugc")

    brief = {
        "schema": SCHEMA_BRIEF,
        "url": norm_url,
        "domain": domain,
        "brand_name": brand_name,
        "tagline": tagline,
        "category": category,
        "value_props": value_props,
        "pricing_signals": pricing_signals,
        "pain_points": pain_points,
        "target_audience": target_audience,
        "platform_priority": list(DEFAULT_PLATFORM_PRIORITY),
        "instagram_hashtags": instagram_hashtags,
        "ugc_search_queries": ugc_search_queries[:6],
        "creator_archetypes": ["ugc", "product_demo", "talking_head"],
        "ugc_seed_angles": ugc_seed_angles,
        "relevance_keywords": relevance_keywords,
        "negative_keywords": negative_keywords,
    }

    # Apply any remaining explicit overrides cleanly
    for key, val in ov.items():
        if key in ("schema",):
            continue
        if key == "instagram_hashtags" and isinstance(val, list):
            cleaned_tags = []
            for t in val:
                alnum = re.sub(r"[^a-z0-9]", "", str(t).lower())
                if alnum and f"#{alnum}" not in _BANNED_SPAM_HASHTAGS:
                    cleaned_tags.append(f"#{alnum}")
            brief[key] = cleaned_tags
        else:
            brief[key] = val

    return brief


def _flatten_text(obj) -> str:
    if obj is None:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        return " ".join(_flatten_text(v) for v in obj.values())
    if isinstance(obj, (list, tuple, set)):
        return " ".join(_flatten_text(v) for v in obj)
    return str(obj)


def _normalize_keyword_weights(raw, default_weight: float = 2.0) -> dict[str, float]:
    if isinstance(raw, dict):
        out: dict[str, float] = {}
        for k, v in raw.items():
            ks = str(k).strip().lower()
            if ks:
                try:
                    out[ks] = float(v)
                except (TypeError, ValueError):
                    out[ks] = default_weight
        return out
    if isinstance(raw, (list, tuple, set)):
        return {str(k).strip().lower(): default_weight for k in raw if str(k).strip()}
    return {}


def _score_niche_relevance(
    brief: dict,
    cluster: dict,
) -> tuple[float, list[str], list[str]]:
    pos_kw = _normalize_keyword_weights(brief.get("relevance_keywords"), 2.0)
    neg_kw = _normalize_keyword_weights(brief.get("negative_keywords"), 3.5)

    # Fold hashtag stems into mild positive signals if not already present
    for tag in brief.get("instagram_hashtags") or []:
        stem = str(tag).lstrip("#").strip().lower()
        if len(stem) >= 4 and stem not in pos_kw and stem not in neg_kw:
            pos_kw[stem] = 1.6

    label_text = " ".join([
        str(cluster.get("format_label") or cluster.get("label") or ""),
        str(cluster.get("hook_pattern") or "").replace("_", " "),
    ]).lower()

    blueprint = cluster.get("blueprint") if isinstance(cluster.get("blueprint"), dict) else {}
    blueprint_text = " ".join([
        str(blueprint.get("hook_template") or ""),
        str(blueprint.get("visual_structure") or ""),
    ]).lower()

    examples = cluster.get("examples") if isinstance(cluster.get("examples"), list) else []
    example_texts: list[str] = []
    for ex in examples:
        if not isinstance(ex, dict):
            continue
        ex_blob = " ".join([
            str(ex.get("title") or ""),
            str(ex.get("text") or ex.get("caption") or ""),
            str(ex.get("author") or ""),
            _flatten_text(ex.get("why_viral")),
        ]).lower()
        example_texts.append(ex_blob)

    creators_text = " ".join(str(c) for c in (cluster.get("creators") or [])).lower()
    combined_examples = " ".join(example_texts)
    full_text = " ".join([label_text, blueprint_text, combined_examples, creators_text]).lower()

    pos_total = 0.0
    matched_pos: list[tuple[float, str]] = []
    for kw, weight in pos_kw.items():
        if not _keyword_present(full_text, kw):
            continue
        eff = weight
        if _keyword_present(label_text, kw):
            eff *= 1.30
        ex_hits = sum(1 for et in example_texts if _keyword_present(et, kw))
        if ex_hits >= 2:
            eff *= 1.25
        elif ex_hits == 1:
            eff *= 1.05
        pos_total += eff
        matched_pos.append((eff, kw))

    neg_total = 0.0
    matched_neg: list[tuple[float, str]] = []
    for kw, weight in neg_kw.items():
        if not _keyword_present(full_text, kw):
            continue
        eff = weight
        if _keyword_present(label_text, kw):
            eff *= 1.50
        ex_hits = sum(1 for et in example_texts if _keyword_present(et, kw))
        if ex_hits >= 2:
            eff *= 1.35
        neg_total += eff
        matched_neg.append((eff, kw))

    if pos_total <= 0.0:
        pos_score = 0.0
    else:
        # Smooth saturating curve: strong niche match (~10+ weighted pts) -> 77..98, mild overlap -> 25..50
        pos_score = 100.0 * (1.0 - math.exp(-pos_total / 6.8))

    # Each weighted negative hit penalizes strongly so off-niche formats never leak through
    neg_penalty = min(100.0, neg_total * 11.5)
    raw_score = max(0.0, min(100.0, pos_score - neg_penalty))

    matched_pos.sort(key=lambda kv: (-kv[0], kv[1]))
    matched_neg.sort(key=lambda kv: (-kv[0], kv[1]))
    return (
        round(raw_score, 2),
        [k for _, k in matched_pos[:12]],
        [k for _, k in matched_neg[:12]],
    )


def _score_ugc_replicability(cluster: dict, *, ugc_first: bool) -> float:
    archetype = str(cluster.get("archetype") or "talking_head").strip().lower()
    repeatability = str(cluster.get("repeatability_mode") or "").strip().lower()
    vlm_count = int(cluster.get("vlm_verified_count") or 0)
    examples = cluster.get("examples") if isinstance(cluster.get("examples"), list) else []
    has_vlm = vlm_count > 0 or any(
        isinstance(ex, dict) and str(ex.get("format_verified_by") or "").lower() == "vlm"
        for ex in examples
    )
    med_followers = cluster.get("median_followers")

    if ugc_first:
        base_map = {
            "ugc": 90.0,
            "product_demo": 86.0,
            "talking_head": 76.0,
            "viral_clip": 30.0,
        }
        score = base_map.get(archetype, 50.0)
        if archetype == "talking_head" and has_vlm:
            score += 6.0
        elif has_vlm:
            score += 3.0
        if repeatability in ("cross_creator_format", "hybrid_series_and_niche"):
            score += 5.0
        if isinstance(med_followers, (int, float)) and 0 < med_followers <= 50_000:
            score += 4.0
        if archetype == "viral_clip":
            score = min(score, 42.0)
    else:
        base_map = {
            "ugc": 78.0,
            "product_demo": 78.0,
            "talking_head": 78.0,
            "viral_clip": 72.0,
        }
        score = base_map.get(archetype, 60.0)
        if has_vlm:
            score += 4.0
        if repeatability in ("cross_creator_format", "hybrid_series_and_niche"):
            score += 4.0

    return round(max(0.0, min(100.0, score)), 2)


def _score_platform_match(cluster: dict, *, prefer_platform: str) -> tuple[float, str, bool]:
    prefer = (prefer_platform or "instagram").strip().lower()
    platforms = {
        str(p).strip().lower()
        for p in (cluster.get("platforms") or [])
        if str(p).strip()
    }
    examples = cluster.get("examples") if isinstance(cluster.get("examples"), list) else []
    ex_platforms = [
        str(ex.get("platform") or "").strip().lower()
        for ex in examples
        if isinstance(ex, dict) and str(ex.get("platform") or "").strip()
    ]
    all_platforms = platforms | set(ex_platforms)
    has_instagram = "instagram" in all_platforms

    if prefer in all_platforms:
        if ex_platforms:
            prefer_ratio = sum(1 for p in ex_platforms if p == prefer) / len(ex_platforms)
        else:
            prefer_ratio = 1.0 if len(all_platforms) == 1 else 0.6
        bonus = 75.0 + 25.0 * prefer_ratio
        return round(min(100.0, bonus), 2), f"{prefer}_native", has_instagram

    if "tiktok" in all_platforms:
        return 35.0, "cross_platform_transfer", has_instagram
    if "youtube" in all_platforms:
        return 20.0, "cross_platform_transfer", has_instagram
    if all_platforms:
        return 25.0, "cross_platform_transfer", has_instagram
    return 10.0, "cross_platform_transfer", has_instagram


def _build_brand_adaptation(
    brief: dict,
    cluster: dict,
    *,
    accuracy_tier: str,
    platform_source: str,
    matched_pos: list[str],
    matched_neg: list[str],
    niche_relevance_score: float,
    prefer_platform: str,
) -> dict:
    brand = str(brief.get("brand_name") or "your brand")
    pains = brief.get("pain_points") or ["the old clunky way"]
    primary_pain = str(pains[0])
    value_props = brief.get("value_props") or [brief.get("tagline") or f"what {brand} offers"]
    primary_vp = str(value_props[0])
    pricing = brief.get("pricing_signals") or []
    brand_price = ""
    for p_tok in pricing:
        low_p = str(p_tok).lower()
        if "free" in low_p or "one-time" in low_p or "pay once" in low_p or "no subscription" in low_p:
            brand_price = str(p_tok)
            break
    if not brand_price and pricing:
        m_num = re.search(r"(\d+(?:\.\d+)?)", str(pricing[0]))
        if not m_num or float(m_num.group(1)) <= 49.0:
            brand_price = str(pricing[0])
    price_note = f" ({brand_price})" if brand_price else ""

    hook_pattern = str(cluster.get("hook_pattern") or "direct_story").strip().lower()
    archetype = str(cluster.get("archetype") or "ugc").strip().lower()
    format_label = str(cluster.get("format_label") or cluster.get("label") or "Short-form format")
    blueprint = cluster.get("blueprint") if isinstance(cluster.get("blueprint"), dict) else {}
    vis_struct = str(blueprint.get("visual_structure") or "Vertical 9:16 mobile framing with tight pacing and readable captions.")

    if accuracy_tier == "off_niche_rejected":
        neg_str = ", ".join(matched_neg[:4]) if matched_neg else "unrelated vertical topics"
        return {
            "adapted_hook": f"Do not run '{format_label}' for {brand} - off-niche mismatch.",
            "how_to_film_for_brand": (
                f"Skip this format for {brand}; use one of brief['ugc_seed_angles'] tailored to "
                f"{brief.get('category', 'this vertical')} instead."
            ),
            "why_it_fits_brand": (
                f"Rejected (niche_relevance_score={niche_relevance_score:.1f} < {OFF_NICHE_THRESHOLD:.0f}): "
                f"format centers on {neg_str}, which conflicts with {brand}'s {brief.get('category', 'general')} audience."
            ),
            "accuracy_tier": accuracy_tier,
        }

    hook_templates = {
        "contrarian_callout": f"Stop dealing with {primary_pain}: why people are switching to {brand}{price_note}.",
        "before_after_versus": f"My old way of handling {primary_pain} vs switching to {brand}{price_note}.",
        "numbered_list": f"3 things nobody tells you about fixing {primary_pain} with {brand}.",
        "step_by_step_tutorial": f"How to go from {primary_pain} to '{primary_vp}' in 30 seconds with {brand}.",
        "build_in_public_proof": f"Real proof: what happened after I replaced {primary_pain} with {brand}{price_note}.",
        "guided_routine": f"Follow my real daily routine with {brand} to beat {primary_pain}.",
        "dialogue_clip": f"Honest conversation: is {brand} actually worth it if you are tired of {primary_pain}?",
        "direct_story": f"POV: I finally ditched {primary_pain} after trying {brand}{price_note}.",
    }
    adapted_hook = hook_templates.get(
        hook_pattern,
        f"How {brand} solves {primary_pain}: {primary_vp}.",
    )

    transfer_note = ""
    if platform_source == "cross_platform_transfer":
        transfer_note = (
            f" Note: source proof is cross-platform rather than {prefer_platform}_native - tighten the first 1.5s "
            f"visual hook and native {prefer_platform.capitalize()} Reels captions."
        )

    how_to_film = (
        f"Film as a repeatable {archetype} Reel for {brand}: {vis_struct} "
        f"Show the real {brand} product/experience within 0-5s and close with the concrete payoff ({primary_vp})."
        f"{transfer_note}"
    )

    kw_str = ", ".join(matched_pos[:5]) if matched_pos else str(brief.get("category") or "general")
    consistency = float(cluster.get("consistency_score") or 0.0)
    why_it_fits = (
        f"Strong overlap with {brand} ({brief.get('category', 'general')}) via [{kw_str}] "
        f"(niche_relevance={niche_relevance_score:.1f}, consistency={consistency:.1f}, "
        f"archetype={archetype}, source={platform_source})."
    )

    return {
        "adapted_hook": adapted_hook,
        "how_to_film_for_brand": how_to_film,
        "why_it_fits_brand": why_it_fits,
        "accuracy_tier": accuracy_tier,
    }


def match_formats_for_business(
    brief: dict,
    formats_doc: dict,
    *,
    prefer_platform: str = "instagram",
    ugc_first: bool = True,
) -> dict:
    """Score and rank ``formats/1`` clusters for UGC fit, brand relevance, and platform provenance."""
    prefer = (prefer_platform or "instagram").strip().lower()
    clusters = (
        formats_doc.get("formats", [])
        if isinstance(formats_doc, dict)
        else (formats_doc if isinstance(formats_doc, list) else [])
    )

    matched_formats: list[dict] = []
    rejected_off_niche: list[dict] = []

    instagram_native_count = 0
    cross_platform_count = 0
    high_fit_count = 0
    transferable_count = 0

    for cluster in clusters:
        if not isinstance(cluster, dict):
            continue

        niche_relevance_score, matched_pos, matched_neg = _score_niche_relevance(brief, cluster)
        ugc_replicability_score = _score_ugc_replicability(cluster, ugc_first=ugc_first)
        platform_match_bonus, platform_source, has_instagram = _score_platform_match(
            cluster, prefer_platform=prefer
        )
        consistency_score = max(0.0, min(100.0, float(cluster.get("consistency_score") or 0.0)))

        brand_fit_score = round(
            0.45 * niche_relevance_score
            + 0.30 * consistency_score
            + 0.15 * ugc_replicability_score
            + 0.10 * platform_match_bonus,
            2,
        )

        if niche_relevance_score < OFF_NICHE_THRESHOLD:
            accuracy_tier = "off_niche_rejected"
        elif niche_relevance_score >= HIGH_FIT_RELEVANCE_MIN and brand_fit_score >= HIGH_FIT_SCORE_MIN:
            accuracy_tier = "high_fit"
        else:
            accuracy_tier = "transferable_blueprint"

        brand_adaptation = _build_brand_adaptation(
            brief,
            cluster,
            accuracy_tier=accuracy_tier,
            platform_source=platform_source,
            matched_pos=matched_pos,
            matched_neg=matched_neg,
            niche_relevance_score=niche_relevance_score,
            prefer_platform=prefer,
        )

        enriched = {
            "format_id": str(cluster.get("format_id") or ""),
            "format_key": str(cluster.get("format_key") or ""),
            "format_label": str(cluster.get("format_label") or cluster.get("label") or ""),
            "archetype": str(cluster.get("archetype") or ""),
            "hook_pattern": str(cluster.get("hook_pattern") or ""),
            "repeatability_mode": str(cluster.get("repeatability_mode") or ""),
            "consistency_score": round(consistency_score, 2),
            "platforms": list(cluster.get("platforms") or []),
            "creators": list(cluster.get("creators") or []),
            "median_views": cluster.get("median_views"),
            "hit_rate_50k": cluster.get("hit_rate_50k"),
            "episode_count": cluster.get("episode_count"),
            "creator_count": cluster.get("creator_count"),
            "blueprint": cluster.get("blueprint"),
            "examples": list(cluster.get("examples") or []),
            "niche_relevance_score": niche_relevance_score,
            "ugc_replicability_score": ugc_replicability_score,
            "platform_match_bonus": platform_match_bonus,
            "platform_source": platform_source,
            "brand_fit_score": brand_fit_score,
            "accuracy_tier": accuracy_tier,
            "matched_positive_keywords": matched_pos,
            "matched_negative_keywords": matched_neg,
            "brand_adaptation": brand_adaptation,
        }

        if accuracy_tier == "off_niche_rejected":
            neg_detail = (
                f"conflicting negative keywords matched: {', '.join(matched_neg[:5])}"
                if matched_neg
                else "insufficient semantic keyword overlap with business vertical"
            )
            enriched["rejection_reason"] = (
                f"Off-niche for {brief.get('brand_name', 'brand')} ({brief.get('category', 'general')}): "
                f"niche_relevance_score={niche_relevance_score:.1f} < {OFF_NICHE_THRESHOLD:.0f} ({neg_detail})."
            )
            rejected_off_niche.append(enriched)
        else:
            if has_instagram:
                instagram_native_count += 1
            if platform_source == "cross_platform_transfer":
                cross_platform_count += 1
            if accuracy_tier == "high_fit":
                high_fit_count += 1
            else:
                transferable_count += 1
            matched_formats.append(enriched)

    matched_formats.sort(
        key=lambda f: (
            -f["brand_fit_score"],
            -f["niche_relevance_score"],
            -f["platform_match_bonus"],
            -f["consistency_score"],
            f["format_id"],
        )
    )
    rejected_off_niche.sort(
        key=lambda f: (
            -f["niche_relevance_score"],
            -f["consistency_score"],
            f["format_id"],
        )
    )

    warnings: list[str] = []
    total_evaluated = len(matched_formats) + len(rejected_off_niche)
    if total_evaluated == 0:
        warnings.append("No format clusters were provided in formats_doc.")
    elif not matched_formats:
        warnings.append(
            f"All {len(rejected_off_niche)} candidate format(s) were rejected as off-niche for "
            f"{brief.get('brand_name', 'brand')} ({brief.get('category', 'general')}); "
            "collect niche-specific Instagram Reels using brief['instagram_hashtags']."
        )
    else:
        if prefer == "instagram" and instagram_native_count == 0:
            warnings.append(
                "Missing Instagram native coverage: 0 matched formats have native Instagram proof "
                "(all matched formats are flagged as cross_platform_transfer)."
            )
        elif prefer == "instagram" and instagram_native_count < len(matched_formats):
            warnings.append(
                f"Partial Instagram native coverage ({instagram_native_count}/{len(matched_formats)} matched formats); "
                f"{cross_platform_count} format(s) are cross_platform_transfer."
            )
        if high_fit_count == 0:
            warnings.append(
                "No high_fit formats matched; returned formats are transferable_blueprint only."
            )

    accuracy_diagnostics = {
        "prefer_platform": prefer,
        "ugc_first": bool(ugc_first),
        "total_evaluated": total_evaluated,
        "matched_count": len(matched_formats),
        "instagram_native_count": instagram_native_count,
        "cross_platform_count": cross_platform_count,
        "high_fit_count": high_fit_count,
        "transferable_count": transferable_count,
        "off_niche_rejected_count": len(rejected_off_niche),
        "warnings": warnings,
    }

    return {
        "schema": SCHEMA_MATCHES,
        "brief": brief,
        "matched_formats": matched_formats,
        "rejected_off_niche": rejected_off_niche,
        "accuracy_diagnostics": accuracy_diagnostics,
    }
