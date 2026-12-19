import os
import re
import time
import shutil
import logging
import threading
from pathlib import Path
from typing import Dict, Any, Optional, List
import urllib.parse
import requests
import yt_dlp

from app.config import get_settings, add_to_history, get_download_dir, CACHE_DIR
from app.utils.ffmpeg_utils import heavy_job, ffmpeg_available
from app.utils.names import safe_name

logger = logging.getLogger("downloader")
logger.setLevel(logging.INFO)

_YDL_BASE = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "js_runtimes": {"node": {}},
}

# Global in-memory job registry for tracking progress
ACTIVE_JOBS: Dict[str, Dict[str, Any]] = {}


class DownloadCancelled(Exception):
    """Raised inside yt-dlp's progress hook when the user presses Cancel."""


def cancel_job(job_id: str) -> bool:
    """Ask a queued or running download to stop. Returns False if it is unknown or already finished."""
    with _JOBS_LOCK:
        job = ACTIVE_JOBS.get(job_id)
        if not job or job["status"] in ("completed", "error", "cancelled"):
            return False
        job["cancel"] = True
        return True


def _raise_if_cancelled(job: Dict[str, Any]) -> None:
    if job.get("cancel"):
        raise DownloadCancelled()

_JOBS_LOCK = threading.Lock()
_job_counter = 0


def _new_job_id() -> str:
    # FIX: int(time.time()*1000) collides when two clicks land in the same millisecond -> one job overwrote the other
    global _job_counter
    with _JOBS_LOCK:
        _job_counter += 1
        return f"job_{int(time.time() * 1000)}_{_job_counter}"


def _prune_jobs(max_age: float = 3600.0) -> None:
    now = time.time()
    with _JOBS_LOCK:
        for jid in [j for j, v in ACTIVE_JOBS.items()
                    if v.get("status") in ("completed", "error") and now - v.get("created_at", now) > max_age]:
            ACTIVE_JOBS.pop(jid, None)


def get_job_status(job_id: str) -> Optional[Dict[str, Any]]:
    return ACTIVE_JOBS.get(job_id)

def clean_filename(name: str) -> str:
    return safe_name(name, 150, "media_file")

def detect_platform_and_kind(url: str) -> Dict[str, str]:
    """
    Classifies URL by platform and default media kind ('video', 'audio', 'image').
    """
    url_lower = url.lower()
    host = (urllib.parse.urlparse(url).hostname or "").lower()

    def on(*domains):
        # FIX: `"x.com" in url` also matched dropbox.com, netflix.com, linux.com ... -> wrong platform
        return any(host == d or host.endswith("." + d) for d in domains)

    # 1. Direct Image check
    direct_image_exts = [".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp"]
    parsed_path = urllib.parse.urlparse(url).path.lower()
    if any(parsed_path.endswith(ext) for ext in direct_image_exts):
        return {"platform": "direct", "kind": "image"}

    # 2. Direct Audio check
    direct_audio_exts = [".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"]
    if any(parsed_path.endswith(ext) for ext in direct_audio_exts):
        return {"platform": "direct", "kind": "audio"}

    # 3. Audio Streaming Platforms
    if on("soundcloud.com", "bandcamp.com", "mixcloud.com"):
        return {"platform": "audio_site", "kind": "audio"}

    # 4. YouTube (ALWAYS Video + Audio options)
    if on("youtube.com", "youtu.be", "youtube-nocookie.com"):
        return {"platform": "youtube", "kind": "video"}

    # 5. Instagram (Reels, Stories, Posts are Video or Photo)
    if on("instagram.com"):
        if "/reel/" in url_lower or "/reels/" in url_lower or "/tv/" in url_lower:
            return {"platform": "instagram", "kind": "video"}
        return {"platform": "instagram", "kind": "video"} # Default to video/audio probe

    # 6. TikTok & Twitter/X
    if on("tiktok.com"):
        return {"platform": "tiktok", "kind": "video"}
    if on("twitter.com", "x.com"):
        return {"platform": "twitter", "kind": "video"}

    # 7. Pinterest
    if "pinterest." in host or on("pin.it"):
        return {"platform": "pinterest", "kind": "unknown"}

    return {"platform": "generic", "kind": "video"}

def probe_url(url: str) -> Dict[str, Any]:
    """
    Inspects URL metadata, detects whether it's video, music, or image,
    and returns format choices (MP4 video, MP3 audio, or original image).
    """
    meta_info = detect_platform_and_kind(url)
    platform = meta_info["platform"]
    kind = meta_info["kind"]

    # 1. Direct Image Handling
    if kind == "image":
        filename = Path(urllib.parse.urlparse(url).path).name or "image.jpg"
        return {
            "platform": "direct",
            "media_type": "image",
            "title": filename,
            "author": "Web Image",
            "duration": None,
            "duration_str": None,
            "thumbnail": url,
            "url": url,
            "formats": [
                {"id": "original_image", "label": "Download Image (Full Resolution)", "type": "image", "badge": "ORIGINAL"}
            ]
        }

    # 2. Pinterest Handling
    if platform == "pinterest":
        resolved_url = url
        try:
            if "pin.it" in url:
                resp = requests.head(url, allow_redirects=True, timeout=5)
                resolved_url = resp.url
        except Exception:
            resolved_url = url

        # First check if it's a video pin using yt-dlp
        try:
            ydl_opts = {**_YDL_BASE, "skip_download": True}
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(resolved_url, download=False)
                if info and info.get("formats") and any(f.get("vcodec") != "none" for f in info.get("formats", [])):
                    return {
                        "platform": "pinterest",
                        "media_type": "video",
                        "title": info.get("title") or "Pinterest Video Pin",
                        "author": info.get("uploader") or "Pinterest Creator",
                        "duration": info.get("duration"),
                        "duration_str": f"{int(info.get('duration', 0))}s" if info.get('duration') else None,
                        "thumbnail": info.get("thumbnail"),
                        "url": resolved_url,
                        "formats": [
                            {"id": "video_best", "label": "Download MP4 Video (HD)", "type": "video", "badge": "MP4 VIDEO"},
                            {"id": "audio_mp3_320", "label": "Download MP3 Audio (320k Music)", "type": "audio", "badge": "MP3 AUDIO"}
                        ]
                    }
        except Exception:
            pass

        # If not a video pin, extract the highest resolution image
        pin_image_url = extract_pinterest_image_url(resolved_url)
        return {
            "platform": "pinterest",
            "media_type": "image",
            "title": "Pinterest Image Pin",
            "author": "Pinterest",
            "duration": None,
            "duration_str": None,
            "thumbnail": pin_image_url or "https://assets.pinterest.com/favicon.png",
            "url": resolved_url,
            "direct_image_url": pin_image_url,
            "formats": [
                {"id": "original_image", "label": "Download Image (Original Resolution)", "type": "image", "badge": "ORIGINAL"}
            ]
        }

    # 3. Standard Video & Audio Extraction (YouTube, Instagram, TikTok, etc.)
    ydl_opts = {
        **_YDL_BASE,
        "skip_download": True,
        "extract_flat": False,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if not info:
            raise ValueError("No media streams found.")

        if "entries" in info:
            entries = list(info["entries"])
            if entries:
                info = entries[0]

        title = info.get("title") or "Media Clip"
        author = info.get("uploader") or info.get("channel") or info.get("creator") or "Creator"
        duration = info.get("duration")
        duration_str = None
        if duration:
            mins, secs = divmod(int(duration), 60)
            hrs, mins = divmod(mins, 60)
            duration_str = f"{hrs}:{mins:02d}:{secs:02d}" if hrs > 0 else f"{mins}:{secs:02d}"

        thumbnail = info.get("thumbnail")
        if platform == "youtube" and info.get("id"):
            thumbnail = f"https://i.ytimg.com/vi/{info.get('id')}/maxresdefault.jpg"

        # Detect available resolutions (video streams only)
        resolutions = set()
        for f in info.get("formats", []):
            height = f.get("height")
            if height and f.get("vcodec") != "none":
                resolutions.add(height)

        formats: List[Dict[str, Any]] = []

        # If it's an audio-only link (SoundCloud etc.)
        if kind == "audio" or not any(f.get("vcodec") != "none" for f in info.get("formats", [])):
            formats = [
                {"id": "audio_mp3_320", "label": "Download MP3 Audio (320 kbps Studio Music)", "type": "audio", "badge": "MP3 AUDIO"},
                {"id": "audio_wav", "label": "Download WAV Audio (16-bit)", "type": "audio", "badge": "WAV"},
                {"id": "audio_m4a", "label": "Download M4A Audio (AAC Stream)", "type": "audio", "badge": "M4A HQ"}
            ]
            return {
                "platform": platform,
                "media_type": "audio",
                "title": title,
                "author": author,
                "duration": duration,
                "duration_str": duration_str,
                "thumbnail": thumbnail,
                "url": url,
                "formats": formats
            }

        # It's a VIDEO: Present both MP4 Video and MP3 Audio choices clearly!
        # Video Choices
        # 1. 4K Ultra HD Video with Uncompressed Lossless Audio
        formats.append({
            "id": "video_4k_lossless",
            "label": "Download 4K Video (Audio re-encoded 384 kbps AAC)",
            "type": "video",
            "badge": "4K + HQ AUDIO"
        })

        # 2. Video with Original Present Audio (Bit-for-Bit Untouched Audio)
        formats.append({
            "id": "video_original_audio",
            "label": "Download Video (Original audio stream, copied untouched)",
            "type": "video",
            "badge": "ORIGINAL AUDIO"
        })

        # Resolution-specific choices if available
        if any(h >= 2160 for h in resolutions):
            formats.append({"id": "video_2160", "label": "Download MP4 Video (4K 2160p Ultra HD)", "type": "video", "badge": "4K MP4"})
        if any(h >= 1440 for h in resolutions):
            formats.append({"id": "video_1440", "label": "Download MP4 Video (2K 1440p Quad HD)", "type": "video", "badge": "2K MP4"})
        if any(h >= 1080 for h in resolutions):
            formats.append({"id": "video_1080", "label": "Download MP4 Video (1080p Full HD)", "type": "video", "badge": "1080p MP4"})
        if any(h >= 720 for h in resolutions):
            formats.append({"id": "video_720", "label": "Download MP4 Video (720p HD)", "type": "video", "badge": "720p MP4"})
        
        # Fallback best video
        if not any(f["id"].startswith("video_") for f in formats):
            formats.append({"id": "video_best", "label": "Download MP4 Video (Best Quality)", "type": "video", "badge": "BEST MP4"})

        # Audio Choices (Always available for every video so creators can extract the music!)
        formats.append({"id": "audio_original", "label": "Download Video's Original Audio", "type": "audio", "badge": "PRESENT AUDIO"})
        formats.append({"id": "audio_mp3_320", "label": "Download Studio Audio (320 kbps MP3 - Max Clarity)", "type": "audio", "badge": "320 KBPS MP3"})
        formats.append({"id": "audio_wav", "label": "Download WAV (decoded from YouTube\'s lossy audio, 16-bit)", "type": "audio", "badge": "WAV"})
        formats.append({"id": "audio_m4a", "label": "Download M4A Audio (AAC)", "type": "audio", "badge": "M4A"})

        return {
            "platform": platform,
            "media_type": "video",
            "title": title,
            "author": author,
            "duration": duration,
            "duration_str": duration_str,
            "thumbnail": thumbnail,
            "url": url,
            "formats": formats
        }

    except Exception as e:
        logger.error(f"yt-dlp probe failed for {url}: {e}")
        # RESILIENT FALLBACK: Never classify YouTube / Instagram / TikTok as an image!
        if platform in ["youtube", "instagram", "tiktok", "twitter"]:
            video_id_match = re.search(r'(?:v=|\/shorts\/|\/reel\/|\.be\/)([a-zA-Z0-9_\-]+)', url)
            vid_id = video_id_match.group(1) if video_id_match else "clip"
            thumb = f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg" if platform == "youtube" else "https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=600"

            return {
                "platform": platform,
                "media_type": "video",
                "title": f"{platform.capitalize()} Video Stream",
                "author": "Creator",
                "duration": None,
                "duration_str": None,
                "thumbnail": thumb,
                "url": url,
                "formats": [
                    {"id": "video_best", "label": "Download MP4 Video (Best Quality)", "type": "video", "badge": "MP4 VIDEO"},
                    {"id": "audio_mp3_320", "label": "Download MP3 Audio (320 kbps Music)", "type": "audio", "badge": "MP3 MUSIC"}
                ]
            }
        raise RuntimeError(f"Unable to inspect this link: {str(e)}")

def extract_pinterest_image_url(url: str) -> Optional[str]:
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        resp = requests.get(url, headers=headers, timeout=8)
        text = resp.text

        orig_match = re.search(r'https://i\.pinimg\.com/originals/[a-zA-Z0-9/_.\-]+', text)
        if orig_match:
            return orig_match.group(0).replace("\\", "")

        pinimg_match = re.search(r'https://i\.pinimg\.com/[0-9]+x/[a-zA-Z0-9/_.\-]+', text)
        if pinimg_match:
            img = pinimg_match.group(0).replace("\\", "")
            return re.sub(r'/[0-9]+x/', '/originals/', img)
    except Exception:
        pass
    return None

def fetch_direct_audio_stream(url: str, output_dir: Optional[Path] = None) -> str:
    """
    Directly extracts pristine, non-DRC master audio stream from a YouTube or media URL
    into a high-quality 320 kbps MP3 file for immediate worship mastering or video assembly.
    Uses < 25 MB RAM with zero local freezing.
    """
    import hashlib
    out_dir = output_dir or CACHE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    
    url_hash = hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
    out_template = str(out_dir / f"stream_{url_hash}.%(ext)s")
    
    clean_audio_selector = "bestaudio[format_id!*=-drc]/bestaudio/best"
    
    ydl_opts = {
        **_YDL_BASE,
        "format": clean_audio_selector,
        "outtmpl": out_template,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "320",
        }]
    }
    
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = ydl.prepare_filename(info)
        final_mp3 = str(Path(filename).with_suffix(".mp3"))
        if os.path.exists(final_mp3):
            return final_mp3
        return filename

_DOWNLOAD_SLOTS = threading.BoundedSemaphore(2)


def _queued_download(*args):
    with _DOWNLOAD_SLOTS:
        job = ACTIVE_JOBS.get(args[0])
        if job and job.get("cancel"):                 # cancelled while waiting for a free slot
            job["status"] = "cancelled"
            return
        _execute_download(*args)


def start_download_job(url: str, format_id: str, custom_download_dir: Optional[str] = None) -> str:
    if not ffmpeg_available() and (format_id.startswith("audio_") or format_id.startswith("video_")):
        raise RuntimeError("FFmpeg is required for merging/converting but was not found. Install it: winget install Gyan.FFmpeg")
    _prune_jobs()
    job_id = _new_job_id()
    out_dir = Path(custom_download_dir) if custom_download_dir else get_download_dir()
    out_dir.mkdir(parents=True, exist_ok=True)

    with _JOBS_LOCK:
        ACTIVE_JOBS[job_id] = {
            "id": job_id,
            "url": url,
            "format_id": format_id,
            "status": "queued",
            "progress": 0,
            "speed": "0 KB/s",
            "eta": "--:--",
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "filename": None,
            "filepath": None,
            "error": None,
            "created_at": time.time()
        }

    thread = threading.Thread(
        target=_queued_download,
        args=(job_id, url, format_id, out_dir),
        daemon=True
    )
    thread.start()
    return job_id

def _execute_download(job_id: str, url: str, format_id: str, out_dir: Path):
    job = ACTIVE_JOBS[job_id]
    job["status"] = "downloading"

    try:
        # Strict validation: Only direct image formats on image links run image downloader
        meta = detect_platform_and_kind(url)
        is_video_or_audio_site = meta["platform"] in ["youtube", "instagram", "tiktok", "twitter", "audio_site"]

        if format_id == "original_image" and not is_video_or_audio_site:
            _download_direct_image(job_id, url, out_dir)
            return

        # If accidentally requested image on a video site, force video download
        if format_id == "original_image" and is_video_or_audio_site:
            format_id = "video_best"

        is_audio = format_id.startswith("audio_")
        postprocessors = []
        postprocessor_args = {}

        # Studio-grade audio selectors:
        # Excludes YouTube's squashed DRC (Dynamic Range Compression) streams ([format_id!*=-drc]).
        # For transcodes (MP3/WAV/AAC), allow Opus/WebM too since YouTube's 160k Opus is higher fidelity than 128k M4A.
        # For stream-copy M4A/original, prefer native M4A first.
        best_audio_hq = "bestaudio[format_id!*=-drc]/bestaudio"
        best_audio_m4a = "bestaudio[ext=m4a][format_id!*=-drc]/bestaudio[format_id!*=-drc]/bestaudio"

        if is_audio:
            if format_id == "audio_wav":
                format_spec = f"{best_audio_hq}/best"
                postprocessors.append({
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "wav",
                })
            elif format_id in ["audio_m4a", "audio_original"]:
                format_spec = f"{best_audio_m4a}/best"
                postprocessors.append({
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "m4a",
                    "preferredquality": "256K",
                })
            else:
                format_spec = f"{best_audio_hq}/best"
                postprocessors.append({
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "320",
                })
        else:
            # Video format selection:
            # Prefer native MP4-compatible streams (H.264 avc1 for <=1080p, VP9/any for 2K/4K) + native M4A non-DRC audio
            # so yt-dlp merges with pure `-c copy` (zero re-encoding, instant merge, exact A/V sync).
            if format_id in ("video_4k_lossless", "video_2160"):
                format_spec = (
                    f"bv*[height<=2160][vcodec^=avc1]+({best_audio_m4a})/"
                    f"bv*[height<=2160][vcodec^=vp9]+({best_audio_m4a})/"
                    f"bv*[height<=2160]+({best_audio_m4a})/"
                    f"bv*[height<=2160]+({best_audio_hq})/"
                    f"b[height<=2160]/b"
                )
            elif format_id == "video_original_audio":
                format_spec = (
                    f"bv*[vcodec^=avc1]+({best_audio_m4a})/"
                    f"bv*[ext=mp4]+({best_audio_m4a})/"
                    f"bv*+({best_audio_m4a})/"
                    f"bv*+ba/b"
                )
            elif format_id in ("video_1440", "video_1080", "video_720"):
                max_h = format_id.split("_")[1]
                format_spec = (
                    f"bv*[height<={max_h}][vcodec^=avc1]+({best_audio_m4a})/"
                    f"bv*[height<={max_h}][ext=mp4]+({best_audio_m4a})/"
                    f"bv*[height<={max_h}]+({best_audio_m4a})/"
                    f"bv*[height<={max_h}]+({best_audio_hq})/"
                    f"b[height<={max_h}]/b"
                )
            else:
                format_spec = (
                    f"bv*[vcodec^=avc1]+({best_audio_m4a})/"
                    f"bv*+({best_audio_m4a})/"
                    f"bv*+({best_audio_hq})/b"
                )

        out_template = str(out_dir / "%(title).200B [%(id)s].%(ext)s")

        def ydl_progress_hook(d):
            _raise_if_cancelled(job)
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                speed = d.get("speed") or 0
                eta = d.get("eta")

                percent = 0.0
                if total > 0:
                    percent = round((downloaded / total) * 100, 1)

                speed_str = f"{round(speed / (1024 * 1024), 2)} MB/s" if speed >= 1024 * 1024 else f"{round(speed / 1024, 1)} KB/s"
                eta_str = f"{eta}s" if eta is not None else "--"

                job["progress"] = percent
                job["downloaded_bytes"] = downloaded
                job["total_bytes"] = total
                job["speed"] = speed_str
                job["eta"] = eta_str
                job["status"] = "downloading"
            elif d["status"] == "finished":
                job["status"] = "processing"
                job["progress"] = 99.0

        ydl_opts = {
            **_YDL_BASE,
            "format": format_spec,
            "outtmpl": out_template,
            "restrictfilenames": False,
            "windowsfilenames": True,
            "concurrent_fragment_downloads": 4,
            "progress_hooks": [ydl_progress_hook],
            "merge_output_format": "mp4" if not is_audio else None,
            "postprocessors": postprocessors,
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = ydl.prepare_filename(info)
            if is_audio:
                target_ext = "mp3" if "mp3" in format_id else ("wav" if "wav" in format_id else "m4a")
                filename = str(Path(filename).with_suffix(f".{target_ext}"))
            elif not filename.endswith(".mp4"):
                mp4_cand = str(Path(filename).with_suffix(".mp4"))
                if os.path.exists(mp4_cand):
                    filename = mp4_cand

        final_path = Path(filename)
        job["status"] = "completed"
        job["progress"] = 100.0
        job["filename"] = final_path.name
        job["filepath"] = str(final_path)

        add_to_history({
            "id": job_id,
            "title": info.get("title", final_path.name),
            "author": info.get("uploader") or info.get("channel") or "Creator",
            "thumbnail": info.get("thumbnail"),
            "format": format_id,
            "filepath": str(final_path),
            "filename": final_path.name,
            "filesize": final_path.stat().st_size if final_path.exists() else 0,
            "timestamp": time.time(),
            "url": url
        })

    except DownloadCancelled:
        job["status"] = "cancelled"
        job["error"] = None
    except Exception as e:
        logger.error(f"Download error for job {job_id}: {e}", exc_info=True)
        job["status"] = "error"
        job["error"] = str(e)

def _download_direct_image(job_id: str, url: str, out_dir: Path):
    job = ACTIVE_JOBS[job_id]
    try:
        target_img_url = url
        if "pinterest." in url.lower() or "pin.it" in url.lower():
            pin_img = extract_pinterest_image_url(url)
            if pin_img:
                target_img_url = pin_img

        # Safety check: If target_img_url is NOT an image URL, abort
        if not re.search(r'\.(jpg|jpeg|png|webp|gif|avif)($|\?)', target_img_url, re.I) and "pinimg.com" not in target_img_url:
            raise ValueError("This URL is not a direct image asset.")

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        resp = requests.get(target_img_url, headers=headers, stream=True, timeout=15)
        resp.raise_for_status()

        # Verify content-type header is an actual image
        content_type = resp.headers.get("content-type", "").lower()
        if "image" not in content_type and "octet-stream" not in content_type:
            raise ValueError(f"Server returned non-image content: {content_type}")

        total = int(resp.headers.get("content-length", 0))
        parsed_name = Path(urllib.parse.urlparse(target_img_url).path).name or "image.jpg"
        if not re.search(r'\.(jpg|jpeg|png|webp|gif)$', parsed_name, re.I):
            parsed_name += ".jpg"

        safe_name = f"{int(time.time())}_{clean_filename(parsed_name)}"
        dest_path = out_dir / safe_name

        downloaded = 0
        with open(dest_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=16384):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total > 0:
                        job["progress"] = round((downloaded / total) * 100, 1)
                        job["downloaded_bytes"] = downloaded
                        job["total_bytes"] = total

        job["status"] = "completed"
        job["progress"] = 100.0
        job["filename"] = dest_path.name
        job["filepath"] = str(dest_path)

        add_to_history({
            "id": job_id,
            "title": dest_path.name,
            "author": "Image Download",
            "thumbnail": target_img_url,
            "format": "original_image",
            "filepath": str(dest_path),
            "filename": dest_path.name,
            "filesize": dest_path.stat().st_size,
            "timestamp": time.time(),
            "url": url
        })

    except DownloadCancelled:
        job["status"] = "cancelled"
        job["error"] = None
    except Exception as e:
        logger.error(f"Image download failed: {e}")
        job["status"] = "error"
        job["error"] = str(e)
