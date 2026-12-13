"""Reference rhyme -> ORIGINAL rhyme. Only the TEMPO is read from the reference: no lyrics, melody, audio or art is reused."""
import json, logging, random, re, shutil, time, wave
from pathlib import Path

import numpy as np
import requests

from app import jobs
from app.clipper.engine import is_url
from app.clipper.source import download_audio_only
from app.clipper.transcript import devanagari_to_hinglish
from app.config import get_settings
from app.safety import BLOCK
from app.utils.ffmpeg_utils import probe_duration, run_ffmpeg
from app.video_studio.engine import assemble_kids_rhyme_video, generate_kids_narrator_speech, generate_kids_scene_image

log = logging.getLogger("kids.rhyme")
SR = 44100
TEMPOS = (80, 96, 100, 120)          # 2 bars = 6 / 5 / 4.8 / 4 s: exact 30 fps frames, so no drift
# Change these once and keep them forever: recurring characters are what children come back for.
CAST = ("Gullu, a small round baby elephant, sky blue skin, yellow dungarees; "
        "Mimi, a little orange kitten with a green bow")


def detect_bpm(path: str, work: Path) -> float:
    pcm = work / "ref.raw"
    run_ffmpeg(["-i", path, "-t", "90", "-ac", "1", "-ar", "11025", "-f", "s16le", str(pcm)], what="Read tempo")
    a = np.frombuffer(pcm.read_bytes(), np.int16).astype(float)
    env = np.array([np.sqrt(np.mean(a[i:i + 256] ** 2)) for i in range(0, len(a) - 256, 256)])
    on = np.maximum(np.diff(env), 0)
    on -= on.mean()
    fps = 11025 / 256
    lags = np.arange(int(fps * 60 / 160), int(fps * 60 / 70) + 1)
    return float(60 * fps / max(lags, key=lambda k: float(np.dot(on[k:], on[:-k]))))


def write_lyrics(topic: str, lang: str, n: int) -> list:
    """-> [{"line": sung words, "scene": English picture description}]"""
    key = (get_settings().get("gemini_api_key") or get_settings().get("anthropic_api_key") or "").strip()
    if not key:
        raise ValueError("Add a Gemini or Claude API key in Settings: original lyrics need it.")
    prompt = (f"Write a completely ORIGINAL nursery rhyme for ages 2-5 about: {topic}. "
              f"Language: {'simple Hindi in Devanagari' if lang == 'hi' else 'simple English'}. Do not quote or imitate any existing song. "
              f"Exactly {n} lines of 4-7 words, rhyming in pairs. Repeat a catchy 2-line chorus. One clear learning goal, "
              "an action the child can copy (clap, jump, wave), kind behaviour, and a calm goodbye in the last 2 lines. "
              f"Characters: {CAST}. For each line also describe the picture in English (under 20 words, no text in image). "
              'Reply ONLY JSON: {"lines":[{"line":"...","scene":"..."}]}')
    if key.startswith("sk-ant"):
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=60,
                          headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                          json={"model": get_settings().get("anthropic_model") or "claude-haiku-4-5", "max_tokens": 2000,
                                "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        text = "".join(b.get("text", "") for b in r.json()["content"])
    else:
        model = get_settings().get("gemini_model") or "gemini-3.8-flash"
        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", timeout=60,
                          headers={"x-goog-api-key": key}, json={"contents": [{"parts": [{"text": prompt}]}]})
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    lines = json.loads(text[text.index("{"): text.rindex("}") + 1])["lines"][:n]
    if not lines or any(BLOCK.search(x["line"] + " " + x["scene"]) for x in lines):
        raise ValueError("The lyrics failed the child-safety check. Try again.")
    return lines


def make_music(bpm: int, bars: int, out: Path, seed: int) -> None:
    """A new backing track every time (random melody), synthesised here so nothing is borrowed."""
    rng = random.Random(seed)
    beat = 60 / bpm
    mix = np.zeros(int(SR * bars * 4 * beat) + SR)

    def add(t, freq, dur, vol, decay):
        x = np.arange(int(SR * dur)) / SR
        env = np.minimum(x * 200, 1) * np.exp(-x * decay) * np.minimum((dur - x) * 100, 1)
        i = int(SR * t)
        mix[i:i + len(x)] += vol * env * np.sin(2 * np.pi * freq * x)

    hz = lambda m: 440 * 2 ** ((m - 69) / 12)
    root = 60 + rng.choice([0, 2, 5, 7])
    chords = [0, 7, 9, 5]
    motif = [[rng.choice([0, 2, 4, 7, 9, 12]) for _ in range(8)] for _ in range(2)]
    for bar in range(bars):
        t, c = bar * 4 * beat, chords[bar % 4]
        for k in range(8):                                     # repeating melody = memorable
            add(t + k * beat / 2, hz(root + 12 + motif[bar % 2][k]), beat * .9, .10, 6)
        for b in range(4):
            add(t + b * beat, hz(root - 24 + c + (7 if b % 2 else 0)), beat * .8, .22, 3)
            if b % 2 == 0:
                add(t + b * beat, 70, .15, .35, 25)            # soft kick
            else:
                add(t + b * beat, 900, .05, .12, 60)           # wood block
    pcm = (np.clip(mix, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())


def mix_song(lines: list, lang: str, music: Path, slot: float, work: Path) -> Path:
    args, chains = ["-i", str(music)], []
    for i, item in enumerate(lines):
        jobs.message(f"Recording line {i + 1}/{len(lines)}")
        v = work / f"v{i}.mp3"
        generate_kids_narrator_speech(item["line"], v, lang=lang)
        tempo = max(0.85, min(1.6, probe_duration(str(v)) / (slot - 0.4)))
        args += ["-i", str(v)]
        chains.append(f"[{i + 1}:a]atempo={tempo:.3f},atrim=0:{slot - 0.15:.2f},aresample={SR},adelay={int((i * slot + .15) * 1000)}:all=1[v{i}]")
    labels = "".join(f"[v{i}]" for i in range(len(lines)))
    chains.append(f"[0:a]volume=0.6[m];[m]{labels}amix=inputs={len(lines) + 1}:normalize=0:duration=first,loudnorm=I=-16:TP=-1.5[o]")
    out = work / "song.m4a"
    run_ffmpeg(args + ["-filter_complex", ";".join(chains), "-map", "[o]", "-t", f"{len(lines) * slot:.2f}",
                       "-c:a", "aac", "-b:a", "192k", str(out)], what="Mix song")
    return out


def make_rhyme(reference: str, topic: str, lang: str, aspect: str, out: Path, work_root: Path, n_lines: int = 12) -> dict:
    topic = (topic or "").strip()
    if not topic or BLOCK.search(topic):
        raise ValueError("Enter a child-friendly topic, e.g. brushing teeth.")
    work = work_root / f"rhyme_{int(time.time() * 1000)}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        bpm, detected = 100, None
        ref = (reference or "").strip().strip('"')
        if ref:
            jobs.message("Listening to the reference tempo...")
            detected = detect_bpm(str(download_audio_only(ref, work)) if is_url(ref) else ref, work)
            t = detected / 2 if detected > 130 else detected
            bpm = min(TEMPOS, key=lambda x: abs(x - t))
        jobs.message("Writing an original rhyme...")
        lines = write_lyrics(topic, lang, n_lines)
        slot, seed = 480 / bpm, random.randint(1, 10 ** 6)
        music = work / "music.wav"
        make_music(bpm, len(lines) * 2, music, seed)
        song = mix_song(lines, lang, music, slot, work)
        images = []
        for i, item in enumerate(lines):
            jobs.message(f"Drawing scene {i + 1}/{len(lines)}")
            images.append(generate_kids_scene_image(item["scene"], "3d_pixar", aspect, work / f"s{i}.jpg", character=CAST, seed=seed))
        captions = [devanagari_to_hinglish(x["line"]) for x in lines]
        jobs.message("Assembling the video...")
        assemble_kids_rhyme_video(images, str(song), out, "\n".join(captions), aspect,
                                  durations=[slot] * len(lines), groups=[[i] for i in range(len(lines))])
        return {"filepath": str(out), "filename": out.name, "bpm": bpm, "detected_bpm": detected, "lyrics": captions}
    finally:
        shutil.rmtree(work, ignore_errors=True)
