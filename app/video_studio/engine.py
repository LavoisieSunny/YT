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
from typing import List, Dict, Any, Optional, Tuple
import requests

from app import jobs
from app.safety import check_kids_prompt
from app.utils.sync_tools import scene_durations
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

def _wikimedia_scene_image(prompt: str, output_path: Path) -> Optional[str]:
    """Free, no-key real photography fallback via Wikimedia Commons."""
    try:
        words = [w for w in re.sub(r"[^a-zA-Z0-9\s]", " ", prompt).split() if len(w) > 3][:4]
        query = " ".join(words) or "golden sunrise nature"
        r = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query", "generator": "search", "gsrnamespace": "6",
                "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": "6",
                "prop": "imageinfo", "iiprop": "url|mime", "iiurlwidth": "1280", "format": "json",
            },
            headers={"User-Agent": "ReelCraftStudio/1.2 (local creator app)"},
            timeout=10,
        )
        if not r.ok:
            return None
        pages = list((r.json().get("query") or {}).get("pages", {}).values())
        random.shuffle(pages)
        for pg in pages:
            ii = (pg.get("imageinfo") or [{}])[0]
            mime = (ii.get("mime") or "").lower()
            img_url = ii.get("thumburl") or ii.get("url")
            if img_url and ("jpeg" in mime or "png" in mime or "webp" in mime):
                try:
                    return _download_image(img_url, output_path, attempts=1)
                except Exception:
                    continue
    except Exception as e:
        logger.warning("Wikimedia fallback failed: %s", e)
    return None


def _pillow_cinematic_backdrop(aspect_ratio: str, output_path: Path, seed: int = 0) -> str:
    """Offline-safe cinematic gradient + radial glow backdrop so video generation never crashes."""
    from PIL import Image, ImageDraw
    w, h = (768, 1344) if aspect_ratio == "9:16" else (1344, 768)
    palettes = [
        ((15, 23, 42), (88, 28, 135), (245, 158, 11)),   # midnight -> purple -> gold glow
        ((12, 24, 38), (15, 76, 117), (251, 191, 36)),   # deep ocean -> teal -> sunrise
        ((24, 18, 30), (120, 53, 15), (253, 224, 71)),   # warm amber -> golden hour
        ((10, 25, 20), (20, 83, 45), (167, 243, 208)),   # peaceful forest -> soft mint
    ]
    c1, c2, glow = palettes[seed % len(palettes)]
    img = Image.new("RGB", (w, h), c1)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        col = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=col)
    # Soft radial horizon glow
    cx, cy = w // 2, int(h * 0.42)
    for r in range(min(w, h) // 2, 10, -12):
        alpha = 0.04
        col = tuple(int(c2[i] * (1 - alpha) + glow[i] * alpha) for i in range(3))
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=col)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), "JPEG", quality=92)
    return str(output_path)


def _pollinations_with_fallback(encoded_prompt: str, aspect_ratio: str, output_path: Path, seed: int, raw_prompt: str = "") -> str:
    """Tries Pollinations free 512x512 tier, then Wikimedia Commons real photos, then Pillow cinematic backdrop."""
    for model in ("flux", "turbo"):
        try:
            url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=512&height=512&model={model}&nologo=true&seed={seed}"
            return _download_image(url, output_path, attempts=1)
        except Exception as e:
            logger.warning("Pollinations %s failed (%s)", model, e)
            seed += 1
    if raw_prompt:
        wm = _wikimedia_scene_image(raw_prompt, output_path)
        if wm:
            return wm
    return _pillow_cinematic_backdrop(aspect_ratio, output_path, seed)


def generate_ai_scene_image(prompt: str, aspect_ratio: str, output_path: Path) -> str:
    """
    Generates a high-detail cinematic scene via Cloud FLUX.1 (with Wikimedia & offline backdrop fallbacks).
    Zero local RAM usage: streaming download directly to disk.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cinematic_prompt = f"{prompt}, cinematic composition, dramatic lighting, 8k resolution, highly detailed, photorealistic"
    encoded = urllib.parse.quote(cinematic_prompt)
    seed = random.randint(1000, 999999)
    return _pollinations_with_fallback(encoded, aspect_ratio, output_path, seed, raw_prompt=prompt)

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
    fade_filter = f"fade=t=in:st=0:d=0.3,fade=t=out:st={max(0.0, duration - 0.3):.2f}:d=0.3" if duration >= 0.8 else ""
    vf_parts = [_motion_vf(motion, w, h, frames), look]
    if fade_filter:
        vf_parts.append(fade_filter)
    vf_parts.append("format=yuv420p")
    vf = ",".join(vf_parts)
    if subtitle_filter:
        vf += "," + subtitle_filter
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
              make_clip, tag: str, durations: Optional[List[float]] = None) -> str:
    out_video.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = get_temp_dir(BASE_DIR)

    n = max(1, len(image_paths))
    if durations and len(durations) == n:
        total = sum(durations)
        scene_durs = durations
    else:
        total = _audio_window(audio_path, start, end, max_duration)
        scene_durs = [total / n] * n

    stamp = int(time.time() * 1000)
    clips: List[Path] = []
    concat_txt = temp_dir / f"concat_{tag}_{stamp}.txt"

    with heavy_job():
        try:
            for i, img in enumerate(image_paths):
                clip = temp_dir / f"{tag}_{i}_{stamp}.mp4"
                dur_i = scene_durs[i]
                with jobs.span(i / n * 90, (i + 1) / n * 90):
                    make_clip(i, img, dur_i, clip)
                clips.append(clip)

            with open(concat_txt, "w", encoding="utf-8") as f:
                for c in clips:
                    f.write(f"file '{c.resolve().as_posix()}'\n")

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


def overlay_filter(text_file: Path, duration: float, fontsize: int = 56, y: str = "(h-text_h)/2", fade: float = 0.6) -> str:
    alpha = f"if(lt(t,{fade}),t/{fade},if(gt(t,{duration - fade:.2f}),({duration:.2f}-t)/{fade},1))"
    font = filter_path(find_font())
    tfile = filter_path(text_file)
    return (
        f"drawtext=fontfile='{font}':textfile='{tfile}':reload=0:expansion=none:"
        f"fontsize={fontsize}:fontcolor=white:borderw=3:bordercolor=black@0.7:line_spacing=14:"
        f"box=1:boxcolor=black@0.35:boxborderw=24:x=(w-text_w)/2:y={y}:alpha='{alpha}'"
    )


def create_cinematic_motion_clip(image_path: str, duration: float, motion_type: str,
                                 aspect_ratio: str, output_clip_path: Path,
                                 subtitle_filter: Optional[str] = None) -> str:
    look = _WORSHIP_LOOK if not subtitle_filter else _WORSHIP_LOOK + ",eq=brightness=-0.08"
    return _render_image_clip(image_path, duration, motion_type, aspect_ratio, output_clip_path, look, subtitle_filter=subtitle_filter)


def assemble_music_video(
    image_paths: List[str],
    audio_path: str,
    output_video_path: Path,
    aspect_ratio: str = "9:16",
    max_duration: Optional[float] = None,
    audio_start_time: float = 0.0,
    audio_end_time: Optional[float] = None,
    overlays: Optional[List[str]] = None,
) -> str:
    temp_dir = get_temp_dir(BASE_DIR)
    text_files: List[Path] = []
    try:
        def make(i, img, dur, clip):
            sub_filter = None
            if overlays and i < len(overlays) and overlays[i].strip():
                clean_txt = strip_emoji(overlays[i].strip())
                wrapped = "\n".join(wrap_text(clean_txt, 30))
                tf = temp_dir / f"overlay_{int(time.time() * 1000)}_{i}.txt"
                write_text_file(tf, wrapped)
                text_files.append(tf)
                h = 1920 if aspect_ratio == "9:16" else 1080
                sub_filter = overlay_filter(tf, dur, fontsize=int(h * 0.035))
            create_cinematic_motion_clip(img, dur, _WORSHIP_MOTIONS[i % len(_WORSHIP_MOTIONS)], aspect_ratio, clip, subtitle_filter=sub_filter)

        return _assemble(image_paths, audio_path, output_video_path, aspect_ratio,
                         audio_start_time, audio_end_time, max_duration, make, "clip")
    finally:
        for tf in text_files:
            safe_unlink(tf)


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

def generate_kids_scene_image(prompt: str, style_id: str, aspect_ratio: str, output_path: Path,
                              character: str = "", seed: Optional[int] = None) -> str:
    """
    Generates a child-friendly, cartoon/3D scene via Cloud FLUX.1.
    Zero local RAM usage: streamed directly to disk.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    checked_prompt = check_kids_prompt(prompt)
    style = KIDS_STYLE_PRESETS.get(style_id, KIDS_STYLE_PRESETS["3d_pixar"])
    if character:
        kids_prompt = f"{style['prompt_prefix']}, {character}, {checked_prompt}, high detail, child friendly, beautiful composition, masterpiece"
    else:
        kids_prompt = f"{style['prompt_prefix']}, {checked_prompt}, high detail, child friendly, beautiful composition, masterpiece"
    encoded = urllib.parse.quote(kids_prompt)

    img_seed = seed if seed is not None else random.randint(1000, 999999)
    return _pollinations_with_fallback(encoded, aspect_ratio, output_path, img_seed, raw_prompt=prompt)


VOICES = {"en": "en-US-AnaNeural", "hi": "hi-IN-SwaraNeural"}


def generate_kids_narrator_speech(text: str, output_path: Path, lang: str = "en") -> str:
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
    voice_name = VOICES.get(lang, VOICES["en"])

    # --- 1. edge-tts
    try:
        import asyncio
        import edge_tts  # type: ignore

        async def _go():
            comm = edge_tts.Communicate(text, voice_name, rate="-5%", pitch="+4Hz")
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


def build_synced_narration(lines: List[str], n_scenes: int, out_mp3: Path, gap: float = 0.35, lang: str = "en") -> Tuple[List[float], List[List[int]]]:
    temp = get_temp_dir(BASE_DIR)
    stamp = int(time.time() * 1000)
    sil = temp / f"sil_{stamp}.wav"
    run_ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", str(gap), str(sil)], what="Silence")
    wavs, durs = [], []
    lst = temp / f"list_{stamp}.txt"
    try:
        for i, line in enumerate(lines):
            mp3 = temp / f"line_{stamp}_{i}.mp3"
            generate_kids_narrator_speech(line, mp3, lang=lang)
            wav = temp / f"line_{stamp}_{i}.wav"
            run_ffmpeg(["-i", str(mp3), "-ar", "44100", "-ac", "1", str(wav)], what="Normalise line")
            safe_unlink(mp3)
            wavs.append(wav)
            durs.append(probe_duration(str(wav)))
        lst.write_text("".join(f"file '{w.resolve().as_posix()}'\nfile '{sil.resolve().as_posix()}'\n" for w in wavs), encoding="utf-8")
        out_mp3.parent.mkdir(parents=True, exist_ok=True)
        run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(lst), "-ar", "44100", "-ac", "1", "-b:a", "192k", str(out_mp3)], what="Join narration")
        scene_durs, groups = scene_durations(durs, n_scenes, gap=gap)
        return scene_durs, groups
    finally:
        safe_unlink(sil, lst, *wavs)


def mix_voice_music(voice: str, music: str, out_mp3: str, music_gain: float = 0.35) -> str:
    dur = probe_duration(voice)
    run_ffmpeg([
        "-i", voice, "-stream_loop", "-1", "-i", music,
        "-filter_complex",
        f"[0:a]asplit[vsc][vmix];[1:a]volume={music_gain}[m];"
        "[m][vsc]sidechaincompress=threshold=0.02:ratio=10:attack=20:release=400[duck];"
        "[vmix][duck]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.95[o]",
        "-map", "[o]", "-t", f"{dur + 0.5:.2f}", "-b:a", "192k", out_mp3,
    ], what="Mix voice + music", expected=dur)
    return out_mp3


def repeat_video(src: str, target_minutes: float, out: str) -> str:
    length = probe_duration(src)
    n = max(1, math.ceil(target_minutes * 60 / length))
    run_ffmpeg(["-stream_loop", str(n - 1), "-i", src, "-c", "copy", out], what="Repeat video")
    return out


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
    durations: Optional[List[float]] = None,
    groups: Optional[List[List[int]]] = None,
) -> str:
    lines = [ln.strip() for ln in (lyrics or "").splitlines() if ln.strip()] if (lyrics and burn_subtitles) else []
    n = max(1, len(image_paths))

    def caption_for(i: int) -> Optional[str]:
        if not lines:
            return None
        if groups and i < len(groups):
            return "\n".join(lines[j] for j in groups[i] if j < len(lines))
        L = len(lines)
        a = i * L // n
        b = max((i + 1) * L // n, a + 1)
        return "\n".join(lines[a:b])

    def make(i, img, dur, clip):
        create_kids_motion_clip(img, dur, motion_type, aspect_ratio, clip, caption_for(i), subtitle_style)

    return _assemble(image_paths, audio_path, output_video_path, aspect_ratio,
                     audio_start_time, audio_end_time, max_duration, make, "kids", durations=durations)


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
