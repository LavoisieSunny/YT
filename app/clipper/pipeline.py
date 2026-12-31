"""
ONE call: link (or file) -> transcript -> best moments -> ratings -> captions-ready words -> post kit.

    paste link
      1. video info (title, thumbnail, length)                            ~2 s
      2. transcript: cache -> YouTube captions (no model) -> local Whisper
      3. moment finder (reads the text; skips intro / ad / disclaimer)    ~1 s
      4. per clip: rating + why + hook title + titles/description/30 hashtags + visual-panel preview
"""
import concurrent.futures
import logging
from pathlib import Path
from typing import Callable, Dict, List, Optional

from app import jobs
from app.clipper.engine import _loudness_per_second, format_timestamp, is_url, probe_video_metadata
from app.clipper.source import download_audio_only
from app.clipper.transcript import (fetch_youtube_captions, load_cached, parse_srt_vtt, save_cached, source_key,
                                    transcribe_audio, whisper_available, devanagari_to_hinglish)
from app.clipper.transcript_tools import build_initial_prompt
from app.clipper.viral import find_moments, tier_for
from app.clipper.visuals import plan_cards_offline
from app.config import BASE_DIR, get_settings
from app.metadata.seo import apply_seo, build_seo
from app.metadata.postkit import build_postkit_ai
from app.utils.ffmpeg_utils import probe_duration, heavy_job

logger = logging.getLogger("clipper.pipeline")


class NoTranscript(RuntimeError):
    pass


def _cache_dir() -> Path:
    d = BASE_DIR / ".clipper_temp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _key_for(source: str) -> str:
    if is_url(source):
        return source_key(source)
    p = Path(source.strip().strip('"'))
    st = p.stat() if p.exists() else None
    return source_key(str(p.resolve()), st.st_size if st else 0, st.st_mtime if st else 0)


def _energy_fn(media: Optional[str]):
    """0..1 loudness of a time range relative to the rest of the video (None when no audio is available)."""
    if not media:
        return None
    try:
        lv = _loudness_per_second(media)
    except Exception:
        return None
    if len(lv) < 30:
        return None
    srt = sorted(lv)
    lo, hi = srt[int(0.10 * (len(srt) - 1))], srt[int(0.90 * (len(srt) - 1))]
    P = [0.0]
    for v in lv:
        P.append(P[-1] + v)

    def at(a: float, b: float) -> float:
        i, j = max(0, int(a)), min(len(lv), int(b) + 1)
        if j <= i:
            return 0.5
        m = (P[j] - P[i]) / (j - i)
        return max(0.0, min(1.0, (m - lo) / max(1e-6, hi - lo)))
    return at


def get_transcript(source: str, meta: Dict, language: Optional[str] = None) -> Dict:
    key = _key_for(source)
    cached = load_cached(key)
    if cached:
        jobs.message("Using the saved transcript")
        return {**cached, "key": key, "audio": None}

    audio: Optional[str] = None
    if is_url(source):
        jobs.message("Reading YouTube captions...")
        tr = fetch_youtube_captions(source, language)
        if tr:
            save_cached(key, tr)
            return {**tr, "key": key, "audio": None}
    else:
        p = Path(source.strip().strip('"'))
        for ext in (".srt", ".vtt", ".en.srt", ".en.vtt"):                 # a subtitle file next to the video wins
            sib = p.with_name(p.stem + ext)
            if sib.exists():
                words = parse_srt_vtt(sib.read_text(encoding="utf-8", errors="replace"))
                if len(words) > 20:
                    tr = {"words": words, "language": language or "en", "source": "subtitle_file"}
                    save_cached(key, tr)
                    return {**tr, "key": key, "audio": str(p)}
        audio = str(p)

    if not whisper_available():
        raise NoTranscript(
            "This video has no usable captions and local transcription is not installed. "
            "Fix: run  pip install faster-whisper  (about 150 MB model downloads on first use), or put a .srt file next to your video.")
    if audio is None:
        with jobs.span(5, 20):
            audio = str(download_audio_only(source, _cache_dir()))
    jobs.message("Transcribing speech on this computer (first run downloads the model)...")
    model = get_settings().get("whisper_model", "base")
    prompt = build_initial_prompt(title=meta.get("title", ""), uploader=meta.get("uploader", ""))
    try:
        with heavy_job(), jobs.span(20, 80):
            tr = transcribe_audio(audio, model, language, on_progress=jobs.report_fraction, initial_prompt=prompt)
    except jobs.Cancelled:
        raise
    except Exception as e:
        logger.warning("Local transcription failed: %s", e)
        raise NoTranscript(
            f"Local transcription failed: {e}. Please ensure internet access to download model '{model}' on first run, "
            "or put a .srt file next to your video.")
    if len(tr["words"]) < 20:
        raise NoTranscript("Almost no speech was detected in this video, so there is nothing to clip.")
    save_cached(key, tr)
    return {**tr, "key": key, "audio": audio}


def analyze(source: str, clip_duration: int = 45, max_clips: int = 6, niche: str = "general",
            seeds: Optional[List[str]] = None, language: Optional[str] = None) -> Dict:
    settings = get_settings()
    api_key = (settings.get("gemini_api_key") or settings.get("anthropic_api_key") or "").strip()
    ig_limit = int(settings.get("ig_hashtag_limit", 5))
    max_clips = 40 if int(max_clips) <= 0 else max(1, min(int(max_clips), 40))
    clip_duration = 90 if int(clip_duration or 0) <= 0 else int(clip_duration)

    jobs.set_running("Reading video info...")
    meta = probe_video_metadata(source)
    with jobs.span(0, 90):
        tr = get_transcript(source, meta, language)
    words = tr["words"]
    total = max(meta["duration"] or 0, words[-1][1] if words else 0)     # never shorter than the transcript itself

    jobs.message("Finding the best moments...")
    media = tr.get("audio") or (None if is_url(source) else str(Path(source.strip().strip('"'))))
    found = find_moments(words, clip_duration, max_clips, total, _energy_fn(media), api_key,
                         {"worship": "worship / sermon", "kids": "kids content", "motivation": "motivation"}.get(niche, ""))
    jobs.report_fraction(1.0)
    for c in found["clips"]:            # score on the original words, then show everything in Hinglish
        c["hook_title"], c["text"] = devanagari_to_hinglish(c["hook_title"]), devanagari_to_hinglish(c["text"])
        c["words"] = [(a, b, devanagari_to_hinglish(t)) for a, b, t in c["words"]]

    out = []
    keep = [c for c in found["clips"] if c["rating"] >= 40] or found["clips"][:1]      # never show filler: weak candidates are hidden
    hidden = len(found["clips"]) - len(keep)
    jobs.message(f"Writing titles, captions and hashtags for {len(keep)} clip(s)...")

    try:                                          # who is in the video, what people search for: once per video
        seo = build_seo(api_key, meta, " ".join(w[2] for w in words[:400]), tr.get("language", "") or "")
    except Exception as e:
        logger.warning("SEO step skipped: %s", e)
        seo = {}

    def _build_kit(idx_clip):
        idx, c = idx_clip
        return idx, apply_seo(build_postkit_ai(api_key, c["hook_title"], c["text"], niche, seeds or [], ig_limit, meta["title"], seo=seo), seo)

    kits: Dict[int, Dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool_exec:
        for idx, kit in pool_exec.map(_build_kit, enumerate(keep)):
            kits[idx] = kit

    for i, c in enumerate(keep):
        rel = [(w[0] - c["start"], w[1] - c["start"], w[2]) for w in c["words"]]
        cards = []   # planned by the AI at render time
        kit = kits[i]
        tier, badge = tier_for(c["rating"])
        pct = lambda x: int(round(100 * max(0.0, min(1.0, x))))
        start, end = round(c["start"], 1), round(c["end"], 1)
        out.append({
            "clip_id": f"clip_{i + 1}", "rank": i + 1, "start_time": start, "end_time": end, "duration": round(end - start, 1),
            "formatted_range": f"{format_timestamp(start)} - {format_timestamp(end)}",
            "virality_score": c["rating"], "tier_name": tier, "tier_badge": badge, "virality_reason": c["reason"],
            "hook_score": pct(c["hook"]), "engagement_score": pct(c["flow"]), "value_score": pct(c["value"]),
            "shareability_score": pct(c["clarity"]), "emotional_peak": pct(c["value"]), "rewatchability": pct(c["focus"]),
            "hook_title": c["hook_title"], "excerpt": c["text"], "word_count": len(c["words"]),
            "visual_preview": [{"kind": k["kind"], "title": (k.get("title") or "")[:40]} for k in cards],
            "postkit": kit, "hashtags": kit["instagram"]["hashtags_limit"], "hashtag_str": " ".join(kit["instagram"]["hashtags_limit"]),
            "subtitle_preview": "",
        })
    best = out[0]["virality_score"] if out else 0
    return {
        "status": "success", "analysis_id": tr["key"], "video_title": meta["title"], "uploader": meta["uploader"],
        "thumbnail": meta["thumbnail"], "source": source, "source_type": meta["source_type"], "total_duration": meta["duration"],
        "formatted_duration": meta["formatted_duration"], "target_clip_length": clip_duration, "engine": found["engine"],
        "analysis_method": "transcript", "transcript_source": tr["source"], "language": tr.get("language", ""),
        "word_count": len(words), "note": found.get("note", "") or (f"{hidden} weaker candidate(s) hidden - only clips scoring 40+ are shown." if hidden else ""),
        "warning": ("No strongly standalone moment was found - the best candidate scores below 55. Try a different clip length "
                    "or edit the hook title before rendering.") if out and best < 55 else "",
        "seo": seo,
        "clips": out,
    }
