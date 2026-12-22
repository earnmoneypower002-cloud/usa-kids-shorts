import datetime
import json
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path

from google import genai
from google.genai import types
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
from gradio_client import Client, handle_file

from audio_engine import (
    generate_cartoon_bgm,
    generate_transition_sfx,
)

# --- CORE CONFIGURATION ---
LTX_SPACE_ID = "Lightricks/LTX-2.5"
GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
HISTORY_FILE = "history.json"
WORK_DIR = Path("build_tmp")
IST_TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# Valid USA YouTube Video Category IDs for dynamic selection
YOUTUBE_CATEGORIES = {
    "1": "Film & Animation",
    "15": "Pets & Animals",
    "23": "Comedy",
    "24": "Entertainment",
}

# --- ANTI-BOT DEFAULTS (Override via GitHub Variables/Secrets if ever needed) ---
# "auto_warmup" (21-day trust builder):
#   Days 1-7   -> 1/day (escapes fresh-channel 0-view jail)
#   Days 8-14  -> 1-2/day
#   Days 15-21 -> 2-3/day
#   Day 22+    -> full rotate345 (3-5/day rotating every 14 days)
DEFAULT_DAILY_MODE = "auto_warmup"
DEFAULT_CHANNEL_SEED = 94721  # Unique number for this channel only

# 4 weekly patterns rotating every 14 days (Mon..Sun).
# The weekly random Mon-Fri off-day overrides that day to 0; Sat & Sun always stay active.
WEEKLY_PATTERNS = [
    [3, 4, 5, 3, 4, 5, 4],
    [4, 3, 4, 5, 3, 4, 5],
    [5, 4, 3, 4, 5, 5, 4],
    [3, 5, 4, 3, 5, 4, 5],
]

# Maps GitHub cron UTC schedules (9:15 PM to 1:50 AM IST, ~65-70 min apart) -> Slot index 0..4
CRON_TO_SLOT = {
    "45 15 * * *": 0,  # 9:15 PM IST  -> publishes ~11:10 PM IST (12:40 PM EST)
    "55 16 * * *": 1,  # 10:25 PM IST -> publishes ~12:12 AM IST (1:42 PM EST)
    "5 18 * * *": 2,   # 11:35 PM IST -> publishes ~1:18 AM IST  (2:48 PM EST)
    "10 19 * * *": 3,  # 12:40 AM IST -> publishes ~2:22 AM IST  (3:52 PM EST)
    "20 20 * * *": 4,  # 1:50 AM IST  -> publishes ~3:35 AM IST  (5:05 PM EST)
}

# Publish target bases in IST (between 11:00 PM and 4:00 AM IST, ±15m jitter, 61-120m ahead of upload)
IST_PUBLISH_TARGETS = [
    (23, 10),  # Slot 0: ~11:10 PM IST
    (0, 12),   # Slot 1: ~12:12 AM IST
    (1, 18),   # Slot 2: ~1:18 AM IST
    (2, 22),   # Slot 3: ~2:22 AM IST
    (3, 35),   # Slot 4: ~3:35 AM IST
]

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# 8 COPPA-Safe, High-Retention 3D Comedy Concepts locked to the 3-4 scene (~13-18s) sweet spot
CONCEPTS = [
    {
        "id": "animal_slapstick",
        "name": "3D Animal Slapstick & Spicy/Sour Reaction",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D animal (never duplicate or add a second animal).",
        "default_category_id": "23",  # Comedy
        "style_guide": "Wordless Pixar-style 3D animal comedy (one cute chubby green frog, otter, or red panda). Instant hook taking a big bite of a bright red chili or super sour lemon, hilarious cartoon steam from ears, bouncy jump into cool water or milk, and satisfied goofy smile.",
    },
    {
        "id": "fruit_dino_asmr",
        "name": "Fruit-Dino & Plush Creature ASMR",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D hybrid creature (never clone or duplicate).",
        "default_category_id": "1",   # Film & Animation
        "style_guide": "One adorable hybrid fruit-animal 3D creature (strawberry baby dino or watermelon hippo) spotting a giant glowing jelly berry, taking big crispy crunchy bites with sparkling juice drops, then happy belly-patting nap.",
    },
    {
        "id": "animal_food_race",
        "name": "Animal Food Race & Funny Sharing Twist",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY TWO distinct cute animals only (e.g., one brown puppy and one white kitten — never duplicate either).",
        "default_category_id": "15",  # Pets & Animals
        "style_guide": "One brown puppy and one white kitten scrambling toward a giant frosted cupcake on a sunny picnic table, clumsy comical tumble with frosting splat on both noses, then happily sharing a bite together.",
    },
    {
        "id": "clumsy_chef_kitchen",
        "name": "Tiny 3D Animal Clumsy Chef Comedy",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single tiny 3D animal chef (never add a second character).",
        "default_category_id": "23",  # Comedy
        "style_guide": "One tiny chubby 3D hamster or fluffy orange cat wearing a tall white chef hat flipping a giant pancake in a sunlit kitchen, comical flour puff explosion turning its fur white, pancake landing flat on its head, then proudly serving the wobbly stack.",
    },
    {
        "id": "sneaky_snack_heist",
        "name": "Sneaky 3D Animal Cookie Jar Heist",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single sneaky 3D animal (never duplicate or clone).",
        "default_category_id": "23",  # Comedy
        "style_guide": "One playful 3D raccoon or chubby squirrel tiptoeing across a sunny kitchen counter toward a glowing glass cookie jar, comical slip as the lid pops off, stuffing cheeks with a giant chocolate chip cookie and winking happily.",
    },
    {
        "id": "weather_puddle_comedy",
        "name": "Grumpy Cute Animal vs Tiny Raincloud",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D animal (never clone or add a second animal).",
        "default_category_id": "15",  # Pets & Animals
        "style_guide": "One fluffy grumpy 3D kitten or tiny duckling followed everywhere by a single comical tiny grey raincloud in a sunny park, trying to hide under a big green leaf, getting soaked by a silly splash, then giggling while jumping in a rainbow puddle.",
    },
    {
        "id": "toy_farm_rescue",
        "name": "3D Miniature Rescue Adventure",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONE tiny yellow duckling and ONE smiling red mini jeep only (never duplicate the duckling or jeep).",
        "default_category_id": "1",   # Film & Animation
        "style_guide": "Bright 3D miniature garden where one baby yellow duckling sits stuck in a small mud puddle, one smiling red toy jeep rolls right up and bumps a wooden plank bridge to the puddle, the duckling hops cleanly out onto green grass and both bounce happily.",
    },
    {
        "id": "cozy_magic_loop",
        "name": "Cozy Magic Wand Backfire & Bouncy Loop",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D magician animal (never duplicate or clone).",
        "default_category_id": "24",  # Entertainment
        "style_guide": "One cute 3D white bunny or bear wearing a tiny sparkly magician hat waves a glowing star wand at a carrot, comical puff of pastel sparkles turns it into giant floating bouncy marshmallows and bubbles, and the bunny happily lands in a soft marshmallow pile.",
    },
]

# Strong anti-glitch, anti-cloning, anti-text, and no-speech enforcement for LTX-2.5
NEGATIVE_PROMPT_SUFFIX = (
    " Smooth Pixar-style 3D animation, vibrant studio lighting, crisp textures, rock-solid character "
    "proportions, exact same single subject continuity with zero character cloning or extra animals. "
    "Purely silent characters with NO speech, NO talking, NO human voices, NO mumbling, NO background "
    "music — crisp playful cartoon sound effects only. Strictly NO subtitles, NO captions, NO bottom "
    "text, NO credits, NO watermarks, NO logos, NO distorted faces, NO extra limbs, NO flickering."
)

# Forbidden tags/hashtags so YouTube keeps 'Not Made for Kids' active
BANNED_KID_TAGS = {
    "nurseryrhymes", "babysongs", "toddlers", "forkids", "kidssongs",
    "babysong", "nurseryrhyme", "toddler", "preschool", "babyvideos",
    "kidslearning", "kidscartoon", "abcsong", "cocomelon",
}

# Varied clean fallback tag pool (avoid repeating identical static fallback tags)
FALLBACK_TAG_POOL = [
    "3d animation", "cute animals", "funny animation", "pixar style",
    "animated short", "animal comedy", "cute cartoon", "3d character",
    "funny moments", "wholesome animation", "cgi short", "adorable animals",
    "animated comedy", "short film", "funny pets", "try not to laugh",
]

# Varied human-like description formats to eliminate template footprint
DESCRIPTION_STYLES = [
    "Write ONE short witty sentence about the video, then a newline and 3 relevant hashtags including #shorts.",
    "Write ONE playful question to viewers about the funny moment, then a newline and 2-3 relevant hashtags including #shorts.",
    "Write TWO very brief casual US English lines reacting to the scene, ending with 3 relevant hashtags including #shorts.",
    "Write ONE punchy 8-word reaction line + 1 emoji, followed by 3 relevant hashtags including #shorts.",
]


# --- ANTI-BOT SCHEDULING & 21-DAY AUTO WARM-UP ENGINE ---

def get_cycle_date(now_ist: datetime.datetime) -> datetime.date:
    """Groups 9:15 PM - 1:50 AM IST slots under the same evening broadcast day."""
    return (now_ist - datetime.timedelta(hours=5)).date()


def get_week_index(cycle_date: datetime.date) -> int:
    """Week index relative to Monday Dec 29, 2025."""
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


def get_channel_start_date(history: list[dict], fallback_date: datetime.date) -> datetime.date:
    """Finds the channel's Day-1 date from CHANNEL_START_DATE env or earliest history entry."""
    env_start = os.environ.get("CHANNEL_START_DATE", "").strip()
    if env_start:
        try:
            return datetime.date.fromisoformat(env_start)
        except ValueError:
            pass

    dates = []
    for item in history:
        cd = item.get("cycle_date", "")
        if cd:
            try:
                dates.append(datetime.date.fromisoformat(cd))
            except ValueError:
                continue
    return min(dates) if dates else fallback_date


def get_daily_plan(
    cycle_date: datetime.date,
    channel_seed: int,
    daily_mode: str,
    channel_start_date: datetime.date,
) -> tuple[bool, int, list[int], str]:
    """Returns (is_off_day, off_weekday_index, active_slot_indices, effective_phase_label)."""
    week_idx = get_week_index(cycle_date)
    off_day = get_weekly_off_day(week_idx, channel_seed)
    weekday = cycle_date.weekday()  # Mon=0 .. Sun=6

    # Enforce 1 random day off Mon-Fri; Saturday (5) & Sunday (6) always stay ON
    if weekday < 5 and weekday == off_day:
        return True, off_day, [], "off_day"

    rng_day = random.Random(f"{channel_seed}-slots-{cycle_date.isoformat()}")
    mode = (daily_mode or DEFAULT_DAILY_MODE).strip().lower()
    days_active = max(0, (cycle_date - channel_start_date).days)

    if mode == "ramp1":
        count = 1
        phase = "ramp1"
    elif mode == "ramp2":
        count = rng_day.choice([1, 2])
        phase = "ramp2"
    elif mode == "auto_warmup":
        if days_active < 7:
            count = 1
            phase = f"warmup_week1 (day {days_active + 1}/21 -> 1/day)"
        elif days_active < 14:
            count = rng_day.choice([1, 2])
            phase = f"warmup_week2 (day {days_active + 1}/21 -> {count}/day)"
        elif days_active < 21:
            count = rng_day.choice([2, 3])
            phase = f"warmup_week3 (day {days_active + 1}/21 -> {count}/day)"
        else:
            pattern_idx = ((week_idx // 2) + channel_seed) % len(WEEKLY_PATTERNS)
            count = WEEKLY_PATTERNS[pattern_idx][weekday]
            phase = f"rotate345 (pattern #{pattern_idx + 1} -> {count}/day)"
    else:  # rotate345 direct
        pattern_idx = ((week_idx // 2) + channel_seed) % len(WEEKLY_PATTERNS)
        count = WEEKLY_PATTERNS[pattern_idx][weekday]
        phase = f"rotate345 (pattern #{pattern_idx + 1} -> {count}/day)"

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

    # Fallback by closest IST minute-of-day
    approx_ist_minutes = [21 * 60 + 15, 22 * 60 + 25, 23 * 60 + 35, 0 * 60 + 40, 1 * 60 + 50]
    cur_min = now_ist.hour * 60 + now_ist.minute

    def dist(a: int, b: int) -> int:
        d = abs(a - b)
        return min(d, 1440 - d)

    return min(range(5), key=lambda idx: dist(cur_min, approx_ist_minutes[idx]))


def compute_publish_at_utc(slot_idx: int, is_manual: bool, has_explicit_slot: bool) -> tuple[str, datetime.datetime, int]:
    """Schedules private video at USA prime time (11 PM-4 AM IST) ±15m, avoiding :00/:30, 61-120m ahead."""
    now_ist = datetime.datetime.now(IST_TZ)
    rng = random.Random()
    min_pub = now_ist + datetime.timedelta(minutes=61)
    max_pub = now_ist + datetime.timedelta(minutes=120)

    if is_manual and not has_explicit_slot:
        target = now_ist + datetime.timedelta(minutes=rng.randint(65, 112))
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

        # Keep inside 11:00 PM - 4:00 AM IST window for scheduled slots
        if not is_manual:
            if slot_idx == 0 and target.hour == 22:
                target = target.replace(hour=23, minute=rng.randint(1, 14))
            elif slot_idx == 4 and 4 <= target.hour < 12:
                target = target.replace(hour=3, minute=rng.randint(46, 58))

            # Guarantee 61 to 120 minutes advance processing window
            if target < min_pub:
                target = min_pub + datetime.timedelta(minutes=rng.randint(1, 4))
            elif target > max_pub:
                target = max_pub - datetime.timedelta(minutes=rng.randint(1, 4))
        else:
            if target < min_pub:
                target = min_pub + datetime.timedelta(minutes=rng.randint(1, 4))

    target = target.replace(second=0, microsecond=0)

    # Never land on fixed :00 or :30
    if target.minute in (0, 30):
        step = rng.choice([2, 3, 4])
        if (not is_manual) and (target + datetime.timedelta(minutes=step) > max_pub):
            target -= datetime.timedelta(minutes=step)
        else:
            target += datetime.timedelta(minutes=step)

    while target < min_pub:
        target += datetime.timedelta(minutes=1)
    while target.minute in (0, 30):
        target += datetime.timedelta(minutes=1)

    lead_minutes = int(round((target - now_ist).total_seconds() / 60.0))
    target_utc = target.astimezone(datetime.timezone.utc)
    return target_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), target, lead_minutes


# --- AUTH, HISTORY & HELPERS ---

def load_hf_tokens() -> list[str]:
    """Collects HF tokens from HF_TOKENS (comma-separated) and/or HF_TOKEN_1..30 and shuffles order."""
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

    # Shuffle every run so GPU quota load spreads evenly across all accounts
    random.shuffle(tokens)
    print(f"[Auth] Loaded & shuffled {len(tokens)} Hugging Face token(s) for ZeroGPU rotation.")
    return tokens


def get_youtube_client():
    """Creates YouTube Data API v3 client using the token's granted OAuth scopes."""
    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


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


def pick_concept(history: list[dict]) -> dict:
    """Randomly picks a concept while avoiding the last 3 used concepts."""
    recent_ids = {item.get("concept_id") for item in history[-3:]}
    candidates = [c for c in CONCEPTS if c["id"] not in recent_ids] or CONCEPTS
    return random.choice(candidates)


def resolve_category_id(raw_category_id, concept: dict) -> tuple[str, str]:
    """Validates Gemini-chosen YouTube category ID, falling back to the concept's default category."""
    cand = str(raw_category_id or "").strip()
    if cand in YOUTUBE_CATEGORIES:
        return cand, YOUTUBE_CATEGORIES[cand]
    default_id = concept.get("default_category_id", "1")
    return default_id, YOUTUBE_CATEGORIES.get(default_id, "Film & Animation")


def sanitize_text_for_mfk_no(text: str) -> str:
    """Removes hashtag triggers that might cause YouTube to reclassify the video as Made for Kids."""
    cleaned = text or ""
    for tag in BANNED_KID_TAGS:
        cleaned = re.sub(rf"#\s*{re.escape(tag)}\b", "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def sanitize_human_title(title: str) -> str:
    """Keeps title clean and human-like by stripping robotic #Shorts spam from titles."""
    cleaned = sanitize_text_for_mfk_no(title or "Wait for the ending")
    # Strip #shorts from title 85% of the time (keep #shorts in description instead)
    if random.random() < 0.85:
        cleaned = re.sub(r"\s*#shorts\b", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -|")
    return (cleaned or "Wait for the ending!")[:90]


def sanitize_tags(tags: list[str] | None, fallback_concept: str) -> list[str]:
    target_max = random.randint(5, 10)  # Variable tag count looks human, not templated
    sampled_fallbacks = random.sample(FALLBACK_TAG_POOL, k=min(3, len(FALLBACK_TAG_POOL)))
    base_candidates = list(tags or []) + sampled_fallbacks
    result = []
    seen = set()
    total_chars = 0
    for raw in base_candidates:
        t = re.sub(r"[^a-zA-Z0-9\s-]", "", str(raw)).strip()
        key = t.lower().replace(" ", "")
        if not t or len(t) < 2 or key in seen or key in BANNED_KID_TAGS:
            continue
        if total_chars + len(t) + 1 > 400 or len(result) >= target_max:
            break
        result.append(t)
        seen.add(key)
        total_chars += len(t) + 1
    if not result:
        return ["3d animation", "funny animation", fallback_concept[:20]]
    return result


def make_unique_filename(slug: str, concept_id: str) -> str:
    """Generates unique filename like frog_chili_dec22_4821.mp4 instead of short.mp4."""
    clean_slug = re.sub(r"[^a-z0-9_]", "", (slug or "").lower().replace(" ", "_").replace("-", "_"))
    clean_slug = re.sub(r"_+", "_", clean_slug).strip("_")[:24]
    if not clean_slug:
        clean_slug = concept_id[:16]
    date_tag = datetime.datetime.now(IST_TZ).strftime("%b%d").lower()
    rand_digits = random.randint(1000, 9999)
    return f"{clean_slug}_{date_tag}_{rand_digits}.mp4"


# --- GEMINI STORY DIRECTOR & UNIQUE METADATA (3-4 Scene Sweet Spot + Instant Hook) ---

def generate_story_plan(concept: dict, history: list[dict]) -> dict:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    recent_titles = [h.get("title", "") for h in history[-25:]]
    default_cat = concept.get("default_category_id", "1")
    min_s = concept.get("min_scenes", 3)
    max_s = concept.get("max_scenes", 4)
    char_limit = concept.get("character_limit", "STRICTLY ONLY ONE single cute 3D character.")
    desc_style = random.choice(DESCRIPTION_STYLES)

    prompt = f"""
You are a senior Pixar-style 3D animation director creating a high-retention vertical YouTube Short for a broad all-ages USA audience.

Selected Concept: {concept['name']}
Creative Direction: {concept['style_guide']}
Character Count Constraint: {char_limit}
Scene Count: Choose either {min_s} or {max_s} sequential 5-second scenes (~13s to ~18s total) — whichever finishes the comedic arc cleanly with zero rushed or stretched beats.
Suggested Category ID: "{default_cat}" ({YOUTUBE_CATEGORIES.get(default_cat, 'Film & Animation')})
Avoid repeating these recent topics: {recent_titles}

HIGH-RETENTION & ANTI-GLITCH RULES:
1. INSTANT 0.0-SECOND HOOK: Scene 1 MUST start immediately mid-action or with a big expressive close-up right on Frame 1 (NO slow empty establishing shots or static pauses) so viewers don't swipe away.
2. COMPLETE PUNCHLINE ENDING: Structure cleanly as Hook (Scene 1) -> Escalation/Twist (Scene 2) -> Big Comedic Climax (Scene 3) -> Optional Cute Resolution/Loop (Scene 4). NEVER leave an unfinished ending.
3. ZERO CHARACTER CLONING: Keep the EXACT SAME character appearance, size, clothing, and background across EVERY scene. Explicitly state the exact character count in every scene prompt so the video AI never spawns a duplicate/clone animal.
4. SIMPLE, CLEAR PHYSICS: One clear physical action per 5-second scene (biting, slipping, jumping, puffing flour, splashing, catching) — NO weapons, NO complex fingers, NO sudden teleporting off-screen.
5. 100% WORDLESS & SILENT CHARACTERS: Characters NEVER speak, talk, or whisper — describe ONLY playful physical sound effects (crunch, boing, pop, splash, giggle). NEVER put any text, subtitles, letters, or signs in any scene.

HUMAN-LIKE METADATA & COPPA-SAFE RULES:
6. Title: Catchy, curiosity-driven 30-50 char US English title (max 1 emoji, DO NOT put #Shorts in the title).
7. Description: {desc_style}
   - STRICTLY AVOID toddler/nursery tags (#nurseryrhymes, #babysongs, #toddlers, #forkids, #preschool).
8. Generate 6-9 unique video-specific SEO tags (lowercase phrases, no # symbol, no kid-restricted tags).
9. Provide a 2-word lowercase underscore file_slug describing this exact video (e.g., "hamster_pancake").
10. Pick the BEST matching YouTube "category_id" string strictly from these 4 options:
    - "1"  = Film & Animation (3D CGI shorts, ASMR creatures, miniature rescue)
    - "15" = Pets & Animals (cute puppy/kitten/animal-focused race or reactions)
    - "23" = Comedy (funny slapstick, spicy/sour pranks, clumsy chef, cookie heist)
    - "24" = Entertainment (magic tricks, visual loops, lighthearted fun)

Return ONLY valid JSON matching this schema (the "scenes" array MUST contain {min_s} or {max_s} scene objects):
{{
  "file_slug": "two_words",
  "category_id": "{default_cat}",
  "character_anchor": "Exact fixed visual description of the character(s), exact count, and fixed sunlit setting",
  "scenes": [
    {{
      "scene_number": 1,
      "visual_prompt": "Instant frame-1 hook action + camera close-up + crisp non-verbal sound effects"
    }},
    {{
      "scene_number": 2,
      "visual_prompt": "Direct continuation from last frame + funny twist + crisp sound effects"
    }},
    {{
      "scene_number": 3,
      "visual_prompt": "Direct continuation from last frame + big funny climax or punchline ending + crisp sound effects"
    }}
  ],
  "title": "He instantly regretted that giant bite 😅",
  "description": "Short natural viewer line.\n#3danimation #funnycartoon #shorts",
  "tags": ["tag one", "tag two"],
  "pin_comment": "Short engaging question for viewers? 😄"
}}
"""
    last_err = None
    dead_models: set[str] = set()
    max_rounds = 4

    for round_num in range(1, max_rounds + 1):
        for model_name in GEMINI_MODELS:
            if model_name in dead_models:
                continue
            try:
                print(f"[Gemini] Round {round_num}/{max_rounds} — generating story plan using {model_name}...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.92,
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
            print(f"[Gemini Retry] High demand (503/temp error). Waiting {wait_sec}s before retry...")
            time.sleep(wait_sec)

    raise RuntimeError(f"All Gemini models failed after {max_rounds} rounds: {last_err}")


# --- LTX-2.5 VIDEO GENERATION (SHUFFLED TOKEN ROTATION + LAST-FRAME CHAINING) ---

def resolve_ltx_endpoint(client: Client) -> str:
    try:
        api_info = client.view_api(return_format="dict")
        named = api_info.get("named_endpoints", {})
        for ep_name, ep_details in named.items():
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
            val = result.get(key)
            found = _find_video_path(val)
            if found:
                return found
    if isinstance(result, (list, tuple)):
        for item in result:
            found = _find_video_path(item)
            if found:
                return found
    return None


def extract_video_path(result) -> str:
    found = _find_video_path(result)
    if found:
        return found
    raise ValueError(f"Unexpected LTX-2.5 output structure: {result}")


def generate_scene_with_rotation(
    prompt: str,
    init_image_path: str | None,
    out_mp4: Path,
    tokens: list[str],
    exhausted_tokens: set[str],
) -> Path:
    full_prompt = f"{prompt}{NEGATIVE_PROMPT_SUFFIX}"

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

            video_file = extract_video_path(result)
            if os.path.getsize(video_file) < 25_000:
                raise RuntimeError("Generated clip file too small / corrupted.")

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
    cmd = [
        "ffmpeg", "-y",
        "-sseof", "-0.12",
        "-i", str(video_path),
        "-frames:v", "1",
        "-q:v", "2",
        str(frame_out),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return str(frame_out)


# --- PRO FFMPEG POST-PROCESSING (Bottom Watermark Crop + Loudnorm -14 LUFS + Anti-Template) ---

def assemble_final_short(
    clip_paths: list[Path],
    final_output: Path,
    seed: int,
) -> tuple[Path, int, float]:
    """Crops bottom AI text edge, trims intro for instant hook, normalizes audio to -14 LUFS."""
    n_clips = len(clip_paths)
    if n_clips == 0:
        raise RuntimeError("No clips generated to assemble.")

    rng = random.Random(seed)
    crf_val = rng.randint(19, 22)
    audio_br = rng.choice(["160k", "192k"])
    sat_val = round(rng.uniform(0.99, 1.07), 2)
    contrast_val = round(rng.uniform(0.99, 1.04), 2)
    sharp_val = round(rng.uniform(0.55, 0.85), 2)
    bgm_vol = round(rng.uniform(0.11, 0.16), 2)
    sfx_vol = round(rng.uniform(0.45, 0.60), 2)

    trimmed_clips = []
    clip_durations = []

    for i, clip in enumerate(clip_paths):
        trimmed = WORK_DIR / f"trim_{i}_{rng.randint(100, 999)}.mp4"
        # Trim slightly deeper on Scene 1 so Frame 1 opens straight into crisp movement
        ss_val = round(rng.uniform(0.20, 0.30), 2) if i == 0 else round(rng.uniform(0.12, 0.20), 2)
        dur_val = round(rng.uniform(4.20, 4.65), 2)
        clip_durations.append(dur_val)

        # Zoom 1.07x-1.10x and crop top-anchored to cleanly slice off bottom ~6% (kills AI fake subtitles)
        zoom_factor = round(rng.uniform(1.07, 1.10), 3)
        zw = (int(round(1080 * zoom_factor)) // 2) * 2
        zh = (int(round(1920 * zoom_factor)) // 2) * 2
        crop_x = max(0, (zw - 1080) // 2)
        crop_y = max(0, int((zh - 1920) * 0.15))

        vf_str = (
            f"fps=24,scale={zw}:{zh}:flags=lanczos,crop=1080:1920:{crop_x}:{crop_y},"
            f"unsharp=5:5:{sharp_val}:3:3:0.35,"
            f"eq=saturation={sat_val}:contrast={contrast_val}"
        )

        cmd = [
            "ffmpeg", "-y",
            "-ss", str(ss_val),
            "-i", str(clip),
            "-t", str(dur_val),
            "-vf", vf_str,
            "-af", "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            str(trimmed),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        trimmed_clips.append(trimmed)

    stitched = WORK_DIR / f"stitch_{rng.randint(1000, 9999)}.mp4"
    if n_clips == 1:
        shutil.copy2(trimmed_clips[0], stitched)
    else:
        v_inputs = "".join(f"[{i}:v]" for i in range(n_clips))
        filter_parts = [f"{v_inputs}concat=n={n_clips}:v=1:a=0[vout]"]
        prev_a = "[0:a]"
        for i in range(1, n_clips):
            out_a = "[aout]" if i == n_clips - 1 else f"[a0{i}]"
            filter_parts.append(f"{prev_a}[{i}:a]acrossfade=d=0.15:c1=tri:c2=tri{out_a}")
            prev_a = out_a
        filter_complex = ";".join(filter_parts)

        stitch_cmd = ["ffmpeg", "-y"]
        for tc in trimmed_clips:
            stitch_cmd.extend(["-i", str(tc)])
        stitch_cmd.extend([
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", audio_br,
            str(stitched),
        ])
        subprocess.run(stitch_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    total_raw_dur = sum(clip_durations)
    approx_duration = round(total_raw_dur - max(0, n_clips - 1) * 0.15, 1)
    bgm_duration = round(total_raw_dur + 2.5, 1)

    bgm_wav = generate_cartoon_bgm(str(WORK_DIR / "bgm.wav"), duration_sec=bgm_duration, seed=seed)
    sfx_wav = generate_transition_sfx(str(WORK_DIR / "sfx.wav"), sfx_type=rng.choice(["pop", "boing", "whoosh"]))

    if n_clips == 1:
        sfx_delay_ms = 1200
    else:
        mid = 1 if n_clips <= 3 else (n_clips // 2)
        trans_sec = sum(clip_durations[:mid]) - (0.15 * mid)
        sfx_delay_ms = max(500, int(trans_sec * 1000))

    # normalize=0 prevents FFmpeg from cutting volume by 1/3; loudnorm hits YouTube's -14 LUFS target
    audio_mix = (
        f"[0:a]volume=1.0[orig];"
        f"[1:a]volume={bgm_vol}[bgm];"
        f"[2:a]adelay={sfx_delay_ms}|{sfx_delay_ms},volume={sfx_vol}[sfx1];"
        "[orig][bgm][sfx1]amix=inputs=3:duration=first:dropout_transition=2:normalize=0,"
        "loudnorm=I=-14:TP=-1.5:LRA=11[final_a]"
    )

    cmd_final = [
        "ffmpeg", "-y",
        "-i", str(stitched),
        "-i", bgm_wav,
        "-i", sfx_wav,
        "-filter_complex", audio_mix,
        "-map", "0:v", "-map", "[final_a]",
        "-map_metadata", "-1",
        "-movflags", "+faststart",
        "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", audio_br, "-shortest",
        str(final_output),
    ]
    subprocess.run(cmd_final, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return final_output, crf_val, approx_duration


# --- YOUTUBE UPLOAD ---

def upload_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    category_id: str,
    publish_at_utc: str,
) -> str:
    youtube = get_youtube_client()
    body = {
        "snippet": {
            "title": title[:95],
            "description": description,
            "tags": tags,
            "categoryId": category_id,
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": publish_at_utc,
            "selfDeclaredMadeForKids": False,  # Strictly 'No, not made for kids'
            "containsSyntheticMedia": False,   # AI Use: No (non-realistic 3D cartoon animation)
        },
    }

    def _run_upload(payload: dict) -> str:
        media = MediaFileUpload(str(video_path), mimetype="video/mp4", chunksize=-1, resumable=True)
        request = youtube.videos().insert(part="snippet,status", body=payload, media_body=media)
        response = None
        while response is None:
            _, response = request.next_chunk()
        return response["id"]

    try:
        return _run_upload(body)
    except HttpError as e:
        if "containsSyntheticMedia" in str(e):
            print("[YouTube Upload Note] API rejected containsSyntheticMedia, retrying without it...")
            body["status"].pop("containsSyntheticMedia", None)
            return _run_upload(body)
        raise


def main():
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
    channel_start_date = get_channel_start_date(history, cycle_date)

    is_off_day, off_weekday, active_slots, phase_label = get_daily_plan(
        cycle_date, channel_seed, daily_mode, channel_start_date
    )
    print(
        f"[Anti-Bot] Event={event_name} | Mode={daily_mode} | Phase={phase_label} | Seed={channel_seed} | "
        f"Start={channel_start_date.isoformat()} | Cycle={cycle_date.isoformat()} ({WEEKDAY_NAMES[cycle_date.weekday()]}) | "
        f"Weekly Off-Day={WEEKDAY_NAMES[off_weekday]} | Active Slots={active_slots} | Current Slot={slot_idx}"
    )

    # Scheduled runs enforce Mon-Fri random off-day, 21-day warm-up / rotate345 slot limits & anti-duplicate guard
    if not is_manual:
        if is_off_day:
            print(f"[Anti-Bot SKIP] Today ({WEEKDAY_NAMES[cycle_date.weekday()]}) is this week's random off-day. Zero uploads.")
            return
        if slot_idx not in active_slots:
            print(f"[Anti-Bot SKIP] Slot {slot_idx} is not selected in today's {len(active_slots)}-video random slot pattern {active_slots}.")
            return
        already_done = any(
            h.get("cycle_date") == cycle_date.isoformat() and h.get("slot_index") == slot_idx
            for h in history
        )
        if already_done:
            print(f"[Anti-Bot SKIP] Slot {slot_idx} for cycle {cycle_date.isoformat()} already uploaded.")
            return

        # Human-like start jitter (1 to 5 minutes) — safe for Private GitHub Actions free minutes
        jitter_sec = random.randint(60, 300)
        print(f"[Anti-Bot Jitter] Sleeping {jitter_sec}s (~{jitter_sec / 60:.1f} min) before starting...")
        time.sleep(jitter_sec)
    else:
        print("[Manual Run] Bypassing off-day, slot limits, and start jitter.")

    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR)
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    tokens = load_hf_tokens()
    exhausted_tokens: set[str] = set()

    concept = pick_concept(history)
    print(f"[Director] Selected Concept: {concept['name']} | Slot #{slot_idx}")

    plan = generate_story_plan(concept, history)
    char_anchor = plan["character_anchor"]
    max_allowed = min(concept.get("max_scenes", 4), 4)
    scenes_to_render = (plan.get("scenes") or [])[:max_allowed]
    if not scenes_to_render:
        raise RuntimeError("Gemini returned an empty scenes list.")

    print(f"[Director] Story Length Decided: {len(scenes_to_render)} scenes (~{round(len(scenes_to_render) * 4.4, 1)}s)")
    category_id, category_name = resolve_category_id(plan.get("category_id"), concept)

    # Clean human-like title (no robotic #Shorts spam) & COPPA-safe description/tags
    clean_title = sanitize_human_title(plan.get("title", "Wait for the ending!"))
    clean_desc = sanitize_text_for_mfk_no(plan.get("description", ""))
    if "#shorts" not in clean_desc.lower():
        clean_desc = f"{clean_desc}\n#3danimation #funnycartoon #shorts".strip()
    clean_tags = sanitize_tags(plan.get("tags"), concept["id"])
    pin_comment = (plan.get("pin_comment") or "Which moment got you? 😄").strip()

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

    unique_filename = make_unique_filename(plan.get("file_slug", ""), concept["id"])
    final_short = WORK_DIR / unique_filename
    render_seed = random.randint(1, 9999999)

    final_short, crf_used, approx_duration = assemble_final_short(
        clip_paths=clip_paths,
        final_output=final_short,
        seed=render_seed,
    )

    publish_utc, publish_ist, lead_minutes = compute_publish_at_utc(
        slot_idx=slot_idx,
        is_manual=is_manual,
        has_explicit_slot=has_explicit_slot,
    )
    video_id = upload_to_youtube(
        video_path=final_short,
        title=clean_title,
        description=clean_desc,
        tags=clean_tags,
        category_id=category_id,
        publish_at_utc=publish_utc,
    )

    history.append({
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "cycle_date": cycle_date.isoformat(),
        "slot_index": slot_idx,
        "concept_id": concept["id"],
        "scene_count": len(clip_paths),
        "approx_duration_sec": approx_duration,
        "category_id": category_id,
        "category_name": category_name,
        "file_name": unique_filename,
        "crf": crf_used,
        "title": clean_title,
        "video_id": video_id,
        "scheduled_utc": publish_utc,
        "lead_minutes": lead_minutes,
        "pin_comment": pin_comment,
    })
    save_history(history)

    print("\n================ UPLOAD & ANTI-BOT SUMMARY ================")
    print(f"Video URL      : https://youtube.com/shorts/{video_id}")
    print(f"Phase          : {phase_label}")
    print(f"Scenes & Length: {len(clip_paths)} scenes (~{approx_duration}s)")
    print(f"Unique File    : {unique_filename} (CRF={crf_used}, bottom-crop, -14 LUFS, metadata stripped)")
    print(f"Title          : {clean_title}")
    print(f"Category       : {category_name} (ID={category_id})")
    print(f"Tags           : {', '.join(clean_tags)}")
    print(f"Scheduled IST  : {publish_ist.strftime('%Y-%m-%d %I:%M %p IST')} ({publish_utc})")
    print(f"Processing Gap : {lead_minutes} min before publish")
    print(f"Made for Kids  : No (selfDeclaredMadeForKids=False)")
    print(f"AI Disclosure  : No (containsSyntheticMedia=False)")
    print(f"Pin Comment    : {pin_comment}")
    print("===========================================================\n")


if __name__ == "__main__":
    main()
