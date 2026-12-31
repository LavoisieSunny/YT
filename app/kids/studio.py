"""Kids Rhyme Studio: reference link -> original rhyme (words, music, pictures) -> full video + vertical reels + post guide.

Every step reads and writes <project folder>/project.json, so a run can be resumed, re-cut or driven by an agent (app/agent_tools.py)."""
import json
import logging
import random
import re
import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional

import requests

from app import jobs
from app.clipper.engine import is_url, probe_video_metadata
from app.clipper.source import download_audio_only
from app.clipper.transcript import devanagari_to_hinglish
from app.clipper.uploadpack import write_docx, write_pack
from app.clipper.viral import llm_json
from app.config import get_download_dir, get_settings
from app.kids.analyze import analyze_reference
from app.kids.rhyme_maker import make_music, mix_song
from app.metadata.postkit import build_postkit_ai
from app.safety import BLOCK
from app.utils.branding import add_logo
from app.utils.ffmpeg_utils import find_devanagari_font, probe_duration, run_ffmpeg
from app.utils.names import safe_name
from app.video_studio.engine import assemble_kids_rhyme_video, generate_kids_scene_image

log = logging.getLogger("kids.studio")
DEFAULT_CAST = "Gullu, a small round baby elephant with sky blue skin and yellow dungarees, and Mimi, an orange kitten with a green bow"
NOTES = ("Before you upload: choose 'Yes, it's made for kids' (required for children's content), keep the title and thumbnail honest, "
         "and check YouTube's current disclosure options for AI-generated content.")
ACTION = re.compile(r"\b(clap|jump|dance|wave|spin|stomp|hop|wiggle|shake|tap|nod|sing|hug|march)\b", re.I)


# ----------------------------------------------------------------------------- 1. words + pictures plan
def _lines(raw, characters: str) -> List[Dict]:
    """Lines as {line, scene, action}. Accepts strings, one dict, missing scenes, 'yes'/'true' actions; drops empty lines."""
    out: List[Dict] = []
    for x in ([raw] if isinstance(raw, (dict, str)) else (raw or [])):
        x = {"line": x} if isinstance(x, str) else x
        if not isinstance(x, dict):
            continue
        line = " ".join(str(x.get("line") or x.get("text") or "").split())[:120]
        if line:
            out.append({"line": line, "scene": " ".join(str(x.get("scene") or x.get("image") or "").split())[:240] or f"{characters}: {line}",
                        "action": str(x.get("action")).strip().lower() in ("true", "yes", "1")})
    return out


def clean_plan(p: Dict) -> Dict:
    """Make whatever the AI returned safe to build from: whole rhyme pairs, no blank lines, no unsafe words."""
    if not isinstance(p, dict):
        raise ValueError("The AI answer was not a rhyme plan. Try again.")
    chars = str(p.get("characters") or DEFAULT_CAST)[:300]
    raw = p.get("verses") or []
    if raw and all(isinstance(v, (dict, str)) for v in raw):            # one flat list of lines: cut it into verses of 4
        flat = _lines(raw, chars)
        raw = [flat[i:i + 4] for i in range(0, len(flat), 4)]
    verses = []
    for v in raw:
        ls = _lines(v, chars)
        ls = ls[: len(ls) - len(ls) % 2]                                 # rhyme pairs: an odd last line is dropped
        if len(ls) >= 2:
            verses.append(ls)
    chorus = _lines(p.get("chorus"), chars)[:4]
    if len(chorus) % 2:
        chorus = chorus + chorus[-1:]                                    # a one-line chorus is sung twice
    if not verses or not chorus:
        raise ValueError("The AI rhyme came back incomplete. Try again.")
    if any(BLOCK.search(x["line"] + " " + x["scene"]) for v in verses for x in v + chorus):
        raise ValueError("The lyrics failed the child-safety check. Try again.")
    return {**p, "characters": chars, "verses": verses, "chorus": chorus}


def plan_song(profile: Dict, topic: str, lang: str, n_verses: int, ref_title: str = "") -> Dict:
    key = (get_settings().get("gemini_api_key") or get_settings().get("anthropic_api_key") or "").strip()
    if not key:
        raise ValueError("Add a Gemini or Claude API key in Settings: original lyrics need it.")
    beats = 8 if sorted(profile["phrase_beats"])[len(profile["phrase_beats"]) // 2] >= 6 else 4
    syll = "6-9" if beats == 8 else "4-6"
    theme = topic or f"a brand-new rhyme in the spirit of '{ref_title}' with different words, characters and story"
    prompt = (f"Write a completely ORIGINAL nursery rhyme for ages 2-5 about: {theme}. Mood: {profile['mode']} key, {profile['brightness']}, "
              f"{profile['energy']}. Language: {'simple Hindi in Devanagari' if lang == 'hi' else 'simple English'}. "
              "Never quote or imitate any existing song or its characters. "
              f"Structure: {n_verses} verses of 4 lines (rhyming in pairs) and ONE chorus of 2 catchy lines that repeats after every verse. "
              f"Each line {syll} syllables, easy to sing. One learning goal, one action the child can copy (clap, jump, wave), kind behaviour; "
              "the last verse ends with a calm goodbye. Invent 1-2 friendly recurring characters and describe them ONCE in 'characters' "
              "(colour, clothes, shape) so every picture looks the same. For every line add 'scene': what the picture shows in English, "
              "under 20 words, subject centred, no text in the image. "
              'JSON only: {"title":"max 50 chars","characters":"","verses":[[{"line":"","scene":"","action":false}]],'
              '"chorus":[{"line":"","scene":"","action":false}],"concept":"one word"}')
    p = clean_plan(llm_json(key, prompt, 90))
    p["beats_per_line"] = beats
    p["verses"] = p["verses"][:n_verses]
    return p


def build_timeline(plan: Dict) -> List[Dict]:
    """Verse, chorus, verse, chorus ... Chorus lines reuse the same pictures (children love repetition, and it saves renders)."""
    out: List[Dict] = []
    for vi, verse in enumerate(plan["verses"]):
        for li, x in enumerate(verse):
            out.append({"line": x["line"], "scene": x["scene"], "action": bool(x.get("action")), "img": f"v{vi}_{li}", "chorus": False})
        for li, x in enumerate(plan["chorus"]):
            out.append({"line": x["line"], "scene": x["scene"], "action": bool(x.get("action")), "img": f"c_{li}", "chorus": True})
    return out


# ----------------------------------------------------------------------------- 2. the song
def sing_remote(url: str, plan: Dict, tl: List[Dict], profile: Dict, lang: str, out: Path, seconds: float) -> Optional[Path]:
    """Real singing from the Colab ACE-Step server (colab_song_server.py). None when it is not set up or fails."""
    if not url:
        return None
    lyr, mode = [], None
    for item in tl:
        tag = "[chorus]" if item["chorus"] else "[verse]"
        if tag != mode:
            lyr.append(tag); mode = tag
        lyr.append(item["line"])
    style = (f"children's nursery rhyme, {profile['mode']} key, {profile['brightness']} and cheerful, {profile['energy']}, "
             f"{profile['bpm']} bpm, friendly child-like singing voice, xylophone, ukulele, soft claps, simple repeating melody")
    try:
        r = requests.post(url.rstrip("/") + "/song", timeout=900, json={"prompt": style, "lyrics": "\n".join(lyr), "duration": round(seconds),
                          "bpm": profile["bpm"], "language": "hi" if lang == "hi" else "en"})
        r.raise_for_status()
        out.write_bytes(r.content)
        return out if out.stat().st_size > 10_000 else None
    except Exception as e:
        log.warning("Remote singing failed (%s); using the built-in chant", e)
        return None


# ----------------------------------------------------------------------------- 3. Reels (vertical Shorts)
def _windows(tl: List[Dict], slot: float, lo: float, hi: float) -> List[Dict]:
    n, out = len(tl), []
    m = int(-(-(lo - 1e-6) // slot))
    for k in range(max(2, m + m % 2), int(hi / slot + 1e-6) + 1, 2):       # (14.4 // 2.4 is 5.0 in floating point)              # whole rhyme pairs only
        for a in range(0, n - k + 1, 2):
            win = tl[a:a + k]
            score = (3.0 * sum(x["chorus"] for x in win) / k + 2.0 * sum(x["action"] or bool(ACTION.search(x["line"])) for x in win) / k
                     + (1.5 if a == 0 else 0) + (1.0 if k * slot >= 15 else 0) + (1.5 if all(x["chorus"] for x in win[-2:]) else 0))
            out.append({"a": a, "b": a + k, "score": score,
                        "kind": "chorus loop" if all(x["chorus"] for x in win) else ("hook" if a == 0 else "action")})
    return out


def pick_shorts(tl: List[Dict], slot: float, max_len: float = 30.0, want: int = 3) -> List[Dict]:
    """The best set of `want` non-overlapping 15-30 s windows (chorus, copy-me actions, the hook).
    Chosen together, so all of them fit even in a short song; the minimum length relaxes only when it has to."""
    from itertools import combinations
    hi = min(max_len, max(slot * 4, len(tl) * slot / max(1, want)))
    free = lambda a, b: a["b"] <= b["a"] or b["b"] <= a["a"]
    for lo in (15.0, 10.0, 6.0):
        cands = sorted(_windows(tl, slot, lo, hi), key=lambda c: c["score"], reverse=True)[:40]
        if want <= 3:
            fits = [c for c in combinations(cands, want) if all(free(x, y) for x, y in combinations(c, 2))]
            if fits:
                return sorted(max(fits, key=lambda c: sum(x["score"] for x in c)), key=lambda c: c["a"])
        else:
            picked: List[Dict] = []
            for c in cands:
                if len(picked) < want and all(free(c, q) for q in picked):
                    picked.append(c)
            if len(picked) == want:
                return sorted(picked, key=lambda c: c["a"])
    return []


def _portrait(src: str, dst: Path) -> str:
    from PIL import Image
    im = Image.open(src).convert("RGB")
    w, h = im.size
    cw = int(h * 9 / 16)
    im.crop(((w - cw) // 2, 0, (w - cw) // 2 + cw, h)).save(dst, quality=92)
    return str(dst)


# ----------------------------------------------------------------------------- 4. the steps (each one updates project.json)
MAX_REFERENCE_SECONDS = 600          # one rhyme, not a 3-hour compilation
_AUDIO_VIDEO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".mp4", ".webm", ".mkv", ".mov"}
STEPS = ("Learning the reference", "Writing the rhyme", "Making the song", "Drawing the scenes",
         "Rendering the full video", "Cutting vertical reels", "Writing titles, hashtags and descriptions")


def _step(i: int, text: Optional[str] = None) -> None:
    jobs.message(f"Step {i}/{len(STEPS)}: {text or STEPS[i - 1]}")
    jobs.report_fraction((i - 1) / len(STEPS))


def _save(pod: Path, m: Dict) -> None:
    (pod / "project.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")


def load_project(folder: str) -> Dict:
    return json.loads((Path(folder) / "project.json").read_text(encoding="utf-8"))


def list_projects(root: Path) -> List[Dict]:
    out = []
    for d in root.iterdir() if root.exists() else []:
        if (d / "project.json").exists():
            m = load_project(str(d))
            out.append({"id": d.name, "folder": str(d), "title": m.get("title", d.name), "reels": len(m.get("reels", [])),
                        "modified": int(d.stat().st_mtime), "done": m.get("done", []),
                        "status": m.get("status", "done" if "guide" in m.get("done", []) else "failed"), "error": m.get("error", "")})
    return sorted(out, key=lambda x: x["modified"], reverse=True)


def _times(m: Dict) -> List[float]:
    t = [0.0]
    for d in m["durations"]:
        t.append(t[-1] + d)
    return t


def _step_song(pod: Path, m: Dict, lang: str) -> None:
    assets, tl, prof = pod / "_assets", m["timeline"], m["profile"]
    song = sing_remote(get_settings().get("song_api_url", ""), m["plan"], tl, prof, lang, assets / "sung.wav", m["slot"] * len(tl))
    if song:
        dur = probe_duration(str(song))
        m["durations"], m["engine"], m["song"] = [round(dur / len(tl) * 30) / 30] * len(tl), "ai-singing", song.name
    else:
        music = assets / "music.wav"
        make_music(prof["bpm"], int(len(tl) * m["plan"]["beats_per_line"] / 4), music, random.randint(1, 10 ** 6))
        run = mix_song([{"line": x["line"]} for x in tl], lang, music, m["slot"], assets)
        m["durations"], m["engine"], m["song"] = [m["slot"]] * len(tl), "built-in chant", Path(run).name


def _step_draw(pod: Path, m: Dict, aspect: str) -> None:
    assets, seed = pod / "_assets", random.randint(1000, 999999)
    uniq = list(dict.fromkeys(x["img"] for x in m["timeline"]))
    for n, key in enumerate(uniq, 1):
        _step(4, f"Drawing picture {n}/{len(uniq)}")
        if not (assets / f"{key}.jpg").exists():
            item = next(x for x in m["timeline"] if x["img"] == key)
            generate_kids_scene_image(item["scene"], "3d_pixar", aspect, assets / f"{key}.jpg", character=m["plan"]["characters"], seed=seed)


def render_full(pod: Path, m: Dict) -> Path:
    tl, assets = m["timeline"], pod / "_assets"
    full = pod / f"{m['title']} - Full Video.mp4"
    assemble_kids_rhyme_video([str(assets / f"{x['img']}.jpg") for x in tl], str(assets / m["song"]), full,
                              "\n".join(x["caption"] for x in tl), m["inputs"]["aspect"], durations=m["durations"],
                              groups=[[i] for i in range(len(tl))])
    add_logo(full)
    m["full_video"] = full.name
    return full


def cut_reels(pod: Path, m: Dict, n: int = 3, windows: Optional[List[Dict]] = None) -> List[Dict]:
    """2-3 vertical reels from the finished song. `windows` ([{a, b}] line ranges) lets an agent choose its own."""
    tl, assets, t = m["timeline"], pod / "_assets", _times(m)
    for old in m.get("reels", []):
        (pod / old["file"]).unlink(missing_ok=True)
    picks = windows or pick_shorts(tl, m["slot"], want=max(1, min(int(n), 5)))
    reels = []
    for k, w in enumerate(picks, 1):
        a, b = int(w["a"]), int(w["b"])
        kind = w.get("kind") or "reel"
        _step(6, f"Cutting reel {k}/{len(picks)}")
        clip_audio = assets / f"reel{k}.m4a"
        run_ffmpeg(["-ss", f"{t[a]:.3f}", "-t", f"{t[b] - t[a]:.3f}", "-i", str(assets / m["song"]), "-c:a", "aac", "-b:a", "192k", str(clip_audio)], what="Reel audio")
        imgs = [_portrait(str(assets / f"{x['img']}.jpg"), assets / f"p{k}_{i}.jpg") for i, x in enumerate(tl[a:b])]
        out = pod / f"{m['title']} - Reel {k}.mp4"
        assemble_kids_rhyme_video(imgs, str(clip_audio), out, "\n".join(x["caption"] for x in tl[a:b]), "9:16",
                                  durations=m["durations"][a:b], groups=[[i] for i in range(b - a)])
        add_logo(out)
        reels.append({"file": out.name, "a": a, "b": b, "kind": kind, "seconds": round(t[b] - t[a], 1),
                      "hook": tl[a]["caption"] if kind != "chorus loop" else f"{m['title']}: sing along!"})
    m["reels"] = reels
    return reels


def write_guide(pod: Path, m: Dict) -> None:
    """Titles, taglines, hashtags and descriptions for the full video and every reel: Word guide + upload desk."""
    lyrics = "\n".join(x["caption"] for x in m["timeline"])

    def kit(hook: str, text: str, source: str) -> Dict:
        k = build_postkit_ai("", hook, text, "kids", [], 5, source)
        k["notes"] = NOTES
        return k

    items = [(1, m["full_video"], "Full video", {"hook_title": m["title"], "formatted_range": f"{sum(m['durations']):.0f}s",
                                                 "postkit": kit(m["title"], lyrics, "")})]
    for k, r in enumerate(m["reels"], 2):
        text = "\n".join(x["caption"] for x in m["timeline"][r["a"]:r["b"]])
        items.append((k, r["file"], f"Reel {k - 1}", {"hook_title": r["hook"], "formatted_range": f"{r['seconds']:.0f}s, {r['kind']}",
                                                      "postkit": kit(r["hook"], text, m["title"])}))
    guide = pod / f"{m['title']} - Post Guide.docx"
    write_docx(guide, m["title"], [(i, label, c) for i, _, label, c in items])
    write_pack(pod, [(i, rel, c) for i, rel, _, c in items], m["title"], m["inputs"].get("reference") or "original", "", write_txt=False)
    (pod / "lyrics.txt").write_text(lyrics, encoding="utf-8")
    m.update(guide=guide.name, desk="UPLOAD_DESK.html")


def _check_reference(ref: str) -> None:
    """A link, or an audio/video file inside your user or download folder: never an arbitrary path on the computer."""
    if is_url(ref):
        return
    p = Path(ref).expanduser()
    try:
        p = p.resolve(strict=True)
    except OSError:
        raise ValueError("Reference file not found.")
    roots = [Path.home().resolve(), get_download_dir().resolve()]
    if p.suffix.lower() not in _AUDIO_VIDEO_EXT or not p.is_file() or not any(p == r or r in p.parents for r in roots):
        raise ValueError("Use a YouTube link, or an audio/video file inside your user or download folder.")


def _run(pod: Path, m: Dict) -> None:
    """Runs every step that is not finished yet; saves after each; records where it failed so it can be resumed."""
    inp = m["inputs"]
    stages = (("song", 3, lambda: _step_song(pod, m, inp["lang"])),
              ("draw", 4, lambda: _step_draw(pod, m, inp["aspect"])),
              ("full", 5, lambda: render_full(pod, m)),
              ("reels", 6, lambda: cut_reels(pod, m, inp["reels"])),
              ("guide", 7, lambda: write_guide(pod, m)))
    name = ""
    try:
        for name, n, fn in stages:
            if name in m["done"]:
                continue
            m["status"] = "running"
            _step(n)
            fn()
            m["done"].append(name)
            _save(pod, m)
    except BaseException as e:                                   # includes Cancelled: the project stays resumable
        m.update(status="failed", failed_step=name, error=str(e)[:300])
        _save(pod, m)
        raise
    m.update(status="done", error="")
    m.pop("failed_step", None)
    _save(pod, m)
    jobs.report_fraction(1.0)


def create_project(reference: str, topic: str, lang: str, n_verses: int, aspect: str, reels: int, out_dir: Path, work_root: Path,
                   caption_script: str = "devanagari") -> Dict:
    topic = (topic or "").strip()
    ref = reference.strip().strip('"')
    if (not topic and not ref) or BLOCK.search(topic):
        raise ValueError("Paste a reference link and/or enter a child-friendly topic.")
    if ref:
        _check_reference(ref)
    work = work_root / f"kids_{int(time.time() * 1000)}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        ref_title = ""
        profile = {"bpm": 100, "mode": "major", "brightness": "bright", "energy": "lively", "phrase_beats": [8] * 12,
                   "n_phrases": 0, "structure_source": "standard"}
        _step(1)
        if ref:
            if is_url(ref):
                try:
                    meta = probe_video_metadata(ref)
                except Exception:
                    meta = {}
                if float(meta.get("duration") or 0) > MAX_REFERENCE_SECONDS:
                    raise ValueError("That video is longer than 10 minutes. Paste the link of a single rhyme, not a compilation.")
                ref_title = str(meta.get("title") or "")
            profile = analyze_reference(str(download_audio_only(ref, work)) if is_url(ref) else ref)
        _step(2)
        plan = plan_song(profile, topic, lang, max(1, min(4, n_verses)), ref_title)
        tl = build_timeline(plan)
        # Hindi captions: real Devanagari when the computer has a font for it (Windows: Nirmala UI), otherwise Roman letters
        deva = caption_script == "devanagari" and lang == "hi" and bool(find_devanagari_font())
        for x in tl:
            x["caption"] = x["line"] if (deva or lang != "hi") else devanagari_to_hinglish(x["line"])
        title = safe_name(plan.get("title") or topic or ref_title, 60, "Kids Rhyme")
        pod = out_dir / title
        if pod.exists():
            pod = out_dir / f"{title} {time.strftime('%H%M%S')}"
        (pod / "_assets").mkdir(parents=True, exist_ok=True)
        slot = plan["beats_per_line"] * 60.0 / profile["bpm"]
        m = {"id": pod.name, "title": title, "created": int(time.time()), "status": "running", "done": ["learn", "write"],
             "profile": profile, "plan": plan, "timeline": tl, "slot": slot,
             "inputs": {"reference": ref, "topic": topic, "lang": lang, "verses": n_verses, "aspect": aspect, "reels": reels,
                    "caption_script": "devanagari" if deva else "hinglish"}, "reels": []}
        _save(pod, m)
        _run(pod, m)
        return {**m, "folder": str(pod)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def resume_project(folder: str) -> Dict:
    """Finish a project that stopped part-way (rate limit, lost connection, cancelled). Finished steps are not repeated."""
    pod, m = Path(folder), load_project(folder)
    if m.get("status") != "done" or "guide" not in m.get("done", []):
        _run(pod, m)
    return {**m, "folder": str(pod)}


def recut_reels(folder: str, n: int = 3, windows: Optional[List[Dict]] = None) -> Dict:
    """Re-make the reels (and the guide) of an existing project, e.g. with a different count or chosen line ranges."""
    pod, m = Path(folder), load_project(folder)
    cut_reels(pod, m, n, windows)
    write_guide(pod, m)
    _save(pod, m)
    return {**m, "folder": str(pod)}
