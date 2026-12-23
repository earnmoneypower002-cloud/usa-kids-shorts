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

# Valid USA YouTube Video Category IDs for dynamic visual-based selection
YOUTUBE_CATEGORIES = {
    "1": "Film & Animation",
    "15": "Pets & Animals",
    "23": "Comedy",
    "24": "Entertainment",
}

# --- ANTI-BOT & VIRAL PACING DEFAULTS (Override via GitHub Variables if ever needed) ---
# "viral_growth" (Quality-First 1M+ Growth & 0-View Jail Recovery):
#   Days 1-10  -> 1 Short every 48 hours (gives YouTube 48h testing breath, zero self-cannibalization)
#   Days 11-30 -> 1 Short/day (with 1 random Mon-Fri off-day = 6/week)
#   Day 31+    -> 1-2 ultra-polished Shorts/day (with 1 random Mon-Fri off-day)
# Other options: "ramp1", "ramp2", "rotate345"
DEFAULT_DAILY_MODE = "viral_growth"
DEFAULT_CHANNEL_SEED = 94721  # Unique seed for @PobbleBox

# 4 weekly patterns rotating every 14 days (used only if DAILY_MODE="rotate345")
WEEKLY_PATTERNS = [
    [3, 4, 5, 3, 4, 5, 4],
    [4, 3, 4, 5, 3, 4, 5],
    [5, 4, 3, 4, 5, 5, 4],
    [3, 5, 4, 3, 5, 4, 5],
]

# Maps GitHub cron UTC schedules (9:15 PM to 1:50 AM IST) -> Slot index 0..4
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

# 8 High-Retention, COPPA-Safe All-Ages 3D Comedy Concepts (NO brand words like 'Pixar' that trigger fake watermarks!)
CONCEPTS = [
    {
        "id": "animal_slapstick",
        "name": "3D Animal Instant Spicy/Sour Chaos",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D animal (keep exact same fur color from start to finish — NEVER turn pink/neon or duplicate).",
        "default_category_id": "23",  # Comedy
        "style_guide": "Wordless stylized 3D animated animal comedy (one chubby green frog, otter, or orange kitten). Frame 1 starts mid-bite on a bright red chili or giant sour lemon, instant wide-eyed shock, tiny white steam puffs from ears while fur stays its natural color, comedic splash into a glass of cold milk, and relieved happy burp/smile.",
    },
    {
        "id": "clumsy_chef_kitchen",
        "name": "Tiny 3D Animal Clumsy Chef Disaster",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single tiny 3D animal chef (never add a second animal).",
        "default_category_id": "23",  # Comedy
        "style_guide": "One tiny chubby 3D hamster or fluffy tabby kitten wearing a crisp white chef hat flipping a sizzling giant pancake in a sunlit kitchen. Frame 1 opens mid-flip, comical white flour puff explosion covering its face, the giant pancake flops right onto its head like a hat, and it peeks out proudly holding a tiny fork.",
    },
    {
        "id": "sneaky_snack_heist",
        "name": "Sneaky 3D Animal Cookie Jar Heist",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single sneaky 3D animal (never duplicate or clone).",
        "default_category_id": "23",  # Comedy
        "style_guide": "One playful 3D baby raccoon or chubby squirrel caught mid-reach on a sunny kitchen counter grabbing a giant chocolate chip cookie from a glass jar. Sudden funny wobble as the lid pops up and lands on its head, stuffing giant cheeks full of cookie, then darting away with a cheeky wink.",
    },
    {
        "id": "animal_food_race",
        "name": "Two-Animal Dessert Tug-of-War & Sharing Twist",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY TWO distinct animals ONLY (one golden puppy and one white kitten — never spawn a third).",
        "default_category_id": "15",  # Pets & Animals
        "style_guide": "One golden puppy and one white kitten lunging toward a towering frosted cupcake on a bright wooden table, hilarious slow-motion frosting splat right onto both noses, surprised blink, then bursting into giggles and happily sharing it together.",
    },
    {
        "id": "weather_puddle_comedy",
        "name": "Grumpy Cute Cat vs Personal Mini Raincloud",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single fluffy 3D kitten (never clone or duplicate).",
        "default_category_id": "15",  # Pets & Animals
        "style_guide": "One super-fluffy grumpy 3D kitten in a bright sunny park being chased by a single tiny mischievous grey raincloud pouring right over its head. Tries dodging under a big green leaf, leaf flips inside-out with a splash, then the cloud turns into a tiny rainbow and the kitten happily splashes.",
    },
    {
        "id": "fruit_dino_asmr",
        "name": "Tiny Fruit-Creature Glossy Jelly Crunch ASMR",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D creature (never clone or duplicate).",
        "default_category_id": "1",   # Film & Animation
        "style_guide": "One adorable miniature strawberry-patterned baby dinosaur in a sunlit moss garden biting straight into a giant translucent glossy jelly berry on Frame 1. Satisfying crispy crunching, sparkling juice droplets bouncing off its nose, delighted wiggle dance, and cozy happy belly pat.",
    },
    {
        "id": "cozy_magic_loop",
        "name": "Baby Bunny Magic Wand Backfire",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single white 3D bunny (never duplicate or spawn extra animals).",
        "default_category_id": "24",  # Entertainment
        "style_guide": "One cute 3D white bunny in a sparkly purple magician hat waving a glowing star wand right on Frame 1 at a tiny carrot. Instant comical sparkle burst transforms the carrot into a giant bouncing avalanche of soft pastel marshmallows, bunny bounces once onto the biggest marshmallow and grins happily.",
    },
    {
        "id": "mini_vehicle_mishap",
        "name": "Tiny Animal vs Giant Wobbly Tower",
        "min_scenes": 3,
        "max_scenes": 4,
        "character_limit": "STRICTLY ONLY ONE single cute 3D animal (never clone or add extra characters).",
        "default_category_id": "1",   # Film & Animation
        "style_guide": "One adorable 3D baby duckling or panda balancing a ridiculously tall wobbly stack of colorful donuts on a bright sunny table. Frame 1 shows the stack already tilting dramatically, comical frantic balancing wobble, soft funny tumble into a donut cushion, poking its head right through the middle donut hole.",
    },
]

# CRITICAL: Never put brand names like 'Pixar' or 'Disney' here — they make LTX-2.5 hallucinate fake bottom logos ('Fixmer', 'ttfxker')!
NEGATIVE_PROMPT_SUFFIX = (
    " High-budget stylized 3D CGI animated movie aesthetic, soft subsurface fur lighting, crisp studio "
    "detail, vivid warm colors, rock-solid character proportions and exact original fur color with zero "
    "color shifting, zero cloning, and zero random extra objects appearing. 100% silent characters with "
    "NO speech, NO talking, NO human voice, NO background music — crisp playful cartoon physical sound "
    "effects only. Strictly NO text, NO letters, NO words, NO subtitles, NO captions, NO credits, "
    "NO logos, NO watermarks anywhere in the frame, NO blank staring pauses, NO flickering."
)

# Forbidden tags/hashtags so YouTube keeps 'Not Made for Kids' active
BANNED_KID_TAGS = {
    "nurseryrhymes", "babysongs", "toddlers", "forkids", "kidssongs",
    "babysong", "nurseryrhyme", "toddler", "preschool", "babyvideos",
    "kidslearning", "kidscartoon", "abcsong", "cocomelon",
}

FALLBACK_TAG_POOL = [
    "3d animation", "cute animals", "funny animation", "3d cartoon",
    "animated short", "animal comedy", "cute cartoon", "3d character",
    "funny moments", "wholesome animation", "cgi short", "adorable animals",
    "animated comedy", "short film", "funny pets", "try not to laugh",
]

DESCRIPTION_STYLES = [
    "Write ONE witty 8-12 word reaction sentence + 1 emoji, then a newline and 3 relevant hashtags including #shorts.",
    "Write ONE short playful question to viewers about the twist, then a newline and 3 relevant hashtags including #shorts.",
    "Write TWO brief casual US English lines reacting to the funniest moment, ending with 3 hashtags including #shorts.",
]


# --- ANTI-BOT SCHEDULING & VIRAL GROWTH PACING ENGINE ---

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


def get_channel_start_date(history: list[dict], fallback_date: datetime.date) -> datetime.date:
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
    history: list[dict],
) -> tuple[bool, int, list[int], str]:
    """Returns (is_off_day, off_weekday_index, active_slot_indices, effective_phase_label)."""
    week_idx = get_week_index(cycle_date)
    off_day = get_weekly_off_day(week_idx, channel_seed)
    weekday = cycle_date.weekday()  # Mon=0 .. Sun=6
    rng_day = random.Random(f"{channel_seed}-slots-{cycle_date.isoformat()}")
    mode = (daily_mode or DEFAULT_DAILY_MODE).strip().lower()
    days_active = max(0, (cycle_date - channel_start_date).days)

    # Enforce 1 random day off Mon-Fri; Saturday (5) & Sunday (6) always stay ON
    if weekday < 5 and weekday == off_day:
        return True, off_day, [], "weekly_off_day"

    if mode == "ramp1":
        count = 1
        phase = "ramp1 (1/day)"
    elif mode == "ramp2":
        count = rng_day.choice([1, 2])
        phase = f"ramp2 ({count}/day)"
    elif mode == "viral_growth":
        if days_active < 10:
            # 0-View Jail Recovery: 1 Short every 48 hours (gives YouTube 48h full test window per video)
            last_dates = [
                datetime.date.fromisoformat(h["cycle_date"])
                for h in history
                if h.get("cycle_date")
            ]
            if last_dates and (cycle_date - max(last_dates)).days < 2:
                return True, off_day, [], f"recovery_48h_breath (day {days_active + 1}/10 -> resting 24h)"
            count = 1
            phase = f"recovery_48h (day {days_active + 1}/10 -> 1 Short / 48h)"
        elif days_active < 30:
            # Month-1 Trust Builder: strictly 1 high-retention Short/day (6/week with off-day)
            count = 1
            phase = f"month1_trust (day {days_active + 1}/30 -> 1/day)"
        else:
            # Scale Phase: 1-2 ultra-polished Shorts/day (quality beats spam)
            count = rng_day.choice([1, 2])
            phase = f"viral_scale (day {days_active + 1} -> {count}/day)"
    else:  # rotate345 (3-5/day only if explicitly enabled later)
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

    while target < min_pub:
        target += datetime.timedelta(minutes=1)
    while target.minute in (0, 30):
        target += datetime.timedelta(minutes=1)

    lead_minutes = int(round((target - now_ist).total_seconds() / 60.0))
    target_utc = target.astimezone(datetime.timezone.utc)
    return target_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), target, lead_minutes


# --- AUTH, HISTORY & SELF-IMPROVING ANALYTICS FEEDBACK ---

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


def get_youtube_client():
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


def sync_channel_performance(history: list[dict]) -> str:
    """Safely fetches public stats for past Shorts (if OAuth scope allows) to guide self-improvement."""
    recent = [h for h in history[-20:] if h.get("video_id")]
    if not recent:
        return "No past performance data yet — prioritize instant Frame-1 visual hook and tight 10-14s loop."

    ids = [h["video_id"] for h in recent]
    try:
        youtube = get_youtube_client()
        resp = youtube.videos().list(part="statistics", id=",".join(ids)).execute()
        stats_map = {item["id"]: item.get("statistics", {}) for item in resp.get("items", [])}
        updated = False
        for item in recent:
            st = stats_map.get(item["video_id"])
            if st:
                item["views"] = int(st.get("viewCount", 0))
                item["likes"] = int(st.get("likeCount", 0))
                updated = True
        if updated:
            save_history(history)
            print(f"[Self-Improve] Synced live stats for {len(stats_map)} past Short(s).")
    except Exception as e:
        print(f"[Self-Improve Note] Live stats sync skipped (upload-only scope or API note): {e}")

    scored = [h for h in history[-30:] if isinstance(h.get("views"), int) or isinstance(h.get("editor_score"), int)]
    if not scored:
        return "Focus on instant Frame-1 movement, crisp visual comedy, and zero dead seconds."

    top = sorted(
        scored,
        key=lambda x: (x.get("views", 0), x.get("editor_score", 0)),
        reverse=True,
    )[:3]
    summary_lines = []
    for t in top:
        summary_lines.append(
            f"- '{t.get('title', '')}' (concept={t.get('concept_id')}, "
            f"len={t.get('approx_duration_sec')}s, views={t.get('views', 'n/a')}, "
            f"editor_score={t.get('editor_score', 'n/a')}/10)"
        )
    return "Top recent Shorts on this channel:\n" + "\n".join(summary_lines)


def pick_concept(history: list[dict]) -> dict:
    """Weighted smart selection: avoids last 3 concepts and slightly favors proven top performers."""
    recent_ids = {item.get("concept_id") for item in history[-3:]}
    candidates = [c for c in CONCEPTS if c["id"] not in recent_ids] or CONCEPTS

    # Weight concepts slightly higher if past videos in that concept earned high views or editor_score >= 8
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


def resolve_category_id(raw_category_id, concept: dict) -> tuple[str, str]:
    cand = str(raw_category_id or "").strip()
    if cand in YOUTUBE_CATEGORIES:
        return cand, YOUTUBE_CATEGORIES[cand]
    default_id = concept.get("default_category_id", "1")
    return default_id, YOUTUBE_CATEGORIES.get(default_id, "Film & Animation")


def sanitize_text_for_mfk_no(text: str) -> str:
    cleaned = text or ""
    for tag in BANNED_KID_TAGS:
        cleaned = re.sub(rf"#\s*{re.escape(tag)}\b", "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def sanitize_human_title(title: str) -> str:
    cleaned = sanitize_text_for_mfk_no(title or "Wait for the ending!")
    if random.random() < 0.85:
        cleaned = re.sub(r"\s*#shorts\b", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -|")
    return (cleaned or "Wait for the ending!")[:88]


def sanitize_tags(tags: list[str] | None, fallback_concept: str) -> list[str]:
    target_max = random.randint(5, 9)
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
        if total_chars + len(t) + 1 > 380 or len(result) >= target_max:
            break
        result.append(t)
        seen.add(key)
        total_chars += len(t) + 1
    if not result:
        return ["3d animation", "funny animation", fallback_concept[:20]]
    return result


def make_unique_filename(slug: str, concept_id: str) -> str:
    clean_slug = re.sub(r"[^a-z0-9_]", "", (slug or "").lower().replace(" ", "_").replace("-", "_"))
    clean_slug = re.sub(r"_+", "_", clean_slug).strip("_")[:24]
    if not clean_slug:
        clean_slug = concept_id[:16]
    date_tag = datetime.datetime.now(IST_TZ).strftime("%b%d").lower()
    rand_digits = random.randint(1000, 9999)
    return f"{clean_slug}_{date_tag}_{rand_digits}.mp4"


def get_video_duration(video_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return float(out)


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


# --- GEMINI STORY DIRECTOR (80%+ Swipe-Stopper Hook & Zero Brand-Name Watermarks) ---

def generate_story_plan(concept: dict, history: list[dict], perf_context: str) -> dict:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    recent_titles = [h.get("title", "") for h in history[-25:]]
    default_cat = concept.get("default_category_id", "1")
    min_s = concept.get("min_scenes", 3)
    max_s = concept.get("max_scenes", 4)
    char_limit = concept.get("character_limit", "STRICTLY ONLY ONE single cute 3D animal.")
    desc_style = random.choice(DESCRIPTION_STYLES)

    prompt = f"""
You are a viral 10M-view YouTube Shorts 3D animation director optimizing for a broad all-ages USA audience.
Goal: Achieve 80%+ Viewed-vs-Swiped-Away rate and 100%+ Average View Duration (rewatchable loop).

Selected Concept: {concept['name']}
Creative Direction: {concept['style_guide']}
Character Constraint: {char_limit}
Scene Count: Choose {min_s} or {max_s} sequential 5-second clips (an automated retention editor will trim dead frames afterward to a snappy 10-15s final cut).
Suggested Category ID: "{default_cat}" ({YOUTUBE_CATEGORIES.get(default_cat, 'Film & Animation')})
Past Channel Learning:
{perf_context}
Avoid repeating these recent titles: {recent_titles}

VIRAL RETENTION & ANTI-GLITCH RULES:
1. 0.0-SECOND VISUAL HOOK: Scene 1 MUST start RIGHT IN THE MIDDLE OF ACTION on Frame 1 (mid-bite, mid-flip, mid-slip, mid-spell) with a bright expressive close-up — NEVER start with an empty background, slow walk-in, or blank stare!
2. CONSTANT MOTION & ESCALATION: Every single scene must have clear, funny physical escalation (NO 3-second static staring or repetitive bouncing!). Keep actions simple and physically logical so AI video stays razor sharp.
3. ZERO CLONING, ZERO COLOR-SHIFTING, ZERO RANDOM PROPS: Keep the EXACT same animal species, exact fur color, exact clothing, and exact background across all scenes. Never introduce sudden unrelated objects.
4. NEVER WRITE STUDIO/BRAND NAMES IN VISUAL PROMPTS: Do NOT write the words "Pixar", "Disney", "DreamWorks", or "3D movie title" inside visual_prompt or character_anchor (video AI hallucinates garbled text watermarks when brand names appear). Describe lighting, fur texture, and camera angle instead.
5. 100% WORDLESS PHYSICAL COMEDY: Characters NEVER talk or whisper — specify crisp cartoon physical sound effects only (crunch, splat, boing, splash, whoosh). ZERO on-screen text or subtitles.

HUMAN PACKAGING & COPPA-SAFE METADATA:
6. Title: Ultra-curious 30-48 char US English hook (max 1 emoji, NO #Shorts in title). Make a human want to watch till the end.
7. Description: {desc_style}
   - NEVER use toddler/nursery tags (#nurseryrhymes, #babysongs, #toddlers, #forkids, #preschool).
8. Generate 6-8 natural video-specific SEO tags (lowercase phrases, no # symbol).
9. Provide a 2-word lowercase underscore file_slug (e.g., "hamster_pancake").
10. Choose the best "category_id" strictly from: "1" (Film & Animation), "15" (Pets & Animals), "23" (Comedy), "24" (Entertainment).

Return ONLY valid JSON:
{{
  "file_slug": "two_words",
  "category_id": "{default_cat}",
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
  "description": "Short natural line.\n#3danimation #funnycartoon #shorts",
  "tags": ["tag one", "tag two"],
  "pin_comment": "Short engaging question for viewers? 😄"
}}
"""
    return call_gemini_json(client, prompt, temperature=0.92)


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


def strip_brand_words(text: str) -> str:
    """Strips studio brand names from visual prompts so LTX-2.5 never renders garbled fake logos."""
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


# --- STEP 1: ROUGH CUT ASSEMBLY (Snappy 1.12x Pacing + Safe Bottom Crop) ---

def build_rough_cut(clip_paths: list[Path], seed: int) -> tuple[Path, list[float], int]:
    rng = random.Random(seed)
    crf_val = rng.randint(19, 21)
    sat_val = round(rng.uniform(1.01, 1.07), 2)
    contrast_val = round(rng.uniform(1.00, 1.05), 2)
    sharp_val = round(rng.uniform(0.60, 0.85), 2)
    speed_val = round(rng.uniform(1.10, 1.16), 2)  # Snappy human-edited Shorts pace

    trimmed_clips = []
    clip_durations = []

    for i, clip in enumerate(clip_paths):
        trimmed = WORK_DIR / f"rough_trim_{i}_{rng.randint(100, 999)}.mp4"
        ss_val = round(rng.uniform(0.18, 0.28), 2) if i == 0 else round(rng.uniform(0.12, 0.20), 2)
        dur_val = round(rng.uniform(4.25, 4.60), 2)

        # Top-biased 1.08x-1.11x crop cleanly removes bottom edge artifacts & adds subtle framing variety
        zoom_factor = round(rng.uniform(1.08, 1.11), 3)
        zw = (int(round(1080 * zoom_factor)) // 2) * 2
        zh = (int(round(1920 * zoom_factor)) // 2) * 2
        crop_x = max(0, (zw - 1080) // 2)
        crop_y = max(0, int((zh - 1920) * 0.12))

        # Dynamic subtle punch-in zoom on climax clip (Akash Grow dynamic editing boost)
        if i == len(clip_paths) - 1:
            vf_str = (
                f"setpts=PTS/{speed_val},fps=24,"
                f"scale={zw}:{zh}:flags=lanczos,crop=1080:1920:{crop_x}:{crop_y},"
                f"zoompan=z='min(zoom+0.0008,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=24,"
                f"unsharp=5:5:{sharp_val}:3:3:0.35,eq=saturation={sat_val}:contrast={contrast_val}"
            )
        else:
            vf_str = (
                f"setpts=PTS/{speed_val},fps=24,"
                f"scale={zw}:{zh}:flags=lanczos,crop=1080:1920:{crop_x}:{crop_y},"
                f"unsharp=5:5:{sharp_val}:3:3:0.35,eq=saturation={sat_val}:contrast={contrast_val}"
            )

        cmd = [
            "ffmpeg", "-y",
            "-ss", str(ss_val),
            "-i", str(clip),
            "-t", str(dur_val),
            "-vf", vf_str,
            "-af", f"atempo={speed_val},aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k",
            str(trimmed),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        trimmed_clips.append(trimmed)
        clip_durations.append(get_video_duration(trimmed))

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

    return rough_path, clip_durations, crf_val


# --- STEP 2: GEMINI MULTIMODAL RETENTION VIDEO EDITOR (RealGrow's Exact 10M+ Secret!) ---

def run_gemini_video_editor(
    rough_video: Path,
    rough_duration: float,
    draft_title: str,
    concept: dict,
) -> dict | None:
    """Uploads rough cut so Gemini WATCHES the actual frames, cuts boring pauses, places SFX, and refines title/category."""
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    uploaded = None
    try:
        print(f"[AI Video Editor] Uploading rough cut ({rough_duration:.1f}s) to Gemini for human-like retention audit...")
        uploaded = client.files.upload(file=str(rough_video))

        # Wait until Gemini finishes indexing the short mp4 (~3-10 seconds)
        for _ in range(30):
            file_info = client.files.get(name=uploaded.name)
            state_name = getattr(file_info.state, "name", str(file_info.state)).upper()
            if state_name == "ACTIVE":
                break
            if state_name == "FAILED":
                raise RuntimeError("Gemini file processing failed.")
            time.sleep(2)

        editor_prompt = f"""
You are a ruthless 10M-view YouTube Shorts editor reviewing this {rough_duration:.1f}-second rough cut like a real human viewer scrolling the Shorts feed.

Draft Title: "{draft_title}"
Concept: "{concept['name']}"

YOUR 4 JOBS AFTER WATCHING EVERY SECOND OF THIS VIDEO:
1. RETENTION TRIM (Cut Dead Air & Boring Stares):
   - Identify ONLY the crisp, high-energy segments to KEEP (`keep_segments`, in seconds from 0.0 to {rough_duration:.1f}) so there are ZERO slow pauses, ZERO 2+ second static staring frames, and ZERO repetitive ending loops.
   - Aim for a tight, hyper-engaging final runtime between 8.5s and 14.5s (never cut the story's climax/payoff, and keep segments strictly in chronological order without overlaps).
2. PUNCHY CARTOON SFX TIMING:
   - Based on the TRIMMED timeline (starting from 0.0s of the final kept video), pick 2 to 4 exact timestamps (`sfx_beats`) where a playful cartoon SFX ("pop", "boing", or "whoosh") hits a visual twist, jump, surprise, or climax!
3. TRUE VISUAL CATEGORY & CURIOSITY TITLE:
   - Watch what ACTUALLY happens visually on screen and choose the single best YouTube category ID ("1" Film & Animation, "15" Pets & Animals, "23" Comedy, "24" Entertainment).
   - Improve the title into an irresistible 30-48 char US English curiosity hook (max 1 emoji, NO #Shorts) matching what ACTUALLY happened on screen.
4. HONEST HUMAN QUALITY RATING (1-10):
   - Rate this Short honestly like a human viewer (`quality_score` 1-10) and write a brief 1-sentence `editor_notes` noting any flaw (e.g., watermark, slow beat, glitch) you trimmed or noticed.

Return ONLY valid JSON:
{{
  "keep_segments": [
    {{"start": 0.0, "end": 3.4}},
    {{"start": 4.1, "end": 7.8}},
    {{"start": 8.4, "end": 12.2}}
  ],
  "sfx_beats": [
    {{"time_sec": 3.3, "type": "whoosh"}},
    {{"time_sec": 7.1, "type": "boing"}},
    {{"time_sec": 10.5, "type": "pop"}}
  ],
  "final_title": "Upgraded curiosity title matching actual video 😅",
  "final_category_id": "{concept.get('default_category_id', '23')}",
  "quality_score": 8,
  "editor_notes": "Trimmed 2s blank stare in scene 1 and tightened ending loop."
}}
"""
        result = call_gemini_json(client, [uploaded, editor_prompt], temperature=0.4)
        print(
            f"[AI Video Editor] Audit Complete! Score={result.get('quality_score', 'n/a')}/10 | "
            f"Notes: {result.get('editor_notes', '')}"
        )
        return result

    except Exception as e:
        print(f"[AI Video Editor Note] Falling back to rule-based tight edit ({e})")
        return None
    finally:
        if uploaded is not None:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:
                pass


def sanitize_keep_segments(raw_segments, total_dur: float) -> list[tuple[float, float]]:
    """Validates Gemini keep_segments so FFmpeg never receives invalid or tiny slices."""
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

    kept_total = sum(e - s for s, e in clean)
    if kept_total < 6.5 or not clean:
        return [(0.0, total_dur)]
    return clean


# --- STEP 3: FINAL MASTERING (Retention Cuts + Multi-Beat Cartoon SFX + -14 LUFS Audio) ---

def master_final_short(
    rough_video: Path,
    rough_duration: float,
    keep_segments: list[tuple[float, float]],
    sfx_beats: list[dict],
    final_output: Path,
    crf_val: int,
    seed: int,
) -> tuple[Path, float]:
    rng = random.Random(seed)
    audio_br = rng.choice(["160k", "192k"])
    bgm_vol = round(rng.uniform(0.11, 0.16), 2)

    # Extract each kept high-retention segment cleanly and concat
    seg_files = []
    for idx, (s, e) in enumerate(keep_segments):
        seg_out = WORK_DIR / f"kept_{idx}_{rng.randint(100, 999)}.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-ss", str(s),
                "-to", str(e),
                "-i", str(rough_video),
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

    # Validate & build 2-4 punchy cartoon SFX tracks (RealGrow SFX retention boost!)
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
        # Smart default multi-beat SFX placement across hook, midpoint twist, and climax
        valid_beats = [
            (int(final_dur * 0.28 * 1000), "whoosh"),
            (int(final_dur * 0.62 * 1000), "boing"),
            (int(final_dur * 0.85 * 1000), "pop"),
        ]

    inputs = ["-i", str(tight_cut), "-i", bgm_wav]
    mix_parts = [f"[0:a]volume=1.0[orig]", f"[1:a]volume={bgm_vol}[bgm]"]
    mix_labels = ["[orig]", "[bgm]"]

    for i, (delay_ms, stype) in enumerate(valid_beats):
        sfx_path = generate_transition_sfx(str(WORK_DIR / f"sfx_{i}.wav"), sfx_type=stype)
        inputs.extend(["-i", sfx_path])
        in_idx = 2 + i
        sfx_vol = round(rng.uniform(0.50, 0.68), 2)
        mix_parts.append(f"[{in_idx}:a]adelay={delay_ms}|{delay_ms},volume={sfx_vol}[sfx{i}]")
        mix_labels.append(f"[sfx{i}]")

    # normalize=0 prevents FFmpeg volume collapse; loudnorm hits YouTube's crisp -14 LUFS standard
    audio_filter = (
        ";".join(mix_parts)
        + f";{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=2:normalize=0,"
        + "loudnorm=I=-14:TP=-1.5:LRA=11[final_a]"
    )

    cmd_final = [
        "ffmpeg", "-y", *inputs,
        "-filter_complex", audio_filter,
        "-map", "0:v", "-map", "[final_a]",
        "-map_metadata", "-1",
        "-movflags", "+faststart",
        "-c:v", "libx264", "-preset", "medium", "-crf", str(crf_val), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", audio_br, "-shortest",
        str(final_output),
    ]
    subprocess.run(cmd_final, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return final_output, final_dur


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
        cycle_date, channel_seed, daily_mode, channel_start_date, history
    )
    print(
        f"[Anti-Bot] Event={event_name} | Mode={daily_mode} | Phase={phase_label} | Seed={channel_seed} | "
        f"Start={channel_start_date.isoformat()} | Cycle={cycle_date.isoformat()} ({WEEKDAY_NAMES[cycle_date.weekday()]}) | "
        f"Weekly Off-Day={WEEKDAY_NAMES[off_weekday]} | Active Slots={active_slots} | Current Slot={slot_idx}"
    )

    if not is_manual:
        if is_off_day:
            print(f"[Anti-Bot SKIP] Rest day ({phase_label}). Giving YouTube algorithm clean breathing room.")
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

        # Human-like start jitter (1 to 5 minutes)
        jitter_sec = random.randint(60, 300)
        print(f"[Anti-Bot Jitter] Sleeping {jitter_sec}s (~{jitter_sec / 60:.1f} min) before starting...")
        time.sleep(jitter_sec)
    else:
        print("[Manual Run] Bypassing off-day, slot limits, and start jitter.")

    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR)
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    # Self-improving feedback loop from previous Shorts
    perf_context = sync_channel_performance(history)

    tokens = load_hf_tokens()
    exhausted_tokens: set[str] = set()

    concept = pick_concept(history)
    print(f"[Director] Selected Concept: {concept['name']} | Slot #{slot_idx}")

    plan = generate_story_plan(concept, history, perf_context)
    char_anchor = plan["character_anchor"]
    max_allowed = min(concept.get("max_scenes", 4), 4)
    scenes_to_render = (plan.get("scenes") or [])[:max_allowed]
    if not scenes_to_render:
        raise RuntimeError("Gemini returned an empty scenes list.")

    print(f"[Director] Planned {len(scenes_to_render)} raw clips before AI Retention Editor pass.")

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
    rough_video, _, crf_used = build_rough_cut(clip_paths, render_seed)
    rough_dur = get_video_duration(rough_video)

    # Multimodal AI Retention Audit & Auto-Trim (watches the actual rendered mp4!)
    draft_title = plan.get("title", "Wait for the ending!")
    editor_review = run_gemini_video_editor(rough_video, rough_dur, draft_title, concept)

    if editor_review:
        keep_segments = sanitize_keep_segments(editor_review.get("keep_segments"), rough_dur)
        sfx_beats = editor_review.get("sfx_beats") or []
        chosen_title = editor_review.get("final_title") or draft_title
        chosen_cat_raw = editor_review.get("final_category_id") or plan.get("category_id")
        editor_score = int(editor_review.get("quality_score", 7))
        editor_notes = str(editor_review.get("editor_notes", ""))
    else:
        keep_segments = [(0.0, rough_dur)]
        sfx_beats = []
        chosen_title = draft_title
        chosen_cat_raw = plan.get("category_id")
        editor_score = 7
        editor_notes = "Fallback tight cut used."

    category_id, category_name = resolve_category_id(chosen_cat_raw, concept)
    clean_title = sanitize_human_title(chosen_title)
    clean_desc = sanitize_text_for_mfk_no(plan.get("description", ""))
    if "#shorts" not in clean_desc.lower():
        clean_desc = f"{clean_desc}\n#3danimation #funnycartoon #shorts".strip()
    clean_tags = sanitize_tags(plan.get("tags"), concept["id"])
    pin_comment = (plan.get("pin_comment") or "Which second made you laugh? 😄").strip()

    unique_filename = make_unique_filename(plan.get("file_slug", ""), concept["id"])
    final_short = WORK_DIR / unique_filename

    final_short, final_dur = master_final_short(
        rough_video=rough_video,
        rough_duration=rough_dur,
        keep_segments=keep_segments,
        sfx_beats=sfx_beats,
        final_output=final_short,
        crf_val=crf_used,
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
        "rough_duration_sec": round(rough_dur, 1),
        "approx_duration_sec": final_dur,
        "kept_segments": keep_segments,
        "editor_score": editor_score,
        "editor_notes": editor_notes,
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

    print("\n================ VIRAL DIRECTOR & UPLOAD SUMMARY ================")
    print(f"Video URL      : https://youtube.com/shorts/{video_id}")
    print(f"Phase          : {phase_label}")
    print(f"Retention Trim : {rough_dur:.1f}s rough -> {final_dur:.1f}s tight cut ({len(keep_segments)} segs)")
    print(f"AI Editor Audit: {editor_score}/10 | {editor_notes}")
    print(f"Unique File    : {unique_filename} (CRF={crf_used}, -14 LUFS, multi-SFX, no metadata)")
    print(f"Title          : {clean_title}")
    print(f"Category       : {category_name} (ID={category_id})")
    print(f"Tags           : {', '.join(clean_tags)}")
    print(f"Scheduled IST  : {publish_ist.strftime('%Y-%m-%d %I:%M %p IST')} ({publish_utc})")
    print(f"Processing Gap : {lead_minutes} min before publish")
    print(f"Made for Kids  : No | AI Disclosure: No")
    print(f"Pin Comment    : {pin_comment}")
    print("=================================================================\n")


if __name__ == "__main__":
    main()
