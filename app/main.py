import collections
import concurrent.futures
import functools
import json
import hmac
import logging
import mimetypes
import os
import threading
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Header, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.ai_music.client import CloudAIMusicClient, ensure_voice_samples_in_background, get_voice_profiles
from app.audio_studio.mastering import get_worship_presets, master_audio
from app.channels import get_channel, list_channels, save_channels
from app.clipper.engine import (_SUB_STYLES, analyze_long_video_for_viral_clips, clean_clipper_temp, is_url,
                                probe_video_metadata, render_viral_clip)
from app.clipper import pipeline as clip_pipeline
from app.clipper.reel import render_reel
from app.clipper.visuals import plan_cards
from app.kids.rhyme_maker import make_rhyme
from app.kids.studio import create_project, list_projects, load_project, recut_reels, resume_project
from app.clipper.transcript import load_cached as load_transcript, whisper_available
from app.exporter import build_pack
from app.metadata.generator import generate as generate_metadata
from app.metadata.ai_titles import generate_with_ai
from app.thumbnail import make_thumbnail, pick_best_timestamp
from app.trends.radar import autocomplete, search_radar
from app import jobs, projects, tracker, ytdlp_updater
from app.config import (
    DATA_DIR,
    BASE_DIR, BUNDLE_DIR, CACHE_DIR, add_to_history, get_download_dir, get_history, get_settings, save_settings,
)
from app.downloader.engine import cancel_job as cancel_download, fetch_direct_audio_stream, get_job_status, probe_url, start_download_job
from app.utils.names import safe_name
from app.utils.ffmpeg_utils import FFmpegError, FFmpegMissing, IS_MAC, IS_WIN, ffmpeg_available, find_binary, ensure_disk, safe_unlink, probe_duration
from app.video_studio.engine import (
    assemble_kids_rhyme_video, assemble_music_video, clean_temp_storage, generate_ai_scene_image,
    generate_kids_narrator_speech, generate_kids_scene_image, get_kids_styles, get_storage_stats,
    get_temp_dir, trim_media_file, build_synced_narration, mix_voice_music, repeat_video,
)
from app.video_studio.pro_editor import (
    cut_silences, list_assets, mix_sfx_at_timestamps, render_circular_pip, sync_external_audio,
)
from app.worship.lyrics import parse_lrc, to_lrc, to_events, burn_lyrics
from app.worship.loop import extend_audio, make_long_ambient_video
from app.worship.sections import suggest_sections

class RingBufferLogHandler(logging.Handler):
    def __init__(self, capacity: int = 100):
        super().__init__()
        self.buffer = collections.deque(maxlen=capacity)

    def emit(self, record):
        try:
            msg = self.format(record)
            self.buffer.append(msg)
        except Exception:
            pass

_log_handler = RingBufferLogHandler(100)
_log_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
logging.getLogger().addHandler(_log_handler)

app = FastAPI(title="ReelCraft Studio - Creator Media Engine", version="1.2.0")

@app.on_event("startup")
def _startup_cleanup():
    try:
        clean_temp_storage(BASE_DIR)
        clean_clipper_temp(BASE_DIR)
    except Exception:
        pass

# Blocks DNS-rebinding: a malicious web page cannot talk to this local server through a rebinding hostname.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


# NOTE: every endpoint below is a plain `def`, not `async def`.  FastAPI runs those in a worker thread.
# The old `async def` + blocking ffmpeg/yt-dlp calls froze the WHOLE server (progress polling, history,
# even the page itself) for the duration of every render.

# ------------------------------------------------------------------ request models
class ProbeRequest(BaseModel):
    url: str


class DownloadRequest(BaseModel):
    url: str
    format_id: str
    custom_dir: Optional[str] = None


class OpenFileRequest(BaseModel):
    filepath: str


class TransformRequest(BaseModel):
    audio_path: str
    profile_id: str
    pitch_shift: int = 0
    lyrics: Optional[str] = ""
    new_instruments: bool = True
    music_style: str = ""
    background: bool = False
    channel: str = ""


class MasterWorshipRequest(BaseModel):
    audio_path: str
    preset_id: str = "cathedral_worship"
    add_choir: bool = True
    target_lufs: float = -14.0
    output_format: str = "mp3"
    background: bool = False
    channel: str = ""


class MatchTrendingStyleRequest(BaseModel):
    query: str = "worship song"
    region: str = "IN"


class GenerateSceneRequest(BaseModel):
    prompt: str
    aspect_ratio: str = "9:16"


class CreateVideoRequest(BaseModel):
    image_paths: List[str]
    audio_path: str
    aspect_ratio: str = "9:16"
    max_duration: Optional[float] = None
    audio_start_time: float = 0.0
    audio_end_time: Optional[float] = None
    overlays: Optional[List[str]] = None
    background: bool = False
    channel: str = ""


class PromptToVideoRequest(BaseModel):
    prompt: str
    aspect_ratio: str = "9:16"
    scene_count: int = 4
    voice_lang: str = "en"
    burn_subtitles: bool = True
    audio_path: Optional[str] = None
    background: bool = False
    channel: str = ""


class ProVideoEditRequest(BaseModel):
    video_path: str
    external_audio_path: str = ""
    cut_silences: bool = True
    pip_bg_path: str = ""
    pip_side: str = "LR"
    add_sfx: bool = True
    target_lufs: float = -14.0
    background: bool = True
    channel: str = ""


class WorshipLyricVideoRequest(BaseModel):
    image_paths: List[str]
    audio_path: str
    aspect_ratio: str = "9:16"
    audio_start_time: float = 0.0
    audio_end_time: Optional[float] = None
    lyrics_timed: List[Dict[str, Any]]
    overlays: Optional[List[str]] = None
    background: bool = False
    channel: str = ""


class WorshipLongLoopRequest(BaseModel):
    audio_path: str
    minutes: float = 30.0
    slideshow_path: Optional[str] = None
    crossfade: float = 3.0
    background: bool = False
    channel: str = ""


class TrimMediaRequest(BaseModel):
    filepath: str
    start_time: float
    end_time: float
    precise: bool = True          # False = stream copy (instant, lossless, keyframe-snapped)
    background: bool = False
    channel: str = ""


class GenerateKidsSceneRequest(BaseModel):
    prompt: str
    style_id: str = "3d_pixar"
    aspect_ratio: str = "16:9"
    character: str = ""
    seed: Optional[int] = None


class GenerateKidsVoiceoverRequest(BaseModel):
    lyrics: str
    lang: str = "en"


class CreateKidsSyncedVideoRequest(BaseModel):
    image_paths: List[str]
    lines: Optional[List[str]] = None
    lyrics: Optional[str] = None
    bg_music_path: Optional[str] = None
    aspect_ratio: str = "16:9"
    motion_type: str = "playful_bounce"
    subtitle_style: str = "bubbly_yellow"
    burn_subtitles: bool = True
    background: bool = False
    channel: str = ""
    lang: str = "en"


class RepeatVideoRequest(BaseModel):
    filepath: str
    target_minutes: float = 1.0
    background: bool = False
    channel: str = ""


class CreateKidsVideoRequest(BaseModel):
    image_paths: List[str]
    audio_path: str
    lyrics: Optional[str] = None
    aspect_ratio: str = "16:9"
    max_duration: Optional[float] = None
    audio_start_time: float = 0.0
    audio_end_time: Optional[float] = None
    motion_type: str = "playful_bounce"
    subtitle_style: str = "bubbly_yellow"
    burn_subtitles: bool = True
    background: bool = False
    channel: str = ""


class AnalyzeClipperRequest(BaseModel):
    video_source: str
    clip_duration: int = 0          # 0 = any natural length (up to 90 s)
    max_clips: int = 0              # 0 = every strong moment
    channel: str = ""
    language: str = ""            # "" = auto-detect (en, hi, ...)
    mode: str = "transcript"      # "transcript" (reads the content) | "energy" (old loudness-only fallback)
    background: bool = False


class RenderClipperRequest(BaseModel):
    video_source: str
    start_time: float
    duration: float
    reframing_mode: str = "face_track"
    subtitle_style: str = "hormozi_yellow"
    subtitle_text: Optional[str] = None
    hook_title: Optional[str] = None
    burn_hook_banner: bool = True
    background: bool = False
    channel: str = ""
    draft: bool = False
    source_permission: str = "own"
    # --- new reel pipeline (used when analysis_id is sent)
    analysis_id: str = ""
    layout: str = "visual_split"          # visual_split (speaker + diagram cards) | speaker_full
    caption_mode: str = "auto"            # auto (word-synced from transcript) | custom (subtitle_text) | off
    visuals: bool = True


class DownloadAllClipsRequest(BaseModel):
    analysis_id: str
    video_source: str
    video_title: str = ""
    uploader: str = ""
    channel: str = ""
    source_permission: str = "own"
    clips: List[Dict[str, Any]]
    background: bool = True
    top_n: int = 0                  # render only the best N clips (0 = every clip sent)
    min_score: int = 0              # ...and only clips scoring at least this
    guide_only: bool = False        # write the Word guide + upload desk now, render nothing
    seo: Dict[str, Any] = {}        # names / handle / search phrases found during analysis


class MetadataRequest(BaseModel):
    topic: str
    transcript: str = ""
    niche: str = "general"      # worship | kids | motivation | general
    is_short: bool = True
    extra_tags: List[str] = []
    channel: str = ""


class ExportPackRequest(BaseModel):
    channel: str = ""
    video_path: str
    title: str
    description: str
    ig_hashtags: List[str] = []
    yt_hashtags: List[str] = []
    tags_field: str = ""
    thumbnail_path: Optional[str] = None
    music_source: str = "none"
    ai_used: bool = False
    alternatives: List[str] = []


class ThumbnailRequest(BaseModel):
    video_path: str
    text: str = ""
    size: str = "yt"          # "yt" (1280x720) | "cover" (1080x1920)
    at: Optional[float] = None


# ------------------------------------------------------------------ helpers
_MEDIA_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".mp4", ".mkv", ".webm", ".mov", ".m4v",
              ".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp"}


def _allowed_roots() -> List[Path]:
    return [Path.home().resolve(), BASE_DIR.resolve(), BUNDLE_DIR.resolve(), get_download_dir().resolve()]


def _safe_media_path(raw: str) -> Path:
    """The old /api/stream-file served ANY file on disk (path=C:/Users/you/.ssh/id_rsa) to whatever page
    asked, and the history list injected unescaped YouTube titles into the page -> a hostile video title
    could read your files.  Now: media extensions only, and only inside your home / app / download folders."""
    p = Path(raw).expanduser()
    try:
        p = p.resolve(strict=True)
    except Exception:
        raise HTTPException(status_code=404, detail="File not found")
    if p.suffix.lower() not in _MEDIA_EXT or not p.is_file():
        raise HTTPException(status_code=403, detail="Only media files can be accessed")
    if not any(p == r or r in p.parents for r in _allowed_roots()):
        raise HTTPException(status_code=403, detail="File is outside the allowed folders")
    return p


def _reveal(path: Path, select: bool) -> None:
    """Cross-platform, no shell string (the old f'explorer \"{path}\"' was Windows-only and shell-injectable)."""
    if IS_WIN:
        subprocess.Popen(["explorer", f"/select,{path}"] if select else ["explorer", str(path)])
    elif IS_MAC:
        subprocess.Popen(["open", "-R", str(path)] if select else ["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent if select else path)])


def _resolve_audio(raw: str, what: str = "audio") -> str:
    raw = (raw or "").strip().strip('"')
    if raw.lower().startswith(("http://", "https://")):
        try:
            return fetch_direct_audio_stream(raw)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Failed to fetch {what} from URL: {e}")
    if not os.path.exists(raw):
        raise HTTPException(status_code=400, detail=f"{what.capitalize()} file not found on disk")
    return raw


def _fail(e: Exception, code: int = 500):
    if isinstance(e, HTTPException):
        raise e
    if isinstance(e, FFmpegMissing):
        raise HTTPException(status_code=503, detail=str(e))
    raise HTTPException(status_code=code, detail=str(e))


def _history(kind_id: str, title: str, author: str, thumb: str, fmt: str, path: Path, url: str) -> None:
    add_to_history({
        "id": f"{kind_id}_{int(time.time() * 1000)}", "title": title, "author": author, "thumbnail": thumb,
        "format": fmt, "filepath": str(path), "filename": path.name,
        "filesize": path.stat().st_size if path.exists() else 0, "timestamp": time.time(), "url": url,
    })


def _stream_url(p: str) -> str:
    from urllib.parse import quote
    return f"/api/stream-file?path={quote(os.path.abspath(p))}"


# ------------------------------------------------------------------ health & ping
@app.get("/api/ping")
def api_ping():
    """Ultra-fast (0.1ms) ping endpoint for startup detection and process reuse."""
    return {"status": "ok", "app": "reelcraft"}


@functools.lru_cache(maxsize=32)
def _check_module_cached(mod: str) -> bool:
    try:
        __import__(mod)
        return True
    except Exception:
        return False


@app.get("/api/health")
def api_health():
    settings = get_settings()
    yt_key = bool(settings.get("youtube_api_key"))
    ant_key = bool(settings.get("anthropic_api_key"))
    gem_key = bool(settings.get("gemini_api_key"))
    disk_free = round(shutil.disk_usage(str(get_download_dir())).free / 1e9, 1)

    return {
        "status": "ok",
        "version": "1.2.0",
        "ffmpeg": ffmpeg_available(),
        "ffmpeg_path": find_binary("ffmpeg"),
        "yt_dlp": ytdlp_updater.status().get("version", "unknown"),
        "opencv": _check_module_cached("cv2"),
        "faster_whisper": _check_module_cached("faster_whisper"),
        "edge_tts": _check_module_cached("edge_tts"),
        "pywin32": _check_module_cached("win32com"),
        "demucs": _check_module_cached("demucs"),
        "disk_free_gb": disk_free,
        "keys": {"youtube": yt_key, "anthropic": ant_key, "gemini": gem_key},
        "ai_model": settings.get("gemini_model") if gem_key else settings.get("anthropic_model", "offline"),
        "platform": sys.platform,
    }


@app.get("/api/system/pick-file")
def api_system_pick_file(kind: str = "media"):
    from app.desktop_api import pick_file_native
    path = pick_file_native(kind)
    return {"path": path}


@app.get("/api/system/pick-folder")
def api_system_pick_folder():
    from app.desktop_api import pick_folder_native
    path = pick_folder_native()
    return {"path": path}


@app.get("/api/system/log-tail")
def api_system_log_tail(lines: int = 50):
    log_file = BASE_DIR / ".app_data" / "reelcraft.log"
    if log_file.exists():
        try:
            content = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = content[-lines:]
            return {"lines": tail, "text": "\n".join(tail)}
        except Exception:
            pass
    recent = list(_log_handler.buffer)[-lines:]
    return {"lines": recent, "text": "\n".join(recent)}


# ------------------------------------------------------------------ channels
@app.get("/api/channels")
def api_list_channels():
    return list_channels()


@app.post("/api/channels")
def api_save_channels(items: List[dict]):
    try:
        return save_channels(items)
    except Exception as e:
        _fail(e, 400)



# ------------------------------------------------------------------ downloader
@app.post("/api/probe")
def api_probe(req: ProbeRequest):
    url = req.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="Please enter a valid URL.")
    try:
        return probe_url(url)
    except Exception as e:
        _fail(e, 400)


@app.post("/api/download")
def api_download(req: DownloadRequest):
    url = req.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="Invalid URL")
    try:
        return {"job_id": start_download_job(url, req.format_id, req.custom_dir), "status": "started"}
    except Exception as e:
        _fail(e, 400)


@app.get("/api/progress/{job_id}")
def api_progress(job_id: str):
    status = get_job_status(job_id)
    if not status:
        raise HTTPException(status_code=404, detail="Job not found")
    return status


@app.post("/api/download/{job_id}/cancel")
def api_download_cancel(job_id: str):
    if not get_job_status(job_id):
        raise HTTPException(status_code=404, detail="Job not found")
    return {"cancelled": cancel_download(job_id)}


@app.get("/api/history")
def api_history():
    return get_history()


# ------------------------------------------------------------------ system
@app.get("/api/settings")
def api_get_settings():
    s = get_settings()
    for k in ("youtube_api_key", "anthropic_api_key", "gemini_api_key", "pexels_api_key", "pixabay_api_key", "agent_token"):
        s[k + "_set"] = bool(s.get(k))
        s[k] = ""
    return s


@app.post("/api/settings")
def api_save_settings(req: dict):
    try:
        save_settings(req)
        return {"status": "saved", "settings": api_get_settings()}      # same masked view as GET: keys never travel back
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ------------------------------------------------------------------ background jobs
@app.get("/api/jobs/{job_id}")
def api_job(job_id: str):
    j = jobs.get(job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    return j


@app.post("/api/jobs/{job_id}/cancel")
def api_job_cancel(job_id: str):
    return {"cancelled": jobs.cancel(job_id)}


@app.get("/api/system/storage")
def api_storage_stats():
    return get_storage_stats(BASE_DIR, get_download_dir())


@app.post("/api/system/clean-temp")
def api_clean_temp():
    freed = clean_temp_storage(BASE_DIR) + clean_clipper_temp(BASE_DIR)
    if CACHE_DIR.exists():                                   # stream_*.mp3 cache was never cleaned before
        for f in CACHE_DIR.glob("stream_*"):
            try:
                freed += f.stat().st_size
                f.unlink()
            except Exception:
                pass
    return {"status": "cleaned", "freed_mb": round(freed / (1024 * 1024), 2),
            "stats": get_storage_stats(BASE_DIR, get_download_dir())}


@app.post("/api/open-folder")
def api_open_folder():
    folder = get_download_dir()
    _reveal(folder, select=False)
    return {"status": "opened", "folder": str(folder)}


@app.post("/api/open-file")
def api_open_file(req: OpenFileRequest):
    p = _safe_media_path(req.filepath)
    _reveal(p, select=True)
    return {"status": "opened"}


@app.get("/api/stream-file")
def api_stream_file(path: str):
    p = _safe_media_path(path)
    media_type = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
    return FileResponse(str(p), media_type=media_type)


# ------------------------------------------------------------------ worship audio
@app.get("/api/audio/worship-presets")
def api_worship_presets():
    return get_worship_presets()


@app.post("/api/audio/match-trending-style")
def api_match_trending_style(req: MatchTrendingStyleRequest):
    s = get_settings()
    yt_key = (s.get("youtube_api_key") or "").strip()
    if not yt_key:
        raise HTTPException(status_code=400, detail="Add your YouTube API key in Trend Radar / .env first.")
    q = (req.query or "worship song").strip()
    try:
        items = search_radar(yt_key, q, req.region, hours=168, shorts_only=False, max_results=10, cache_dir=CACHE_DIR)
    except Exception as e:
        _fail(e)

    top_tracks = [{"title": it.get("title", ""), "channel": it.get("channel", ""), "vph": it.get("vph", 0)} for it in items[:3]]
    titles_blob = "\n".join(f"- {it.get('title', '')} ({it.get('vph', 0)} views/hr)" for it in items[:6])

    # Default offline heuristic
    low = titles_blob.lower()
    if any(k in low for k in ("acoustic", "unplugged", "piano", "guitar", "prayer", "calm", "peaceful")):
        preset_id, add_choir = "acoustic_devotional", False
        summary = "Trending tracks lean toward intimate acoustic prayer (warm 1.2s room, clear vocals)."
        vid_prompt = "Warm candlelit wooden chapel, soft golden rays, acoustic worship atmosphere"
    elif any(k in low for k in ("gospel", "choir", "praise", "hallelujah", "dance", "jubilee")):
        preset_id, add_choir = "gospel_soul", True
        summary = "Trending tracks lean toward energetic gospel praise & choir harmonies (punchy mids, 2s hall)."
        vid_prompt = "Joyful sunlit cathedral with golden light beams, uplifting worship celebration"
    elif any(k in low for k in ("cinematic", "epic", "hans", "instrument", "orchestra", "glory", "lion")):
        preset_id, add_choir = "cinematic_hans_zimmer", True
        summary = "Trending tracks favor deep cinematic holy edits (rich low-end, 5s wide atmosphere)."
        vid_prompt = "Majestic mountain sunrise above clouds with golden heavenly light rays, epic biblical landscape"
    else:
        preset_id, add_choir = "cathedral_worship", True
        summary = "Trending tracks favor modern Cathedral Worship (Bethel/Elevation style, 4.5s tail & vocal air)."
        vid_prompt = "Peaceful golden hour cross silhouette over calm glowing water, sacred worship sky"

    gem_key = (s.get("gemini_api_key") or "").strip()
    if gem_key and items:
        try:
            import requests as _req
            gmodel = s.get("gemini_model") or "gemini-3.8-flash"
            prompt = (
                f"You are a worship music producer. Based on these trending YouTube songs for '{q}':\n{titles_blob}\n\n"
                "Pick the best matching mastering preset from ONLY: cathedral_worship, cinematic_hans_zimmer, acoustic_devotional, gospel_soul.\n"
                'Reply ONLY with JSON: {"preset_id":"...","add_choir":true,"summary":"max 140 chars explaining the trending sound/beat","video_prompt":"short scenic worship visual description max 120 chars"}'
            )
            r = _req.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{gmodel}:generateContent",
                headers={"x-goog-api-key": gem_key},
                timeout=15,
                json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"}},
            )
            if r.ok:
                txt = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                parsed = json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
                if parsed.get("preset_id") in ("cathedral_worship", "cinematic_hans_zimmer", "acoustic_devotional", "gospel_soul"):
                    preset_id = parsed["preset_id"]
                if isinstance(parsed.get("add_choir"), bool):
                    add_choir = parsed["add_choir"]
                if parsed.get("summary"):
                    summary = str(parsed["summary"])[:180]
                if parsed.get("video_prompt"):
                    vid_prompt = str(parsed["video_prompt"])[:160]
        except Exception:
            pass

    return {
        "preset_id": preset_id,
        "add_choir": add_choir,
        "summary": summary,
        "suggested_video_prompt": vid_prompt,
        "top_tracks": top_tracks,
    }


@app.post("/api/audio/master-worship")
def api_master_worship(req: MasterWorshipRequest):
    input_path = _resolve_audio(req.audio_path)
    out_dir = get_download_dir(req.channel) / "Worship_Masters"

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_disk(out_dir, 2.0)
        try:
            mastered = Path(master_audio(input_path, out_dir, req.preset_id, req.add_choir, req.target_lufs, req.output_format))
            _history("master", mastered.name, "Worship Audio Studio",
                     "https://images.unsplash.com/photo-1511671782779-c97d3d27a1d4?w=600",
                     f"{mastered.suffix[1:]}_worship_master", mastered, req.audio_path)
            return {"status": "success", "filepath": str(mastered), "filename": mastered.name,
                    "stream_url": _stream_url(str(mastered))}
        except Exception as e:
            _fail(e)

    return {"job_id": jobs.submit(work, "Master worship audio")} if req.background else work()


# ------------------------------------------------------------------ voice presets
@app.get("/api/ai/profiles")
def api_ai_profiles():
    return get_voice_profiles()


def _voice_swap_notice(method: str) -> str:
    """Plain-language warning when the new-singer step did not run (the fallbacks only apply a sound preset)."""
    if str(method or "").startswith("colab_seedvc"):
        return ""
    if method == "none_full_mix":
        return "Vocals could not be separated, so a sound preset was applied to the whole song. No new singer was created."
    return "The voice-swap server was not used, so this is a sound preset on the original voice, not a new singer. Start the Colab server and check its address in Settings."


@app.post("/api/ai/transform")
def api_ai_transform(req: TransformRequest):
    src = _resolve_audio(req.audio_path)
    out_dir = get_download_dir(req.channel) / "AI_Covers"
    client = CloudAIMusicClient()

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_disk(out_dir, 2.0)
        try:
            cover = client.generate_ai_cover_colab(
                src, req.profile_id, req.pitch_shift, req.new_instruments, req.music_style, out_dir
            )
            if cover:
                new_song = cover["filepath"]
                method = cover["method"]
            else:
                stems = client.separate_stems_cloud(src, out_dir / "stems")
                new_song = client.transform_voice(stems["vocals"], stems["instrumental"], req.profile_id,
                                                  req.pitch_shift, req.lyrics or "", out_dir)
                method = stems.get("method")
            _history("ai_cover", Path(new_song).name, "AI Cover & Vocal Studio",
                     "https://images.unsplash.com/photo-1511671782779-c97d3d27a1d4?w=600",
                     f"mp3_{method}", Path(new_song), req.audio_path)
            return {"status": "success", "filepath": new_song, "filename": Path(new_song).name,
                    "stem_method": method, "notice": _voice_swap_notice(method), "stream_url": _stream_url(new_song)}
        except Exception as e:
            _fail(e)

    return {"job_id": jobs.submit(work, "Voice transform")} if req.background else work()


# ------------------------------------------------------------------ worship video
@app.post("/api/video/generate-scene")
def api_generate_scene(req: GenerateSceneRequest):
    out_img = get_temp_dir(BASE_DIR) / f"scene_{int(time.time() * 1000)}.jpg"
    try:
        path = generate_ai_scene_image(req.prompt, req.aspect_ratio, out_img)
        return {"status": "success", "image_path": path, "filename": out_img.name}
    except Exception as e:
        _fail(e)


@app.post("/api/video/create")
def api_create_video(req: CreateVideoRequest):
    if not req.image_paths:
        raise HTTPException(status_code=400, detail="At least 1 scene image is required")
    audio_path = _resolve_audio(req.audio_path, "song")          # FIX: resolved path is now what gets used
    for p in req.image_paths:
        if not os.path.exists(p):
            raise HTTPException(status_code=400, detail=f"Scene image missing: {p}")
    out_dir = get_download_dir(req.channel) / "Worship_Videos"
    slug = "Shorts_9x16" if req.aspect_ratio == "9:16" else "Widescreen_16x9"
    out_video = out_dir / f"JesusEdit_{slug}_{int(time.time())}.mp4"

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_disk(out_dir, 2.0)
        try:
            final = Path(assemble_music_video(req.image_paths, audio_path, out_video, req.aspect_ratio,
                                              req.max_duration, req.audio_start_time, req.audio_end_time,
                                              overlays=req.overlays))
            _history("video", final.name, "AI Video Studio", "https://images.unsplash.com/photo-1544816155-12df9643f363?w=600",
                     f"mp4_{req.aspect_ratio}", final, "local://ai-video")
            return {"status": "success", "filepath": str(final), "filename": final.name, "stream_url": _stream_url(str(final))}
        except Exception as e:
            _fail(e)

    return {"job_id": jobs.submit(work, "Worship video assemble")} if req.background else work()


@app.post("/api/video/prompt-to-video")
def api_prompt_to_video(req: PromptToVideoRequest):
    user_prompt = (req.prompt or "").strip()
    if not user_prompt:
        raise HTTPException(status_code=400, detail="Please enter a prompt describing the video you want.")
    n_scenes = max(2, min(6, int(req.scene_count or 4)))
    ratio = "9:16" if req.aspect_ratio == "9:16" else "16:9"
    s = get_settings()
    gem_key = (s.get("gemini_api_key") or "").strip()

    # 1. Plan scene prompts + narration lines (Gemini AI with offline fallback)
    scene_prompts = [f"{user_prompt}, scene {i+1} wide cinematic shot" for i in range(n_scenes)]
    narration_lines = [user_prompt]
    if gem_key:
        try:
            import requests as _req
            gmodel = s.get("gemini_model") or "gemini-3.8-flash"
            lang_name = "Hindi (Devanagari or simple Hinglish)" if req.voice_lang == "hi" else "English"
            plan_prompt = (
                f"Create a {n_scenes}-scene short video storyboard for this user request:\n\"{user_prompt}\"\n\n"
                f"Write {n_scenes} distinct visual image prompts (in English, vivid & specific to the user's request) "
                f"and {n_scenes} short spoken narration lines (in {lang_name}, 8-14 words each, natural and engaging).\n"
                'Reply ONLY with JSON: {"scenes":["..."],"narration":["..."]}'
            )
            r = _req.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{gmodel}:generateContent",
                headers={"x-goog-api-key": gem_key},
                timeout=20,
                json={"contents": [{"parts": [{"text": plan_prompt}]}],
                      "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json"}},
            )
            if r.ok:
                txt = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                parsed = json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
                sc = [str(x).strip() for x in parsed.get("scenes", []) if str(x).strip()]
                nl = [str(x).strip() for x in parsed.get("narration", []) if str(x).strip()]
                if len(sc) >= n_scenes:
                    scene_prompts = sc[:n_scenes]
                if nl:
                    narration_lines = nl[:n_scenes]
        except Exception:
            pass

    if len(narration_lines) < n_scenes and len(narration_lines) == 1:
        parts = [p.strip() for p in re.split(r"[.!?\n]+", user_prompt) if p.strip()]
        narration_lines = parts[:n_scenes] if len(parts) >= 2 else [user_prompt]

    out_dir = get_download_dir(req.channel) / "AI_Videos"
    slug = "Shorts_9x16" if ratio == "9:16" else "Widescreen_16x9"
    out_video = out_dir / f"AIVideo_{slug}_{int(time.time())}.mp4"

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_disk(out_dir, 2.0)
        temp_dir = get_temp_dir(BASE_DIR)
        stamp = int(time.time() * 1000)
        img_paths: List[str] = []
        narration_mp3 = temp_dir / f"pv_narr_{stamp}.mp3"
        try:
            for i, sp in enumerate(scene_prompts):
                jobs.message(f"Generating AI scene {i + 1}/{len(scene_prompts)}...")
                img_file = temp_dir / f"pv_scene_{stamp}_{i}.jpg"
                generate_ai_scene_image(sp, ratio, img_file)
                img_paths.append(str(img_file))

            if req.audio_path and req.audio_path.strip():
                audio_src = _resolve_audio(req.audio_path.strip(), "audio")
                final = Path(assemble_music_video(
                    img_paths, audio_src, out_video, ratio,
                    max_duration=float(n_scenes * 6),
                    overlays=narration_lines if req.burn_subtitles else None,
                ))
            else:
                jobs.message("Generating AI voiceover & syncing scenes...")
                scene_durs, groups = build_synced_narration(narration_lines, len(img_paths), narration_mp3, lang=req.voice_lang)
                final = Path(assemble_kids_rhyme_video(
                    img_paths, str(narration_mp3), out_video, "\n".join(narration_lines), ratio,
                    motion_type="zoom_in", subtitle_style="storybook_white",
                    burn_subtitles=req.burn_subtitles, durations=scene_durs, groups=groups,
                ))

            _history("video", final.name, "AI Prompt Video Studio",
                     "https://images.unsplash.com/photo-1544816155-12df9643f363?w=600",
                     f"mp4_{ratio}", final, "local://prompt-ai-video")
            return {
                "status": "success",
                "filepath": str(final),
                "filename": final.name,
                "stream_url": _stream_url(str(final)),
                "scenes": scene_prompts,
                "narration": narration_lines,
            }
        except Exception as e:
            _fail(e)
        finally:
            safe_unlink(narration_mp3, *[Path(p) for p in img_paths])

    return {"job_id": jobs.submit(work, "Prompt to AI Video")} if req.background else work()


@app.get("/api/assets/library")
def api_assets_library():
    return list_assets()


@app.post("/api/video/pro-edit")
def api_video_pro_edit(req: ProVideoEditRequest):
    vid = _safe_media_path(req.video_path)
    ext_aud = str(_safe_media_path(req.external_audio_path)) if req.external_audio_path.strip() else ""
    pip_bg = str(_safe_media_path(req.pip_bg_path)) if req.pip_bg_path.strip() else ""
    out_dir = get_download_dir(req.channel) / "Pro_Edits"
    out_final = out_dir / f"{vid.stem}_pro_{int(time.time())}.mp4"

    def work():
        ensure_disk(out_dir, 4.0)
        temp_dir = get_temp_dir(BASE_DIR)
        stamp = int(time.time() * 1000)
        tmps: List[Path] = []
        cur = str(vid)
        sil_count = 0
        try:
            if ext_aud:
                jobs.message("Syncing external mic audio via FFT...")
                s1 = temp_dir / f"pro_sync_{stamp}.mp4"
                tmps.append(s1)
                cur = sync_external_audio(cur, ext_aud, s1, temp_dir, req.target_lufs)
            if req.cut_silences:
                jobs.message("Detecting & cutting silences / retakes...")
                s2 = temp_dir / f"pro_cut_{stamp}.mp4"
                tmps.append(s2)
                cur, sil_count = cut_silences(cur, s2)
            if pip_bg:
                jobs.message("Compositing Circular PiP over B-roll / Style...")
                s3 = temp_dir / f"pro_pip_{stamp}.mp4"
                tmps.append(s3)
                cur = render_circular_pip(cur, pip_bg, s3, side=req.pip_side)
            if req.add_sfx:
                jobs.message("Mixing studio transition SFX...")
                dur = probe_duration(cur)
                sfx_ts = [t for t in (1.0, dur * 0.35, dur * 0.7) if t < dur - 0.5]
                mix_sfx_at_timestamps(cur, sfx_ts, out_final)
            else:
                out_final.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cur, out_final)
            _history("video", out_final.name, "Pro Video Editor",
                     "https://images.unsplash.com/photo-1574717024653-61fd2cf4d44d?w=600",
                     "mp4_pro_edit", out_final, str(vid))
            return {
                "status": "success",
                "filepath": str(out_final),
                "filename": out_final.name,
                "silences_removed": sil_count,
                "stream_url": _stream_url(str(out_final)),
            }
        except Exception as e:
            _fail(e)
        finally:
            safe_unlink(*tmps)

    return {"job_id": jobs.submit(work, "Pro Video Edit")} if req.background else work()


@app.get("/api/worship/verses")
def api_worship_verses():
    vf = BUNDLE_DIR / "app" / "data" / "verses.json"
    if not vf.exists():
        return {}
    try:
        return json.loads(vf.read_text(encoding="utf-8"))
    except Exception as e:
        _fail(e)


@app.get("/api/audio/suggest-sections")
def api_audio_suggest_sections(path: str, length: int = 30):
    src = _safe_media_path(path)
    if not src.exists():
        raise HTTPException(status_code=404, detail="Audio file not found")
    try:
        return {"sections": suggest_sections(str(src), length=length)}
    except Exception as e:
        _fail(e)


@app.post("/api/worship/lyric-video")
def api_worship_lyric_video(req: WorshipLyricVideoRequest):
    if not req.image_paths:
        raise HTTPException(status_code=400, detail="At least 1 scene image is required")
    audio_path = _resolve_audio(req.audio_path, "song")
    for p in req.image_paths:
        if not os.path.exists(p):
            raise HTTPException(status_code=400, detail=f"Scene image missing: {p}")
    out_dir = get_download_dir(req.channel) / "Worship_Videos"
    slug = "Shorts_9x16" if req.aspect_ratio == "9:16" else "Widescreen_16x9"
    out_video = out_dir / f"WorshipLyrics_{slug}_{int(time.time())}.mp4"
    w, h = (1080, 1920) if req.aspect_ratio == "9:16" else (1920, 1080)

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_disk(out_dir, 3.0)
        temp_dir = get_temp_dir(BASE_DIR)
        raw_video = temp_dir / f"worship_raw_{int(time.time()*1000)}.mp4"
        try:
            with jobs.span(0, 70):
                assemble_music_video(
                    req.image_paths, audio_path, raw_video, req.aspect_ratio,
                    audio_start_time=req.audio_start_time, audio_end_time=req.audio_end_time,
                    overlays=req.overlays
                )
            dur = probe_duration(str(raw_video))
            shift = req.audio_start_time or 0.0
            adjusted = []
            for item in req.lyrics_timed:
                t = float(item.get("t", 0.0)) - shift
                if 0 <= t <= dur:
                    adjusted.append({"t": t, "text": item.get("text", "")})
            events = to_events(adjusted, dur)
            with jobs.span(70, 100):
                burn_lyrics(str(raw_video), events, str(out_video), w, h)

            _history("worship_lyric", out_video.name, "Worship Lyric Video",
                     "https://images.unsplash.com/photo-1544816155-12df9643f363?w=600",
                     f"mp4_lyric_{req.aspect_ratio}", out_video, "local://worship-lyric-video")
            return {"status": "success", "filepath": str(out_video), "filename": out_video.name, "stream_url": _stream_url(str(out_video))}
        except Exception as e:
            _fail(e)
        finally:
            safe_unlink(raw_video)

    return {"job_id": jobs.submit(work, "Worship lyric video assemble")} if req.background else work()


@app.post("/api/worship/long-loop")
def api_worship_long_loop(req: WorshipLongLoopRequest):
    src = _safe_media_path(req.audio_path)
    if not src.exists():
        raise HTTPException(status_code=404, detail="Audio file not found")
    if req.minutes <= 0 or req.minutes > 180:
        raise HTTPException(status_code=400, detail="Duration must be between 1 and 180 minutes")
    out_dir = get_download_dir(req.channel) / "Worship_Long_Format"
    target_sec = req.minutes * 60.0
    out_audio = out_dir / f"{src.stem}_loop_{int(req.minutes)}m_{int(time.time())}.mp3"
    out_video = out_dir / f"{src.stem}_ambient_{int(req.minutes)}m_{int(time.time())}.mp4" if req.slideshow_path else None

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_disk(out_dir, 6.0)
        try:
            extended_audio = extend_audio(str(src), target_sec, str(out_audio), crossfade=req.crossfade)
            final_path = extended_audio
            if req.slideshow_path and os.path.exists(req.slideshow_path):
                final_path = make_long_ambient_video(req.slideshow_path, extended_audio, str(out_video), target_sec)
                _history("worship_loop", Path(final_path).name, "Long Ambient Video",
                         "https://images.unsplash.com/photo-1519681393784-d120267933ba?w=600",
                         "mp4_long", Path(final_path), f"local://{Path(final_path).name}")
            else:
                _history("worship_loop", Path(final_path).name, "Long Ambient Audio",
                         "https://images.unsplash.com/photo-1519681393784-d120267933ba?w=600",
                         "mp3_long", Path(final_path), f"local://{Path(final_path).name}")

            return {"status": "success", "filepath": str(final_path), "filename": Path(final_path).name, "stream_url": _stream_url(str(final_path))}
        except Exception as e:
            _fail(e)

    return {"job_id": jobs.submit(work, "Worship long loop")} if req.background else work()


# ------------------------------------------------------------------ trimmer
@app.post("/api/media/trim")
def api_trim_media(req: TrimMediaRequest):
    src = _safe_media_path(req.filepath)
    if req.end_time <= req.start_time or req.start_time < 0:
        raise HTTPException(status_code=400, detail="End time must be greater than start time")
    out_dir = get_download_dir(req.channel) / "Trimmed_Cuts"
    out_path = out_dir / f"{src.stem}_cut_{int(req.start_time)}s_to_{int(req.end_time)}s{src.suffix}"

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_disk(out_dir, 2.0)
        try:
            final = Path(trim_media_file(str(src), req.start_time, req.end_time, out_path, req.precise))
            _history("trim", final.name, "Precision Media Cutter", "https://images.unsplash.com/photo-1574717024653-61fd2cf4d44d?w=600",
                     f"cut_{final.suffix[1:]}", final, f"local://{final.name}")
            return {"status": "success", "filepath": str(final), "filename": final.name,
                    "duration": round(req.end_time - req.start_time, 2), "stream_url": _stream_url(str(final))}
        except Exception as e:
            _fail(e)

    return {"job_id": jobs.submit(work, "Trim media")} if req.background else work()


# ------------------------------------------------------------------ kids
class KidsRhymeRequest(BaseModel):
    reference: str = ""
    topic: str
    lang: str = "hi"
    aspect_ratio: str = "16:9"


class KidsStudioRequest(BaseModel):
    reference: str = ""
    topic: str = ""
    lang: str = "hi"
    verses: int = 3
    aspect_ratio: str = "16:9"
    reels: int = 3                      # vertical reels cut from every video (2-3 by default)
    caption_script: str = "devanagari"  # Hindi captions: "devanagari" or "hinglish"


def _kids_root() -> Path:
    return get_download_dir("kids") / "Kids_Rhymes"


def _kids_view(m: Dict[str, Any]) -> Dict[str, Any]:
    pod = Path(m["folder"]) if m.get("folder") else _kids_root() / m["id"]
    return {**m, "folder": str(pod), "full_url": _stream_url(str(pod / m["full_video"])) if m.get("full_video") else "",
            "reels": [{**r, "url": _stream_url(str(pod / r["file"]))} for r in m.get("reels", [])]}


@app.post("/api/kids/studio")
def api_kids_studio(req: KidsStudioRequest):
    def work():
        ensure_disk(_kids_root(), 3.0)
        m = create_project(req.reference, req.topic, req.lang, req.verses, req.aspect_ratio, req.reels, _kids_root(), get_temp_dir(BASE_DIR), req.caption_script)
        full = Path(m["folder"]) / m["full_video"]
        _history("kids_video", full.name, "Kids Rhyme Studio", "", f"mp4_kids_{req.aspect_ratio}", full, "local://kids-rhyme-studio")
        return _kids_view(m)

    return {"job_id": jobs.submit(work, "Kids rhyme studio")}


@app.get("/api/kids/projects")
def api_kids_projects():
    return {"projects": list_projects(_kids_root())}


@app.get("/api/kids/projects/{pid}")
def api_kids_project(pid: str):
    folder = _kids_root() / pid
    if "/" in pid or "\\" in pid or not (folder / "project.json").exists():
        raise HTTPException(404, "Project not found")
    return _kids_view({**load_project(str(folder)), "folder": str(folder)})


_AGENT_COSTLY = {"kids_create_project", "kids_recut_reels", "kids_resume_project", "clipper_analyze", "clipper_download_all"}
_agent_calls: "collections.deque[float]" = collections.deque()
_agent_lock = threading.Lock()


def _agent_guard(name: str, token: str) -> None:
    """Optional AGENT_TOKEN (header X-Agent-Token), an hourly cap on costly tools, and a call log."""
    s = get_settings()
    need = (s.get("agent_token") or "").strip()
    if need and not hmac.compare_digest(token or "", need):
        raise HTTPException(401, "Missing or wrong X-Agent-Token")
    now = time.time()
    with _agent_lock:
        if name in _AGENT_COSTLY:
            while _agent_calls and now - _agent_calls[0] > 3600:
                _agent_calls.popleft()
            limit = max(1, int(s.get("agent_hourly_limit") or 10))
            if len(_agent_calls) >= limit:
                raise HTTPException(429, f"Hourly limit of {limit} costly tool calls reached. Raise agent_hourly_limit in .env if intended.")
            _agent_calls.append(now)
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(DATA_DIR / "agent_calls.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {name}\n")
        except OSError:
            pass


@app.get("/api/agent/tools")
def api_agent_tools(x_agent_token: str = Header(default="")):
    from app.agent_tools import list_tools
    _agent_guard("list_tools", x_agent_token)
    return {"tools": list_tools()}


class AgentCall(BaseModel):
    name: str
    args: Dict[str, Any] = {}


@app.post("/api/agent/call")
def api_agent_call(req: AgentCall, x_agent_token: str = Header(default="")):
    from app.agent_tools import call_tool
    _agent_guard(req.name, x_agent_token)
    try:
        return call_tool(req.name, req.args)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/kids/projects/{pid}/resume")
def api_kids_resume(pid: str):
    folder = _kids_root() / pid
    if "/" in pid or "\\" in pid or not (folder / "project.json").exists():
        raise HTTPException(404, "Project not found")
    return {"job_id": jobs.submit(lambda: _kids_view(resume_project(str(folder))), "Resume kids rhyme")}


class KidsRecutRequest(BaseModel):
    reels: int = 3


@app.post("/api/kids/projects/{pid}/recut")
def api_kids_recut(pid: str, req: KidsRecutRequest):
    folder = _kids_root() / pid
    if "/" in pid or "\\" in pid or not (folder / "project.json").exists():
        raise HTTPException(404, "Project not found")
    return {"job_id": jobs.submit(lambda: _kids_view(recut_reels(str(folder), req.reels)), "Re-cut reels")}


@app.post("/api/kids/rhyme")
def api_kids_rhyme(req: KidsRhymeRequest):
    out = get_download_dir("kids") / "Kids_Rhymes" / f"Rhyme_{int(time.time())}.mp4"

    def work():
        ensure_disk(out.parent, 2.0)
        res = make_rhyme(req.reference, req.topic, req.lang, req.aspect_ratio, out, get_temp_dir(BASE_DIR))
        _history("kids_video", out.name, "Kids Rhyme Maker", "", f"mp4_kids_{req.aspect_ratio}", out, "local://kids-rhyme-maker")
        return {**res, "stream_url": _stream_url(str(out))}

    return {"job_id": jobs.submit(work, "Kids rhyme video")}


@app.get("/api/kids/styles")
def api_kids_styles():
    return get_kids_styles()


@app.post("/api/kids/generate-scene")
def api_kids_generate_scene(req: GenerateKidsSceneRequest):
    prompt = req.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Scene prompt is required")
    out_path = get_download_dir() / "Kids_Scenes" / f"KidsScene_{req.style_id}_{int(time.time() * 1000)}.jpg"
    try:
        saved = generate_kids_scene_image(prompt, req.style_id, req.aspect_ratio, out_path,
                                           character=req.character, seed=req.seed)
        return {"status": "success", "filepath": saved, "filename": out_path.name, "stream_url": _stream_url(saved)}
    except Exception as e:
        _fail(e)


@app.post("/api/kids/generate-voiceover")
def api_kids_generate_voiceover(req: GenerateKidsVoiceoverRequest):
    lyrics = req.lyrics.strip()
    if not lyrics:
        raise HTTPException(status_code=400, detail="Poem lyrics or storyline text is required")
    out_path = get_download_dir() / "Kids_Voiceovers" / f"KidsNarrator_{int(time.time())}.mp3"
    try:
        saved = generate_kids_narrator_speech(lyrics, out_path, lang=req.lang)
        return {"status": "success", "filepath": saved, "filename": out_path.name, "stream_url": _stream_url(saved)}
    except Exception as e:
        _fail(e)


@app.post("/api/kids/synced-video")
def api_kids_synced_video(req: CreateKidsSyncedVideoRequest):
    if not req.image_paths:
        raise HTTPException(status_code=400, detail="At least 1 scene image is required")
    lines = req.lines if req.lines else [ln.strip() for ln in (req.lyrics or "").splitlines() if ln.strip()]
    if not lines:
        raise HTTPException(status_code=400, detail="At least 1 line of lyrics/story is required")
    for p in req.image_paths:
        if not os.path.exists(p):
            raise HTTPException(status_code=400, detail=f"Scene image missing: {p}")

    slug = "Shorts_9x16" if req.aspect_ratio == "9:16" else "Widescreen_16x9"
    out_dir = get_download_dir(req.channel) / "Kids_Rhymes"
    out_video = out_dir / f"KidsRhyme_Synced_{slug}_{int(time.time())}.mp4"
    temp_dir = get_temp_dir(BASE_DIR)
    stamp = int(time.time() * 1000)
    narration_mp3 = temp_dir / f"synced_narr_{stamp}.mp3"

    def work():
        ensure_disk(out_video.parent, 2.0)
        mixed_mp3 = None
        try:
            scene_durs, groups = build_synced_narration(lines, len(req.image_paths), narration_mp3, lang=req.lang)
            audio_for_assemble = str(narration_mp3)
            if req.bg_music_path and os.path.exists(req.bg_music_path):
                mixed_mp3 = temp_dir / f"synced_mix_{stamp}.mp3"
                audio_for_assemble = mix_voice_music(str(narration_mp3), req.bg_music_path, str(mixed_mp3))

            final = Path(assemble_kids_rhyme_video(
                req.image_paths, audio_for_assemble, out_video, "\n".join(lines), req.aspect_ratio,
                durations=scene_durs, groups=groups,
                motion_type=req.motion_type, subtitle_style=req.subtitle_style, burn_subtitles=req.burn_subtitles
            ))
            _history("kids_video", final.name, "Kids Rhyme & Story Studio (Synced)",
                     "https://images.unsplash.com/photo-1596461404969-9ae70f2830c1?w=600",
                     f"mp4_kids_{req.aspect_ratio}", final, "local://kids-synced-video")
            return {"status": "success", "filepath": str(final), "filename": final.name, "stream_url": _stream_url(str(final))}
        except Exception as e:
            _fail(e)
        finally:
            safe_unlink(narration_mp3)
            if mixed_mp3:
                safe_unlink(mixed_mp3)

    return {"job_id": jobs.submit(work, "Kids synced video assemble")} if req.background else work()


@app.post("/api/video/repeat")
def api_video_repeat(req: RepeatVideoRequest):
    src = _safe_media_path(req.filepath)
    if not src.exists():
        raise HTTPException(status_code=404, detail="Source video not found")
    if req.target_minutes <= 0:
        raise HTTPException(status_code=400, detail="Target minutes must be greater than 0")
    out_dir = get_download_dir(req.channel) / "Compilations"
    out_video = out_dir / f"{src.stem}_loop_{int(req.target_minutes)}m_{int(time.time())}.mp4"

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_disk(out_dir, 2.0)
        try:
            final = repeat_video(str(src), req.target_minutes, str(out_video))
            _history("repeat", Path(final).name, "Compilation Looper",
                     "https://images.unsplash.com/photo-1574717024653-61fd2cf4d44d?w=600",
                     "mp4_repeat", Path(final), f"local://{Path(final).name}")
            return {"status": "success", "filepath": str(final), "filename": Path(final).name, "stream_url": _stream_url(str(final))}
        except Exception as e:
            _fail(e)

    return {"job_id": jobs.submit(work, "Repeat video compilation")} if req.background else work()


@app.post("/api/kids/create-video")
def api_kids_create_video(req: CreateKidsVideoRequest):
    if not req.image_paths:
        raise HTTPException(status_code=400, detail="At least 1 scene image is required")
    audio_path = _resolve_audio(req.audio_path, "soundtrack")
    for p in req.image_paths:
        if not os.path.exists(p):
            raise HTTPException(status_code=400, detail=f"Scene image missing: {p}")
    slug = "Shorts_9x16" if req.aspect_ratio == "9:16" else "Widescreen_16x9"
    out_video = get_download_dir(req.channel) / "Kids_Rhymes" / f"KidsRhyme_{slug}_{int(time.time())}.mp4"

    def work():
        ensure_disk(out_video.parent, 2.0)
        try:
            final = Path(assemble_kids_rhyme_video(
                req.image_paths, audio_path, out_video, req.lyrics, req.aspect_ratio, req.max_duration,
                req.audio_start_time, req.audio_end_time, req.motion_type, req.subtitle_style, req.burn_subtitles))
            _history("kids_video", final.name, "Kids Rhyme & Story Studio",
                     "https://images.unsplash.com/photo-1596461404969-9ae70f2830c1?w=600",
                     f"mp4_kids_{req.aspect_ratio}", final, "local://kids-rhyme-video")
            return {"status": "success", "filepath": str(final), "filename": final.name, "stream_url": _stream_url(str(final))}
        except Exception as e:
            _fail(e)

    return {"job_id": jobs.submit(work, "Kids video assemble")} if req.background else work()


# ------------------------------------------------------------------ clipper
@app.post("/api/clipper/analyze")
def api_clipper_analyze(req: AnalyzeClipperRequest):
    source = req.video_source.strip()
    if not source:
        raise HTTPException(status_code=400, detail="Please enter a YouTube URL or local video filepath.")
    ch = get_channel(req.channel)

    def work():
        try:
            if req.mode == "energy":                                   # legacy loudness-only mode (kept for compatibility)
                return analyze_long_video_for_viral_clips(source, req.clip_duration, req.max_clips)
            return clip_pipeline.analyze(source, req.clip_duration, req.max_clips, ch["niche"], ch.get("hashtag_seed", []),
                                         req.language or None)
        except clip_pipeline.NoTranscript as e:
            raise HTTPException(status_code=422, detail=str(e)) if not req.background else RuntimeError(str(e))
        except Exception as e:
            if req.background:
                raise
            _fail(e)

    return {"job_id": jobs.submit(work, "Analyse video")} if req.background else work()


@app.get("/api/clipper/capabilities")
def api_clipper_caps():
    s = get_settings()
    gem_key = bool((s.get("gemini_api_key") or "").strip())
    ant_key = bool((s.get("anthropic_api_key") or "").strip())
    active_model = s.get("gemini_model" if gem_key else "whisper_model", "gemini-3.8-flash")
    return {"whisper": whisper_available(), "claude": ant_key, "gemini": gem_key,
            "ai_active": gem_key or ant_key, "model": active_model}


@app.post("/api/clipper/render")
def api_clipper_render(req: RenderClipperRequest):
    source = req.video_source.strip()
    if not source:
        raise HTTPException(status_code=400, detail="Video source is required.")
    ts = int(time.time() * 1000)
    use_reel = bool(req.analysis_id) and req.reframing_mode in ("face_track", "center_crop", "visual_split", "speaker_full") and req.layout in ("visual_split", "speaker_full", "broll_pip")
    out_path = get_download_dir(req.channel) / "Viral_Clips" / f"Reel_{'draft_' if req.draft else ''}{ts}.mp4"
    notes: List[str] = []
    if req.source_permission == "not_sure":
        notes.append("WARNING: Re-uploading other creators' videos can get the channel demonetised or struck.")

    def work():
        ensure_disk(out_path.parent, 2.0)
        try:
            if use_reel:
                tr = load_transcript(req.analysis_id)
                words = tr["words"] if tr else []
                style = req.subtitle_style if req.subtitle_style in ("karaoke_yellow", "karaoke_green", "mrbeast_green", "tiktok_cyan", "minimal_white", "hormozi_yellow") else "karaoke_yellow"
                if style == "hormozi_yellow":
                    style = "karaoke_yellow"                      # old default name -> new word-highlight style
                res = render_reel(source, req.start_time, req.duration, words, req.hook_title or "", req.layout, style,
                                  req.caption_mode, req.subtitle_text or "", req.visuals, None, out_path, req.draft,
                                  req.reframing_mode != "center_crop", req.burn_hook_banner, notes, BASE_DIR / ".clipper_temp")
                clip = Path(res["path"])
                extra = {"layout": res["layout"], "captions": res["captions"], "cards": res["cards"]}
            else:
                clip = Path(render_viral_clip(source, req.start_time, req.duration, req.reframing_mode, req.subtitle_style,
                                              req.subtitle_text, req.hook_title, req.burn_hook_banner, out_path, BASE_DIR, notes,
                                              draft=req.draft, source_permission=req.source_permission))
                extra = {}
            if not req.draft:
                _history("clipper", req.hook_title or clip.name, "Viral Shorts & Reels Clipper",
                         "https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=600", "mp4_9x16_reel", clip, source)
            transcript, clean_notes = "", []
            for n in notes:
                if n.startswith("Transcript: "):
                    transcript = n[len("Transcript: "):]
                else:
                    clean_notes.append(n)
            return {"status": "success", "filepath": str(clip), "filename": clip.name,
                    "stream_url": _stream_url(str(clip)), "notes": clean_notes, "transcript": transcript, "draft": req.draft, **extra}
        except Exception as e:
            if req.background:
                raise
            _fail(e)

    return {"job_id": jobs.submit(work, "Reel render")} if req.background else work()


def _write_post_guide(out_dir: Path, req, source: str, creator: str, entries, failed: Dict[int, str]) -> Path:
    """Word guide: names to tag, titles, descriptions, hashtags for every clip. Written before rendering starts."""
    from docx import Document
    seo = req.seo or {}
    handle = seo.get("handle") or ("@" + re.sub(r"[^A-Za-z0-9_.]", "", creator) if creator else "")
    doc = Document()
    doc.add_heading(req.video_title or out_dir.name, level=0)
    if req.source_permission != "own":
        doc.add_paragraph(_RIGHTS_NOTE).runs[0].bold = True
    meta_p = doc.add_paragraph()
    meta_p.add_run("Original Creator / Channel: ").bold = True
    meta_p.add_run(f"{creator} ({handle})\n")
    if seo.get("people"):
        meta_p.add_run("People in the video (use their names in titles and tag them): ").bold = True
        meta_p.add_run(", ".join(p["name"] for p in seo["people"]) + "\n")
    if seo.get("phrases"):
        meta_p.add_run("What people search for (YouTube suggestions): ").bold = True
        meta_p.add_run("; ".join(seo["phrases"][:8]) + "\n")
    meta_p.add_run("Source Link: ").bold = True
    meta_p.add_run(f"{source}\n")
    meta_p.add_run("Total Reels: ").bold = True
    meta_p.add_run(str(len(entries)))
    from app.clipper.uploadpack import checklist_rules
    if checklist_rules():
        doc.add_heading("Before you upload (your playbook)", level=2)
        for rule in checklist_rules():
            doc.add_paragraph(rule, style="List Bullet")
    for idx, fname, c in entries:
        kit = c.get("postkit") or {}
        yt, ig = kit.get("youtube") or {}, kit.get("instagram") or {}
        all_tags = kit.get("hashtags_30") or c.get("hashtags") or []
        doc.add_heading(f"Reel {idx:02d}: {c.get('hook_title') or fname}", level=1)
        p = doc.add_paragraph()
        p.add_run("Video File: ").bold = True
        p.add_run(f"{fname}  ({c.get('formatted_range', '')})\n")
        if idx in failed:
            p.add_run("This video failed to render: ").bold = True
            p.add_run(f"{failed[idx]}. The text below is still valid; render it again from the app.\n")
        p.add_run("Whom to Tag / Credit: ").bold = True
        p.add_run(f"{creator} ({handle}); " + ", ".join(x["name"] for x in seo.get("people", [])[:3]) + "\n")
        doc.add_heading("Video Titles (best first)", level=2)
        for t in (yt.get("titles") or [c.get("hook_title") or fname]):
            doc.add_paragraph(str(t), style="List Bullet")
        if ig.get("hooks"):
            doc.add_heading("Instagram Hook Lines", level=2)
            for hk in ig["hooks"]:
                doc.add_paragraph(str(hk), style="List Bullet")
        doc.add_heading("YouTube Description", level=2)
        doc.add_paragraph(str(yt.get("description") or ""))
        doc.add_heading("Instagram Caption", level=2)
        doc.add_paragraph(str(ig.get("caption") or ""))
        if yt.get("pinned_comment"):
            doc.add_heading("Pinned Comment", level=2)
            doc.add_paragraph(str(yt["pinned_comment"]))
        doc.add_heading("Hashtags & Tags", level=2)
        hp = doc.add_paragraph()
        hp.add_run(f"All Hashtags ({len(all_tags)}): ").bold = True
        hp.add_run(" ".join(str(x) for x in all_tags) + "\n")
        hp.add_run("YouTube Tags Field: ").bold = True
        hp.add_run(str(yt.get("tags_field") or ""))
    path = out_dir / "All_Reels_Post_Guide.docx"
    doc.save(str(path))
    return path


_RIGHTS_NOTE = ("Rights check: this video is not marked as your own. Get written permission from the creator before you upload these clips; "
                "crediting them is not a licence, and a claim or strike can follow without it.")


class LearnStyleRequest(BaseModel):
    url: str
    background: bool = True


@app.post("/api/clipper/learn-style")
def api_learn_style(req: LearnStyleRequest):
    """Measure a reference video's editing style (cuts, punch-ins, captions, layout, loudness, pauses) and propose settings."""
    from app.clipper.stylelearn import analyze_style, recommend
    from app.clipper.source import download_full_video
    from app.clipper.transcript import fetch_youtube_captions
    from app.kids.studio import _check_reference

    first = req.url.strip().strip('"')
    if first and not is_url(first):                      # a bad file path is a clean 400, not a crash inside the job
        try:
            _check_reference(first)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    def work():
        src = req.url.strip().strip('"')
        if not src:
            raise ValueError("Paste a video link or a file path.")
        title, words = Path(src).stem, None
        if is_url(src):
            jobs.message("Reading the video details...")
            meta = probe_video_metadata(src)
            if float(meta.get("duration") or 0) > 1500:
                raise ValueError("Pick a shorter reference (under 25 minutes): a Short or a reel works best.")
            title = str(meta.get("title") or title)
            jobs.message("Downloading a small copy to measure...")
            path = download_full_video(src, BASE_DIR / ".clipper_temp", max_height=480)
            try:
                cap = fetch_youtube_captions(src)
                words = cap["words"] if cap else None
            except Exception:
                words = None
        else:
            path = Path(src)
        jobs.message("Measuring cuts, captions, layout, loudness and pauses...")
        metrics = analyze_style(str(path), words)
        return {"title": title, "metrics": metrics, "recommendation": recommend(metrics)}

    return {"job_id": jobs.submit(work, "Learn edit style")} if req.background else work()


# ------------------------------------------------------------------ viral playbook
class PlaybookLearnRequest(BaseModel):
    url: str = ""
    text: str = ""
    title: str = ""
    background: bool = True


class PlaybookSaveRequest(BaseModel):
    rules: List[Dict[str, Any]]
    source: str = ""


class PlaybookToggleRequest(BaseModel):
    enabled: bool


@app.get("/api/playbook")
def api_playbook():
    from app.clipper import playbook
    return {"rules": playbook.load(), "areas": list(playbook.AREAS)}


@app.post("/api/playbook/learn")
def api_playbook_learn(req: PlaybookLearnRequest):
    """Candidate rules from a video's captions or from pasted text. Nothing is saved until the user picks the rules to keep."""
    from app.clipper import playbook
    from app.clipper.transcript import fetch_youtube_captions
    key = (get_settings().get("gemini_api_key") or get_settings().get("anthropic_api_key") or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Add a Gemini or Claude API key in Settings first.")
    if not req.url.strip() and len(req.text.strip()) < 200:
        raise HTTPException(status_code=400, detail="Paste a video link, or paste the transcript / your notes (a few paragraphs).")

    def work():
        title, text = req.title.strip(), req.text.strip()[:200_000]
        if not text:
            jobs.message("Reading the video's captions...")
            cap = fetch_youtube_captions(req.url.strip())
            if not cap or not cap.get("words"):
                raise ValueError("No captions were found for that video. Paste its transcript or your notes instead.")
            text = " ".join(w[2] for w in cap["words"])
            try:
                title = title or str(probe_video_metadata(req.url.strip()).get("title") or "")
            except Exception:
                pass
        jobs.message("Finding the concrete rules...")
        return {"title": title, "source": req.url.strip() or title, "rules": playbook.extract_rules(key, text, title)}

    return {"job_id": jobs.submit(work, "Learn viral playbook")} if req.background else work()


@app.post("/api/playbook/save")
def api_playbook_save(req: PlaybookSaveRequest):
    from app.clipper import playbook
    return {"rules": playbook.add_rules(req.rules[:60], req.source)}


@app.post("/api/playbook/{rid}/toggle")
def api_playbook_toggle(rid: str, req: PlaybookToggleRequest):
    from app.clipper import playbook
    if not playbook.set_enabled(rid, req.enabled):
        raise HTTPException(status_code=404, detail="Rule not found")
    return {"status": "ok"}


@app.delete("/api/playbook/{rid}")
def api_playbook_delete(rid: str):
    from app.clipper import playbook
    if not playbook.delete(rid):
        raise HTTPException(status_code=404, detail="Rule not found")
    return {"status": "deleted"}


@app.post("/api/clipper/apply-style")
def api_apply_style(req: dict):
    allowed_caption = set(_SUB_STYLES) | {""}
    zoom = max(0, min(20, int(req.get("style_zoom_every", 8))))
    pct = max(2, min(20, int(req.get("style_zoom_percent", 8))))
    cap = str(req.get("style_caption_style", ""))
    lay = str(req.get("style_layout", ""))
    if cap not in allowed_caption or lay not in ("", "visual_split", "speaker_full", "broll_pip"):
        raise HTTPException(status_code=400, detail="Unknown caption style or layout")
    save_settings({"style_zoom_every": zoom, "style_zoom_percent": pct, "style_caption_style": cap, "style_layout": lay})
    return {"status": "applied", "style_zoom_every": zoom, "style_zoom_percent": pct, "style_caption_style": cap, "style_layout": lay}


@app.get("/api/clipper/folders")
def api_clipper_folders(channel: str = ""):
    base = get_download_dir(channel)
    found = []
    for d in base.iterdir():
        if d.is_dir() and (d / "UPLOAD_DESK.html").exists():
            found.append({"name": d.name, "path": str(d), "clips": sum(1 for _ in d.glob("*/*.mp4")), "modified": int(d.stat().st_mtime)})
    return {"folders": sorted(found, key=lambda f: f["modified"], reverse=True)[:30]}


class OpenDeskRequest(BaseModel):
    folder: str
    mode: str = "desk"


@app.post("/api/clipper/open-desk")
def api_open_desk(req: OpenDeskRequest):
    p = Path(req.folder).expanduser().resolve()
    base = get_download_dir().resolve()
    if not (p == base or base in p.parents) or not p.is_dir():
        raise HTTPException(status_code=403, detail="Folder is outside the download folder")
    if req.mode == "folder":
        _reveal(p, select=False)
    elif req.mode == "guide":
        docs = sorted(p.glob("*Post Guide.docx")) or sorted(p.glob("*.docx"))
        _reveal(docs[0] if docs else p, select=bool(docs))
    else:
        import webbrowser
        webbrowser.open((p / "UPLOAD_DESK.html").as_uri())
    return {"status": "opened"}


@app.post("/api/clipper/download-all")
def api_clipper_download_all(req: DownloadAllClipsRequest):
    if not req.clips:
        raise HTTPException(status_code=400, detail="No clips provided.")
    source = req.video_source.strip()
    if not source:
        raise HTTPException(status_code=400, detail="Video source is required.")

    raw_title = re.sub(r'[\\/*?:"<>|]+', "", (req.video_title or "Clipped_Reels")).strip()
    folder_name = safe_name(raw_title, 80, f"Clipped_Reels_{int(time.time())}")
    out_dir = get_download_dir(req.channel) / folder_name

    def work():
        out_dir.mkdir(parents=True, exist_ok=True)
        if not req.guide_only:
            ensure_disk(out_dir, 3.0)
        tr = load_transcript(req.analysis_id)
        words = tr["words"] if tr else []
        score_of = lambda c: float(c.get("virality_score") or c.get("rating") or 0)
        chosen = [c for c in req.clips if score_of(c) >= req.min_score]
        if req.top_n > 0:                                            # best N by score, but keep the original (rank) order
            best = {id(c) for c in sorted(chosen, key=score_of, reverse=True)[:req.top_n]}
            chosen = [c for c in chosen if id(c) in best]
        if not chosen:
            raise ValueError("No clip passes the score filter. Lower the minimum score.")
        n_clips = len(chosen)
        creator = req.uploader or "Original Creator"

        # 1) plan every file name, then write the Word guide + upload desk FIRST: it needs no rendering, so it always exists
        plan = []
        for idx, c in enumerate(chosen, start=1):
            hook = str(c.get("hook_title") or f"Reel {idx}").strip()
            slug = re.sub(r'[\\/*?:"<>|\s]+', "_", hook)[:45].strip("_") or f"reel_{idx}"
            clip_dir = out_dir / f"{idx:02d}_{slug}"
            clip_dir.mkdir(parents=True, exist_ok=True)
            plan.append((idx, hook, clip_dir, clip_dir / f"{slug}.mp4", c))
        entries = [(idx, f"{cd.name}/{mp4.name}", c) for idx, _, cd, mp4, c in plan]
        if req.source_permission != "own":
            for _, _, c in entries:
                c.setdefault("postkit", {})["notes"] = _RIGHTS_NOTE        # also shown on every upload-desk card
        jobs.message("Writing the Word guide and upload desk first...")
        failed: Dict[int, str] = {}
        docx_path = _write_post_guide(out_dir, req, source, creator, entries, failed)
        from app.clipper.uploadpack import write_pack
        desk = write_pack(out_dir, entries, req.video_title or folder_name, source, creator)
        result = lambda extra=None: {"status": "success", "folder": str(out_dir), "docx_path": str(docx_path), "desk_path": str(desk),
                                     "first_video": next((str(out_dir / r) for _, r, _ in entries if (out_dir / r).exists()), ""),
                                     "count": sum(1 for _, r, _ in entries if (out_dir / r).exists()), "selected": n_clips,
                                     "available": len(req.clips), "failed": [{"clip": i, "error": e} for i, e in failed.items()],
                                     "files": [r for _, r, _ in entries if (out_dir / r).exists()], **(extra or {})}
        if req.guide_only:
            jobs.report_fraction(1.0)
            return result({"guide_only": True})

        # 2) AI visual plans for all clips at once (they are network waits), then render one clip at a time
        api_key = (get_settings().get("gemini_api_key") or get_settings().get("anthropic_api_key") or "").strip()

        def plan_one(item):
            idx, _, _, _, c = item
            if not c.get("visuals", True) or not api_key:
                return idx, []
            st, du = float(c.get("start_time", 0.0)), max(5.0, min(180.0, float(c.get("duration") or 30)))
            rel = [(a - st, b - st, t) for a, b, t in words if st <= a < st + du]
            try:
                return idx, plan_cards(rel, du, api_key, max_cards=max(8, min(20, round(du / 4.5))))
            except Exception:
                return idx, []
        jobs.message("Planning visuals for every reel...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            cards_map = dict(ex.map(plan_one, plan))

        done_secs: List[float] = []
        stopped = False
        for idx, hook, clip_dir, target_mp4, c in plan:
            if jobs.cancelled():
                stopped = True
                break
            existing = str(c.get("rendered_filepath") or "")
            left = ""
            if done_secs:
                left = f" (about {max(1, round(sum(done_secs) / len(done_secs) * (n_clips - idx + 1) / 60))} min left)"
            t0 = time.time()
            try:
                if existing and os.path.exists(existing) and "draft_" not in existing:
                    jobs.message(f"Copying already-rendered reel {idx}/{n_clips}...")
                    shutil.copy2(existing, target_mp4)
                elif target_mp4.exists() and target_mp4.stat().st_size > 100_000:
                    jobs.message(f"Reel {idx}/{n_clips} already rendered, skipping")
                else:
                    jobs.message(f"Rendering reel {idx}/{n_clips}: {hook[:35]}{left}")
                    start_t = float(c.get("start_time", 0.0))
                    dur_t = max(5.0, min(180.0, float(c.get("duration") or (float(c.get("end_time", 30.0)) - start_t))))
                    style = c.get("subtitle_style") or "karaoke_yellow"
                    if style == "hormozi_yellow":
                        style = "karaoke_yellow"
                    with jobs.span((idx - 1) / n_clips * 92, idx / n_clips * 92):
                        render_reel(
                            source=source, start=start_t, duration=dur_t, words_abs=words, hook_title=hook,
                            layout=c.get("layout") or "visual_split", caption_style=style, caption_mode=c.get("caption_mode") or "auto",
                            custom_text=c.get("subtitle_text") or "", visuals=bool(c.get("visuals", True)), out_path=target_mp4,
                            draft=False, face_track=bool(c.get("face_track", True)), burn_hook=bool(c.get("burn_hook_banner", True)),
                            notes=[], cards=cards_map.get(idx) or None, cache_dir=BASE_DIR / ".clipper_temp",
                        )
                done_secs.append(time.time() - t0)
                _history("clipper", hook or target_mp4.name, "AI Shorts Clipper (Batch)",
                         "https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=600", "mp4_9x16_reel", target_mp4, source)
            except Exception as e:                                       # one bad clip must not lose the rest or the guide
                logging.getLogger("clipper").warning("Reel %d failed: %s", idx, e, exc_info=True)
                failed[idx] = str(e)[:200]
                target_mp4.unlink(missing_ok=True)
        if failed:
            docx_path = _write_post_guide(out_dir, req, source, creator, entries, failed)
        jobs.report_fraction(1.0)
        return result({"stopped": stopped})

    return {"job_id": jobs.submit(work, "Download All Reels + Word Guide")} if req.background else work()


# ------------------------------------------------------------------ metadata
@app.post("/api/metadata/generate")
def api_metadata(req: MetadataRequest):
    settings = get_settings()
    ig_limit = int(settings.get("ig_hashtag_limit", 5))
    api_key = (settings.get("gemini_api_key") or settings.get("anthropic_api_key") or "").strip()
    return generate_with_ai(api_key, req.topic, req.transcript, req.niche, req.is_short, req.extra_tags, ig_limit=ig_limit)


# ------------------------------------------------------------------ trends
@app.get("/api/trends/search")
def api_trends(q: str, region: str = "IN", hours: int = 72, shorts_only: bool = True):
    key = get_settings().get("youtube_api_key", "")
    if not key:
        raise HTTPException(400, "Add your YouTube API key in Settings first.")
    try:
        return search_radar(key, q, region, hours, shorts_only, 25, CACHE_DIR)
    except Exception as e:
        _fail(e)


@app.get("/api/trends/suggest")
def api_suggest(q: str):
    try:
        return autocomplete(q)
    except Exception:
        return []


# ------------------------------------------------------------------ system / updater
@app.get("/api/system/ytdlp")
def api_ytdlp_status():
    return ytdlp_updater.status()


@app.post("/api/system/ytdlp/update")
def api_ytdlp_update():
    try:
        return ytdlp_updater.update()
    except Exception as e:
        raise HTTPException(500, str(e))


# ------------------------------------------------------------------ thumbnail & export
@app.post("/api/thumbnail")
def api_thumbnail(req: ThumbnailRequest):
    src = _safe_media_path(req.video_path)
    wh = (1080, 1920) if req.size == "cover" else (1280, 720)
    out_path = get_download_dir() / "Thumbnails" / f"thumb_{int(time.time() * 1000)}.jpg"
    ensure_disk(out_path.parent, 1.0)
    try:
        saved = make_thumbnail(str(src), req.text, out_path, size=wh, at=req.at)
        return {"status": "success", "filepath": saved, "stream_url": _stream_url(saved)}
    except Exception as e:
        _fail(e)


@app.post("/api/export/pack")
def api_export_pack(req: ExportPackRequest):
    src = _safe_media_path(req.video_path)
    thumb = str(_safe_media_path(req.thumbnail_path)) if req.thumbnail_path else None
    ensure_disk(get_download_dir(req.channel), 2.0)
    try:
        pack = build_pack(
            channel_id=req.channel,
            video=str(src),
            title=req.title,
            description=req.description,
            ig_hashtags=req.ig_hashtags,
            yt_hashtags=req.yt_hashtags,
            tags_field=req.tags_field,
            thumbnail=thumb,
            music_source=req.music_source,
            ai_used=req.ai_used,
            alternatives=req.alternatives,
        )
        return {"status": "success", "folder": pack["folder"], "checklist": pack["checklist"]}
    except Exception as e:
        _fail(e, 400 if isinstance(e, ValueError) else 500)


# ------------------------------------------------------------------ projects
_PID_RE = re.compile(r"^[a-f0-9]{8,16}$")


@app.get("/api/projects")
def api_list_projects(channel: str = ""):
    return {"projects": projects.list_projects(channel)}


@app.post("/api/projects")
def api_save_project(proj: dict):
    try:
        return {"status": "saved", "project": projects.save_project(proj)}
    except Exception as e:
        _fail(e)


@app.get("/api/projects/{pid}")
def api_get_project(pid: str):
    if not _PID_RE.match(pid):
        raise HTTPException(status_code=400, detail="Invalid project ID format")
    try:
        return projects.load_project(pid)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found")
    except Exception as e:
        _fail(e)


@app.delete("/api/projects/{pid}")
def api_delete_project(pid: str):
    if not _PID_RE.match(pid):
        raise HTTPException(status_code=400, detail="Invalid project ID format")
    deleted = projects.delete_project(pid)
    if not deleted:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"status": "deleted", "id": pid}


# ------------------------------------------------------------------ tracker
@app.get("/api/posts")
def api_list_posts(channel: str = ""):
    return {"posts": tracker.list_posts(channel)}


@app.post("/api/posts")
def api_create_post(data: dict):
    try:
        return {"status": "recorded", "post": tracker.record_post(data)}
    except Exception as e:
        _fail(e)


@app.put("/api/posts/{post_id}")
def api_update_post(post_id: str, updates: dict):
    res = tracker.update_post(post_id, updates)
    if not res:
        raise HTTPException(status_code=404, detail="Post not found")
    return {"status": "updated", "post": res}


@app.delete("/api/posts/{post_id}")
def api_delete_post(post_id: str):
    deleted = tracker.delete_post(post_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Post not found")
    return {"status": "deleted", "id": post_id}


@app.get("/api/posts/summary")
def api_posts_summary(channel: str = ""):
    return tracker.get_summary(channel)



# ------------------------------------------------------------------ static
static_dir = BUNDLE_DIR / "app" / "static"
if static_dir.exists():
    ensure_voice_samples_in_background(static_dir)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
def root():
    index_file = static_dir / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "ReelCraft Studio API is active."}
