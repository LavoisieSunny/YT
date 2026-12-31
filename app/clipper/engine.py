"""
Viral-clip engine.

HONESTY FIRST - what the original did vs. what this does
  * The old "AI virality analysis" returned the SAME hard-coded scores (98, 95, 93 ...), the same hook
    texts and the same positions (8 %, 22 %, 44 % ... of the video) for EVERY video.  Nothing was analysed.
  * Now: ffmpeg measures the loudness of every second of the video (astats, ~20 s per hour of video,
    ~30 MB RAM), and clips are the windows with the strongest sustained energy / dynamics / speech-or-music
    activity / strong opening.  Scores are RELATIVE to the video being analysed.  Hook texts are editable
    templates (they are not generated from the content - that would need an LLM).
  * Subtitles: with `pip install faster-whisper` the clip is transcribed locally (base model, int8,
    ~300 MB RAM, freed right after) and captions follow the real word timings.  Without it, the text you
    type is split into 4-word chunks and spread evenly over the clip (the old code burned the whole text
    as one static block for the entire clip).
"""
import gc
import logging
import math
import re
import shutil
import statistics
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yt_dlp

from app.config import get_settings
from app.metadata.generator import generate
from app.utils.ffmpeg_utils import (
    FFmpegError, ffmpeg_threads, filter_path, find_font, heavy_job, probe, run_ffmpeg,
    run_ffmpeg_capture, safe_unlink, strip_emoji, wrap_text, write_ass, write_ass_events,
    write_text_file, even_cues,
)
from app.utils.sync_tools import snap_end, karaoke_events

logger = logging.getLogger("clipper")
logger.setLevel(logging.INFO)

CLIPPER_TEMP_DIR = ".clipper_temp"
_URL_RE = re.compile(r"^https?://", re.I)


def is_url(s: str) -> bool:
    return bool(_URL_RE.match((s or "").strip()))


def format_timestamp(seconds: float) -> str:
    secs = int(max(0, seconds))
    h, m, s = secs // 3600, (secs % 3600) // 60, secs % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def get_temp_dir(base_dir: Path) -> Path:
    d = base_dir / CLIPPER_TEMP_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def clean_clipper_temp(base_dir: Path) -> int:
    d = base_dir / CLIPPER_TEMP_DIR
    freed = 0
    if d.exists():
        for item in d.glob("*"):
            try:
                if item.is_file():
                    freed += item.stat().st_size
                    item.unlink(missing_ok=True)
                elif item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
            except Exception:
                pass
    return freed


# ----------------------------------------------------------------------------- metadata
_YDL_BASE = {"quiet": True, "no_warnings": True, "noplaylist": True, "js_runtimes": {"node": {}}}   # noplaylist: a watch?v=..&list=.. link must NOT pull 200 videos


def probe_video_metadata(video_source: str) -> Dict[str, Any]:
    video_source = video_source.strip()
    if is_url(video_source):
        with yt_dlp.YoutubeDL({**_YDL_BASE, "skip_download": True}) as ydl:
            info = ydl.extract_info(video_source, download=False)
        if not info:
            raise ValueError("Could not retrieve video information from the provided URL.")
        if info.get("is_live"):
            raise ValueError("Live streams cannot be analysed. Try again after the stream has ended.")
        duration = float(info.get("duration") or 0)
        return {
            "source_type": "url", "source": video_source,
            "title": info.get("title", "Online Video"),
            "uploader": info.get("uploader") or info.get("channel") or info.get("creator") or "Content Creator",
            "thumbnail": info.get("thumbnail") or "",
            "description": str(info.get("description") or "")[:1500], "uploader_id": info.get("uploader_id") or "",
            "channel_url": info.get("channel_url") or info.get("uploader_url") or "", "tags": list(info.get("tags") or [])[:20],
            "webpage_url": info.get("webpage_url") or video_source,
            "duration": duration, "formatted_duration": format_timestamp(duration), "is_live": False,
        }
    path = Path(video_source.strip('"'))
    if not path.exists():
        raise FileNotFoundError(f"Local file does not exist: {video_source}")
    info = probe(str(path))
    return {
        "source_type": "local", "source": str(path.resolve()), "title": path.stem,
        "uploader": "Local Media", "thumbnail": "",
        "duration": info["duration"], "formatted_duration": format_timestamp(info["duration"]), "is_live": False,
    }


# ----------------------------------------------------------------------------- real analysis
_RMS_RE = re.compile(r"lavfi\.astats\.Overall\.RMS_level=(-?inf|-?[\d.]+)")


def _loudness_per_second(media_path: str) -> List[float]:
    """RMS level (dB) for every second of audio.  ffmpeg does the heavy lifting in C."""
    log = run_ffmpeg_capture([
        "-i", media_path, "-vn", "-ac", "1", "-ar", "8000",
        "-af", "asetnsamples=n=8000:p=0,astats=metadata=1:reset=1,"
               "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
        "-f", "null", "-",
    ])
    # ffmpeg may emit several frames per second -> bucket by the printed timestamp (pts_time)
    bins: Dict[int, List[float]] = {}
    t = 0.0
    for line in log.splitlines():
        if "pts_time:" in line:
            try:
                t = float(line.split("pts_time:")[1].split()[0])
            except ValueError:
                pass
            continue
        m = _RMS_RE.search(line)
        if m:
            v = m.group(1)
            bins.setdefault(int(t), []).append(-60.0 if "inf" in v else max(-60.0, float(v)))
    if not bins:
        return []
    last = max(bins)
    out, prev = [], -60.0
    for sec in range(last + 1):
        vals = bins.get(sec)
        prev = sum(vals) / len(vals) if vals else prev
        out.append(prev)
    return out


def _percentile_rank(values: List[float]) -> List[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    n = max(1, len(values) - 1)
    for r, i in enumerate(order):
        ranks[i] = r / n
    return ranks


def _score_windows(levels: List[float], win: int) -> List[Dict[str, float]]:
    n = len(levels)
    win = max(5, min(win, n))
    # 3 s moving average removes single-frame spikes (door slam, mic bump)
    sm = [sum(levels[max(0, i - 1):i + 2]) / len(levels[max(0, i - 1):i + 2]) for i in range(n)]
    ordered = sorted(sm)
    floor = ordered[int(0.10 * (n - 1))]
    gmean = sum(sm) / n
    active = [1.0 if v > floor + 10 else 0.0 for v in sm]

    P1, P2, PA = [0.0], [0.0], [0.0]
    for v, a in zip(sm, active):
        P1.append(P1[-1] + v); P2.append(P2[-1] + v * v); PA.append(PA[-1] + a)

    rows = []
    for s in range(0, n - win + 1):
        e = s + win
        mean = (P1[e] - P1[s]) / win
        var = max(0.0, (P2[e] - P2[s]) / win - mean * mean)
        act = (PA[e] - PA[s]) / win
        h_end = min(e, s + 5)
        hook = (P1[h_end] - P1[s]) / (h_end - s) - gmean
        rows.append({"start": s, "mean": mean, "dyn": math.sqrt(var), "act": act, "hook": hook})
    if not rows:
        return []
    r_mean = _percentile_rank([r["mean"] for r in rows])
    r_dyn = _percentile_rank([r["dyn"] for r in rows])
    r_act = _percentile_rank([r["act"] for r in rows])
    r_hook = _percentile_rank([r["hook"] for r in rows])
    for i, r in enumerate(rows):
        r["s_level"], r["s_dyn"], r["s_act"], r["s_hook"] = r_mean[i], r_dyn[i], r_act[i], r_hook[i]
        r["score"] = 0.35 * r_mean[i] + 0.25 * r_dyn[i] + 0.25 * r_act[i] + 0.15 * r_hook[i]
    rows.append({"_floor": floor})   # sentinel carrying the noise floor
    return rows


def _pick_windows(rows, levels: List[float], win: int, max_clips: int) -> List[Dict[str, float]]:
    floor = rows[-1]["_floor"]
    rows = rows[:-1]
    picked: List[Dict[str, float]] = []
    for r in sorted(rows, key=lambda r: r["score"], reverse=True):
        if len(picked) >= max_clips:
            break
        if any(abs(r["start"] - p["start"]) < win * 0.8 for p in picked):
            continue
        picked.append(dict(r))
    # Snap each start to the quietest second within +-3 s (a pause = sentence/phrase boundary)
    for p in picked:
        lo, hi = max(0, int(p["start"]) - 3), min(len(levels) - 1, int(p["start"]) + 3)
        best = min(range(lo, hi + 1), key=lambda i: levels[i])
        if levels[best] < floor + 6:
            p["start"] = float(best)
    return picked


_HOOK_TEMPLATES = [
    ("The Exact Moment Everything Shifted", ["#shorts", "#viral", "#reels", "#trending"]),
    ("Wait Till You Hear This Part...", ["#reels", "#powerful", "#shorts", "#inspiration"]),
    ("Nobody Was Prepared For This", ["#trending", "#shorts", "#viralshorts", "#reels"]),
    ("Turn The Volume Up For This", ["#shorts", "#music", "#goosebumps", "#reels"]),
    ("Why Most People Miss This", ["#mindset", "#shorts", "#fyp", "#reels"]),
    ("Save This Before You Scroll", ["#wisdom", "#motivation", "#shorts", "#dailyreminder"]),
]


def analyze_long_video_for_viral_clips(video_source: str, clip_duration: int = 45, max_clips: int = 6) -> Dict[str, Any]:
    meta = probe_video_metadata(video_source)
    duration = meta["duration"]
    if duration <= 0:
        raise ValueError("Could not determine the video length.")
    max_clips = 12 if int(max_clips) <= 0 else max(1, min(int(max_clips), 12))          # 0 = "Any" (all top picks)
    clip_len = float(min(max(15, clip_duration), 180, duration))

    tmp_audio: Optional[Path] = None
    method = "audio_energy"
    levels: List[float] = []
    with heavy_job():
        try:
            if meta["source_type"] == "url":
                from app.config import BASE_DIR
                tdir = get_temp_dir(BASE_DIR)
                stem = tdir / f"analysis_{int(time.time())}"
                with yt_dlp.YoutubeDL({**_YDL_BASE, "format": "worstaudio/worst",
                                       "outtmpl": str(stem) + ".%(ext)s"}) as ydl:
                    ydl.download([meta["source"]])
                found = sorted(tdir.glob(stem.name + ".*"))
                if not found:
                    raise FFmpegError("Could not fetch the audio track for analysis.")
                tmp_audio = found[0]
                media = str(tmp_audio)
            else:
                media = meta["source"]
            try:
                levels = _loudness_per_second(media)
            except Exception as e:
                logger.warning("Energy analysis failed (%s) - falling back to even split", e)
        finally:
            if tmp_audio:
                safe_unlink(tmp_audio)

    clips_raw: List[Dict[str, float]] = []
    if len(levels) >= 20:
        rows = _score_windows(levels, int(clip_len))
        if rows:
            clips_raw = _pick_windows(rows, levels, int(clip_len), max_clips)
    if not clips_raw:                                     # no audio track / failed -> be explicit about it
        method = "even_split_no_audio"
        for i in range(max_clips):
            s = (duration - clip_len) * (i + 0.5) / max_clips
            clips_raw.append({"start": s, "score": 0.5, "mean": -30, "act": 0.5, "s_level": .5, "s_dyn": .5, "s_act": .5, "s_hook": .5})

    clips_raw.sort(key=lambda c: c["score"], reverse=True)
    out_clips = []
    for i, c in enumerate(clips_raw):
        start = round(max(0.0, min(c["start"], duration - clip_len)), 1)
        end = round(start + clip_len, 1)
        pct = lambda x: int(round(100 * x))
        virality = pct(0.5 + 0.5 * c["score"]) if method == "audio_energy" else 50   # 50..100, relative
        tier_name, tier_badge = (
            ("Top Energy Moment", "badge-viral") if virality >= 92 else
            ("High Energy", "badge-high") if virality >= 80 else
            ("Strong Section", "badge-strong") if virality >= 65 else
            ("Candidate", "badge-good"))
        hook = _HOOK_TEMPLATES[i % len(_HOOK_TEMPLATES)][0]
        m = generate(meta["title"], "", "general", True)
        if method == "audio_energy":
            reason = (f"Measured: avg level {c['mean']:.0f} dB, {c['act'] * 100:.0f}% of the window is active "
                      f"speech/music, opening is in the top {max(1, 100 - pct(c['s_hook']))}% of this video.")
        else:
            reason = "No audio track could be analysed - evenly spaced candidate."
        out_clips.append({
            "clip_id": f"clip_{i + 1}", "rank": i + 1,
            "virality_score": virality,
            "hook_score": pct(0.5 + 0.5 * c["s_hook"]),
            "engagement_score": pct(0.5 + 0.5 * c["s_dyn"]),
            "value_score": pct(0.5 + 0.5 * c["s_act"]),
            "shareability_score": pct(0.5 + 0.5 * c["s_level"]),
            "emotional_peak": pct(0.5 + 0.5 * c["s_dyn"]), "rewatchability": pct(0.5 + 0.5 * c["s_level"]),
            "tier_name": tier_name, "tier_badge": tier_badge, "virality_reason": reason,
            "start_time": start, "end_time": end, "duration": round(end - start, 1),
            "formatted_range": f"{format_timestamp(start)} - {format_timestamp(end)}",
            "hook_title": hook,                     # editable template
            "subtitle_preview": "",                 # EMPTY on purpose: the old placeholder text was burned into videos
            "hashtags": m["instagram"]["hashtags"], "hashtag_str": " ".join(m["instagram"]["hashtags"]),
            "metadata": m,
        })
    return {
        "status": "success", "video_title": meta["title"], "uploader": meta["uploader"],
        "thumbnail": meta["thumbnail"], "source": video_source, "source_type": meta["source_type"],
        "total_duration": meta["duration"], "formatted_duration": meta["formatted_duration"],
        "target_clip_length": clip_len, "engine": "audio_energy_v1", "analysis_method": method,
        "clips": out_clips,
    }


# ----------------------------------------------------------------------------- face tracking
def detect_active_speaker_crop(video_path: Path, start_time: float, duration: float,
                               width: int, height: int, notes: Optional[List[str]] = None,
                               crop_w: Optional[int] = None) -> int:
    """Returns X offset (source pixels) of a 9:16 crop window.
    FIX: width/height now come from ffprobe and the crop width is derived from the real height; the old
    code hard-coded 1920x1080 (x=656, w=608) which made ffmpeg fail on every non-1080p source and
    silently used x=656 when OpenCV was missing (opencv is now in requirements.txt)."""
    crop_w = crop_w or int(height * 9 / 16) // 2 * 2
    centre = max(0, (width - crop_w) // 2)
    try:
        import cv2  # type: ignore
    except ImportError:
        if notes is not None:
            notes.append("OpenCV not installed - used centre crop instead of face tracking (pip install opencv-python-headless).")
        return centre
    try:
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        cap = cv2.VideoCapture(str(video_path))
        if cascade.empty() or not cap.isOpened():
            if notes is not None:
                notes.append("Face model could not be loaded - used centre crop.")
            return centre
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        scale = 640.0 / max(width, 1)
        xs = []
        for i in range(1, 9):                                  # 8 samples (was 5)
            t = start_time + duration * (i / 9.0)
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(t * fps))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(frame, None, fx=scale, fy=scale)   # detect on 640 px wide: ~9x faster
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(30, 30))
            if len(faces):
                fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                xs.append((fx + fw / 2) / scale)
        cap.release()
        del cascade
        if not xs:
            if notes is not None:
                notes.append("No face found - used centre crop.")
            return centre
        x = int(statistics.median(xs) - crop_w / 2)           # median, not mean: two speakers no longer average into a wall
        return max(0, min(width - crop_w, x))
    except Exception as e:
        logger.warning("Face tracking fallback to centre: %s", e)
        return centre


# ----------------------------------------------------------------------------- segment download
def _download_target_segment_ytdlp(url: str, start_time: float, duration: float, out_file: Path) -> Path:
    """Downloads only [start, start+duration] - never the whole 1 h video."""
    stem = out_file.with_suffix("")
    opts = {
        **_YDL_BASE,
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        # FIX: template had no %(ext)s, so the resulting file name/extension was unpredictable
        "outtmpl": str(stem) + ".%(ext)s",
        "merge_output_format": "mp4",
        "download_ranges": yt_dlp.utils.download_range_func([], [(start_time, start_time + duration + 1.0)]),
        "force_keyframes_at_cuts": False,
        "overwrites": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    cands = sorted(out_file.parent.glob(stem.name + ".*"), key=lambda p: (p.suffix != ".mp4", p.name))
    cands = [c for c in cands if c.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
    if not cands:
        raise FileNotFoundError("Segment download failed to produce an output file.")
    return cands[0]


# ----------------------------------------------------------------------------- optional transcription
def _transcribe_words(media: Path, start: float, duration: float, model_name: str,
                      temp_dir: Path, notes: List[str]) -> List[Tuple[float, float, str]]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        notes.append("Auto-subtitles skipped: pip install faster-whisper to transcribe automatically.")
        return []
    wav = temp_dir / f"whisper_{int(time.time() * 1000)}.wav"
    model = None
    try:
        run_ffmpeg(["-ss", str(start), "-t", str(duration), "-i", str(media), "-vn", "-ac", "1", "-ar", "16000", str(wav)],
                   what="Audio extract for transcription")
        # int8 on CPU, 1 worker: ~300 MB RAM for 'base'.  Loaded per clip and freed immediately (8 GB friendly).
        model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=max(1, ffmpeg_threads()))
        segments, _ = model.transcribe(str(wav), word_timestamps=True, vad_filter=True, beam_size=1)
        words = [(w.start, w.end, w.word.strip()) for seg in segments for w in (seg.words or []) if w.word.strip()]
        return words
    except Exception as e:
        notes.append(f"Auto-subtitles failed: {e}")
        return []
    finally:
        del model
        gc.collect()
        safe_unlink(wav)


def _cues_from_words(words, per_chunk: int = 3) -> List[Tuple[float, float, str]]:
    cues = []
    for i in range(0, len(words), per_chunk):
        grp = words[i:i + per_chunk]
        cues.append((grp[0][0], grp[-1][1] + 0.15, " ".join(w[2] for w in grp)))
    for i in range(len(cues) - 1):                         # no overlaps
        s, e, t = cues[i]
        cues[i] = (s, min(e, cues[i + 1][0]), t)
    return cues


def hook_from_words(words: Sequence[Tuple[float, float, str]], max_chars: int = 60) -> str:
    text = " ".join(w[2] for w in words[:30])
    first = re.split(r"(?<=[.!? ।])\s", text, maxsplit=1)[0].strip()
    if len(first) <= max_chars:
        return first
    cut = first[:max_chars].rsplit(" ", 1)[0]
    return cut + "…"


# ----------------------------------------------------------------------------- render
_SUB_STYLES = {                       # colour, font size (at 1080 px width)
    "mrbeast_green": ("#00FF66", 74),
    "tiktok_cyan": ("#00F0FF", 72),
    "minimal_white": ("#FFFFFF", 68),
    "hormozi_yellow": ("#FFE600", 74),
    "karaoke_yellow": ("#FFE600", 74),
    "karaoke_green": ("#00FF88", 74),
}


def render_viral_clip(
    video_source: str, start_time: float, duration: float,
    reframing_mode: str = "face_track", subtitle_style: str = "hormozi_yellow",
    subtitle_text: Optional[str] = None, hook_title: Optional[str] = None,
    burn_hook_banner: bool = True, output_path: Optional[Path] = None,
    base_dir: Optional[Path] = None, notes: Optional[List[str]] = None,
    draft: bool = False, source_permission: str = "own",
) -> str:
    notes = notes if notes is not None else []
    if base_dir is None:
        base_dir = Path(__file__).resolve().parent.parent.parent
    duration = max(3.0, min(float(duration), 180.0))
    if draft:
        duration = min(duration, 8.0)

    if source_permission == "not_sure":
        notes.append("WARNING: Re-uploading other creators' videos can get the channel demonetised or struck.")

    temp_dir = get_temp_dir(base_dir)
    stamp = int(time.time() * 1000)
    raw_segment = temp_dir / f"raw_segment_{stamp}.mp4"
    ass_path = temp_dir / f"subs_{stamp}.ass"
    hook_txt: Optional[Path] = None
    downloaded: Optional[Path] = None

    OW, OH = (540, 960) if draft else (1080, 1920)
    preset = "ultrafast" if draft else "veryfast"
    crf = "30" if draft else "20"

    with heavy_job():
        try:
            # 1. source
            if is_url(video_source):
                downloaded = _download_target_segment_ytdlp(video_source.strip(), start_time, duration + 7.0, raw_segment)
                input_file, seek, det_start = downloaded, ["-ss", "0"], 0.0
            else:
                input_file = Path(video_source.strip().strip('"'))
                if not input_file.exists():
                    raise FileNotFoundError(f"Source video file not found: {video_source}")
                seek, det_start = ["-ss", str(start_time)], start_time

            info = probe(str(input_file))
            if not info["has_video"]:
                raise ValueError("The selected file has no video stream.")
            W, H = info["width"], info["height"]
            cw = int(H * 9 / 16) // 2 * 2                       # even width of a 9:16 window at the SOURCE height
            already_vertical = W <= cw + 2

            # 2. reframing (all expressions are resolution independent)
            if already_vertical or reframing_mode == "center_crop":
                v_chain = f"[0:v]scale={OW}:{OH}:force_original_aspect_ratio=increase,crop={OW}:{OH},setsar=1[v1]"
            elif reframing_mode == "face_track":
                x = detect_active_speaker_crop(input_file, det_start, duration, W, H, notes)
                v_chain = f"[0:v]crop={cw}:{H}:{x}:0,scale={OW}:{OH},setsar=1[v1]"
            elif reframing_mode == "split_screen":
                top_h = OH // 2
                v_chain = (
                    "[0:v]split[a][b];"
                    f"[a]crop={cw}:{H}:(in_w-{cw})/2:0,scale={OW}:{top_h},setsar=1[top];"
                    f"[b]scale={OW//4}:{top_h//4}:force_original_aspect_ratio=increase,crop={OW//4}:{top_h//4},boxblur=6:2,scale={OW}:{top_h},setsar=1[bottom];"
                    "[top][bottom]vstack=inputs=2[v1]")
            elif reframing_mode == "fit_black":
                v_chain = (f"[0:v]scale={OW}:-2,setsar=1[fg];color=c=black:s={OW}x{OH}:r=30[bg];"
                           "[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[v1]")
            else:  # blur_bg
                # blur at 1/4 size then upscale: 2.3x faster than boxblur on full frame
                bw, bh = OW // 4, OH // 4
                v_chain = (
                    "[0:v]split[a][b];"
                    f"[a]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},boxblur=8:2,scale={OW}:{OH},setsar=1[bg];"
                    f"[b]scale={OW}:-2,setsar=1[fg];"
                    "[bg][fg]overlay=(W-w)/2:(H-h)/2[v1]")

            cur = "v1"

            # 3. transcribe & snap_end (if auto_subtitles enabled)
            words = []
            text = strip_emoji((subtitle_text or "").strip())
            if not draft and not text and get_settings().get("auto_subtitles", True):
                raw_words = _transcribe_words(input_file, det_start, duration + 6.0,
                                              get_settings().get("whisper_model", "base"), temp_dir, notes)
                if raw_words:
                    duration = snap_end(raw_words, 0.0, duration)
                    words = [w for w in raw_words if w[1] <= duration]
                    spoken = " ".join(w[2] for w in words)
                    notes.append(f"Transcript: {spoken}")
                    if not hook_title:
                        hook_title = hook_from_words(words)

            # 4. hook banner (first 3.5 s) - text via textfile=, emoji stripped, width-wrapped
            hook = strip_emoji(hook_title or "")
            if burn_hook_banner and hook:
                hook_txt = write_text_file("\n".join(wrap_text(hook, 22)), temp_dir)
                font_sz = int(56 * OW / 1080)
                y_pos = int(260 * OH / 1920)
                v_chain += (
                    f";[{cur}]drawtext=fontfile='{filter_path(find_font())}':textfile='{filter_path(hook_txt)}':reload=0:expansion=none:"
                    f"fontsize={font_sz}:fontcolor=white:box=1:boxcolor=black@0.75:boxborderw=18:line_spacing=10:"
                    f"x=(w-text_w)/2:y={y_pos}:enable='between(t,0,3.5)'[v_hook]")
                cur = "v_hook"

            # 5. subtitles: karaoke > even cues > none
            if words:
                color, size = _SUB_STYLES.get(subtitle_style, _SUB_STYLES["hormozi_yellow"])
                scaled_size = max(24, int(size * OW / 1080))
                margin_v = int(330 * OH / 1920)
                if subtitle_style.startswith("karaoke_"):
                    k_words = [(w[0], w[1], w[2].upper()) for w in words]
                    events = karaoke_events(k_words, per_chunk=3)
                    write_ass_events(ass_path, events, OW, OH, scaled_size, color, secondary_hex="#FFFFFF", outline_hex="#000000", margin_v=margin_v)
                else:
                    cues = _cues_from_words(words)
                    write_ass(ass_path, cues, OW, OH, scaled_size, color, "#000000", margin_v=margin_v, upper=True)
                v_chain += f";[{cur}]subtitles={ass_path.name}[vout]"
                final_map = "[vout]"
            elif text:
                cues = even_cues(text, duration, 4)
                color, size = _SUB_STYLES.get(subtitle_style, _SUB_STYLES["hormozi_yellow"])
                scaled_size = max(24, int(size * OW / 1080))
                margin_v = int(330 * OH / 1920)
                write_ass(ass_path, cues, OW, OH, scaled_size, color, "#000000", margin_v=margin_v, upper=True)
                v_chain += f";[{cur}]subtitles={ass_path.name}[vout]"
                final_map = "[vout]"
            else:
                final_map = f"[{cur}]"

            # 6. output
            if output_path is None:
                output_path = base_dir / "downloads" / "Viral_Clips" / f"ViralReel_9x16_{stamp}.mp4"
            output_path = Path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)

            audio_args = []
            if info.get("has_audio"):
                if not draft:
                    audio_args.extend(["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"])
                audio_args.extend(["-c:a", "aac", "-b:a", "192k"])

            run_ffmpeg([
                *seek, "-i", str(input_file.resolve()), "-t", str(duration),
                "-filter_complex", v_chain, "-map", final_map, "-map", "0:a:0?",
                "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p", "-r", "30",
                *audio_args, "-movflags", "+faststart",
                "-threads", str(ffmpeg_threads()), str(output_path.resolve()),
            ], what="Clip render", cwd=temp_dir, expected=duration)

            if not output_path.exists() or output_path.stat().st_size == 0:
                raise FFmpegError("Render failed: output clip was not created.")
            return str(output_path.resolve())
        finally:
            safe_unlink(raw_segment, ass_path, hook_txt)
            if downloaded:
                safe_unlink(downloaded)
            for p in temp_dir.glob(f"raw_segment_{stamp}*"):
                safe_unlink(p)
