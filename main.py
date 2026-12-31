import datetime
import json
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path

import requests
from google import genai
from google.genai import types
from gradio_client import Client, handle_file

from audio_engine import (
    generate_cartoon_bgm,
    generate_transition_sfx,
)

# --- CORE CONFIGURATION ---
LTX_SPACE_ID = "Lightricks/LTX-2.5"
GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
FB_API_VERSION = os.environ.get("FB_API_VERSION", "v21.0").strip() or "v21.0"
HISTORY_FILE = "history.json"
WORK_DIR = Path("build_tmp")
IST_TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# --- ANTI-BOT & DAILY PACING DEFAULTS ---
# "random123" -> 1, 2, or 3 random Reels/day + 1 random Mon-Fri off-day
# Other options via GitHub Variable DAILY_MODE: "ramp1", "ramp2", "rotate345"
DEFAULT_DAILY_MODE = "random123"
DEFAULT_CHANNEL_SEED = 94721

WEEKLY_PATTERNS = [
    [3, 4, 5, 3, 4, 5, 4],
    [4, 3, 4, 5, 3, 4, 5],
    [5, 4, 3, 4, 5, 5, 4],
    [3, 5, 4, 3, 5, 4, 5],
]

# Maps GitHub cron UTC schedules (9:15 PM to 1:50 AM IST) -> Slot index 0..4
CRON_TO_SLOT = {
    "45 15 * * *": 0,  # 9:15 PM IST  -> publishes ~11:10 PM IST
    "55 16 * * *": 1,  # 10:25 PM IST -> publishes ~12:12 AM IST
    "5 18 * * *": 2,   # 11:35 PM IST -> publishes ~1:18 AM IST
    "10 19 * * *": 3,  # 12:40 AM IST -> publishes ~2:22 AM IST
    "20 20 * * *": 4,  # 1:50 AM IST  -> publishes ~3:35 AM IST
}

# Publish target bases in IST (between 11:00 PM and 4:00 AM IST, ±15m jitter, 61-120m ahead)
IST_PUBLISH_TARGETS = [
    (23, 10),  # Slot 0: ~11:10 PM IST
    (0, 12),   # Slot 1: ~12:12 AM IST
    (1, 18),   # Slot 2: ~1:18 AM IST
    (2, 22),   # Slot 3: ~2:22 AM IST
    (3, 35),   # Slot 4: ~3:35 AM IST
]

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# 8 High-Retention All-Ages 3D Comedy Concepts (NO studio brand names -> zero fake watermarks)
CONCEPTS = [
    {
        "id": "animal_slapstick",
        "name": "3D Animal Instant Spicy/Sour Chaos",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D animal (keep exact same fur color from start to finish — NEVER turn pink/neon or duplicate).",
        "style_guide": "Wordless stylized 3D animated animal comedy (one chubby green frog, otter, or orange kitten). Frame 1 starts mid-bite on a bright red chili or giant sour lemon, instant wide-eyed shock, tiny white steam puffs from ears while fur stays its natural color, comedic splash into a glass of cold milk, and relieved happy smile.",
    },
    {
        "id": "clumsy_chef_kitchen",
        "name": "Tiny 3D Animal Clumsy Chef Disaster",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single tiny 3D animal chef (never add a second animal).",
        "style_guide": "One tiny chubby 3D hamster or fluffy tabby kitten wearing a crisp white chef hat flipping a sizzling giant pancake in a sunlit kitchen. Frame 1 opens mid-flip, comical white flour puff explosion covering its face, the giant pancake flops right onto its head like a hat, and it peeks out proudly holding a tiny fork.",
    },
    {
        "id": "sneaky_snack_heist",
        "name": "Sneaky 3D Animal Cookie Jar Heist",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single sneaky 3D animal (never duplicate or clone).",
        "style_guide": "One playful 3D baby raccoon or chubby squirrel caught mid-reach on a sunny kitchen counter grabbing a giant chocolate chip cookie from a glass jar. Sudden funny wobble as the lid pops up and lands on its head, stuffing giant cheeks full of cookie, then darting away with a cheeky wink.",
    },
    {
        "id": "animal_food_race",
        "name": "Two-Animal Dessert Tug-of-War & Sharing Twist",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY TWO distinct animals ONLY (one golden puppy and one white kitten — never spawn a third).",
        "style_guide": "One golden puppy and one white kitten lunging toward a towering frosted cupcake on a bright wooden table, hilarious slow-motion frosting splat right onto both noses, surprised blink, then bursting into giggles and happily sharing it together.",
    },
    {
        "id": "weather_puddle_comedy",
        "name": "Grumpy Cute Cat vs Personal Mini Raincloud",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single fluffy 3D kitten (never clone or duplicate).",
        "style_guide": "One super-fluffy grumpy 3D kitten in a bright sunny park being chased by a single tiny mischievous grey raincloud pouring right over its head. Tries dodging under a big green leaf, leaf flips inside-out with a splash, then the cloud turns into a tiny rainbow and the kitten happily splashes.",
    },
    {
        "id": "fruit_dino_asmr",
        "name": "Tiny Fruit-Creature Glossy Jelly Crunch ASMR",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D creature (never clone or duplicate).",
        "style_guide": "One adorable miniature strawberry-patterned baby dinosaur in a sunlit moss garden biting straight into a giant translucent glossy jelly berry on Frame 1. Satisfying crispy crunching, sparkling juice droplets bouncing off its nose, delighted wiggle dance, and cozy happy belly pat.",
    },
    {
        "id": "cozy_magic_loop",
        "name": "Baby Bunny Magic Wand Backfire",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single white 3D bunny (never duplicate or spawn extra animals).",
        "style_guide": "One cute 3D white bunny in a sparkly purple magician hat waving a glowing star wand right on Frame 1 at a tiny carrot. Instant comical sparkle burst transforms the carrot into a giant bouncing avalanche of soft pastel marshmallows, bunny bounces once onto the biggest marshmallow and grins happily.",
    },
    {
        "id": "mini_vehicle_mishap",
        "name": "Tiny Animal vs Giant Wobbly Tower",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D animal (never clone or add extra characters).",
        "style_guide": "One adorable 3D baby duckling or panda balancing a ridiculously tall wobbly stack of colorful donuts on a bright sunny table. Frame 1 shows the stack already tilting dramatically, comical frantic balancing wobble, soft funny tumble into a donut cushion, poking its head right through the middle donut hole.",
    },
]

NEGATIVE_PROMPT_SUFFIX = (
    " High-budget stylized 3D CGI animated movie aesthetic, soft subsurface fur lighting, crisp studio "
    "detail, vivid warm colors, rock-solid character proportions and exact original fur color with zero "
    "color shifting, zero cloning, and zero random extra objects appearing. 100% silent characters with "
    "NO speech, NO talking, NO human voice, NO background music — crisp playful cartoon physical sound "
    "effects only. Strictly NO text, NO letters, NO words, NO subtitles, NO captions, NO credits, "
    "NO logos, NO watermarks anywhere in the frame, NO blank staring pauses, NO flickering."
)

CAPTION_STYLES = [
    "Write ONE witty 8-12 word reaction line + 1 emoji, then a blank line and 4 clean hashtags including #reels and #3danimation.",
    "Write ONE short playful reaction about the funniest moment + 1 emoji (NO engagement bait like 'like/share/comment yes'), then a blank line and 4 clean hashtags including #reels.",
    "Write TWO crisp casual US English lines reacting to the twist, ending with 4 clean hashtags including #reels and #funnyanimals.",
]


# --- ANTI-BOT SCHEDULING ENGINE ---

def get_cycle_date(now_ist: datetime.datetime) -> datetime.date:
    """Groups 9:15 PM - 1:50 AM IST slots under the same evening broadcast day."""
    return (now_ist - datetime.timedelta(hours=5)).date()


def get_week_index(cycle_date: datetime.date) -> int:
    week_monday = cycle_date - datetime.timedelta(days=cycle_date.weekday())
    anchor_monday = datetime.date(2025, 12, 29)
    return (week_monday - anchor_monday).days // 7


def get_weekly_off_day(week_idx: int, channel_seed: int) -> int:
    """Deterministic Mon(0)..Fri(4) off-day per week, never equal to the previous week."""
    if week_idx < 0:
        return random.Random(channel_seed * 100003 + week_idx).randint(0, 4)

    prev_off = -1
    off_day = 0
    for w in range(week_idx + 1):
        rng = random.Random(f"{channel_seed}-offday-w{w}")
        choices = [d for d in range(5) if d != prev_off]
        off_day = rng.choice(choices)
        prev_off = off_day
    return off_day


def get_daily_plan(
    cycle_date: datetime.date,
    channel_seed: int,
    daily_mode: str,
) -> tuple[bool, int, list[int], str]:
    """Returns (is_off_day, off_weekday_index, active_slot_indices, phase_label)."""
    week_idx = get_week_index(cycle_date)
    off_day = get_weekly_off_day(week_idx, channel_seed)
    weekday = cycle_date.weekday()  # Mon=0 .. Sun=6
    rng_day = random.Random(f"{channel_seed}-fb-slots-{cycle_date.isoformat()}")
    mode = (daily_mode or DEFAULT_DAILY_MODE).strip().lower()

    # Enforce 1 random day off Mon-Fri; Saturday (5) & Sunday (6) always stay ON
    if weekday < 5 and weekday == off_day:
        return True, off_day, [], "weekly_off_day"

    if mode == "ramp1":
        count = 1
        phase = "ramp1 (1/day)"
    elif mode == "ramp2":
        count = rng_day.choice([1, 2])
        phase = f"ramp2 ({count}/day)"
    elif mode == "rotate345":
        pattern_idx = ((week_idx // 2) + channel_seed) % len(WEEKLY_PATTERNS)
        count = WEEKLY_PATTERNS[pattern_idx][weekday]
        phase = f"rotate345 (pattern #{pattern_idx + 1} -> {count}/day)"
    else:  # Default "random123": 1, 2, or 3 randomly per day
        count = rng_day.choice([1, 2, 3])
        phase = f"random123 ({count}/day)"

    active_slots = sorted(rng_day.sample(range(5), count))
    return False, off_day, active_slots, phase


def resolve_slot_index(event_name: str, schedule_cron: str, manual_slot_env: str, now_ist: datetime.datetime) -> int:
    if event_name == "workflow_dispatch":
        if manual_slot_env.isdigit() and 0 <= int(manual_slot_env) <= 4:
            return int(manual_slot_env)
        return 0

    cron_key = (schedule_cron or "").strip()
    if cron_key in CRON_TO_SLOT:
        return CRON_TO_SLOT[cron_key]

    approx_ist_minutes = [21 * 60 + 15, 22 * 60 + 25, 23 * 60 + 35, 0 * 60 + 40, 1 * 60 + 50]
    cur_min = now_ist.hour * 60 + now_ist.minute

    def dist(a: int, b: int) -> int:
        d = abs(a - b)
        return min(d, 1440 - d)

    return min(range(5), key=lambda idx: dist(cur_min, approx_ist_minutes[idx]))


def compute_publish_schedule(slot_idx: int, is_manual: bool, has_explicit_slot: bool) -> tuple[int, datetime.datetime, int]:
    """Schedules Reel at USA prime time (11 PM-4 AM IST) ±15m, avoiding :00/:30, 61-120m ahead (valid for FB 10m-30d window)."""
    now_ist = datetime.datetime.now(IST_TZ)
    rng = random.Random()
    min_pub = now_ist + datetime.timedelta(minutes=61)
    max_pub = now_ist + datetime.timedelta(minutes=120)

    if is_manual and not has_explicit_slot:
        target = now_ist + datetime.timedelta(minutes=rng.randint(25, 55))
    else:
        base_h, base_m = IST_PUBLISH_TARGETS[slot_idx]
        target = None
        for day_offset in (-1, 0, 1):
            d = now_ist.date() + datetime.timedelta(days=day_offset)
            cand = datetime.datetime(d.year, d.month, d.day, base_h, base_m, 0, tzinfo=IST_TZ)
            if cand > now_ist:
                target = cand
                break
        if target is None:
            d = now_ist.date() + datetime.timedelta(days=1)
            target = datetime.datetime(d.year, d.month, d.day, base_h, base_m, 0, tzinfo=IST_TZ)

        target += datetime.timedelta(minutes=rng.randint(-15, 15))

        if not is_manual:
            if slot_idx == 0 and target.hour == 22:
                target = target.replace(hour=23, minute=rng.randint(1, 14))
            elif slot_idx == 4 and 4 <= target.hour < 12:
                target = target.replace(hour=3, minute=rng.randint(46, 58))

            if target < min_pub:
                target = min_pub + datetime.timedelta(minutes=rng.randint(1, 4))
            elif target > max_pub:
                target = max_pub - datetime.timedelta(minutes=rng.randint(1, 4))
        else:
            if target < min_pub:
                target = min_pub + datetime.timedelta(minutes=rng.randint(1, 4))

    target = target.replace(second=0, microsecond=0)

    if target.minute in (0, 30):
        step = rng.choice([2, 3, 4])
        if (not is_manual) and (target + datetime.timedelta(minutes=step) > max_pub):
            target -= datetime.timedelta(minutes=step)
        else:
            target += datetime.timedelta(minutes=step)

    min_allowed = now_ist + datetime.timedelta(minutes=15)
    while target < min_allowed:
        target += datetime.timedelta(minutes=2)
    while target.minute in (0, 30):
        target += datetime.timedelta(minutes=1)

    lead_minutes = int(round((target - now_ist).total_seconds() / 60.0))
    publish_unix_ts = int(target.astimezone(datetime.timezone.utc).timestamp())
    return publish_unix_ts, target, lead_minutes


# --- AUTH, HISTORY & SELF-IMPROVEMENT ---

def load_hf_tokens() -> list[str]:
    tokens = []
    bulk = os.environ.get("HF_TOKENS", "")
    if bulk.strip():
        for t in bulk.split(","):
            t = t.strip()
            if t and t not in tokens:
                tokens.append(t)

    for i in range(1, 31):
        t = os.environ.get(f"HF_TOKEN_{i}", "").strip()
        if t and t not in tokens:
            tokens.append(t)

    if not tokens:
        raise RuntimeError("No Hugging Face tokens found! Add HF_TOKENS or HF_TOKEN_1..30 in GitHub Secrets.")

    random.shuffle(tokens)
    print(f"[Auth] Loaded & shuffled {len(tokens)} Hugging Face token(s) for ZeroGPU rotation.")
    return tokens


def load_history() -> list[dict]:
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception:
            return []
    return []


def save_history(history: list[dict]) -> None:
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-200:], f, indent=2, ensure_ascii=False)


def sync_fb_performance(history: list[dict], access_token: str) -> str:
    """Safely fetches Reel stats (if token allows) to guide Gemini's self-improvement."""
    recent = [h for h in history[-15:] if h.get("fb_video_id")]
    if not recent:
        return "No past Facebook Reel data yet — prioritize instant Frame-1 visual hook and tight 10-14s loop."

    updated = False
    for item in recent[-6:]:
        vid = item["fb_video_id"]
        try:
            r = requests.get(
                f"https://graph.facebook.com/{FB_API_VERSION}/{vid}",
                params={"fields": "views,likes.summary(true)", "access_token": access_token},
                timeout=12,
            )
            if r.ok:
                data = r.json()
                if "views" in data:
                    item["views"] = int(data["views"])
                    updated = True
                likes_cnt = data.get("likes", {}).get("summary", {}).get("total_count")
                if likes_cnt is not None:
                    item["likes"] = int(likes_cnt)
                    updated = True
        except Exception:
            continue

    if updated:
        save_history(history)

    scored = [h for h in history[-30:] if isinstance(h.get("views"), int) or isinstance(h.get("editor_score"), int)]
    if not scored:
        return "Focus on instant Frame-1 movement, crisp visual comedy, and zero dead seconds."

    top = sorted(
        scored,
        key=lambda x: (x.get("views", 0), x.get("editor_score", 0)),
        reverse=True,
    )[:3]
    lines = [
        f"- '{t.get('title', '')}' (concept={t.get('concept_id')}, len={t.get('approx_duration_sec')}s, "
        f"views={t.get('views', 'n/a')}, editor_score={t.get('editor_score', 'n/a')}/10)"
        for t in top
    ]
    return "Top recent Reels on this Facebook Page:\n" + "\n".join(lines)


def pick_concept(history: list[dict]) -> dict:
    recent_ids = {item.get("concept_id") for item in history[-3:]}
    candidates = [c for c in CONCEPTS if c["id"] not in recent_ids] or CONCEPTS

    weights = []
    for c in candidates:
        past = [h for h in history[-40:] if h.get("concept_id") == c["id"]]
        w = 1.0
        if past:
            avg_views = sum(h.get("views", 0) for h in past) / len(past)
            avg_score = sum(h.get("editor_score", 7) for h in past) / len(past)
            if avg_views >= 5000:
                w += 1.5
            elif avg_views >= 500:
                w += 0.6
            if avg_score >= 8.0:
                w += 0.5
        weights.append(w)

    return random.choices(candidates, weights=weights, k=1)[0]


def clean_fb_caption(title: str, caption: str) -> tuple[str, str]:
    clean_t = re.sub(r"\s*#(shorts|reels)\b", "", title or "Wait for the ending!", flags=re.IGNORECASE)
    clean_t = re.sub(r"\s{2,}", " ", clean_t).strip(" -|")[:88] or "Wait for the ending!"

    clean_c = re.sub(r"#shorts\b", "#reels", caption or "", flags=re.IGNORECASE)
    # Strip Facebook engagement-bait phrases that kill reach
    for bait in ("like and share", "comment yes", "tag a friend", "follow for more"):
        clean_c = re.sub(re.escape(bait), "", clean_c, flags=re.IGNORECASE)
    clean_c = re.sub(r"[ \t]{2,}", " ", clean_c).strip()

    if not clean_c:
        clean_c = f"{clean_t}\n\n#reels #3danimation #funnyanimals #cute"
    elif "#reels" not in clean_c.lower():
        clean_c = f"{clean_c}\n#reels #3danimation #funnyanimals"

    return clean_t, clean_c


def make_unique_filename(slug: str, concept_id: str) -> str:
    clean_slug = re.sub(r"[^a-z0-9_]", "", (slug or "").lower().replace(" ", "_").replace("-", "_"))
    clean_slug = re.sub(r"_+", "_", clean_slug).strip("_")[:24] or concept_id[:16]
    date_tag = datetime.datetime.now(IST_TZ).strftime("%b%d").lower()
    return f"{clean_slug}_{date_tag}_{random.randint(1000, 9999)}.mp4"


def get_video_duration(video_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    return float(subprocess.check_output(cmd, text=True).strip())


# --- GEMINI HELPER WITH 503 AUTO-RETRY ---

def call_gemini_json(client: genai.Client, contents, temperature: float = 0.9) -> dict:
    last_err = None
    dead_models: set[str] = set()
    max_rounds = 4

    for round_num in range(1, max_rounds + 1):
        for model_name in GEMINI_MODELS:
            if model_name in dead_models:
                continue
            try:
                print(f"[Gemini] Round {round_num}/{max_rounds} using {model_name}...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=temperature,
                    ),
                )
                raw_text = (response.text or "").strip()
                raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
                raw_text = re.sub(r"\s*```$", "", raw_text)
                return json.loads(raw_text)
            except Exception as e:
                err_str = str(e)
                print(f"[Gemini Fallback] {model_name} failed: {err_str}")
                last_err = e
                if "404" in err_str or "NOT_FOUND" in err_str:
                    dead_models.add(model_name)

        if len(dead_models) >= len(GEMINI_MODELS):
            break

        if round_num < max_rounds:
            wait_sec = 15 * round_num
            print(f"[Gemini Retry] Waiting {wait_sec}s before retry...")
            time.sleep(wait_sec)

    raise RuntimeError(f"All Gemini models failed after {max_rounds} rounds: {last_err}")


# --- GEMINI STORY DIRECTOR ---

def generate_story_plan(concept: dict, history: list[dict], perf_context: str) -> dict:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    recent_titles = [h.get("title", "") for h in history[-25:]]
    min_s = concept.get("min_scenes", 3)
    max_s = concept.get("max_scenes", 4)
    char_limit = concept.get("character_limit", "STRICTLY ONLY ONE single cute 3D animal.")
    caption_style = random.choice(CAPTION_STYLES)

    prompt = f"""
You are a viral 10M-view Facebook Reels 3D animation director targeting a broad all-ages USA & global family audience.
Goal: Stop the scroll on Frame 1 and achieve 100%+ watch-through & replay loops.

Selected Concept: {concept['name']}
Creative Direction: {concept['style_guide']}
Character Constraint: {char_limit}
Scene Count: Choose {min_s} or {max_s} sequential 5-second clips (an automated retention editor will trim dead frames afterward to a snappy 10-15s final Reel).
Past Page Learning:
{perf_context}
Avoid repeating these recent titles: {recent_titles}

VIRAL RETENTION & ANTI-GLITCH RULES:
1. 0.0-SECOND VISUAL HOOK: Scene 1 MUST start RIGHT IN THE MIDDLE OF ACTION on Frame 1 (mid-bite, mid-flip, mid-slip, mid-spell) with a bright expressive close-up — NEVER start with an empty room or blank stare!
2. CONSTANT MOTION & ESCALATION: Every scene must have clear, funny physical escalation (NO static staring or repetitive bouncing).
3. ZERO CLONING, ZERO COLOR-SHIFTING, ZERO RANDOM PROPS: Keep the EXACT same animal species, exact fur color, exact clothing, and exact background across all scenes.
4. NEVER WRITE STUDIO/BRAND NAMES IN VISUAL PROMPTS: Do NOT write "Pixar", "Disney", "DreamWorks", or movie titles inside visual_prompt or character_anchor (video AI hallucinates fake bottom text watermarks).
5. 100% WORDLESS PHYSICAL COMEDY: Characters NEVER talk — crisp cartoon physical sound effects only. ZERO on-screen text or subtitles.

FACEBOOK REELS PACKAGING:
6. Title: Ultra-curious 30-48 char US English hook (max 1 emoji, NO hashtags in title).
7. Caption: {caption_style}
   - NEVER use engagement bait ("Like & Share", "Comment YES", "Tag a friend").
   - NEVER use #shorts (use #reels).
8. Provide a 2-word lowercase underscore file_slug (e.g., "hamster_pancake").

Return ONLY valid JSON:
{{
  "file_slug": "two_words",
  "character_anchor": "Exact fixed visual description of the 3D character(s), fur color, count, and bright sunlit setting (NO brand names)",
  "scenes": [
    {{
      "scene_number": 1,
      "visual_prompt": "Instant frame-1 mid-action visual hook + close-up + crisp physical sound effects"
    }},
    {{
      "scene_number": 2,
      "visual_prompt": "Direct continuation from last frame + escalating funny chaos + crisp physical sound effects"
    }},
    {{
      "scene_number": 3,
      "visual_prompt": "Direct continuation from last frame + hilarious payoff/climax reaction + crisp sound effects"
    }}
  ],
  "title": "He instantly regretted that giant bite 😅",
  "caption": "He really thought he could handle that giant bite 😅\n\n#reels #3danimation #funnyanimals #cute"
}}
"""
    return call_gemini_json(client, prompt, temperature=0.92)


# --- LTX-2.5 VIDEO GENERATION ---

def resolve_ltx_endpoint(client: Client) -> str:
    try:
        api_info = client.view_api(return_format="dict")
        for ep_name, ep_details in api_info.get("named_endpoints", {}).items():
            param_names = [p.get("parameter_name", "") for p in ep_details.get("parameters", [])]
            if "prompt" in param_names and "duration_s" in param_names:
                return ep_name
    except Exception as e:
        print(f"[API Inspect Note] Falling back to /run ({e})")
    return "/run"


def _find_video_path(result) -> str | None:
    if isinstance(result, str) and os.path.exists(result):
        return result
    if isinstance(result, dict):
        for key in ("video", "path", "url"):
            found = _find_video_path(result.get(key))
            if found:
                return found
    if isinstance(result, (list, tuple)):
        for item in result:
            found = _find_video_path(item)
            if found:
                return found
    return None


def strip_brand_words(text: str) -> str:
    cleaned = re.sub(r"\b(pixar|disney|dreamworks|illumination)(-style)?\b", "stylized 3D animated", text, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def generate_scene_with_rotation(
    prompt: str,
    init_image_path: str | None,
    out_mp4: Path,
    tokens: list[str],
    exhausted_tokens: set[str],
) -> Path:
    safe_prompt = strip_brand_words(prompt)
    full_prompt = f"{safe_prompt}{NEGATIVE_PROMPT_SUFFIX}"

    for idx, token in enumerate(tokens, start=1):
        if token in exhausted_tokens:
            continue

        print(f"[LTX-2.5] Generating {out_mp4.name} using rotated Token #{idx}...")
        try:
            client = Client(LTX_SPACE_ID, token=token)
            endpoint = resolve_ltx_endpoint(client)
            img_arg = handle_file(init_image_path) if init_image_path and os.path.exists(init_image_path) else None

            result = client.predict(
                prompt=full_prompt,
                image_path=img_arg,
                height=896,
                width=512,
                duration_s=5,
                seed=random.randint(1, 2147483640),
                decoder="conv",
                auto_len=False,
                randomize_seed=True,
                do_enhance=False,
                api_name=endpoint,
            )

            video_file = _find_video_path(result)
            if not video_file or os.path.getsize(video_file) < 25_000:
                raise RuntimeError("Generated clip file missing or corrupted.")

            shutil.copy2(video_file, out_mp4)
            print(f"[LTX-2.5] Success on rotated Token #{idx} -> {out_mp4.name}")
            return out_mp4

        except Exception as e:
            err_msg = str(e).lower()
            print(f"[Rotated Token #{idx} Error] {e}")
            if any(k in err_msg for k in ("quota", "zerogpu", "429", "exceeded", "unauthorized", "401")):
                exhausted_tokens.add(token)
            time.sleep(3)

    raise RuntimeError("All available Hugging Face tokens hit ZeroGPU quota or failed for this run.")


def extract_last_frame(video_path: Path, frame_out: Path) -> str:
    subprocess.run(
        [
            "ffmpeg", "-y", "-sseof", "-0.12", "-i", str(video_path),
            "-frames:v", "1", "-q:v", "2", str(frame_out),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return str(frame_out)


# --- STEP 1: ROUGH CUT ASSEMBLY (30fps 1080x1920 for Facebook Reels) ---

def build_rough_cut(clip_paths: list[Path], seed: int) -> tuple[Path, int]:
    rng = random.Random(seed)
    crf_val = rng.randint(19, 21)
    sat_val = round(rng.uniform(1.01, 1.07), 2)
    contrast_val = round(rng.uniform(1.00, 1.05), 2)
    sharp_val = round(rng.uniform(0.60, 0.85), 2)
    speed_val = round(rng.uniform(1.10, 1.16), 2)

    trimmed_clips = []
    for i, clip in enumerate(clip_paths):
        trimmed = WORK_DIR / f"rough_trim_{i}_{rng.randint(100, 999)}.mp4"
        ss_val = round(rng.uniform(0.18, 0.28), 2) if i == 0 else round(rng.uniform(0.12, 0.20), 2)
        dur_val = round(rng.uniform(4.25, 4.60), 2)

        zoom_factor = round(rng.uniform(1.08, 1.11), 3)
        zw = (int(round(1080 * zoom_factor)) // 2) * 2
        zh = (int(round(1920 * zoom_factor)) // 2) * 2
        crop_x = max(0, (zw - 1080) // 2)
        crop_y = max(0, int((zh - 1920) * 0.12))

        if i == len(clip_paths) - 1:
            vf_str = (
                f"setpts=PTS/{speed_val},fps=30,"
                f"scale={zw}:{zh}:flags=lanczos,crop=1080:1920:{crop_x}:{crop_y},"
                f"zoompan=z='min(zoom+0.0007,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=30,"
                f"unsharp=5:5:{sharp_val}:3:3:0.35,eq=saturation={sat_val}:contrast={contrast_val}"
            )
        else:
            vf_str = (
                f"setpts=PTS/{speed_val},fps=30,"
                f"scale={zw}:{zh}:flags=lanczos,crop=1080:1920:{crop_x}:{crop_y},"
                f"unsharp=5:5:{sharp_val}:3:3:0.35,eq=saturation={sat_val}:contrast={contrast_val}"
            )

        subprocess.run(
            [
                "ffmpeg", "-y", "-ss", str(ss_val), "-i", str(clip), "-t", str(dur_val),
                "-vf", vf_str,
                "-af", f"atempo={speed_val},aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo",
                "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k",
                str(trimmed),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        trimmed_clips.append(trimmed)

    rough_path = WORK_DIR / f"rough_cut_{rng.randint(1000, 9999)}.mp4"
    if len(trimmed_clips) == 1:
        shutil.copy2(trimmed_clips[0], rough_path)
    else:
        v_inputs = "".join(f"[{i}:v]" for i in range(len(trimmed_clips)))
        filter_parts = [f"{v_inputs}concat=n={len(trimmed_clips)}:v=1:a=0[vout]"]
        prev_a = "[0:a]"
        for i in range(1, len(trimmed_clips)):
            out_a = "[aout]" if i == len(trimmed_clips) - 1 else f"[a0{i}]"
            filter_parts.append(f"{prev_a}[{i}:a]acrossfade=d=0.10:c1=tri:c2=tri{out_a}")
            prev_a = out_a

        cmd = ["ffmpeg", "-y"]
        for tc in trimmed_clips:
            cmd.extend(["-i", str(tc)])
        cmd.extend([
            "-filter_complex", ";".join(filter_parts),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k",
            str(rough_path),
        ])
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    return rough_path, crf_val


# --- STEP 2: GEMINI MULTIMODAL RETENTION VIDEO EDITOR ---

def run_gemini_video_editor(
    rough_video: Path,
    rough_duration: float,
    draft_title: str,
    draft_caption: str,
    concept: dict,
) -> dict | None:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    uploaded = None
    try:
        print(f"[AI Video Editor] Uploading rough cut ({rough_duration:.1f}s) to Gemini for retention audit...")
        uploaded = client.files.upload(file=str(rough_video))

        for _ in range(30):
            file_info = client.files.get(name=uploaded.name)
            state_name = getattr(file_info.state, "name", str(file_info.state)).upper()
            if state_name == "ACTIVE":
                break
            if state_name == "FAILED":
                raise RuntimeError("Gemini file processing failed.")
            time.sleep(2)

        editor_prompt = f"""
You are a ruthless 10M-view Facebook Reels editor reviewing this {rough_duration:.1f}-second rough cut like a real human scrolling Reels.

Draft Title: "{draft_title}"
Draft Caption: "{draft_caption}"
Concept: "{concept['name']}"

YOUR 4 JOBS AFTER WATCHING EVERY SECOND:
1. RETENTION TRIM: Pick ONLY the crisp, high-energy segments to KEEP (`keep_segments` from 0.0 to {rough_duration:.1f}) so there are ZERO slow pauses or static stares. Target 8.5s to 14.5s final length.
2. PUNCHY CARTOON SFX: Based on the TRIMMED timeline (from 0.0s), pick 2 to 4 exact timestamps (`sfx_beats`) with type "pop", "boing", or "whoosh".
3. TRUE VISUAL TITLE & CAPTION: Upgrade `final_title` (30-48 chars, max 1 emoji, no hashtags) and `final_caption` (1 witty line matching what ACTUALLY happened + 4 clean hashtags including #reels; NO engagement bait).
4. QUALITY RATING (1-10): Honest `quality_score` and 1-sentence `editor_notes`.

Return ONLY valid JSON:
{{
  "keep_segments": [{{"start": 0.0, "end": 3.4}}, {{"start": 4.1, "end": 11.8}}],
  "sfx_beats": [{{"time_sec": 3.2, "type": "whoosh"}}, {{"time_sec": 7.4, "type": "boing"}}, {{"time_sec": 10.2, "type": "pop"}}],
  "final_title": "Upgraded curiosity hook matching actual video 😅",
  "final_caption": "Upgraded short reaction line 😅\n\n#reels #3danimation #funnyanimals #cute",
  "quality_score": 8,
  "editor_notes": "Trimmed slow opening pause and tightened ending."
}}
"""
        result = call_gemini_json(client, [uploaded, editor_prompt], temperature=0.4)
        print(
            f"[AI Video Editor] Score={result.get('quality_score', 'n/a')}/10 | "
            f"Notes: {result.get('editor_notes', '')}"
        )
        return result
    except Exception as e:
        print(f"[AI Video Editor Note] Falling back to tight rough cut ({e})")
        return None
    finally:
        if uploaded is not None:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:
                pass


def sanitize_keep_segments(raw_segments, total_dur: float) -> list[tuple[float, float]]:
    if not isinstance(raw_segments, list) or not raw_segments:
        return [(0.0, total_dur)]

    clean: list[tuple[float, float]] = []
    last_end = 0.0
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        try:
            s = max(last_end, float(seg.get("start", 0.0)))
            e = min(total_dur, float(seg.get("end", total_dur)))
        except (TypeError, ValueError):
            continue
        if e - s >= 0.8:
            clean.append((round(s, 2), round(e, 2)))
            last_end = e

    if sum(e - s for s, e in clean) < 6.5 or not clean:
        return [(0.0, total_dur)]
    return clean


# --- STEP 3: FINAL MASTERING ---

def master_final_reel(
    rough_video: Path,
    keep_segments: list[tuple[float, float]],
    sfx_beats: list[dict],
    final_output: Path,
    crf_val: int,
    seed: int,
) -> tuple[Path, float]:
    rng = random.Random(seed)
    audio_br = rng.choice(["160k", "192k"])
    bgm_vol = round(rng.uniform(0.11, 0.16), 2)

    seg_files = []
    for idx, (s, e) in enumerate(keep_segments):
        seg_out = WORK_DIR / f"kept_{idx}_{rng.randint(100, 999)}.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-ss", str(s), "-to", str(e), "-i", str(rough_video),
                "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", audio_br,
                str(seg_out),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        seg_files.append(seg_out)

    tight_cut = WORK_DIR / f"tight_{rng.randint(1000, 9999)}.mp4"
    if len(seg_files) == 1:
        shutil.copy2(seg_files[0], tight_cut)
    else:
        v_in = "".join(f"[{i}:v]" for i in range(len(seg_files)))
        parts = [f"{v_in}concat=n={len(seg_files)}:v=1:a=0[vout]"]
        prev_a = "[0:a]"
        for i in range(1, len(seg_files)):
            out_a = "[aout]" if i == len(seg_files) - 1 else f"[ka{i}]"
            parts.append(f"{prev_a}[{i}:a]acrossfade=d=0.06:c1=tri:c2=tri{out_a}")
            prev_a = out_a
        cmd = ["ffmpeg", "-y"]
        for sf in seg_files:
            cmd.extend(["-i", str(sf)])
        cmd.extend([
            "-filter_complex", ";".join(parts),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", audio_br,
            str(tight_cut),
        ])
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    final_dur = round(get_video_duration(tight_cut), 1)
    bgm_wav = generate_cartoon_bgm(str(WORK_DIR / "bgm.wav"), duration_sec=final_dur + 2.0, seed=seed)

    valid_beats = []
    if isinstance(sfx_beats, list):
        for b in sfx_beats[:4]:
            if not isinstance(b, dict):
                continue
            try:
                t_sec = float(b.get("time_sec", -1))
            except (TypeError, ValueError):
                continue
            stype = str(b.get("type", "pop")).strip().lower()
            if stype not in ("pop", "boing", "whoosh"):
                stype = rng.choice(["pop", "boing", "whoosh"])
            if 0.3 <= t_sec <= max(0.5, final_dur - 0.4):
                valid_beats.append((int(t_sec * 1000), stype))

    if not valid_beats:
        valid_beats = [
            (int(final_dur * 0.28 * 1000), "whoosh"),
            (int(final_dur * 0.62 * 1000), "boing"),
            (int(final_dur * 0.85 * 1000), "pop"),
        ]

    inputs = ["-i", str(tight_cut), "-i", bgm_wav]
    mix_parts = ["[0:a]volume=1.0[orig]", f"[1:a]volume={bgm_vol}[bgm]"]
    mix_labels = ["[orig]", "[bgm]"]

    for i, (delay_ms, stype) in enumerate(valid_beats):
        sfx_path = generate_transition_sfx(str(WORK_DIR / f"sfx_{i}.wav"), sfx_type=stype)
        inputs.extend(["-i", sfx_path])
        sfx_vol = round(rng.uniform(0.50, 0.68), 2)
        mix_parts.append(f"[{2 + i}:a]adelay={delay_ms}|{delay_ms},volume={sfx_vol}[sfx{i}]")
        mix_labels.append(f"[sfx{i}]")

    audio_filter = (
        ";".join(mix_parts)
        + f";{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=2:normalize=0,"
        + "loudnorm=I=-14:TP=-1.5:LRA=11[final_a]"
    )

    subprocess.run(
        [
            "ffmpeg", "-y", *inputs,
            "-filter_complex", audio_filter,
            "-map", "0:v", "-map", "[final_a]",
            "-map_metadata", "-1",
            "-movflags", "+faststart",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", audio_br, "-shortest",
            str(final_output),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return final_output, final_dur


# --- FACEBOOK REELS DIRECT GRAPH API UPLOAD (3-STEP OFFICIAL FLOW) ---

def upload_to_facebook_reels(
    video_path: Path,
    title: str,
    caption: str,
    publish_unix_ts: int,
    page_id: str,
    access_token: str,
) -> tuple[str, str]:
    """Uploads and schedules (or publishes) a Reel directly to a Facebook Page via Meta Graph API."""
    base_url = f"https://graph.facebook.com/{FB_API_VERSION}/{page_id}/video_reels"

    # Step 1: Initialize upload session
    print("[Facebook Reels] Step 1/3: Initializing upload session...")
    r_start = requests.post(
        base_url,
        data={"upload_phase": "start", "access_token": access_token},
        timeout=30,
    )
    if not r_start.ok:
        raise RuntimeError(f"FB Reels Start Error ({r_start.status_code}): {r_start.text}")

    start_data = r_start.json()
    video_id = start_data.get("video_id")
    upload_url = start_data.get("upload_url")
    if not video_id or not upload_url:
        raise RuntimeError(f"FB Reels Start missing video_id/upload_url: {start_data}")

    # Step 2: Upload MP4 binary to Meta rupload endpoint
    file_size = video_path.stat().st_size
    print(f"[Facebook Reels] Step 2/3: Uploading {video_path.name} ({file_size / (1024 * 1024):.2f} MB)...")
    headers = {
        "Authorization": f"OAuth {access_token}",
        "offset": "0",
        "file_size": str(file_size),
    }
    with open(video_path, "rb") as vf:
        r_up = requests.post(upload_url, headers=headers, data=vf, timeout=180)
    if not r_up.ok:
        raise RuntimeError(f"FB Reels Upload Error ({r_up.status_code}): {r_up.text}")

    up_data = r_up.json()
    if not up_data.get("success", False):
        raise RuntimeError(f"FB Reels binary upload did not confirm success: {up_data}")

    # Step 3: Finish & Schedule (auto-fallback to immediate PUBLISHED if scheduling is rejected)
    print(f"[Facebook Reels] Step 3/3: Finishing & scheduling Reel (video_id={video_id})...")
    finish_payload = {
        "access_token": access_token,
        "video_id": video_id,
        "upload_phase": "finish",
        "video_state": "SCHEDULED",
        "scheduled_publish_time": str(publish_unix_ts),
        "title": title[:88],
        "description": caption,
    }
    r_fin = requests.post(base_url, data=finish_payload, timeout=60)
    if r_fin.ok and r_fin.json().get("success", True):
        return str(video_id), "SCHEDULED"

    print(f"[Facebook Reels Note] SCHEDULED returned ({r_fin.status_code}): {r_fin.text} -> Retrying as PUBLISHED...")
    finish_payload["video_state"] = "PUBLISHED"
    finish_payload.pop("scheduled_publish_time", None)
    r_pub = requests.post(base_url, data=finish_payload, timeout=60)
    if not r_pub.ok:
        raise RuntimeError(f"FB Reels Publish Error ({r_pub.status_code}): {r_pub.text}")

    return str(video_id), "PUBLISHED"


def main():
    page_id = os.environ.get("FB_PAGE_ID", "").strip()
    fb_token = os.environ.get("FB_PAGE_ACCESS_TOKEN", "").strip()
    if not page_id or not fb_token:
        raise RuntimeError("Missing FB_PAGE_ID or FB_PAGE_ACCESS_TOKEN in GitHub Secrets!")

    event_name = os.environ.get("EVENT_NAME", "workflow_dispatch").strip()
    schedule_cron = os.environ.get("SCHEDULE_CRON", "").strip()
    manual_slot_env = os.environ.get("SLOT_INDEX", "").strip()
    daily_mode = os.environ.get("DAILY_MODE", DEFAULT_DAILY_MODE).strip() or DEFAULT_DAILY_MODE

    try:
        channel_seed = int(os.environ.get("CHANNEL_SEED", str(DEFAULT_CHANNEL_SEED)).strip())
    except ValueError:
        channel_seed = DEFAULT_CHANNEL_SEED

    is_manual = (event_name == "workflow_dispatch")
    has_explicit_slot = manual_slot_env.isdigit() and 0 <= int(manual_slot_env) <= 4
    now_ist = datetime.datetime.now(IST_TZ)
    cycle_date = get_cycle_date(now_ist)
    slot_idx = resolve_slot_index(event_name, schedule_cron, manual_slot_env, now_ist)

    history = load_history()

    is_off_day, off_weekday, active_slots, phase_label = get_daily_plan(
        cycle_date, channel_seed, daily_mode
    )
    print(
        f"[Anti-Bot] Event={event_name} | Mode={daily_mode} | Phase={phase_label} | Seed={channel_seed} | "
        f"Cycle={cycle_date.isoformat()} ({WEEKDAY_NAMES[cycle_date.weekday()]}) | "
        f"Weekly Off-Day={WEEKDAY_NAMES[off_weekday]} | Active Slots={active_slots} | Current Slot={slot_idx}"
    )

    if not is_manual:
        if is_off_day:
            print(f"[Anti-Bot SKIP] Weekly rest day ({WEEKDAY_NAMES[off_weekday]}).")
            return
        if slot_idx not in active_slots:
            print(f"[Anti-Bot SKIP] Slot {slot_idx} not in today's active slots {active_slots}.")
            return
        already_done = any(
            h.get("cycle_date") == cycle_date.isoformat() and h.get("slot_index") == slot_idx
            for h in history
        )
        if already_done:
            print(f"[Anti-Bot SKIP] Slot {slot_idx} for cycle {cycle_date.isoformat()} already uploaded.")
            return

        jitter_sec = random.randint(60, 300)
        print(f"[Anti-Bot Jitter] Sleeping {jitter_sec}s (~{jitter_sec / 60:.1f} min)...")
        time.sleep(jitter_sec)
    else:
        print("[Manual Run] Bypassing off-day, slot limits, and start jitter.")

    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR)
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    perf_context = sync_fb_performance(history, fb_token)
    tokens = load_hf_tokens()
    exhausted_tokens: set[str] = set()

    concept = pick_concept(history)
    print(f"[Director] Selected Concept: {concept['name']} | Slot #{slot_idx}")

    plan = generate_story_plan(concept, history, perf_context)
    char_anchor = plan["character_anchor"]
    scenes_to_render = (plan.get("scenes") or [])[:min(concept.get("max_scenes", 4), 4)]
    if not scenes_to_render:
        raise RuntimeError("Gemini returned an empty scenes list.")

    clip_paths: list[Path] = []
    prev_frame: str | None = None

    for idx, scene in enumerate(scenes_to_render, start=1):
        combined_prompt = f"{char_anchor}. {scene['visual_prompt']}"
        clip_file = WORK_DIR / f"scene_{idx}_{random.randint(100, 999)}.mp4"
        generate_scene_with_rotation(
            prompt=combined_prompt,
            init_image_path=prev_frame,
            out_mp4=clip_file,
            tokens=tokens,
            exhausted_tokens=exhausted_tokens,
        )
        clip_paths.append(clip_file)
        if idx < len(scenes_to_render):
            prev_frame = extract_last_frame(clip_file, WORK_DIR / f"last_frame_{idx}.png")

    render_seed = random.randint(1, 9999999)
    rough_video, crf_used = build_rough_cut(clip_paths, render_seed)
    rough_dur = get_video_duration(rough_video)

    draft_title = plan.get("title", "Wait for the ending!")
    draft_caption = plan.get("caption", "")
    editor_review = run_gemini_video_editor(rough_video, rough_dur, draft_title, draft_caption, concept)

    if editor_review:
        keep_segments = sanitize_keep_segments(editor_review.get("keep_segments"), rough_dur)
        sfx_beats = editor_review.get("sfx_beats") or []
        chosen_title = editor_review.get("final_title") or draft_title
        chosen_caption = editor_review.get("final_caption") or draft_caption
        editor_score = int(editor_review.get("quality_score", 7))
        editor_notes = str(editor_review.get("editor_notes", ""))
    else:
        keep_segments = [(0.0, rough_dur)]
        sfx_beats = []
        chosen_title = draft_title
        chosen_caption = draft_caption
        editor_score = 7
        editor_notes = "Fallback tight cut used."

    clean_title, clean_caption = clean_fb_caption(chosen_title, chosen_caption)
    unique_filename = make_unique_filename(plan.get("file_slug", ""), concept["id"])
    final_reel = WORK_DIR / unique_filename

    final_reel, final_dur = master_final_reel(
        rough_video=rough_video,
        keep_segments=keep_segments,
        sfx_beats=sfx_beats,
        final_output=final_reel,
        crf_val=crf_used,
        seed=render_seed,
    )

    publish_unix_ts, publish_ist, lead_minutes = compute_publish_schedule(
        slot_idx=slot_idx,
        is_manual=is_manual,
        has_explicit_slot=has_explicit_slot,
    )
    fb_video_id, final_state = upload_to_facebook_reels(
        video_path=final_reel,
        title=clean_title,
        caption=clean_caption,
        publish_unix_ts=publish_unix_ts,
        page_id=page_id,
        access_token=fb_token,
    )

    history.append({
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "cycle_date": cycle_date.isoformat(),
        "slot_index": slot_idx,
        "platform": "facebook_reels",
        "concept_id": concept["id"],
        "scene_count": len(clip_paths),
        "rough_duration_sec": round(rough_dur, 1),
        "approx_duration_sec": final_dur,
        "editor_score": editor_score,
        "editor_notes": editor_notes,
        "file_name": unique_filename,
        "title": clean_title,
        "caption": clean_caption,
        "fb_video_id": fb_video_id,
        "fb_state": final_state,
        "scheduled_ist": publish_ist.strftime("%Y-%m-%d %I:%M %p IST"),
        "lead_minutes": lead_minutes,
    })
    save_history(history)

    print("\n================ FACEBOOK REELS AUTO-UPLOAD SUMMARY ================")
    print(f"Reel URL       : https://www.facebook.com/reel/{fb_video_id}")
    print(f"State          : {final_state}")
    print(f"Phase          : {phase_label}")
    print(f"Retention Trim : {rough_dur:.1f}s rough -> {final_dur:.1f}s tight cut ({len(keep_segments)} segs)")
    print(f"AI Editor Audit: {editor_score}/10 | {editor_notes}")
    print(f"Title          : {clean_title}")
    print(f"Scheduled IST  : {publish_ist.strftime('%Y-%m-%d %I:%M %p IST')} (+{lead_minutes} min)")
    print("====================================================================\n")


if __name__ == "__main__":
    main()
