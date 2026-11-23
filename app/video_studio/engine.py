import os
import sys
import time
import math
import shutil
import random
import urllib.parse
import subprocess
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional
import requests

from app import jobs
from app.utils.ffmpeg_utils import (
    FFmpegError, run_ffmpeg, heavy_job, probe_duration, ffmpeg_threads, find_font,
    filter_path, strip_emoji, wrap_text, write_text_file, safe_unlink, probe,
)

logger = logging.getLogger("video_studio")
logger.setLevel(logging.INFO)

TEMP_DIR_NAME = ".studio_temp"

def get_temp_dir(base_dir: Path) -> Path:
    temp_dir = base_dir / TEMP_DIR_NAME
    temp_dir.mkdir(parents=True, exist_ok=True)
    return temp_dir

def clean_temp_storage(base_dir: Path) -> int:
    """
    Purges temporary video chunks and cache files to preserve disk space.
    Returns bytes freed.
    """
    temp_dir = base_dir / TEMP_DIR_NAME
    freed = 0
    if temp_dir.exists():
        for item in temp_dir.glob("*"):
            try:
                if item.is_file():
                    freed += item.stat().st_size
                    item.unlink(missing_ok=True)
                elif item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
            except Exception:
                pass
    return freed

def get_storage_stats(base_dir: Path, downloads_dir: Optional[Path] = None) -> Dict[str, Any]:
    """
    Returns storage metrics for the user.
    """
    downloads_dir = downloads_dir or (base_dir / "downloads")   # FIX: honour the user-chosen download folder
    temp_dir = base_dir / TEMP_DIR_NAME

    def dir_size(p: Path) -> int:
        if not p.exists():
            return 0
        total = 0
        for f in p.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                except Exception:
                    pass
        return total

    dl_size = dir_size(downloads_dir)
    tmp_size = dir_size(temp_dir)

    return {
        "downloads_bytes": dl_size,
        "downloads_mb": round(dl_size / (1024 * 1024), 1),
        "temp_bytes": tmp_size,
        "temp_mb": round(tmp_size / (1024 * 1024), 1),
        "total_mb": round((dl_size + tmp_size) / (1024 * 1024), 1)
    }

def get_audio_duration(audio_path: str) -> float:
    d = probe_duration(audio_path, 0.0)
    if d <= 0:
        raise FFmpegError(f"Cannot read audio duration of: {audio_path}")
    return d


def _download_image(url: str, output_path: Path, attempts: int = 3) -> str:
    """Pollinations is a free shared service: it rate-limits (429) and sometimes returns an HTML/JSON
    error with HTTP 200.  The old code saved that as .jpg and ffmpeg failed later with a cryptic error."""
    import time as _t
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    last = None
    for i in range(attempts):
        try:
            resp = requests.get(url, headers=headers, stream=True, timeout=(10, 90))
            if resp.status_code == 429:
                raise RuntimeError("image service is busy (429)")
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "").lower()
            if "image" not in ctype:
                raise RuntimeError(f"image service returned {ctype or 'unknown content'}")
            tmp = output_path.with_suffix(".part")
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)
            if tmp.stat().st_size < 2048:
                tmp.unlink(missing_ok=True)
                raise RuntimeError("image service returned an empty image")
            tmp.replace(output_path)
            return str(output_path)
        except Exception as e:
            last = e
            _t.sleep(2 * (i + 1))
    raise RuntimeError(f"Could not generate scene image after {attempts} tries: {last}")

def generate_ai_scene_image(prompt: str, aspect_ratio: str, output_path: Path) -> str:
    """
    Generates a high-detail cinematic scene via Cloud FLUX.1.
    Zero local RAM usage: streaming download directly to disk.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    # Enrich prompt for sacred / cinematic worship aesthetics
    cinematic_prompt = f"cinematic biblical masterpiece, {prompt}, 8k resolution, volumetric golden hour sacred lighting, highly detailed, dramatic atmosphere, cinematic composition, photorealistic, Unreal Engine 5 render style"
    encoded = urllib.parse.quote(cinematic_prompt)

    # Resolution according to aspect ratio
    if aspect_ratio == "9:16":
        width, height = 768, 1344
    else: # 16:9
        width, height = 1344, 768

    seed = random.randint(1000, 999999)
    url = f"https://image.pollinations.ai/prompt/{encoded}?width={width}&height={height}&model=flux&nologo=true&seed={seed}"

    return _download_image(url, output_path)

# ============================================================================
# SHARED RENDER PIPELINE (worship + kids)
# ============================================================================
from app.config import BASE_DIR

FPS = 30


def _canvas(aspect_ratio: str):
    return (1080, 1920) if aspect_ratio == "9:16" else (1920, 1080)


def _motion_vf(motion: str, w: int, h: int, frames: int) -> str:
    """
    Camera motion with zoompan.

    FIXES vs original
      * Motion is now driven by progress (on/frames) over the WHOLE scene.  The old formulas
        (`min(zoom+0.0015,1.15)`, `on*0.8`) finished after ~3 s and then the picture froze for the rest
        of a 15-30 s scene (verified: frames at 6 s and 11 s were identical, PSNR 49.8 dB).
      * Pre-scale is 1.5x (not 2x) - same smoothness, ~13 % faster, far less RAM per frame.
      * force_original_aspect_ratio=increase + crop: the old plain scale=W:H STRETCHED any image whose
        aspect ratio differed from the video (e.g. a 16:9 image in a 9:16 video).
    """
    zw, zh = int(w * 1.5), int(h * 1.5)
    pre = f"scale={zw}:{zh}:force_original_aspect_ratio=increase,crop={zw}:{zh},setsar=1,"
    n = max(1, frames)
    cx = "iw/2-(iw/zoom/2)"
    cy = "ih/2-(ih/zoom/2)"
    motions = {
        # worship
        "zoom_in":       f"z='1+0.15*on/{n}':x='{cx}':y='{cy}'",
        "zoom_out":      f"z='1.15-0.15*on/{n}':x='{cx}':y='{cy}'",
        "pan_right":     f"z=1.12:x='(iw-iw/zoom)*on/{n}':y='{cy}'",
        "subtle_pulse":  f"z='1.05+0.04*sin(on*0.05)':x='{cx}':y='{cy}'",
        # kids
        "playful_bounce":   f"z=1.08:x='{cx}':y='{cy}+15*sin(on*0.14)'",
        "whimsical_float":  f"z='1.06+0.02*sin(on*0.06)':x='{cx}+20*sin(on*0.04)':y='{cy}+12*cos(on*0.05)'",
        "joyful_pop_zoom":  f"z='1+0.1*min(on/15,1)+0.08*on/{n}':x='{cx}':y='{cy}'",
        "storybook_pan":    f"z=1.12:x='(iw-iw/zoom)*on/{n}':y='{cy}'",
    }
    expr = motions.get(motion) or motions["subtle_pulse"]
    return f"{pre}zoompan={expr}:d={n}:s={w}x{h}:fps={FPS}"


def _render_image_clip(image_path: str, duration: float, motion: str, aspect_ratio: str,
                       out_clip: Path, look: str, subtitle_filter: Optional[str] = None) -> str:
    out_clip.parent.mkdir(parents=True, exist_ok=True)
    w, h = _canvas(aspect_ratio)
    frames = max(1, int(round(duration * FPS)))
    vf = _motion_vf(motion, w, h, frames) + "," + look + ",format=yuv420p"
    if subtitle_filter:
        vf += "," + subtitle_filter
    # veryfast/crf20 (was ultrafast/crf19): the final mux is a stream copy, so these clips ARE the final
    # picture quality - ultrafast made the finished video 2-3x bigger for no visual gain.
    run_ffmpeg([
        "-loop", "1", "-framerate", str(FPS), "-i", image_path, "-vf", vf,
        "-frames:v", str(frames), "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-threads", str(ffmpeg_threads()), str(out_clip),
    ], what=f"Rendering scene clip ({motion})", expected=duration)
    return str(out_clip)


def _audio_window(audio_path: str, start: float, end: Optional[float], max_duration: Optional[float]) -> float:
    raw = get_audio_duration(audio_path)
    start = max(0.0, min(start or 0.0, max(0.0, raw - 1.0)))
    if end and end > start:
        total = min(end, raw) - start
    elif max_duration:
        total = min(max_duration, raw - start)
    else:
        total = raw - start
    return max(1.0, total)


def _assemble(image_paths: List[str], audio_path: str, out_video: Path, aspect_ratio: str,
              start: float, end: Optional[float], max_duration: Optional[float],
              make_clip, tag: str) -> str:
    out_video.parent.mkdir(parents=True, exist_ok=True)
    # FIX: temp dir was output_video_path.parent.parent -> with a custom download folder (e.g. D:\Videos)
    # temp files went to D:\ and "Clean cache" (which scans BASE_DIR/.studio_temp) never found them.
    temp_dir = get_temp_dir(BASE_DIR)

    total = _audio_window(audio_path, start, end, max_duration)
    n = max(1, len(image_paths))
    scene_dur = total / n
    stamp = int(time.time() * 1000)
    clips: List[Path] = []
    concat_txt = temp_dir / f"concat_{tag}_{stamp}.txt"

    with heavy_job():
        try:
            for i, img in enumerate(image_paths):
                clip = temp_dir / f"{tag}_{i}_{stamp}.mp4"
                with jobs.span(i / n * 90, (i + 1) / n * 90):
                    make_clip(i, img, scene_dur, clip)
                clips.append(clip)

            with open(concat_txt, "w", encoding="utf-8") as f:
                for c in clips:
                    f.write(f"file '{c.resolve().as_posix()}'\n")

            # -ss/-t placed before the audio -i apply to the audio input only.
            with jobs.span(90, 100):
                run_ffmpeg([
                    "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                    "-ss", str(start), "-t", str(total), "-i", audio_path,
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "256k",
                    "-movflags", "+faststart", "-shortest", str(out_video),
                ], what="Final mux", expected=total)
            return str(out_video)
        finally:
            safe_unlink(concat_txt, *clips)


# ============================================================================
# WORSHIP / JESUS EDIT VIDEO
# ============================================================================
_WORSHIP_LOOK = "eq=contrast=1.05:brightness=0.01:saturation=1.08"
_WORSHIP_MOTIONS = ["zoom_in", "zoom_out", "pan_right", "subtle_pulse"]


def create_cinematic_motion_clip(image_path: str, duration: float, motion_type: str,
                                 aspect_ratio: str, output_clip_path: Path) -> str:
    return _render_image_clip(image_path, duration, motion_type, aspect_ratio, output_clip_path, _WORSHIP_LOOK)


def assemble_music_video(
    image_paths: List[str],
    audio_path: str,
    output_video_path: Path,
    aspect_ratio: str = "9:16",
    max_duration: Optional[float] = None,
    audio_start_time: float = 0.0,
    audio_end_time: Optional[float] = None,
) -> str:
    def make(i, img, dur, clip):
        create_cinematic_motion_clip(img, dur, _WORSHIP_MOTIONS[i % len(_WORSHIP_MOTIONS)], aspect_ratio, clip)

    return _assemble(image_paths, audio_path, output_video_path, aspect_ratio,
                     audio_start_time, audio_end_time, max_duration, make, "clip")


# ============================================================================
# KIDS & TODDLER RHYMES / POEMS VIDEO STUDIO ENGINE
# ============================================================================

KIDS_STYLE_PRESETS = {
    "3d_pixar": {
        "id": "3d_pixar",
        "name": "3D Pixar / Disney Animation",
        "badge": "3D PIXAR",
        "description": "Adorable rounded 3D characters, vibrant colorful lighting, soft cartoon textures, 8k Pixar look",
        "prompt_prefix": "cute 3D Pixar animation style, adorable rounded cartoon character, bright vibrant joyful colors, soft cinematic lighting, raytraced cute render, 8k, Unreal Engine 5 cartoon",
    },
    "2d_storybook": {
        "id": "2d_storybook",
        "name": "Vibrant 2D Storybook Cartoon",
        "badge": "2D NURSERY",
        "description": "Cheerful Cocomelon & ChuChu TV style 2D nursery illustration, bright joyful pastel colors, clean vector art",
        "prompt_prefix": "vibrant 2D animated nursery rhyme cartoon, Cocomelon colorful storybook illustration, clean vector art, cute cheerful toddler aesthetic, bright joyful pastel colors",
    },
    "claymation": {
        "id": "claymation",
        "name": "Playful Claymation & Felt",
        "badge": "CLAYMATION",
        "description": "Whimsical handmade preschool claymation, soft felt fabric textures, warm gentle lighting",
        "prompt_prefix": "cute stop-motion claymation, handmade felt fabric textures, whimsical preschool cartoon, warm soft lighting, playful tactile aesthetic",
    },
    "watercolor_fairytale": {
        "id": "watercolor_fairytale",
        "name": "Whimsical Watercolor Bedtime Tale",
        "badge": "FAIRY TALE",
        "description": "Dreamy soft children's picture book watercolor and ink, sweet gentle bedtime story art",
        "prompt_prefix": "whimsical children's picture book illustration, soft gentle watercolor and ink, sweet dreamy bedtime story style, beautiful storybook painting",
    }
}

def get_kids_styles() -> Dict[str, Any]:
    return KIDS_STYLE_PRESETS

def generate_kids_scene_image(prompt: str, style_id: str, aspect_ratio: str, output_path: Path) -> str:
    """
    Generates a child-friendly, cartoon/3D scene via Cloud FLUX.1.
    Zero local RAM usage: streamed directly to disk.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    style = KIDS_STYLE_PRESETS.get(style_id, KIDS_STYLE_PRESETS["3d_pixar"])
    kids_prompt = f"{style['prompt_prefix']}, {prompt}, high detail, child friendly, beautiful composition, masterpiece"
    encoded = urllib.parse.quote(kids_prompt)

    if aspect_ratio == "9:16":
        width, height = 768, 1344
    else: # 16:9
        width, height = 1344, 768

    seed = random.randint(1000, 999999)
    url = f"https://image.pollinations.ai/prompt/{encoded}?width={width}&height={height}&model=flux&nologo=true&seed={seed}"
    return _download_image(url, output_path)

def generate_kids_narrator_speech(text: str, output_path: Path) -> str:
    """
    Cheerful narrator voice.  Engines, in order:
      1. edge-tts (pip install edge-tts) - neural child-friendly voice, any OS, needs internet.
      2. Windows SAPI (pywin32) + FFmpeg pitch/warmth filter.
    FIXES: SAPI sample rate was assumed to be 44.1 kHz.  Most SAPI voices write 22.05 kHz, and
    `asetrate=44100*1.12` on that gives ~2.2x speed (chipmunk).  We now read the real rate.
    Also no longer crashes with a bare ImportError on macOS/Linux.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("No narration text.")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    errors = []

    # --- 1. edge-tts
    try:
        import asyncio
        import edge_tts  # type: ignore

        async def _go():
            comm = edge_tts.Communicate(text, "en-US-AnaNeural", rate="-5%", pitch="+4Hz")
            await comm.save(str(output_path.with_suffix(".tts.mp3")))

        asyncio.run(_go())
        raw = output_path.with_suffix(".tts.mp3")
        run_ffmpeg(["-i", str(raw), "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "44100", "-b:a", "192k", str(output_path)],
                   what="Narrator polish")
        safe_unlink(raw)
        return str(output_path)
    except ImportError:
        errors.append("edge-tts not installed")
    except Exception as e:
        errors.append(f"edge-tts failed: {e}")

    # --- 2. Windows SAPI
    raw_wav = output_path.with_suffix(".raw.wav")
    try:
        import win32com.client  # type: ignore
        speaker = win32com.client.Dispatch("SAPI.SpVoice")
        stream = win32com.client.Dispatch("SAPI.SpFileStream")
        try:
            stream.Format.Type = 39           # SAFT44kHz16BitMono
        except Exception:
            pass
        stream.Open(str(raw_wav), 3)          # SSFMCreateForWrite
        speaker.AudioOutputStream = stream
        speaker.Speak(text)
        stream.Close()

        sr = probe(str(raw_wav))["sample_rate"] or 22050
        # pitch x1.12, tempo x0.95  ->  asetrate gives tempo x1.12, so atempo = 0.95/1.12
        af = (f"asetrate={int(sr * 1.12)},aresample=44100,atempo={0.95 / 1.12:.4f},"
              "equalizer=f=3200:t=q:w=1:g=2.5,loudnorm=I=-16:TP=-1.5:LRA=11")
        run_ffmpeg(["-i", str(raw_wav), "-af", af, "-ar", "44100", "-b:a", "192k", str(output_path)],
                   what="Narrator polish")
        return str(output_path)
    except ImportError:
        errors.append("pywin32 not installed / not Windows")
    finally:
        safe_unlink(raw_wav)

    raise RuntimeError("No speech engine available (" + "; ".join(errors) + "). "
                       "Run: pip install edge-tts   (works on every OS, needs internet).")


_KIDS_LOOK = "eq=contrast=1.08:brightness=0.02:saturation=1.20"
_KIDS_COLORS = {
    "rainbow_pop": ("#00F0FF", "#FF007F"),
    "storybook_white": ("#FFFFFF", "#000000"),
    "bubbly_yellow": ("#FFE600", "#000000"),
}


def create_kids_motion_clip(image_path: str, duration: float, motion_type: str, aspect_ratio: str,
                            output_clip_path: Path, subtitle_text: Optional[str] = None,
                            subtitle_style: str = "bubbly_yellow") -> str:
    """Kids clip + optional sing-along caption.  Caption goes through textfile= (see ffmpeg_utils),
    is word-wrapped (the old single line ran off the screen) and emoji are stripped (no glyphs in Arial)."""
    sub_filter, txt_file = None, None
    clean = strip_emoji(subtitle_text or "")
    if clean:
        portrait = aspect_ratio == "9:16"
        font_size = 64 if portrait else 56
        lines = wrap_text(clean, 22 if portrait else 40)
        txt_file = write_text_file("\n".join(lines), get_temp_dir(BASE_DIR))
        color, border = _KIDS_COLORS.get(subtitle_style, _KIDS_COLORS["bubbly_yellow"])
        y = "h-th-300" if portrait else "h-th-90"
        sub_filter = (
            f"drawtext=fontfile='{filter_path(find_font())}':textfile='{filter_path(txt_file)}':reload=0:expansion=none:"
            f"fontsize={font_size}:fontcolor={color}:borderw=6:bordercolor={border}:line_spacing=10:"
            f"x=(w-text_w)/2:y={y}"
        )
    try:
        return _render_image_clip(image_path, duration, motion_type, aspect_ratio, output_clip_path, _KIDS_LOOK, sub_filter)
    finally:
        safe_unlink(txt_file)


def assemble_kids_rhyme_video(
    image_paths: List[str],
    audio_path: str,
    output_video_path: Path,
    lyrics: Optional[str] = None,
    aspect_ratio: str = "16:9",
    max_duration: Optional[float] = None,
    audio_start_time: float = 0.0,
    audio_end_time: Optional[float] = None,
    motion_type: str = "playful_bounce",
    subtitle_style: str = "bubbly_yellow",
    burn_subtitles: bool = True,
) -> str:
    lines = [ln.strip() for ln in (lyrics or "").splitlines() if ln.strip()] if (lyrics and burn_subtitles) else []
    n = max(1, len(image_paths))

    def caption_for(i: int) -> Optional[str]:
        # FIX: old code used lines[i % len(lines)] -> with more lines than scenes the extra lyrics were never
        # shown, with fewer lines they repeated from the top.  Now lines are spread evenly over the scenes.
        if not lines:
            return None
        L = len(lines)
        a = i * L // n
        b = max((i + 1) * L // n, a + 1)
        return "\n".join(lines[a:b])

    def make(i, img, dur, clip):
        create_kids_motion_clip(img, dur, motion_type, aspect_ratio, clip, caption_for(i), subtitle_style)

    return _assemble(image_paths, audio_path, output_video_path, aspect_ratio,
                     audio_start_time, audio_end_time, max_duration, make, "kids")


# ============================================================================
# PRECISION TRIMMER
# ============================================================================
_AUDIO_CODECS = {
    ".mp3":  ["-c:a", "libmp3lame", "-b:a", "320k"],
    ".wav":  ["-c:a", "pcm_s16le"],
    ".flac": ["-c:a", "flac"],
    ".m4a":  ["-c:a", "aac", "-b:a", "256k"],
    ".aac":  ["-c:a", "aac", "-b:a", "256k"],
    ".ogg":  ["-c:a", "libopus", "-b:a", "160k"],
    ".opus": ["-c:a", "libopus", "-b:a", "160k"],
}
_MP4_FAMILY = {".mp4", ".m4v", ".mov", ".mkv"}


def trim_media_file(input_path: str, start_time: float, end_time: float, output_path: Path,
                    precise: bool = True) -> str:
    """
    precise=True : frame-accurate re-encode (x264 crf18 / audio codec of the same type).
    precise=False: stream copy - instant and truly lossless, but cuts snap to the nearest keyframe.

    FIXES: `.webm/.flac/.ogg/.opus` inputs crashed ffmpeg (libx264 cannot go into WebM, and audio-only
    files were treated as video because the decision was made from the *extension*, so FLAC got
    `-c:v libx264`).  We now ask ffprobe whether a video stream exists and fall back to a safe
    container; the REAL output path is returned (it can differ in extension).
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.5, end_time - start_time)
    info = probe(input_path)
    ext = output_path.suffix.lower()

    with heavy_job():
        if not info["has_video"]:                     # ---- audio only
            if ext not in _AUDIO_CODECS:
                output_path = output_path.with_suffix(".mp3")
                ext = ".mp3"
            # FLAC/WAV re-encode is lossless anyway, and `-c copy` on FLAC leaves a stale duration in the header.
            use_copy = (not precise) and ext in (".mp3", ".m4a", ".aac", ".ogg", ".opus")
            codec = ["-c", "copy"] if use_copy else _AUDIO_CODECS[ext]
            run_ffmpeg(["-ss", str(start_time), "-t", str(dur), "-i", input_path, "-vn", *codec, str(output_path)],
                       what="Audio trim")
        else:                                         # ---- video
            if ext not in _MP4_FAMILY:
                output_path = output_path.with_suffix(".mp4")
            if precise:
                codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                         "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", "-threads", str(ffmpeg_threads())]
            else:
                codec = ["-c", "copy", "-avoid_negative_ts", "make_zero"]
            run_ffmpeg(["-ss", str(start_time), "-t", str(dur), "-i", input_path, *codec, str(output_path)],
                       what="Video trim")
    return str(output_path)
