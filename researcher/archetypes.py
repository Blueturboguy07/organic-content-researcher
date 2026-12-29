"""Built-for-Scale 4-Archetype routing, gating, query synthesis, and 6D rubric specs.

Pure Python standard library only. Deterministic: no clock, no filesystem, no network,
no local ML/CV binaries. Runs identically on an 8GB laptop or stateless cloud worker.
"""
import copy
import math
import re
import unicodedata

SUPPORTED_ARCHETYPES = ("auto", "ugc", "talking_head", "product_demo", "viral_clip")
SUPPORTED_ARCHETYPES_ORDERED = ("ugc", "talking_head", "product_demo", "viral_clip")
CONCRETE_ARCHETYPES = ("ugc", "talking_head", "product_demo", "viral_clip")
SUPPORTED_CONTENT_TYPES = SUPPORTED_ARCHETYPES
DEFERRED_ARCHETYPES = ("skit", "visual_montage")
# Edit-led videos (text or voice over B-roll). Only frames can confirm one, so text alone never yields it.
B_ROLL_EDIT = "b_roll_edit"
B_ROLL_EDIT_VISUALS = ("edit or montage", "text over background video", "photo or slide carousel")
_DEFERRED_ARCHETYPE_ALIASES = frozenset({"skit", "skit_pov", "visual_montage"})
PRODUCT_DEMO_SUBMODES = (
    "workflow_automation",
    "before_after_pain_killer",
    "founder_build_in_public",
    "tactical_use_case",
)
DEMO_SUBMODES = PRODUCT_DEMO_SUBMODES

_STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how",
    "i", "in", "into", "is", "it", "its", "my", "of", "on", "or", "our",
    "that", "the", "their", "this", "to", "us", "using", "via", "we", "with",
    "you", "your", "videos", "video", "shorts", "short", "reels", "reel",
    "tiktok", "tiktoks", "content", "niche",
})

_DRY_SPEC_PHRASES = (
    "feature list",
    "features list",
    "feature tour",
    "full specification",
    "technical specifications",
    "pricing tiers",
    "pricing page",
    "release notes",
    "changelog",
    "settings menu",
    "admin panel tour",
)

_SUBMODE_SPECS = {
    "workflow_automation": {
        "submode": "workflow_automation",
        "label": "Workflow Automation ('How I automate X in 30s')",
        "description": "Fast end-to-end automation demo showing trigger -> automated execution -> finished output (e.g. Claude Code, Cursor, Zapier, AI workflows).",
        "query_templates": (
            "how i automate {topic}",
            "real workflow {topic}",
            "how i use {topic} to",
            "{topic} use case",
            "stop doing {topic} manually",
            "{topic} before and after",
            "{topic} in 30 seconds",
            "{topic} workflow",
        ),
        "tag_suffixes": ("workflow", "automation", "demo", "aiworkflow"),
        "community_tags": ("aiworkflow", "workflow", "automation", "techdemo", "productdemo", "usecase"),
        "vlm_focus": (
            "Verify the video demonstrates a concrete automated workflow ('How I automate X in 30s') "
            "with real screen/output proof by 6s and compressed time-to-aha, not a static architecture diagram or feature list."
        ),
    },
    "before_after_pain_killer": {
        "submode": "before_after_pain_killer",
        "label": "Before/After Pain Killer (Manual Pain vs 1-Click Result)",
        "description": "Visceral contrast between the slow, painful manual workflow and the 1-click product outcome (e.g. editing, taxes, design cleanup).",
        "query_templates": (
            "{topic} before and after",
            "stop doing {topic} manually",
            "problem {topic} solves",
            "{topic} use case",
            "real workflow {topic}",
            "how i use {topic} to",
            "{topic} workflow",
            "faster way to {topic}",
        ),
        "tag_suffixes": ("beforeandafter", "workflow", "timesaver", "demo"),
        "community_tags": ("beforeandafter", "timesaver", "workflow", "productdemo", "usecase", "techdemo"),
        "vlm_focus": (
            "Verify an explicit Before-vs-After contrast: viewer sees the painful manual bottleneck "
            "immediately replaced by a fast 1-click/automated output by 6s."
        ),
    },
    "founder_build_in_public": {
        "submode": "founder_build_in_public",
        "label": "Founder Build-in-Public ('I built X to solve Y' + Live UI)",
        "description": "Authentic founder launch framing a real user pain ('I built X to solve Y') backed immediately by live UI/output proof.",
        "query_templates": (
            "i built {topic}",
            "problem {topic} solves",
            "real workflow {topic}",
            "{topic} use case",
            "how i use {topic} to",
            "{topic} before and after",
            "building {topic} in public",
            "{topic} workflow",
        ),
        "tag_suffixes": ("buildinpublic", "indiehacker", "demo", "workflow"),
        "community_tags": ("buildinpublic", "indiehacker", "founderstory", "productdemo", "usecase", "techdemo"),
        "vlm_focus": (
            "Verify authentic founder problem-to-product framing ('I built X to solve Y') paired with "
            "real zoomed UI/output proof by 6s; penalize pure talking-head hype with zero screen proof."
        ),
    },
    "tactical_use_case": {
        "submode": "tactical_use_case",
        "label": "Tactical Use-Case Playbook ('3 ways to use X for [JTBD]')",
        "description": "Concrete job-to-be-done playbook showing reproducible ways to apply a tool for a specific outcome.",
        "query_templates": (
            "3 ways to use {topic}",
            "{topic} use case",
            "how i use {topic} to",
            "real workflow {topic}",
            "stop doing {topic} manually",
            "{topic} before and after",
            "problem {topic} solves",
            "{topic} workflow",
        ),
        "tag_suffixes": ("usecase", "workflow", "playbook", "demo"),
        "community_tags": ("usecase", "productdemo", "workflow", "techdemo", "usecases", "b2bsaas"),
        "vlm_focus": (
            "Verify each beat demonstrates a concrete job-to-be-done use case with live screen output, "
            "never a generic menu walkthrough or dry feature tour."
        ),
    },
}

_ARCHETYPE_SPECS = {
    "ugc": {
        "archetype": "ugc",
        "label": "Creator UGC / PAS / Testimonial",
        "description": "Creator-shot organic & paid-style UGC: honest reviews, problem-agitation-solution stories, switch testimonials, and daily routines.",
        "min_duration_s": 12,
        "max_duration_s": 60,
        "sweet_spot_s": (20, 40),
        "allowed_visuals": (
            "talking head",
            "vlog or day in the life",
            "screen recording or app demo",
        ),
        "disallowed_patterns": (
            "corporate studio commercial without creator POV",
            "static photo or slide carousel",
            "podcast panel clip",
        ),
        "min_outlier": 2.0,
        "platform_weights": {"tiktok": 0.45, "instagram": 0.35, "youtube": 0.20},
        "weights": {
            "hook_pattern_interrupt": 0.25,
            "early_visual_proof": 0.22,
            "anti_ad_authenticity": 0.18,
            "pas_specificity": 0.15,
            "pacing_and_captions": 0.12,
            "native_cta_bridge": 0.08,
        },
        "rubric_dimensions": (
            {
                "key": "hook_pattern_interrupt",
                "weight": 0.25,
                "description": "0-1.5s selfie/prop pattern interrupt, eye contact, and concise opening hook.",
            },
            {
                "key": "early_visual_proof",
                "weight": 0.22,
                "description": "Visible product, texture, before/after, or app result shown on screen by 6s.",
            },
            {
                "key": "anti_ad_authenticity",
                "weight": 0.18,
                "description": "Natural creator framing and friend-recommendation tone rather than glossy brand polish.",
            },
            {
                "key": "pas_specificity",
                "weight": 0.15,
                "description": "Specific Problem-Agitation-Solution details (exact pain, cost, days, or switch trigger).",
            },
            {
                "key": "pacing_and_captions",
                "weight": 0.12,
                "description": "Zero dead air, brisk 1.5-3.5s angle/cut pacing, and readable native captions for muted scroll.",
            },
            {
                "key": "native_cta_bridge",
                "weight": 0.08,
                "description": "Conversational benefit-led CTA bridge in the final seconds without hard-sell friction.",
            },
        ),
        "discovery_templates": (
            "honest review {topic}",
            "switched from {topic}",
            "how i fixed {topic}",
            "day in my life {topic}",
            "{topic} routine",
            "is {topic} worth it",
        ),
        "prompt_directives": (
            "ARCHETYPE: ugc (Creator UGC / Problem-Agitation-Solution / Testimonial). "
            "Judge whether this feels like a real creator's honest recommendation rather than a studio commercial. "
            "Verify visual product/outcome proof appears by <= 6s, score specific PAS pain/cost/time details, "
            "check sound-off caption legibility and brisk jump-cut pacing, and evaluate whether the closing CTA flows naturally."
        ),
    },
    "talking_head": {
        "archetype": "talking_head",
        "label": "Single-Speaker Authority / Contrarian / Tactical Breakdown",
        "description": "Direct-to-camera domain expert, founder, or educator delivering a sharp contrarian thesis, mistake callout, or step-by-step framework.",
        "min_duration_s": 15,
        "max_duration_s": 75,
        "sweet_spot_s": (25, 55),
        "allowed_visuals": (
            "talking head",
            "vlog or day in the life",
        ),
        "disallowed_patterns": (
            "silent b-roll montage with no spoken thesis",
            "slow throat-clearing greeting ('hey guys welcome back')",
            "ungrounded platitudes without concrete examples or numbers",
        ),
        "min_outlier": 2.0,
        "platform_weights": {"youtube": 0.40, "tiktok": 0.35, "instagram": 0.25},
        "weights": {
            "contrarian_or_clear_thesis_0_3s": 0.26,
            "concrete_specificity_and_numbers": 0.20,
            "vocal_cadence_and_zero_filler": 0.18,
            "structured_payoff_arc": 0.16,
            "authority_proof_marker": 0.12,
            "save_or_comment_trigger": 0.08,
        },
        "rubric_dimensions": (
            {
                "key": "contrarian_or_clear_thesis_0_3s",
                "weight": 0.26,
                "description": "0-3s spoken + on-screen hook challenges a default belief or states clear stakes.",
            },
            {
                "key": "concrete_specificity_and_numbers",
                "weight": 0.20,
                "description": "Concrete numbers, mechanisms, named examples, or exact tactical steps.",
            },
            {
                "key": "vocal_cadence_and_zero_filler",
                "weight": 0.18,
                "description": "Immediate entry with zero filler preamble and tight jump-cut delivery.",
            },
            {
                "key": "structured_payoff_arc",
                "weight": 0.16,
                "description": "Coherent Hook -> Stakes -> Steps/Proof -> Payoff progression that sustains retention.",
            },
            {
                "key": "authority_proof_marker",
                "weight": 0.12,
                "description": "Earned domain credibility marker, lived result, chart/screenshot insert, or whiteboard proof.",
            },
            {
                "key": "save_or_comment_trigger",
                "weight": 0.08,
                "description": "Actionable framework worth bookmarking or sharp thesis that invites comment replies.",
            },
        ),
        "discovery_templates": (
            "{topic} mistakes",
            "stop doing {topic}",
            "{topic} framework",
            "truth about {topic}",
            "how to {topic} step by step",
        ),
        "prompt_directives": (
            "ARCHETYPE: talking_head (Single-Speaker Authority / Contrarian / Tactical Breakdown). "
            "Verify the speaker lands a clear contrarian claim, mistake callout, or concrete promise in 0-3s "
            "with zero greeting filler. Reward verifiable numbers/examples, visual resets (zooms/graphics/props), "
            "credible authority proof, and a structured multi-beat payoff worth saving."
        ),
    },
    "product_demo": {
        "archetype": "product_demo",
        "label": "Use-Case-Driven Product & Workflow Demo",
        "description": "Job-to-be-done software, AI workflow, devtool, or product demo anchored on live output proof, never a generic feature tour.",
        "min_duration_s": 15,
        "max_duration_s": 75,
        "sweet_spot_s": (22, 55),
        "allowed_visuals": (
            "screen recording or app demo",
            "talking head",
            "edit or montage",
        ),
        "disallowed_patterns": (
            "generic feature tour or settings-menu walkthrough",
            "company logo intro or manifesto with zero product UI",
            "tiny unreadable 16:9 desktop screen with no zoom on active workflow",
        ),
        "min_outlier": 2.0,
        "platform_weights": {"youtube": 0.40, "tiktok": 0.35, "instagram": 0.25},
        "weights": {
            "concrete_use_case_hook_0_3s": 0.26,
            "live_screen_or_output_proof_by_6s": 0.24,
            "time_to_aha_compression": 0.18,
            "before_vs_after_contrast": 0.14,
            "zero_jargon_clarity": 0.10,
            "try_or_bookmark_trigger": 0.08,
        },
        "rubric_dimensions": (
            {
                "key": "concrete_use_case_hook_0_3s",
                "weight": 0.26,
                "description": "0-3s hook frames a specific job-to-be-done or painful manual workflow, never a dry feature list.",
            },
            {
                "key": "live_screen_or_output_proof_by_6s",
                "weight": 0.24,
                "description": "Real mobile-legible UI, code, or finished product output appears on screen by <= 6s.",
            },
            {
                "key": "time_to_aha_compression",
                "weight": 0.18,
                "description": "Fast 1-3 step path to the 'Aha!' result with dead loading/typing pauses removed.",
            },
            {
                "key": "before_vs_after_contrast",
                "weight": 0.14,
                "description": "Clear contrast between old manual pain/time cost and the new product result.",
            },
            {
                "key": "zero_jargon_clarity",
                "weight": 0.10,
                "description": "Plain-language clarity understood immediately on a mobile feed without SaaS buzzwords.",
            },
            {
                "key": "try_or_bookmark_trigger",
                "weight": 0.08,
                "description": "Reproducible workflow, prompt, template, or tool utility that triggers bookmarks/trials.",
            },
        ),
        "discovery_templates": (
            "{topic} workflow",
            "how i use {topic} to",
            "automate {topic}",
            "{topic} before and after",
        ),
        "prompt_directives": (
            "ARCHETYPE: product_demo (Use-Case-Driven Product & Workflow Demo, NOT a generic feature tour). "
            "Penalize dry feature lists, logo intros, and unzoomed desktop menus. Require a concrete job-to-be-done hook in 0-3s, "
            "live mobile-legible UI or finished output proof by <= 6s, compressed time-to-aha, clear manual-vs-automated contrast, "
            "and zero-jargon clarity that makes viewers bookmark or try the workflow."
        ),
    },
    "viral_clip": {
        "archetype": "viral_clip",
        "label": "Repurposed Long-Form Conversation / Podcast / Interview / Stream Clip",
        "description": "Repurposed multi-speaker or long-form recorded moments (podcast, street interview, stream, panel, debate, publikclip format). Never silent B-roll montages or solo product ads.",
        "min_duration_s": 20,
        "max_duration_s": 85,
        "sweet_spot_s": (28, 60),
        "allowed_visuals": (
            "podcast or interview clip",
            "street interview",
            "gameplay or stream clip",
            "talking head",
        ),
        "disallowed_patterns": (
            "silent b-roll or aesthetic montage",
            "solo DTC / TikTok Shop product ad or unboxing",
            "host greeting windup ('welcome back to the show, tell us about yourself')",
            "context-broken fragment that ends mid-thought without a self-contained payoff",
        ),
        "min_outlier": 2.5,
        "platform_weights": {"youtube": 0.50, "tiktok": 0.35, "instagram": 0.15},
        "weights": {
            "mid_sentence_cold_open_0_3s": 0.28,
            "self_contained_story_arc": 0.22,
            "speaker_conviction_and_turn_taking": 0.18,
            "active_speaker_framing_and_cuts": 0.14,
            "synced_caption_readability": 0.10,
            "debate_or_quote_share_trigger": 0.08,
        },
        "rubric_dimensions": (
            {
                "key": "mid_sentence_cold_open_0_3s",
                "weight": 0.28,
                "description": "Opens mid-claim on a bold take, tension question, or revelation in 0-3s with zero host preamble.",
            },
            {
                "key": "self_contained_story_arc",
                "weight": 0.22,
                "description": "Complete setup -> escalation -> payoff understood without watching the source episode.",
            },
            {
                "key": "speaker_conviction_and_turn_taking",
                "weight": 0.18,
                "description": "Compelling vocal conviction, dialogue tension, or host/guest turn-taking energy.",
            },
            {
                "key": "active_speaker_framing_and_cuts",
                "weight": 0.14,
                "description": "9:16 active-speaker framing and timely reaction cutaways rather than static wide two-shots.",
            },
            {
                "key": "synced_caption_readability",
                "weight": 0.10,
                "description": "High-contrast synced captions positioned cleanly in the vertical safe zone.",
            },
            {
                "key": "debate_or_quote_share_trigger",
                "weight": 0.08,
                "description": "Quotable insight or polarizing stance that sparks comment debate and DM shares.",
            },
        ),
        "discovery_templates": (
            "{topic} podcast clip",
            "{topic} interview",
            "{topic} hot take",
            "{topic} debate",
        ),
        "prompt_directives": (
            "ARCHETYPE: viral_clip (Repurposed Long-Form Conversation / Podcast / Interview / Stream Clip ONLY). "
            "HARD REJECT silent B-roll montages, solo product commercials, and generic non-conversational videos. "
            "Verify a 0-3s mid-sentence cold open (penalize host greetings/intros), confirm a self-contained story arc "
            "that a stranger understands without full-episode context, and evaluate speaker conviction, active-speaker 9:16 cuts, "
            "synced captions, and debate/quote shareability."
        ),
    },
}

# Keyword rules: (phrase_or_regex_token, weight)
_QUERY_KEYWORDS = {
    "ugc": (
        ("ugc", 4.0),
        ("user generated", 4.0),
        ("honest review", 3.5),
        ("tiktok made me buy", 3.5),
        ("tiktok shop", 3.5),
        ("meta ad", 3.5),
        ("ad library", 3.5),
        ("paid social", 3.0),
        ("testimonial", 3.5),
        ("testimonials", 3.5),
        ("unboxing", 3.5),
        ("switched from", 3.0),
        ("problem agitation", 3.0),
        ("worth the hype", 2.5),
        ("product review", 3.0),
        ("customer review", 3.0),
        ("review", 2.2),
        ("reviews", 2.2),
        ("routine", 2.4),
        ("routines", 2.4),
        ("day in my life", 2.5),
        ("grwm", 2.8),
        ("haul", 2.5),
        ("skincare", 2.0),
        ("supplement", 2.0),
        ("serum", 2.0),
        ("dtc", 2.8),
        ("creator ad", 3.2),
        ("paid ad", 2.8),
        ("ad creative", 3.0),
        ("ad", 1.6),
        ("ads", 1.8),
    ),
    "viral_clip": (
        ("podcast clip", 4.5),
        ("podcast clips", 4.5),
        ("publikclip", 4.5),
        ("street interview", 4.2),
        ("street interviews", 4.2),
        ("stream clip", 4.0),
        ("twitch clip", 4.0),
        ("interview clip", 4.2),
        ("podcast", 3.6),
        ("podcasts", 3.6),
        ("interview", 3.2),
        ("interviews", 3.2),
        ("fireside", 3.2),
        ("roundtable", 3.0),
        ("panel discussion", 3.4),
        ("panel clip", 3.6),
        ("panel", 2.6),
        ("debate", 3.2),
        ("debates", 3.2),
        ("stream", 2.6),
        ("streamer", 3.0),
        ("twitch", 3.0),
        ("kick stream", 3.2),
        ("repurposed", 2.8),
        ("long-form", 2.4),
        ("long form", 2.4),
        ("clipper", 3.2),
        ("clipping", 3.0),
        ("episode", 2.4),
        ("ep.", 2.4),
        ("co-host", 2.8),
        ("host", 2.2),
        ("guest", 2.4),
        ("conversation", 2.4),
        ("dialogue", 2.4),
        ("multi-speaker", 3.0),
    ),
    "product_demo": (
        ("product demo", 4.5),
        ("app demo", 4.2),
        ("live demo", 4.0),
        ("screen recording", 4.0),
        ("claude code", 4.0),
        ("build in public", 3.8),
        ("building in public", 3.8),
        ("workflow automation", 4.2),
        ("use case", 3.0),
        ("use cases", 3.0),
        ("demo", 3.2),
        ("demos", 3.2),
        ("workflow", 3.0),
        ("workflows", 3.0),
        ("automate", 2.8),
        ("automation", 2.8),
        ("cursor", 3.4),
        ("claude", 3.0),
        ("zapier", 3.2),
        ("n8n", 3.2),
        ("saas", 3.2),
        ("devtool", 3.4),
        ("devtools", 3.4),
        ("ai coding", 3.4),
        ("ai tool", 3.0),
        ("ai agent", 2.8),
        ("plugin", 2.8),
        ("extension", 2.5),
        ("cli", 2.4),
        ("dashboard", 2.4),
        ("software", 2.5),
        ("app", 2.4),
        ("tool", 2.3),
        ("tools", 2.2),
        ("launch", 2.5),
        ("launching", 2.5),
        ("screen", 2.2),
        ("walkthrough", 2.6),
        ("i built", 3.0),
        ("how i built", 3.0),
    ),
    "talking_head": (
        ("talking head", 4.2),
        ("contrarian", 3.2),
        ("mistakes", 2.8),
        ("mistake", 2.6),
        ("stop doing", 2.8),
        ("truth about", 2.6),
        ("framework", 2.8),
        ("frameworks", 2.8),
        ("authority", 2.8),
        ("advice", 2.6),
        ("tips", 2.4),
        ("lessons", 2.2),
        ("coaching", 2.2),
        ("coach", 2.0),
        ("consultant", 2.2),
        ("cpa", 2.4),
        ("lawyer", 2.4),
        ("founder advice", 3.0),
        ("step by step", 2.2),
        ("breakdown", 2.0),
        ("explainer", 2.2),
        ("strategy", 1.8),
    ),
}

_DEFERRED_KEYWORDS = {
    "skit_pov": (
        ("skit_pov", 5.0),
        ("skit", 4.0),
        ("skits", 4.0),
        ("pov:", 4.0),
        ("pov", 3.2),
        ("roleplay", 3.8),
        ("role play", 3.8),
        ("comedy sketch", 4.0),
        ("parody", 3.4),
        ("two character", 3.6),
        ("two-character", 3.6),
        ("be like", 2.8),
        ("acting", 2.4),
    ),
    "visual_montage": (
        ("visual_montage", 5.0),
        ("visual montage", 4.5),
        ("b-roll", 3.8),
        ("b roll", 3.8),
        ("broll", 3.8),
        ("montage", 3.8),
        ("asmr", 3.4),
        ("faceless", 3.4),
        ("aesthetic edit", 3.8),
        ("cinematic edit", 3.6),
        ("silent recipe", 3.8),
        ("meal prep", 3.0),
        ("timelapse", 3.2),
        ("workout edit", 3.4),
    ),
}

_SUBMODE_KEYWORDS = {
    "workflow_automation": (
        ("workflow", 3.0),
        ("workflows", 3.0),
        ("real workflow", 3.4),
        ("automate", 3.4),
        ("automation", 3.4),
        ("automated", 3.0),
        ("in 30s", 3.2),
        ("in 30 seconds", 3.2),
        ("pipeline", 2.6),
        ("zapier", 3.0),
        ("n8n", 3.0),
        ("claude code", 2.8),
        ("cursor", 2.6),
        ("ai agent", 2.6),
        ("agentic", 2.4),
        ("ai coding", 2.4),
    ),
    "before_after_pain_killer": (
        ("before and after", 4.0),
        ("before/after", 4.0),
        ("before vs after", 4.0),
        ("old way", 3.4),
        ("manual way", 3.6),
        ("manually", 3.0),
        ("stop doing", 2.6),
        ("painful", 2.8),
        ("1-click", 3.4),
        ("one click", 3.4),
        ("one-click", 3.4),
        ("replaces", 2.6),
        ("hours to seconds", 3.5),
        ("save hours", 3.0),
        ("pain killer", 3.4),
        ("problem it solves", 3.2),
        ("solves", 2.4),
    ),
    "founder_build_in_public": (
        ("build in public", 4.2),
        ("building in public", 4.2),
        ("i built", 3.8),
        ("we built", 3.6),
        ("founder launch", 4.0),
        ("founder", 3.0),
        ("indie hacker", 3.4),
        ("launching", 3.0),
        ("launch", 2.8),
        ("shipped", 3.0),
        ("introducing", 2.4),
        ("yc", 2.4),
        ("my saas", 3.2),
    ),
    "tactical_use_case": (
        ("use case", 3.8),
        ("use cases", 3.8),
        ("ways to use", 4.0),
        ("3 ways to use", 4.2),
        ("how i use", 3.6),
        ("how to use", 3.4),
        ("job to be done", 3.6),
        ("playbook", 3.0),
        ("tactical", 3.0),
        ("prompts for", 2.8),
        ("3 ways", 3.2),
        ("5 ways", 3.0),
    ),
}

_VIRAL_CLIP_SILENT_BROLL_RE = re.compile(
    r"(?:(?<!\w)#(?:aestheticedit|cinematicmontage|velocityedit|brollonly|phonkedit|dronefootage|"
    r"travelreel|cinematicedit|silentvlog)\b|"
    r"\b(?:silent\s+b[- ]?roll|b[- ]?roll\s+montage|b[- ]?roll\s+only|silent\s+montage|"
    r"aesthetic\s+montage|aesthetic\s+edit|aesthetic\s+b[- ]?roll|faceless\s+montage|"
    r"no\s+talking|music\s+only|asmr\s+cooking|silent\s+vlog|silent\s+recipe|"
    r"timelapse\s+edit|velocity\s+edit|phonk\s+edit|cinematic\s+edit(?:\s+compilation)?|"
    r"cinematic\s+montage|drone\s+(?:reel|montage|footage)|travel\s+reel(?:\s+montage)?)\b)",
    re.IGNORECASE,
)

_VIRAL_CLIP_SOLO_AD_RE = re.compile(
    r"(?:\btiktok\s+shop\b|\btiktok\s+made\s+me\s+buy\b|\blink\s+in\s+bio\s+to\s+(?:buy|shop)\b|"
    r"\b(?:use|with)\s+my\s+(?:code|discount)\b|\bpromo\s+code\b|\bdiscount\s+code\b|"
    r"\bpaid\s+partnership\b|\bsponsored\s+ad\b|\bunboxing\b|\bgrwm\b|\bskincare\s+routine\b|"
    r"\bshop\s+now\b|(?<!\w)#ad\b)",
    re.IGNORECASE,
)

_VIRAL_CLIP_CONVERSATION_RE = re.compile(
    r"(?:\b(?:podcast|podcasts|interview|interviews|episode|ep\.(?:\s*\d+)?|ep\s+\d+|"
    r"guest|guests|co[- ]?host|host|fireside|panel|roundtable|debate|debates|"
    r"stream|streamer|livestream|live\s+stream|twitch|kick|street\s+interview|"
    r"conversation|conversations|dialogue|multi[- ]?speaker|two[- ]?speaker|"
    r"asked\s+strangers|mic|microphone|live\s+on\s+air|q\s*&\s*a|publikclip|"
    r"speaker\s*[12])\b|"
    r"(?:^|[\s\n])(?:host|guest|interviewer)\s*:)",
    re.IGNORECASE,
)

_GENERIC_VIRAL_TAG_RE = re.compile(
    r"(?:(?<!\w)#(?:viral|fyp|foryou|foryoupage|trending|viralclip|viralclips|viralvideos|explorepage)\b|"
    r"\b(?:viral\s+clip|fyp|trending\s+now)\b)",
    re.IGNORECASE,
)

_EXCLUDED_SKIT_HARD_RE = re.compile(
    r"(?:(?<!\w)#(?:skit|skits|povskit|comedyskit|parodyskit|sketchcomedy|lipsync|lipsyncgag)\b|"
    r"\b(?:comedy\s+skit|pov\s+skit|parody\s+sketch|comedy\s+sketch|sketch\s+comedy|"
    r"roleplay\s+skit|two[- ]?character\s+skit|acting\s+as|acting\s+out|"
    r"lip[- ]?sync\s+gag|lip[- ]?sync\s+comedy|acting\s+characters)\b)",
    re.IGNORECASE,
)

_EXCLUDED_SKIT_SOFT_RE = re.compile(
    r"(?:\bpov\s*:\s*when\s+your\b|\bpov\s*:\s*your\b|\bwhen\s+your\s+[a-z]+\s+be\s+like\b|"
    r"\bparody\b|\broleplay\b|(?<!\w)#(?:relatablecomedy|comedysketch)\b)",
    re.IGNORECASE,
)

_SUBSTANCE_MARKERS_RE = re.compile(
    r"\b(?:workflow|automate|automation|tutorial|framework|step\s+by\s+step|how\s+to|"
    r"how\s+i\s+use|before\s+and\s+after|honest\s+review|use\s+case|product\s+demo|"
    r"saas|cursor|claude|zapier|n8n|mistakes|tips|strategy|cpa|tax|skincare|routine|"
    r"review|demo|i\s+built|software|app|tool|podcast|interview|episode|advice|founder)\b",
    re.IGNORECASE,
)

_EXCLUDED_CLIPPING_SLOP_RE = re.compile(
    r"(?:(?<!\w)#(?:movieclips|movieclip|tvclips|filmclips|celebrity|avengersdoomsday|kaicenat|gta6|gamermom|"
    r"fourierseries|shabab_albomb|tiktoktrend|typebeat|phonk|phonkmusic|aesthetic|"
    r"roblox|minecraft|fortnite|animeedit|edits|davidgoggins|agt|bgt|gottalent|talentshow|shubole)\b|"
    r"\b(?:jennifer\s+lawrence|kai\s+cenat|avengers\s+cast|kill\s+tony|david\s+goggins|"
    r"bert\s+wang|america'?s\s+got\s+talent|britain'?s\s+got\s+talent|got\s+talent|talent\s+show|"
    r"golden\s+buzzer|american\s+idol|the\s+voice\s+audition|agt\s+audition|shubole|"
    r"cause\s+of\s+death|heartbreaking\s+final\s+journey|geometry\s+dash|"
    r"gta\s*6|aura\s+edit|skills\s+aura|calisthenics\s+aura|peak\s+nostalgia|mrs\s+kelce|"
    r"idea\s+backfired\s+immediately|fighting\s+like\s+their\s+lives|"
    r"a\s+huge\s+scammer|satisfaction\s+at\s+peak|stupid\s+alarm\s+to\s+protect|"
    r"crashout\s+at|movie\s+moment|movie\s+clip|tv\s+clip|tv\s+scene|film\s+scene|"
    r"funniest\s+.{1,30}\s+moment|power\s+of\s+photography|horror\s+video)\b)",
    re.IGNORECASE,
)

_EXCLUDED_SLOP_AUTHOR_RE = re.compile(
    r"(?:\b(?:cliprush|trollscrolls|trollaxen|editz|switch\s+the\s+edit|"
    r"comedy\s+pantheon|comedy\s+factory|calisthenics\s+aura|kelce\s+swift|"
    r"visual\s+mathematics|clipping\.com|vexor\d*|nonix|mesho|anivation|ne-1|"
    r"bert\s+wang|got\s+talent|shubole)\b|"
    r"(?:clips?|editz|scrolls|moments|repost)$)",
    re.IGNORECASE,
)

_GENERIC_MEME_REACTION_CUE_RE = re.compile(
    r"(?:(?<!\w)#(?:meme|memes|funny|funnymemes|humor|humour|reaction|reactionvideo|"
    r"laugh|lol|comedyvideos|relatablememes|dank|lmao)\b|"
    r"\b(?:meme\s+repost|reaction\s+repost|reaction\s+clip|reacts?\s+to|reacting\s+to)\b)",
    re.IGNORECASE,
)

_GENERIC_VIRAL_SPAM_TAG_RE = re.compile(
    r"(?<!\w)#(?:viral|trending|fyp|foryou|foryoupage|explore|explorepage|reels|shorts|viralvideos|viralpost)\b",
    re.IGNORECASE,
)

_SINGLE_PRODUCT_GADGET_AD_RE = re.compile(
    r"(?:(?<!\w)#(?:shubole|dropshipping|temufinds)\b|"
    r"\b(?:shubole|must[- ]have\s+gadget|viral\s+gadget|cool\s+gadget|link\s+in\s+bio\s+gadget|"
    r"single[- ]product\s+gadget|order\s+now\s+50%\s+off|limited\s+time\s+gadget)\b)",
    re.IGNORECASE,
)

_TALKING_HEAD_POSITIVE_RE = re.compile(
    r"\b(?:founder|founders|startup|startups|entrepreneur|business|strategy|framework|"
    r"mistakes|mistake|tips|advice|lessons|truth\s+about|stop\s+doing|read\s+this|"
    r"pay\s+attention|how\s+to|step\s+by\s+step|here'?s\s+how|here'?s\s+why|"
    r"why\s+i|psychology|retention|storytelling|marketing|career|money|finance|"
    r"decade|body\s+stops|obese|heart\s+disease|boundaries|relationship|dating\s+advice|"
    r"young\s+founder|inexperienced|action\s+is\s+the\s+only|technique)\b",
    re.IGNORECASE,
)

_UGC_POSITIVE_RE = re.compile(
    r"\b(?:workout|workouts|exercises|exercise|dumbbells|calisthenics|yoga|fitness|"
    r"routine|review|honest\s+review|switched\s+from|day\s+in\s+my\s+life|grwm|"
    r"recipe|meal\s+prep|skincare|supplement|unboxing|before\s+and\s+after|"
    r"bodyweight|home\s+workout|full\s+body|reset\s+your\s+core|weight\s+loss|"
    r"steps|gym\s+vs|gym\s+or\s+home|getting\s+these\s+gains|work\s+starts\s+at\s+midnight|"
    r"jaw\s+surgery|must[- ]haves|pelvic\s+floor|kegel)\b",
    re.IGNORECASE,
)

_EDITING_DEMO_RE = re.compile(
    r"\b(?:capcut|text\s+animation|sound\s+effects|editing\s+101|premiere|after\s+effects|"
    r"davinci|workflow|plugin|chatgpt|gemini|claude|cursor|built\s+in\s+public|"
    r"habit\s+tracker|webdesign|screen\s+recording|app\s+demo)\b",
    re.IGNORECASE,
)

_EXCLUDED_GENERIC_VIRAL_JUNK_RE = re.compile(
    r"(?:(?<!\w)#(?:epicfail|caughtoncamera|dashcam|dankmemes|funnyvideos|fails|failarmy|"
    r"cctv|instantkarma|funnyanimals|catvideos|dogvideos|sportshighlights|insanestunt|"
    r"trynottolaugh|memesdaily|crazyvideos)\b|"
    r"\b(?:epic\s+fail|caught\s+on\s+camera|dash\s?cam(?:\s+footage)?|cctv(?:\s+footage)?|"
    r"security\s+camera(?:\s+footage)?|fail\s+compilation|meme\s+compilation|"
    r"dank\s+memes?|funny\s+(?:animals?|cats?|dogs?|videos?|fails?)|sports\s+highlights?|"
    r"instant\s+karma|try\s+not\s+to\s+laugh|insane\s+stunt|crazy\s+stunt|stunt\s+fail)\b)",
    re.IGNORECASE,
)

_PRODUCT_DEMO_CONTEXT_RE = re.compile(
    r"\b(?:demo|workflow|workflows|automate|automation|app|saas|tool|software|ui|screen|"
    r"cursor|claude|zapier|n8n|plugin|extension|cli|api|code|coding|dashboard|feature|"
    r"built|build\s+in\s+public|launch|launching|1[- ]click|one[- ]click|before\s+and\s+after|"
    r"use\s+case|use\s+cases|template|prompt|solves)\b",
    re.IGNORECASE,
)

_NATIVE_VIRAL_CLIP_VISUALS = frozenset({
    "podcast or interview clip",
    "street interview",
    "gameplay or stream clip",
})

_REPLICABILITY_WEIGHTS = {
    "ugc": 1.00,
    "talking_head": 1.00,
    "product_demo": 0.88,
    "viral_clip": 0.78,
}


def _is_finite_num(x) -> bool:
    if isinstance(x, bool):
        return False
    if isinstance(x, (int, float)):
        return math.isfinite(x)
    return False


def _clamp(val: float, lo: float, hi: float) -> float:
    if not _is_finite_num(val):
        return float(lo)
    if val <= lo:
        return float(lo)
    if val >= hi:
        return float(hi)
    return float(val)


def _norm_text(text) -> str:
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFKD", text).lower()
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _norm_slug(value: str) -> str:
    s = value.strip().lower()
    s = re.sub(r"[\s\-]+", "_", s)
    return s


def _validate_submode(submode: str | None) -> str | None:
    if submode is None:
        return None
    if not isinstance(submode, str):
        raise ValueError(
            f"Invalid product_demo submode {submode!r}: expected one of {PRODUCT_DEMO_SUBMODES}."
        )
    s = _norm_slug(submode)
    if not s:
        return None
    if s not in PRODUCT_DEMO_SUBMODES:
        raise ValueError(
            f"Unknown product_demo submode {submode!r}: expected one of {PRODUCT_DEMO_SUBMODES}."
        )
    return s


def validate_archetype(value: str | None) -> str:
    """Validate and normalize --content-type / archetype values for v1.

    Returns one of SUPPORTED_ARCHETYPES: ("auto", "ugc", "talking_head", "product_demo", "viral_clip").
    Explicitly rejects deferred v2 archetypes ("skit", "skit_pov", "visual_montage") and unknown values.
    """
    if value is None:
        return "auto"
    if not isinstance(value, str):
        raise ValueError(
            f"Unsupported --content-type {value!r}: v1 supports {SUPPORTED_ARCHETYPES}; "
            f"{DEFERRED_ARCHETYPES} are deferred to v2."
        )
    slug = _norm_slug(value)
    if not slug:
        return "auto"
    if slug in _DEFERRED_ARCHETYPE_ALIASES:
        raise ValueError(
            f"Archetype {slug!r} is deferred to v2. "
            f"v1 strictly targets {SUPPORTED_ARCHETYPES} (deferring {DEFERRED_ARCHETYPES} / 'skit_pov' to v2)."
        )
    if slug not in SUPPORTED_ARCHETYPES:
        raise ValueError(
            f"Unknown --content-type {value!r}: v1 targets {SUPPORTED_ARCHETYPES} "
            f"(while {DEFERRED_ARCHETYPES} are deferred to v2)."
        )
    return slug


def _phrase_present(norm: str, phrase: str) -> bool:
    if not norm or not phrase or phrase not in norm:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
    return re.search(pattern, norm) is not None


def _score_phrase_table(norm: str, table: dict[str, tuple[tuple[str, float], ...]]) -> tuple[dict[str, float], dict[str, list[str]]]:
    scores: dict[str, float] = {}
    hits: dict[str, list[str]] = {}
    for key, pairs in table.items():
        total = 0.0
        matched: list[str] = []
        for phrase, weight in pairs:
            if _phrase_present(norm, phrase):
                total += weight
                matched.append(phrase)
        scores[key] = round(total, 4)
        hits[key] = matched
    return scores, hits


def _best_product_demo_submode(norm: str) -> tuple[str, list[str]]:
    scores, hits = _score_phrase_table(norm, _SUBMODE_KEYWORDS)
    best_mode = None
    best_score = 0.0
    for mode in PRODUCT_DEMO_SUBMODES:
        sc = scores.get(mode, 0.0)
        if sc > best_score:
            best_score = sc
            best_mode = mode
    if best_mode is not None and best_score > 0.0:
        return best_mode, hits[best_mode]
    if any(_phrase_present(norm, tok) for tok in ("cursor", "claude", "zapier", "n8n", "ai", "script", "cli", "bot")):
        return "workflow_automation", []
    return "tactical_use_case", []


def infer_demo_submode(text: str) -> str:
    """Infer the best concrete product_demo use-case submode from query or item text."""
    return _best_product_demo_submode(_norm_text(text))[0]


def archetype_creator_replicability_weight(
    archetype: str,
    demo_submode: str | None = None,
) -> float:
    """Return everyday-creator replicability priority weight for a concrete v1 archetype.

    - ugc: 1.00 (highest everyday-creator replicability)
    - talking_head: 1.00 (highest everyday-creator replicability)
    - product_demo: 0.95 with a concrete use-case submode, else 0.88
    - viral_clip: 0.78 (useful when genuine multi-speaker conversational clip, down-weighted
      so generic clips never crowd out original single-creator formats in auto mode)
    """
    arch = validate_archetype(archetype)
    if arch == "auto":
        raise ValueError(
            "archetype_creator_replicability_weight() requires a concrete archetype in "
            f"{SUPPORTED_ARCHETYPES_ORDERED}; resolve 'auto' first."
        )
    if arch == "product_demo":
        checked_submode = _validate_submode(demo_submode)
        return 0.95 if checked_submode in PRODUCT_DEMO_SUBMODES else 0.88
    return float(_REPLICABILITY_WEIGHTS[arch])


_EXTENDED_ALLOWED_VISUALS = {
    "ugc": frozenset({"demonstration or workout", "split screen or comparison"}),
    "product_demo": frozenset({"split screen or comparison"}),
    "talking_head": frozenset(),
    "viral_clip": frozenset(),
}


def _has_creator_substance(norm_txt: str) -> bool:
    return bool(
        _SUBSTANCE_MARKERS_RE.search(norm_txt)
        or _UGC_POSITIVE_RE.search(norm_txt)
        or _TALKING_HEAD_POSITIVE_RE.search(norm_txt)
        or _EDITING_DEMO_RE.search(norm_txt)
        or _PRODUCT_DEMO_CONTEXT_RE.search(norm_txt)
        or _VIRAL_CLIP_CONVERSATION_RE.search(norm_txt)
    )


def detect_excluded_format(
    visual: str | None,
    text: str,
    duration_s: float | None = None,
    author: str | None = None,
    desc_meta: dict | None = None,
) -> tuple[bool, str]:
    """Detect non-target formats excluded from v1 everyday-creator discovery.

    Returns `(True, reason)` where `reason` is one of:
    - `"skit"`: comedy skit, pov skit, acting characters, parody sketch, lip-sync gag
    - `"visual_montage"`: silent aesthetic b-roll montage, drone/travel reel, phonk/velocity/cinematic edit, animation
    - `"clipping_repost_slop"`: 3rd-party celebrity/movie/tv/talent-show/streamer/gaming/tragedy clipping & repost channels
    - `"generic_viral_junk"`: random fail/stunt/CCTV/dashcam/animal/meme/reaction/gadget-ad spam clip
    Otherwise returns `(False, "")`.
    """
    _ = duration_s  # accepted for signature compatibility and future duration-aware heuristics
    eff_visual = visual
    if eff_visual is None and isinstance(desc_meta, dict) and isinstance(desc_meta.get("visual"), str):
        eff_visual = desc_meta.get("visual")
    norm_vis = _norm_visual(eff_visual)
    norm_txt = _norm_text(text)
    norm_auth = _norm_text(author or "")

    # 0. VLM desc_meta originality & movie/TV clip hard exclusions
    if isinstance(desc_meta, dict):
        if desc_meta.get("is_original_creator") is False:
            return True, "clipping_repost_slop"
        if desc_meta.get("hook_visual_type") == "repost_clip" and desc_meta.get("is_original_creator") is not True:
            return True, "clipping_repost_slop"
    if norm_vis == "movie or tv clip":
        return True, "clipping_repost_slop"

    # 1. Skits (comedy skit, pov skit, acting characters, parody sketch, lip-sync gag)
    if norm_vis == "skit with actors":
        return True, "skit"
    if _EXCLUDED_SKIT_HARD_RE.search(norm_txt):
        return True, "skit"
    if _EXCLUDED_SKIT_SOFT_RE.search(norm_txt) and not _SUBSTANCE_MARKERS_RE.search(norm_txt):
        return True, "skit"

    # 2. Visual montages & animations (VLM-verified or caption-detected)
    if norm_vis == "animation":
        return True, "visual_montage"
    if norm_vis == "edit or montage" and not _PRODUCT_DEMO_CONTEXT_RE.search(norm_txt):
        return True, "visual_montage"
    if _VIRAL_CLIP_SILENT_BROLL_RE.search(norm_txt):
        return True, "visual_montage"

    # 3. 3rd-party celebrity / movie / talent-show / streamer / gaming / tragedy clipping slop
    if norm_auth and _EXCLUDED_SLOP_AUTHOR_RE.search(norm_auth):
        return True, "clipping_repost_slop"
    if _EXCLUDED_CLIPPING_SLOP_RE.search(norm_txt):
        return True, "clipping_repost_slop"

    # 4. Single-product dropshipping/gadget ad spam (e.g. SHUBOLE)
    if _SINGLE_PRODUCT_GADGET_AD_RE.search(norm_txt):
        if "shubole" in norm_txt or not _has_creator_substance(norm_txt):
            return True, "generic_viral_junk"

    # 5. Generic viral junk (fails, stunts, CCTV, dashcam, animals, memes, reaction reposts, sports highlights)
    #    Exclude unless it is clearly a genuine conversational/podcast clip analyzing the topic.
    if _EXCLUDED_GENERIC_VIRAL_JUNK_RE.search(norm_txt):
        is_native_conv = norm_vis in _NATIVE_VIRAL_CLIP_VISUALS
        has_conv_markers = bool(_VIRAL_CLIP_CONVERSATION_RE.search(norm_txt))
        if not (is_native_conv and has_conv_markers):
            return True, "generic_viral_junk"

    # 6. Generic meme/reaction reposts (#viral #trending #meme #funny) with zero product/workflow substance
    meme_hits = _GENERIC_MEME_REACTION_CUE_RE.findall(norm_txt)
    if meme_hits and not _has_creator_substance(norm_txt):
        has_viral_spam_tag = bool(_GENERIC_VIRAL_SPAM_TAG_RE.search(norm_txt))
        explicit_repost = any(
            p in norm_txt for p in ("meme repost", "reaction repost", "reaction clip")
        )
        if has_viral_spam_tag or len(set(h.lower() for h in meme_hits)) >= 2 or explicit_repost:
            return True, "generic_viral_junk"

    return False, ""


def passes_viral_clip_gate(
    visual: str | None,
    text: str,
    duration_s: float | None = None,
    desc_meta: dict | None = None,
) -> tuple[bool, str]:
    """Tightened gate for `viral_clip`.

    Generic #viral/#fyp/#trending/#viralclip tags ALONE never pass unless genuine
    spoken/conversational clip markers (podcast, interview, episode, ep., host, guest,
    panel, stream, conversation, multi-speaker dialogue) or native clip visuals are present,
    and excluded formats / silent B-roll / solo product ads are rejected.
    """
    spec = _ARCHETYPE_SPECS["viral_clip"]
    eff_visual = visual
    if eff_visual is None and isinstance(desc_meta, dict) and isinstance(desc_meta.get("visual"), str):
        eff_visual = desc_meta.get("visual")
    norm_vis = _norm_visual(eff_visual)
    norm_txt = _norm_text(text)

    if norm_vis is not None and norm_vis not in spec["allowed_visuals"]:
        return False, f"visual '{norm_vis}' not in {spec['allowed_visuals']}"

    if duration_s is not None:
        dur_ok, _, dur_reason = _duration_eval(duration_s, spec)
        if not dur_ok:
            return False, dur_reason

    is_excl, excl_reason = detect_excluded_format(visual, text, duration_s, desc_meta=desc_meta)
    if is_excl:
        if excl_reason == "visual_montage":
            return False, "rejected: viral_clip forbids silent B-roll / aesthetic montages"
        if excl_reason == "skit":
            return False, "rejected: viral_clip forbids comedy skits / acting sketches"
        if excl_reason == "clipping_repost_slop":
            return False, "rejected: viral_clip forbids 3rd-party movie/TV/celebrity clipping & repost slop"
        if excl_reason == "generic_viral_junk":
            return False, "rejected: viral_clip forbids generic viral fail/stunt/dashcam/meme junk"

    is_native_clip_vis = norm_vis in _NATIVE_VIRAL_CLIP_VISUALS
    has_conv_text = bool(_VIRAL_CLIP_CONVERSATION_RE.search(norm_txt))

    if _VIRAL_CLIP_SOLO_AD_RE.search(norm_txt) and not (is_native_clip_vis and has_conv_text):
        return False, "rejected: viral_clip forbids solo product ads / UGC commercials"

    if not is_native_clip_vis and not has_conv_text:
        if _GENERIC_VIRAL_TAG_RE.search(norm_txt):
            return (
                False,
                "rejected: generic #viral/#fyp/#trending/#viralclip tags alone require spoken "
                "podcast/interview/panel/stream conversation markers (never a generic catch-all)",
            )
        return (
            False,
            "rejected: viral_clip requires repurposed podcast/interview/stream/debate evidence "
            "(never a generic catch-all)",
        )

    return True, "confirmed repurposed conversational/multi-speaker clip"


def classify_query_archetype(niche: str, requested: str = "auto") -> dict:
    """Deterministic pre-discovery router mapping niche/query text to a concrete v1 archetype."""
    req = validate_archetype(requested)
    norm = _norm_text(niche)

    deferred_scores, deferred_hits = _score_phrase_table(norm, _DEFERRED_KEYWORDS)
    deferred_match = None
    best_def_score = 0.0
    for d_key in ("skit_pov", "visual_montage"):
        if deferred_scores[d_key] > best_def_score:
            best_def_score = deferred_scores[d_key]
            deferred_match = d_key
    if best_def_score < 2.8:
        deferred_match = None

    scores, hits = _score_phrase_table(norm, _QUERY_KEYWORDS)

    if req != "auto":
        submode = _best_product_demo_submode(norm)[0] if req == "product_demo" else None
        why = f"Explicitly requested '{req}'"
        if submode:
            why += f" (submode='{submode}')"
        if deferred_match:
            why += f"; note: query contained deferred v2 '{deferred_match}' cues"
        return {
            "archetype": req,
            "submode": submode,
            "confidence": 1.0,
            "why": why + ".",
            "deferred_match": deferred_match,
        }

    # Everyday-creator priority tie-breaking order across concrete archetypes
    tie_order = SUPPORTED_ARCHETYPES_ORDERED
    ranked = sorted(
        CONCRETE_ARCHETYPES,
        key=lambda k: (-scores[k], tie_order.index(k)),
    )
    top_arch = ranked[0]
    top_score = scores[top_arch]
    runner_up_score = scores[ranked[1]]

    # Handle deferred v2 archetype cues gracefully when they dominate or tie
    if deferred_match is not None and best_def_score >= top_score:
        if deferred_match == "skit_pov":
            routed = "ugc" if scores["ugc"] > scores["talking_head"] and scores["ugc"] > 0 else "talking_head"
        else:
            # visual_montage -> product_demo for software/UI/editing, else ugc for consumer/food/fitness/routine, else talking_head
            if scores["product_demo"] > 0 and scores["product_demo"] >= scores["ugc"]:
                routed = "product_demo"
            elif any(_phrase_present(norm, w) for w in ("meal", "recipe", "cooking", "workout", "fitness", "gym", "kitchen", "skin", "coffee", "routine", "aesthetic")):
                routed = "ugc"
            elif scores["ugc"] > 0:
                routed = "ugc"
            else:
                routed = "talking_head"
        submode = _best_product_demo_submode(norm)[0] if routed == "product_demo" else None
        conf = round(_clamp(0.56 + min(0.12, top_score * 0.02), 0.50, 0.72), 2)
        d_terms = ", ".join(deferred_hits[deferred_match][:3])
        return {
            "archetype": routed,
            "submode": submode,
            "confidence": conf,
            "why": (
                f"Query matched deferred v2 archetype '{deferred_match}' ({d_terms}); "
                f"gracefully routed to closest supported v1 archetype '{routed}'."
            ),
            "deferred_match": deferred_match,
        }

    if top_score <= 0.0:
        conf = 0.55 if norm else 0.50
        why = (
            "Defaulted to 'talking_head' (single-speaker authority/educational breakdown) "
            "because no specialized UGC, product_demo, or viral_clip keywords were present."
        )
        if deferred_match:
            why += f" Noted deferred v2 '{deferred_match}' signal."
        return {
            "archetype": "talking_head",
            "submode": None,
            "confidence": conf,
            "why": why,
            "deferred_match": deferred_match,
        }

    margin = max(0.0, top_score - runner_up_score)
    raw_conf = 0.62 + min(0.22, top_score * 0.04) + min(0.12, margin * 0.03)
    if deferred_match is not None:
        raw_conf = min(raw_conf, 0.78)
    conf = round(_clamp(raw_conf, 0.60, 0.96), 2)

    submode = None
    matched_terms = ", ".join(hits[top_arch][:4])
    if top_arch == "product_demo":
        submode, sub_hits = _best_product_demo_submode(norm)
        sub_note = f" via '{ ', '.join(sub_hits[:3]) }'" if sub_hits else ""
        why = f"Matched 'product_demo' ({matched_terms}) with use-case submode '{submode}'{sub_note}."
    else:
        why = f"Matched '{top_arch}' from query signals ({matched_terms})."
    if deferred_match is not None:
        why += f" Also noted deferred v2 '{deferred_match}' phrasing (routed to v1 '{top_arch}')."

    return {
        "archetype": top_arch,
        "submode": submode,
        "confidence": conf,
        "why": why,
        "deferred_match": deferred_match,
    }


def _norm_visual(visual: str | None) -> str | None:
    if visual is None:
        return None
    if not isinstance(visual, str):
        return "other"
    s = _norm_text(visual)
    return s if s else None


def _duration_eval(duration_s: float | None, spec: dict) -> tuple[bool, float, str]:
    lo = float(spec["min_duration_s"])
    hi = float(spec["max_duration_s"])
    sweet_lo, sweet_hi = float(spec["sweet_spot_s"][0]), float(spec["sweet_spot_s"][1])

    if duration_s is None:
        return True, 0.72, "duration unverified (None)"
    if not _is_finite_num(duration_s) or duration_s <= 0:
        return False, 0.0, f"invalid duration ({duration_s!r})"

    d = float(duration_s)
    if d < lo:
        gap = lo - d
        score = _clamp(0.35 * max(0.0, 1.0 - gap / max(lo, 1.0)), 0.0, 0.35)
        return False, score, f"duration {d:.1f}s < min {int(lo)}s"
    if d > hi:
        gap = d - hi
        score = _clamp(0.35 * max(0.0, 1.0 - gap / max(hi - lo, 15.0)), 0.0, 0.35)
        return False, score, f"duration {d:.1f}s > max {int(hi)}s"
    if sweet_lo <= d <= sweet_hi:
        return True, 1.0, f"duration {d:.1f}s in sweet spot {int(sweet_lo)}-{int(sweet_hi)}s"
    if d < sweet_lo:
        denom = max(sweet_lo - lo, 1.0)
        score = 0.75 + 0.25 * ((d - lo) / denom)
        return True, _clamp(score, 0.75, 1.0), f"duration {d:.1f}s within gate {int(lo)}-{int(hi)}s"
    denom = max(hi - sweet_hi, 1.0)
    score = 0.75 + 0.25 * ((hi - d) / denom)
    return True, _clamp(score, 0.75, 1.0), f"duration {d:.1f}s within gate {int(lo)}-{int(hi)}s"


def archetype_fit_score(
    item_visual: str | None,
    item_text: str,
    duration_s: float | None,
    target_archetype: str,
    submode: str | None = None,
    desc_meta: dict | None = None,
) -> dict:
    """Evaluate how well a candidate short video fits a concrete target archetype."""
    arch = validate_archetype(target_archetype)
    checked_submode = _validate_submode(submode)
    eff_visual = item_visual
    if eff_visual is None and isinstance(desc_meta, dict) and isinstance(desc_meta.get("visual"), str):
        eff_visual = desc_meta.get("visual")
    if arch == "auto":
        inferred = classify_item_archetype(eff_visual, item_text, duration_s, desc_meta=desc_meta)
        arch = inferred["archetype"]
        if checked_submode is None:
            checked_submode = inferred["submode"]

    spec = _ARCHETYPE_SPECS[arch]
    norm_vis = _norm_visual(eff_visual)
    norm_txt = _norm_text(item_text)
    allowed = spec["allowed_visuals"]
    ext_allowed = _EXTENDED_ALLOWED_VISUALS.get(arch, frozenset())

    duration_ok, dur_score, dur_reason = _duration_eval(duration_s, spec)

    if norm_vis is None:
        visual_ok = True
        vis_score = 0.65
        vis_reason = "visual unverified (None)"
    elif norm_vis in allowed:
        visual_ok = True
        vis_score = 1.0 if norm_vis == allowed[0] else 0.88
        vis_reason = f"visual '{norm_vis}' allowed"
    elif norm_vis in ext_allowed:
        visual_ok = True
        vis_score = 0.92
        vis_reason = f"visual '{norm_vis}' allowed (granular visual match)"
    else:
        visual_ok = False
        vis_score = 0.0
        vis_reason = f"visual '{norm_vis}' not in {allowed}"

    q_scores, _ = _score_phrase_table(norm_txt, _QUERY_KEYWORDS)
    own_kw = q_scores[arch]
    reasons = [vis_reason, dur_reason]
    semantic_ok = True
    sem_score = 0.68 + min(0.32, own_kw * 0.07)

    is_excl, excl_reason = detect_excluded_format(eff_visual, item_text, duration_s, desc_meta=desc_meta)
    meta_speaker = desc_meta.get("speaker_on_camera") if isinstance(desc_meta, dict) else None
    meta_screen_ui = desc_meta.get("has_screen_ui") if isinstance(desc_meta, dict) else None

    # Archetype-specific structural & semantic guardrails
    if arch == "viral_clip":
        gate_ok, gate_why = passes_viral_clip_gate(eff_visual, item_text, duration_s=None, desc_meta=desc_meta)
        if not gate_ok:
            if norm_vis is not None and norm_vis not in allowed:
                # visual mismatch already recorded in vis_reason
                pass
            else:
                semantic_ok = False
                if "silent B-roll" in gate_why or "skits" in gate_why:
                    sem_score = 0.0
                elif "product ads" in gate_why or "junk" in gate_why or "clipping" in gate_why:
                    sem_score = 0.05
                else:
                    sem_score = 0.15
                reasons.append(gate_why)
        else:
            is_native_clip_vis = norm_vis in _NATIVE_VIRAL_CLIP_VISUALS
            has_conv_text = bool(_VIRAL_CLIP_CONVERSATION_RE.search(norm_txt))
            if is_native_clip_vis and has_conv_text:
                sem_score = min(1.0, sem_score + 0.14)
                reasons.append(gate_why)

    elif arch == "product_demo":
        has_demo_ctx = bool(_PRODUCT_DEMO_CONTEXT_RE.search(norm_txt)) or own_kw > 0.0 or meta_screen_ui is True
        has_dry_spec = any(p in norm_txt for p in _DRY_SPEC_PHRASES)
        if is_excl:
            semantic_ok = False
            sem_score = 0.10
            reasons.append(f"rejected: excluded non-target format '{excl_reason}' for product_demo")
        elif norm_vis == "edit or montage" and not has_demo_ctx:
            semantic_ok = False
            sem_score = 0.12
            reasons.append("rejected: montage lacks product/UI/workflow context for product_demo")
        elif norm_vis == "split screen or comparison" and not has_demo_ctx and (
            q_scores["ugc"] >= 1.5 or _UGC_POSITIVE_RE.search(norm_txt)
        ):
            semantic_ok = False
            sem_score = 0.18
            reasons.append("rejected: split screen comparison is lifestyle/workout UGC rather than product_demo")
        elif norm_vis in ("talking head", None) and not has_demo_ctx and (
            q_scores["ugc"] >= 2.5 or q_scores["viral_clip"] >= 3.0 or _VIRAL_CLIP_SILENT_BROLL_RE.search(norm_txt)
        ):
            semantic_ok = False
            sem_score = 0.20
            reasons.append("rejected: lacks product/workflow demo signal")
        elif has_dry_spec and own_kw < 3.0:
            sem_score = max(0.30, sem_score - 0.28)
            reasons.append("penalized dry feature-spec phrasing (use-case focus required)")

        if checked_submode is not None:
            sub_scores, _ = _score_phrase_table(norm_txt, _SUBMODE_KEYWORDS)
            target_sub_sc = sub_scores.get(checked_submode, 0.0)
            max_other = max((v for k, v in sub_scores.items() if k != checked_submode), default=0.0)
            if target_sub_sc > 0.0:
                sem_score = min(1.0, sem_score + min(0.12, target_sub_sc * 0.03))
                reasons.append(f"aligned with submode '{checked_submode}'")
            elif max_other >= 3.5:
                sem_score = max(0.35, sem_score - 0.10)
                reasons.append(f"weak lexical signal for submode '{checked_submode}'")

    elif arch == "ugc":
        if is_excl and (excl_reason != "visual_montage" or own_kw == 0.0):
            semantic_ok = False
            sem_score = 0.14
            reasons.append(f"rejected: excluded non-target format '{excl_reason}' for ugc")
        elif _VIRAL_CLIP_SILENT_BROLL_RE.search(norm_txt) and own_kw == 0.0:
            semantic_ok = False
            sem_score = 0.18
            reasons.append("rejected: silent B-roll without creator UGC / review context")
        elif norm_vis == "screen recording or app demo" and own_kw == 0.0 and q_scores["product_demo"] >= 3.5:
            sem_score = max(0.52, sem_score - 0.14)
            reasons.append("screen demo leans technical rather than creator UGC")

    elif arch == "talking_head":
        if is_excl:
            semantic_ok = False
            sem_score = 0.12
            reasons.append(f"rejected: excluded non-target format '{excl_reason}' lacks single-speaker talking_head thesis")
        elif meta_speaker is False:
            semantic_ok = False
            sem_score = 0.0
            reasons.append("rejected: VLM speaker_on_camera is False for talking_head")
        elif _VIRAL_CLIP_SILENT_BROLL_RE.search(norm_txt):
            semantic_ok = False
            sem_score = 0.12
            reasons.append("rejected: silent B-roll lacks single-speaker talking_head thesis")

    matches = bool(visual_ok and duration_ok and semantic_ok)
    if matches:
        raw_fit = 0.42 * vis_score + 0.28 * dur_score + 0.30 * sem_score
        fit_score = round(_clamp(raw_fit, 0.50, 1.0), 4)
    else:
        raw_fit = 0.22 * vis_score + 0.14 * dur_score + 0.18 * sem_score
        if not visual_ok or not semantic_ok:
            raw_fit = min(raw_fit, 0.38)
        else:
            raw_fit = min(raw_fit, 0.45)
        fit_score = round(_clamp(raw_fit, 0.0, 0.49), 4)

    return {
        "matches": matches,
        "fit_score": fit_score,
        "duration_ok": duration_ok,
        "visual_ok": visual_ok,
        "why": "; ".join(reasons),
    }


def classify_item_archetype(
    visual: str | None,
    text: str = "",
    duration_s: float | None = None,
    author: str | None = None,
    desc_meta: dict | None = None,
) -> dict:
    """Post-describe item classifier mapping describe.VISUALS + caption/transcript + duration.

    Includes explicit verification checks (`verified`, `verification_reason`, `excluded`,
    `excluded_reason`) and optional VLM `desc_meta` (`is_original_creator`,
    `speaker_on_camera`, `has_screen_ui`, `hook_visual_type`) so excluded clipping/edit/
    animation/movie slop and non-camera videos are never rubber-stamped as verified
    `talking_head` references.
    """
    eff_visual = visual
    if eff_visual is None and isinstance(desc_meta, dict) and isinstance(desc_meta.get("visual"), str):
        eff_visual = desc_meta.get("visual")

    norm_vis = _norm_visual(eff_visual)
    norm_txt = _norm_text(text)
    meta_is_orig = desc_meta.get("is_original_creator") if isinstance(desc_meta, dict) else None
    meta_speaker = desc_meta.get("speaker_on_camera") if isinstance(desc_meta, dict) else None
    meta_screen_ui = desc_meta.get("has_screen_ui") if isinstance(desc_meta, dict) else None

    is_excl, excl_reason = detect_excluded_format(
        eff_visual, text, duration_s, author=author, desc_meta=desc_meta
    )
    q_scores, _ = _score_phrase_table(norm_txt, _QUERY_KEYWORDS)

    fits = {
        arch: archetype_fit_score(eff_visual, text, duration_s, arch, desc_meta=desc_meta)
        for arch in CONCRETE_ARCHETYPES
    }
    compatible = [
        arch
        for arch in sorted(
            CONCRETE_ARCHETYPES,
            key=lambda a: (-fits[a]["fit_score"], SUPPORTED_ARCHETYPES_ORDERED.index(a)),
        )
        if fits[arch]["matches"]
    ]
    if is_excl and (meta_is_orig is False or norm_vis == "movie or tv clip"):
        compatible = []

    vc_gate_ok, _ = passes_viral_clip_gate(eff_visual, text, duration_s=None, desc_meta=desc_meta)

    has_edit_demo = bool(_EDITING_DEMO_RE.search(norm_txt))
    has_pd_pos = bool(_PRODUCT_DEMO_CONTEXT_RE.search(norm_txt) or q_scores["product_demo"] >= 2.0 or has_edit_demo)
    has_ugc_pos = bool(_UGC_POSITIVE_RE.search(norm_txt) or q_scores["ugc"] >= 2.0)
    has_th_pos = bool(_TALKING_HEAD_POSITIVE_RE.search(norm_txt) or q_scores["talking_head"] >= 2.0)
    has_vc_pos = bool(vc_gate_ok and (_VIRAL_CLIP_CONVERSATION_RE.search(norm_txt) or norm_vis in _NATIVE_VIRAL_CLIP_VISUALS))

    # Visual-first deterministic primary selection backed by positive text signals
    primary: str | None = None
    verified = False
    v_reason = "no positive visual or text format evidence"

    if is_excl:
        verified = False
        v_reason = f"excluded format: {excl_reason}"
    elif norm_vis in _NATIVE_VIRAL_CLIP_VISUALS:
        if fits["viral_clip"]["matches"] or vc_gate_ok:
            primary = "viral_clip"
            verified = True
            v_reason = f"VLM visual '{norm_vis}' confirmed conversational clip"
    elif norm_vis == "screen recording or app demo":
        if q_scores["ugc"] > q_scores["product_demo"] + 1.5 and fits["ugc"]["matches"]:
            primary = "ugc"
            verified = True
            v_reason = "VLM screen demo with strong UGC review cues"
        else:
            primary = "product_demo"
            verified = True
            v_reason = "VLM visual 'screen recording or app demo'"
    elif norm_vis == "demonstration or workout":
        primary = "ugc"
        verified = True
        v_reason = "VLM visual 'demonstration or workout'"
    elif norm_vis == "split screen or comparison":
        if meta_screen_ui is True or has_edit_demo or (
            has_pd_pos
            and q_scores["product_demo"] >= q_scores["ugc"]
            and not (_UGC_POSITIVE_RE.search(norm_txt) and q_scores["product_demo"] < 2.0)
        ):
            primary = "product_demo"
            verified = True
            v_reason = "VLM visual 'split screen or comparison' with product/UI demo cues"
        else:
            primary = "ugc"
            verified = True
            v_reason = "VLM visual 'split screen or comparison'"
    elif norm_vis == "edit or montage":
        if has_pd_pos or meta_screen_ui is True:
            primary = "product_demo"
            verified = True
            v_reason = "VLM montage backed by explicit software/workflow demo cues"
        else:
            verified = False
            v_reason = "VLM visual 'edit or montage' without product demo proof"
    elif norm_vis == "vlog or day in the life":
        if q_scores["talking_head"] > q_scores["ugc"] + 1.0 and meta_speaker is not False:
            primary = "talking_head"
            verified = True
            v_reason = "VLM vlog visual with talking-head thesis cues"
        else:
            primary = "ugc"
            verified = True
            v_reason = "VLM visual 'vlog or day in the life'"
    elif norm_vis == "talking head":
        if meta_speaker is False:
            # VLM explicitly determined no human creator is speaking on camera (>40% frames).
            # NEVER verify as talking_head; only route to screen/UGC if explicitly evidenced.
            if meta_screen_ui is True or has_pd_pos:
                primary = "product_demo"
                verified = True
                v_reason = "VLM has_screen_ui/demo cues (speaker_on_camera=False blocks talking_head)"
            elif has_ugc_pos:
                primary = "ugc"
                verified = True
                v_reason = "creator UGC cues (speaker_on_camera=False blocks talking_head)"
            else:
                primary = "talking_head"
                verified = False
                v_reason = "unverified talking_head: VLM confirmed speaker_on_camera=False"
        elif (
            fits["viral_clip"]["matches"]
            and vc_gate_ok
            and q_scores["viral_clip"] >= max(
                2.4, q_scores["talking_head"], q_scores["ugc"], q_scores["product_demo"]
            )
        ):
            primary = "viral_clip"
            verified = True
            v_reason = "VLM talking head with podcast/interview dialogue cues"
        elif q_scores["product_demo"] > max(q_scores["ugc"], q_scores["talking_head"]) and q_scores["product_demo"] >= 2.4:
            primary = "product_demo"
            verified = True
            v_reason = "VLM talking head delivering product/workflow demo"
        elif q_scores["ugc"] > q_scores["talking_head"] and q_scores["ugc"] >= 2.0:
            primary = "ugc"
            verified = True
            v_reason = "VLM talking head delivering UGC review/routine"
        else:
            primary = "talking_head"
            verified = True
            v_reason = "VLM visual 'talking head' with confirmed speaker on camera"
    elif norm_vis in ("other", "animation", "skit with actors", "text over background video", "photo or slide carousel"):
        # Non-talking-head visual: only verify if strong UGC or product demo cues exist (never talking_head)
        if norm_vis == "other" and (meta_screen_ui is True or has_pd_pos):
            primary = "product_demo"
            verified = True
            v_reason = "creator product/workflow cues on non-montage visual"
        elif norm_vis == "other" and has_ugc_pos:
            primary = "ugc"
            verified = True
            v_reason = "creator UGC routine/review cues"
        else:
            verified = False
            v_reason = f"VLM visual '{norm_vis}' does not verify a target format"
    else:
        # Un-VLM'd item (norm_vis is None): NEVER verify 'talking_head' from caption text alone
        # (stick-figure animations, movie clips, and B-roll overlays often have advice captions).
        # Only explicit product/workflow demos, explicit UGC workouts/reviews, or podcast clips verify from text.
        if has_vc_pos and q_scores["viral_clip"] >= max(2.4, q_scores["product_demo"], q_scores["ugc"]):
            primary = "viral_clip"
            verified = True
            v_reason = "conversational podcast/interview text signals"
        elif has_edit_demo or meta_screen_ui is True or (has_pd_pos and q_scores["product_demo"] >= max(2.0, q_scores["ugc"])):
            primary = "product_demo"
            verified = True
            v_reason = "explicit product/workflow/editing demo signals"
        elif has_ugc_pos:
            primary = "ugc"
            verified = True
            v_reason = "explicit creator UGC/workout/review signals"
        elif has_th_pos:
            primary = "talking_head"
            verified = False
            v_reason = "unverified talking_head: requires VLM frame check to confirm speaker on camera"
        else:
            verified = False
            v_reason = "unverified: no VLM visual check and no positive creator-format cues"

    if primary is None:
        if compatible:
            primary = compatible[0]
        else:
            inferred_arch = classify_query_archetype(text, "auto")["archetype"]
            if inferred_arch == "viral_clip" and not vc_gate_ok:
                inferred_arch = "talking_head"
            primary = inferred_arch

    # Ironclad guard: talking_head can NEVER be verified when speaker_on_camera is False
    if primary == "talking_head" and meta_speaker is False:
        verified = False
        v_reason = "unverified talking_head: VLM confirmed speaker_on_camera=False"

    # Keep primary first in compatible_with whenever primary itself is compatible
    if primary in compatible:
        compatible = [primary] + [a for a in compatible if a != primary]

    submode = _best_product_demo_submode(norm_txt)[0] if primary == "product_demo" else None
    return {
        "archetype": primary,
        "submode": submode,
        "compatible_with": compatible,
        "verified": verified,
        "verification_reason": v_reason,
        "excluded": is_excl,
        "excluded_reason": excl_reason,
    }


def _clean_topic(niche: str, base_keywords: list[str] | None) -> str:
    candidates = []
    if isinstance(niche, str) and niche.strip():
        candidates.append(niche)
    if isinstance(base_keywords, (list, tuple)):
        for kw in base_keywords:
            if isinstance(kw, str) and kw.strip():
                candidates.append(kw)

    for raw in candidates:
        cleaned = re.sub(r"#[A-Za-z0-9_]+", " ", raw)
        cleaned = re.sub(r"@[A-Za-z0-9_.-]+", " ", cleaned)
        cleaned = re.sub(r"[^A-Za-z0-9\s\-+]", " ", cleaned)
        tokens = [
            t.lower().strip("-+")
            for t in cleaned.split()
            if t.strip("-+")
        ]
        meaningful = [t for t in tokens if t not in _STOP_WORDS and len(t) >= 2]
        chosen = meaningful[:4] if meaningful else tokens[:4]
        if chosen:
            return " ".join(chosen)[:40].strip()
    return "creator workflow"


def _clean_query_list(items: list[str], cap: int, forbid_dry_specs: bool = False) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        if not isinstance(raw, str):
            continue
        q = re.sub(r"[#@]", "", raw)
        q = re.sub(r"[^A-Za-z0-9\s'&\-]", " ", q)
        q = re.sub(r"\s+", " ", q).strip()
        if not q:
            continue
        low = q.lower()
        if forbid_dry_specs and any(p in low for p in _DRY_SPEC_PHRASES):
            continue
        words = q.split()
        if len(words) > 8:
            q = " ".join(words[:8])
            words = q.split()
        if len(words) < 2:
            continue
        q = q[:80].strip()
        key = q.lower()
        if key not in seen:
            seen.add(key)
            out.append(q)
            if len(out) >= cap:
                break
    return out


_MAX_HASHTAG_LEN = 20
_MIN_HASHTAG_LEN = 3


def _clean_tag_stem(raw: str) -> str:
    """Extract a crisp 1-2 word alphanumeric stem (<= 16 chars), never a concatenated sentence."""
    if not isinstance(raw, str):
        return ""
    stripped = raw.strip()
    if not stripped:
        return ""
    # Single hashtag/token input without spaces
    if " " not in stripped and "\t" not in stripped:
        single = re.sub(r"[^a-z0-9]", "", stripped.lower())
        return single if _MIN_HASHTAG_LEN <= len(single) <= _MAX_HASHTAG_LEN else ""
    tokens = [
        re.sub(r"[^a-z0-9]", "", tok.lower())
        for tok in re.split(r"[\s\-_/]+", stripped)
    ]
    meaningful = [t for t in tokens if t and t not in _STOP_WORDS and len(t) >= 2]
    if not meaningful:
        meaningful = [t for t in tokens if len(t) >= 2]
    if not meaningful:
        return ""
    if len(meaningful) >= 2:
        pair = meaningful[0] + meaningful[1]
        if _MIN_HASHTAG_LEN <= len(pair) <= 14:
            return pair
    first = meaningful[0]
    return first if _MIN_HASHTAG_LEN <= len(first) <= 16 else ""


def _extract_tag_stems(topic: str, base_hashtags: list[str]) -> list[str]:
    """Collect crisp 1-2 word topic/hashtag stems for community tag generation."""
    stems: list[str] = []

    def _add(cand: str) -> None:
        if _MIN_HASHTAG_LEN <= len(cand) <= _MAX_HASHTAG_LEN and cand not in stems:
            stems.append(cand)

    # Prefer clean user-provided base hashtags first (dropping any 21+ char sentence concatenations)
    for raw_t in base_hashtags:
        if not isinstance(raw_t, str):
            continue
        clean_t = _clean_tag_stem(raw_t)
        if clean_t:
            _add(clean_t)

    # Then clean 1-2 word topic stem and individual meaningful topic words
    topic_stem = _clean_tag_stem(topic)
    if topic_stem:
        _add(topic_stem)
    for tok in re.split(r"[\s\-_/]+", topic or ""):
        clean_tok = re.sub(r"[^a-z0-9]", "", tok.lower())
        if clean_tok and clean_tok not in _STOP_WORDS and _MIN_HASHTAG_LEN <= len(clean_tok) <= 14:
            _add(clean_tok)

    return stems


def _compound_tag(stem: str, affix: str, *, prefix: bool = False) -> str | None:
    """Safely join a crisp stem + community affix only if result is strictly 3..20 chars."""
    if not stem or not affix:
        return None
    if len(stem) > 14 or affix in stem or stem in affix:
        return None
    combined = f"{affix}{stem}" if prefix else f"{stem}{affix}"
    if _MIN_HASHTAG_LEN <= len(combined) <= _MAX_HASHTAG_LEN:
        return combined
    return None


def _clean_tag_list(items: list[str], cap: int) -> list[str]:
    """Filter tags to strictly lowercase [a-z0-9], 3..20 chars, deduped, bounded by cap."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        if not isinstance(raw, str):
            continue
        tag = re.sub(r"[^a-z0-9]", "", raw.lower())
        if _MIN_HASHTAG_LEN <= len(tag) <= _MAX_HASHTAG_LEN and tag not in seen:
            seen.add(tag)
            out.append(tag)
            if len(out) >= cap:
                break
    return out


def build_archetype_queries(
    niche: str,
    base_keywords: list[str],
    base_hashtags: list[str],
    archetype: str,
    submode: str | None = None,
) -> dict:
    """Synthesize deduped, clean, bounded discovery queries & crisp 3..20-char community hashtags."""
    arch = validate_archetype(archetype)
    checked_submode = _validate_submode(submode)
    if arch == "auto":
        cls = classify_query_archetype(niche, "auto")
        arch = cls["archetype"]
        if checked_submode is None:
            checked_submode = cls["submode"]
    elif arch == "product_demo" and checked_submode is None:
        checked_submode = _best_product_demo_submode(_norm_text(niche))[0]

    kws = list(base_keywords) if isinstance(base_keywords, (list, tuple)) else []
    tags_in = list(base_hashtags) if isinstance(base_hashtags, (list, tuple)) else []

    topic = _clean_topic(niche, kws)
    tag_stems = _extract_tag_stems(topic, tags_in)
    clean_input_tags = _clean_tag_list(tags_in, cap=8)

    yt_raw: list[str] = []
    tt_raw: list[str] = []
    ig_raw: list[str] = []
    seed_raw: list[str] = []

    primary_stem = tag_stems[0] if tag_stems else ""

    if arch == "ugc":
        yt_raw.extend([
            f"honest review {topic}",
            f"switched from {topic}",
            f"how i fixed {topic}",
            f"day in my life {topic}",
            f"{topic} routine",
            f"is {topic} worth it",
        ])
        for kw in kws[:3]:
            if isinstance(kw, str) and kw.strip():
                yt_raw.append(f"honest review {kw.strip()}")
                yt_raw.append(kw.strip())
        for cand in (
            _compound_tag(primary_stem, "review"),
            _compound_tag(primary_stem, "routine"),
        ):
            if cand:
                tt_raw.append(cand)
                ig_raw.append(cand)
        tt_raw.extend(["ugc", "honestreview", "ugccreator", "tiktokmademebuyit", *clean_input_tags, *tag_stems[:2]])
        ig_raw.extend(["ugc", "honestreview", "ugccreator", "productreview", *clean_input_tags, *tag_stems[:2]])
        seed_raw.extend([
            f"{topic} honest review",
            f"{topic} ugc creator",
            f"{topic} testimonial",
            f"{topic} tiktok shop",
        ])

    elif arch == "talking_head":
        yt_raw.extend([
            f"{topic} mistakes",
            f"stop doing {topic}",
            f"{topic} framework",
            f"truth about {topic}",
            f"how to {topic} step by step",
        ])
        for kw in kws[:3]:
            if isinstance(kw, str) and kw.strip():
                yt_raw.append(f"{kw.strip()} mistakes")
                yt_raw.append(kw.strip())
        for cand in (
            _compound_tag(primary_stem, "tips"),
            _compound_tag(primary_stem, "mistakes"),
        ):
            if cand:
                tt_raw.append(cand)
                ig_raw.append(cand)
        tt_raw.extend(["talkinghead", "founderstory", "creatoradvice", "businesstips", *clean_input_tags, *tag_stems[:2]])
        ig_raw.extend(["talkinghead", "founderstory", "strategy", "b2bsaas", *clean_input_tags, *tag_stems[:2]])
        seed_raw.extend([
            f"{topic} tips",
            f"{topic} mistakes",
            f"{topic} framework",
            f"{topic} breakdown",
        ])

    elif arch == "product_demo":
        active_sub = checked_submode or "tactical_use_case"
        sub_spec = _SUBMODE_SPECS[active_sub]
        for tmpl in sub_spec["query_templates"]:
            yt_raw.append(tmpl.format(topic=topic))
        for kw in kws[:3]:
            if isinstance(kw, str) and kw.strip():
                kw_clean = kw.strip()
                if not any(p in kw_clean.lower() for p in _DRY_SPEC_PHRASES):
                    yt_raw.append(f"{kw_clean} use case")
                    yt_raw.append(f"how i use {kw_clean}")
        # Real community anchors + clean input tags + crisp topic stems (never 28+ char concatenations)
        sub_comm = list(sub_spec.get("community_tags", ("productdemo", "usecase", "workflow", "techdemo")))
        tt_raw.extend([*sub_comm[:4], "productdemo", "usecase", "workflow", "techdemo", *clean_input_tags])
        ig_raw.extend([*sub_comm[:4], "productdemo", "usecase", "workflow", "techdemo", *clean_input_tags])
        for st in tag_stems[:2]:
            tt_raw.append(st)
            ig_raw.append(st)
            for sfx in ("workflow", "demo"):
                cand = _compound_tag(st, sfx)
                if cand:
                    tt_raw.append(cand)
                    ig_raw.append(cand)
        seed_raw.extend([
            f"{topic} use case",
            f"real workflow {topic}",
            f"how i use {topic}",
            f"{topic} before and after",
            f"building {topic} in public" if active_sub == "founder_build_in_public" else f"automate {topic}",
            f"problem {topic} solves",
        ])

    elif arch == "viral_clip":
        yt_raw.extend([
            f"{topic} podcast clip",
            f"{topic} interview",
            f"{topic} hot take",
            f"{topic} debate",
            f"{topic} podcast highlights",
        ])
        for kw in kws[:3]:
            if isinstance(kw, str) and kw.strip():
                yt_raw.append(f"{kw.strip()} podcast clip")
                yt_raw.append(f"{kw.strip()} interview")
        for cand in (
            _compound_tag(primary_stem, "podcast"),
            _compound_tag(primary_stem, "clips"),
        ):
            if cand:
                tt_raw.append(cand)
                ig_raw.append(cand)
        tt_raw.extend(["podcastclips", "interviewclips", "founderclips", "podcast", *clean_input_tags, *tag_stems[:2]])
        ig_raw.extend(["podcastclips", "interviewclips", "founderclips", "podcast", *clean_input_tags, *tag_stems[:2]])
        seed_raw.extend([
            f"{topic} clips",
            f"{topic} podcast shorts",
            f"{topic} interview clips",
            f"{topic} podcast",
        ])

    forbid_dry = arch == "product_demo"
    return {
        "youtube_queries": _clean_query_list(yt_raw, cap=8, forbid_dry_specs=forbid_dry),
        "tiktok_tags": _clean_tag_list(tt_raw, cap=8),
        "instagram_tags": _clean_tag_list(ig_raw, cap=8),
        "creator_seed_queries": _clean_query_list(seed_raw, cap=6, forbid_dry_specs=forbid_dry),
    }


def get_archetype_spec(archetype: str, submode: str | None = None) -> dict:
    """Return full gate profile, normalized 6D weights (sum == 1.0), VLM directives, and submode detail."""
    arch = validate_archetype(archetype)
    if arch == "auto":
        raise ValueError(
            "get_archetype_spec() requires a concrete archetype in "
            f"{CONCRETE_ARCHETYPES}; resolve 'auto' via classify_query_archetype() first."
        )
    checked_submode = _validate_submode(submode)
    if checked_submode is not None and arch != "product_demo":
        raise ValueError(
            f"submode {checked_submode!r} is only valid for archetype 'product_demo', got {arch!r}."
        )

    base = _ARCHETYPE_SPECS[arch]
    weights = dict(base["weights"])
    platform_weights = dict(base["platform_weights"])
    allowed_visuals = tuple(base["allowed_visuals"])
    sweet_spot_s = tuple(base["sweet_spot_s"])
    directives = base["prompt_directives"]
    discovery_templates = list(base["discovery_templates"])

    submode_detail = None
    if arch == "product_demo":
        if checked_submode is not None:
            s_spec = _SUBMODE_SPECS[checked_submode]
            submode_detail = {
                "submode": s_spec["submode"],
                "label": s_spec["label"],
                "description": s_spec["description"],
                "query_templates": list(s_spec["query_templates"]),
                "tag_suffixes": list(s_spec["tag_suffixes"]),
                "vlm_focus": s_spec["vlm_focus"],
            }
            discovery_templates = list(s_spec["query_templates"])
            directives = f"{directives} SUBMODE ({checked_submode}): {s_spec['vlm_focus']}"
        else:
            submode_detail = {
                "submode": None,
                "supported_submodes": list(PRODUCT_DEMO_SUBMODES),
                "modes": {
                    k: {
                        "label": v["label"],
                        "description": v["description"],
                        "query_templates": list(v["query_templates"]),
                        "vlm_focus": v["vlm_focus"],
                    }
                    for k, v in _SUBMODE_SPECS.items()
                },
            }

    gates = {
        "min_duration_s": base["min_duration_s"],
        "max_duration_s": base["max_duration_s"],
        "sweet_spot_s": sweet_spot_s,
        "allowed_visuals": allowed_visuals,
        "min_outlier": base["min_outlier"],
        "platform_weights": dict(platform_weights),
    }

    return {
        "archetype": arch,
        "label": base["label"],
        "description": base["description"],
        "submode": checked_submode,
        "submode_detail": submode_detail,
        "min_duration_s": base["min_duration_s"],
        "max_duration_s": base["max_duration_s"],
        "sweet_spot_s": sweet_spot_s,
        "allowed_visuals": allowed_visuals,
        "disallowed_patterns": tuple(base["disallowed_patterns"]),
        "min_outlier": base["min_outlier"],
        "platform_weights": platform_weights,
        "gates": gates,
        "weights": weights,
        "rubric_dimensions": copy.deepcopy(list(base["rubric_dimensions"])),
        "discovery_templates": discovery_templates,
        "prompt_directives": directives,
    }
