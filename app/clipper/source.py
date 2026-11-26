"""
Getting the right pixels for a clip.

THE BUG THIS REPLACES: render used yt-dlp `download_ranges` and then always cut with `-ss 0`.  If yt-dlp ignores the range
(or the format cannot be sectioned) the file is the WHOLE video from 0:00 - i.e. the intro/disclaimer - and the clip
silently showed the wrong part.
NOW: (1) try a section download, (2) VERIFY its length with ffprobe, (3) if the length is wrong, download the full video
once into the cache and cut locally with an exact `-ss`.  Local files are cut directly.
"""
import logging
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import yt_dlp

from app import jobs
from app.utils.ffmpeg_utils import ensure_disk, probe_duration, safe_unlink
from app.clipper.transcript import source_key

logger = logging.getLogger("clipper.source")
_BASE = {"quiet": True, "no_warnings": True, "noplaylist": True}
PAD_BEFORE, PAD_AFTER = 1.0, 6.0


def _progress_hook(label: str):
    def hook(d):
        try:
            if d.get("status") == "downloading":
                tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                if tot:
                    jobs.report_fraction(d.get("downloaded_bytes", 0) / tot)
        except Exception:
            pass
    return hook


def _find(dirpath: Path, stem: str) -> Optional[Path]:
    c = [p for p in dirpath.glob(stem + ".*") if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3", ".opus")
         and not p.name.endswith((".part", ".ytdl"))]
    c.sort(key=lambda p: (p.suffix.lower() != ".mp4", -p.stat().st_size))
    return c[0] if c else None


def download_full_video(url: str, cache_dir: Path, max_height: int = 1080) -> Path:
    key = source_key(url)
    cache_dir.mkdir(parents=True, exist_ok=True)
    hit = _find(cache_dir, f"src_{key}")
    if hit and probe_duration(str(hit)) > 5:
        return hit
    ensure_disk(cache_dir, 5.0)
    jobs.message("Downloading the full video (needed for an exact cut)...")
    opts = {**_BASE, "format": f"bv*[height<={max_height}][ext=mp4]+ba[ext=m4a]/bv*[height<={max_height}]+ba/b[height<={max_height}]/b",
            "outtmpl": str(cache_dir / f"src_{key}.%(ext)s"), "merge_output_format": "mp4", "overwrites": True,
            "progress_hooks": [_progress_hook("video")]}
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    f = _find(cache_dir, f"src_{key}")
    if not f:
        raise FileNotFoundError("Video download produced no file.")
    return f


def download_audio_only(url: str, cache_dir: Path) -> Path:
    key = source_key(url)
    cache_dir.mkdir(parents=True, exist_ok=True)
    hit = _find(cache_dir, f"aud_{key}")
    if hit:
        return hit
    ensure_disk(cache_dir, 1.0)
    jobs.message("Downloading audio for transcription...")
    opts = {**_BASE, "format": "bestaudio[ext=m4a]/bestaudio/worstaudio", "outtmpl": str(cache_dir / f"aud_{key}.%(ext)s"),
            "overwrites": True, "progress_hooks": [_progress_hook("audio")]}
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    f = _find(cache_dir, f"aud_{key}")
    if not f:
        raise FileNotFoundError("Audio download produced no file.")
    return f


def _download_section(url: str, s0: float, s1: float, out_stem: Path) -> Optional[Path]:
    """Section download via yt-dlp (+ffmpeg).  Returns the file or None."""
    try:
        opts = {**_BASE, "format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
                "outtmpl": str(out_stem) + ".%(ext)s", "merge_output_format": "mp4", "overwrites": True,
                "download_ranges": yt_dlp.utils.download_range_func([], [(s0, s1)]), "force_keyframes_at_cuts": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
        return _find(out_stem.parent, out_stem.name)
    except Exception as e:
        logger.warning("section download failed: %s", e)
        return None


def get_clip_source(source: str, start: float, duration: float, cache_dir: Path,
                    section_fn: Callable = None, full_fn: Callable = None) -> Tuple[Path, float, List[Path]]:
    """-> (file, seek_seconds_inside_file, temp_files_to_delete).  `section_fn/full_fn` are injectable for tests."""
    section_fn = section_fn or _download_section
    full_fn = full_fn or download_full_video
    if not source.lower().startswith(("http://", "https://")):
        p = Path(source.strip().strip('"'))
        if not p.exists():
            raise FileNotFoundError(f"Source video file not found: {source}")
        return p, start, []

    key = source_key(source)
    cached = _find(cache_dir, f"src_{key}")                      # already have the whole video from an earlier render
    if cached and probe_duration(str(cached)) > 5:
        return cached, start, []

    s0 = max(0.0, start - PAD_BEFORE)
    s1 = start + duration + PAD_AFTER
    stem = cache_dir / f"seg_{key}_{int(time.time() * 1000)}"
    cache_dir.mkdir(parents=True, exist_ok=True)
    jobs.message("Downloading just this part of the video...")
    f = section_fn(source, s0, s1, stem)
    if f:
        got, want = probe_duration(str(f)), s1 - s0
        if want * 0.8 <= got <= want + 12:                       # the range was honoured
            return f, start - s0, [f]
        logger.warning("section download returned %.1fs instead of %.1fs - range ignored, using the full video", got, want)
        safe_unlink(f)
    full = full_fn(source, cache_dir)                            # exact local cut from the cached full video
    return full, start, []
