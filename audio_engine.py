import asyncio
import math
import os
import random
import struct
import wave
import edge_tts


def generate_cartoon_bgm(output_wav: str, duration_sec: float = 16.0, seed: int = 0) -> str:
    """Generates a cheerful royalty-free marimba/plucky cartoon melody with slight per-video variation."""
    sample_rate = 44100
    rng = random.Random(seed)

    # Rotate bright pentatonic scales so videos do not share an identical audio fingerprint
    scales = [
        ([523.25, 587.33, 659.25, 783.99, 880.00, 1046.50], [130.81, 146.83, 164.81, 196.00]),  # C major
        ([587.33, 659.25, 739.99, 880.00, 987.77, 1174.66], [146.83, 164.81, 185.00, 220.00]),  # D major
        ([349.23, 392.00, 440.00, 523.25, 587.33, 698.46], [174.61, 196.00, 220.00, 261.63]),   # F major
    ]
    notes_pool, bass_pool = rng.choice(scales)

    step_dur = 0.25 * rng.uniform(0.92, 1.12)
    total_steps = int(duration_sec / step_dur) + 3
    melody = [rng.choice(notes_pool) for _ in range(total_steps)]
    basses = [rng.choice(bass_pool) for _ in range(total_steps)]

    total_samples = int(duration_sec * sample_rate)
    frames = bytearray()

    for i in range(total_samples):
        t = i / sample_rate
        step_idx = int(t / step_dur)
        local_t = t - (step_idx * step_dur)

        env = math.exp(-local_t * 14.0)
        freq = melody[step_idx]
        tone = (
            0.55 * math.sin(2.0 * math.pi * freq * t)
            + 0.25 * math.sin(2.0 * math.pi * (freq * 2.0) * t)
        ) * env

        bass_val = 0.0
        if step_idx % 2 == 0:
            b_env = math.exp(-local_t * 8.0)
            bass_val = 0.35 * math.sin(2.0 * math.pi * basses[step_idx] * t) * b_env

        sample = max(-0.9, min(0.9, (tone + bass_val) * 0.28))
        frames.extend(struct.pack("<h", int(sample * 32767)))

    with wave.open(output_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))

    return output_wav


def generate_transition_sfx(output_wav: str, sfx_type: str = "boing") -> str:
    """Generates crisp cartoon pop/boing/whoosh transition SFX."""
    sample_rate = 44100
    duration = 0.35
    total_samples = int(duration * sample_rate)
    frames = bytearray()

    for i in range(total_samples):
        t = i / sample_rate
        progress = t / duration
        env = math.sin(math.pi * progress) * math.exp(-t * 5.0)

        if sfx_type == "boing":
            freq = 280.0 + 340.0 * progress + 60.0 * math.sin(2 * math.pi * 18 * t)
        elif sfx_type == "pop":
            freq = 420.0 + 580.0 * (progress ** 1.5)
        else:  # whoosh
            freq = 650.0 - 420.0 * progress

        val = math.sin(2.0 * math.pi * freq * t) * env * 0.45
        frames.extend(struct.pack("<h", int(max(-0.95, min(0.95, val)) * 32767)))

    with wave.open(output_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))

    return output_wav


async def _tts_async(text: str, output_mp3: str) -> None:
    communicate = edge_tts.Communicate(
        text=text,
        voice="en-US-AnaNeural",
        rate="+5%",
        pitch="+6Hz",
    )
    await communicate.save(output_mp3)


def generate_english_voiceover(text: str, output_mp3: str) -> str | None:
    """Generates clean US English voiceover for learning/counting Shorts."""
    if not text or not text.strip():
        return None
    try:
        asyncio.run(_tts_async(text.strip(), output_mp3))
        if os.path.exists(output_mp3) and os.path.getsize(output_mp3) > 500:
            return output_mp3
    except Exception as e:
        print(f"[TTS Warning] Could not generate voiceover: {e}")
    return None
