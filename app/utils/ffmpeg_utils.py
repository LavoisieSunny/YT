"""
Shared helpers for every engine in ReelCraft Studio.

Why this file exists
--------------------
* One place that finds ffmpeg/ffprobe (bundled copy first, then PATH) and gives a
  CLEAR error when they are missing instead of a raw FileNotFoundError.
* run_ffmpeg() always surfaces ffmpeg's own error text (the old code used
  subprocess.run(check=True, stderr=PIPE) and threw the stderr away, so the UI only
  ever showed "Command ... returned non-zero exit status 1").
* heavy_job(): ONE heavy render at a time. On an 8 GB laptop two parallel 1080p
  x264 encodes + a browser is what makes the machine freeze.
* Windows: ffmpeg runs at BELOW_NORMAL priority so the UI stays responsive.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# --------------------------------------------------------------------------- binaries
def _bundle_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent.parent


def find_binary(name: str) -> Optional[str]:
    exe = name + (".exe" if IS_WIN else "")
    candidates = [
        _bundle_root() / "bin" / exe,                      # shipped with the app
        Path(sys.executable).resolve().parent / "bin" / exe,
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return shutil.which(name)


class FFmpegMissing(RuntimeError):
    pass


class FFmpegError(RuntimeError):
    pass


def ffmpeg_bin() -> str:
    p = find_binary("ffmpeg")
    if not p:
        raise FFmpegMissing(
            "FFmpeg was not found. Install it (Windows: `winget install Gyan.FFmpeg`) "
            "or put ffmpeg.exe and ffprobe.exe in the 'bin' folder next to run.py, then restart."
        )
    return p


def ffprobe_bin() -> str:
    p = find_binary("ffprobe")
    if not p:
        raise FFmpegMissing("ffprobe was not found (it ships together with FFmpeg).")
    return p


def ffmpeg_available() -> bool:
    return bool(find_binary("ffmpeg") and find_binary("ffprobe"))


# --------------------------------------------------------------------------- limits
def ffmpeg_threads() -> int:
    """Leave one core for the OS/UI. 2-core laptop -> 1, 4-core -> 3, 8+ -> 4."""
    return max(1, min(4, (os.cpu_count() or 2) - 1))


def ensure_disk(path, need_gb: float = 2.0) -> None:
    p = Path(path).resolve()
    while not p.exists() and p != p.parent:
        p = p.parent
    free = shutil.disk_usage(str(p)).free / 1e9
    if free < need_gb:
        raise FFmpegError(f"Only {free:.1f} GB free on that drive - need about {need_gb} GB.")


_HEAVY = threading.Semaphore(1)


@contextmanager
def heavy_job():
    """Serialise heavy renders. Extra requests simply wait their turn."""
    _HEAVY.acquire()
    try:
        from app import jobs
        jobs.check_cancel()                 # cancelled while waiting in the queue
        jobs.set_running("Rendering...")
        yield
    finally:
        _HEAVY.release()


def _popen_flags() -> int:
    if IS_WIN:
        return getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


# --------------------------------------------------------------------------- running
def run_ffmpeg(args: Sequence[str], what: str = "FFmpeg", cwd: Optional[Path] = None,
               timeout: Optional[int] = 60 * 60, expected: Optional[float] = None, stall: Optional[int] = 180) -> None:
    """args = everything AFTER 'ffmpeg'.  expected = length (s) of the OUTPUT -> drives the progress bar.
    Streams ffmpeg's `-progress` output, supports cancel (jobs.cancel kills the process)."""
    from app import jobs
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats",
           *map(str, args)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                            cwd=str(cwd) if cwd else None, creationflags=_popen_flags())
    jobs.attach_process(proc)
    err: List[str] = []
    t = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)   # drain stderr: a full pipe would stall ffmpeg
    t.start()
    state = {"killed": ""}

    def _kill(reason: str):
        state["killed"] = reason
        try:
            proc.kill()
        except Exception:
            pass

    # Watchdog: a hung ffmpeg (no output at all) used to block this function forever, because the timeout was only
    # checked when a progress line arrived.  A timer kills the process no matter what.
    watchdog = threading.Timer(timeout or 10 ** 6, _kill, args=("timed out",))
    watchdog.daemon = True
    watchdog.start()
    last_advance, last_us = time.time(), -1
    try:
        for line in proc.stdout:
            if line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    us = last_us
                if us > last_us:
                    last_us, last_advance = us, time.time()
                    if expected:
                        jobs.report_fraction(us / 1e6 / expected * 0.99)
            if stall and time.time() - last_advance > stall:           # output position has not moved for `stall` seconds
                _kill("stalled (no progress)")
        proc.wait()
    finally:
        watchdog.cancel()
        t.join(timeout=5)
        jobs.detach_process()
    if state["killed"] and not jobs.cancelled():
        raise FFmpegError(f"{what} {state['killed']} - ffmpeg was stopped. Check that the clip really exists inside the source video.")
    if jobs.cancelled():
        raise jobs.Cancelled()
    if proc.returncode != 0:
        tail = ("".join(err)).strip().splitlines()[-6:]
        raise FFmpegError(f"{what} failed: " + " | ".join(tail))
    jobs.report_fraction(1.0)


def run_ffmpeg_capture(args: Sequence[str], timeout: int = 60 * 30) -> str:
    """Like run_ffmpeg but returns stderr (for loudnorm JSON / astats parsing)."""
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", *map(str, args)]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                       errors="replace", timeout=timeout, creationflags=_popen_flags())
    if r.returncode != 0:
        raise FFmpegError("FFmpeg analysis failed: " + " | ".join((r.stderr or "").strip().splitlines()[-4:]))
    return (r.stderr or "") + "\n" + (r.stdout or "")


def probe(path: str) -> Dict:
    r = subprocess.run(
        [ffprobe_bin(), "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,width,height,sample_rate",
         "-of", "json", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
        creationflags=_popen_flags(),
    )
    if r.returncode != 0:
        raise FFmpegError(f"Cannot read media file: {(r.stderr or '').strip()[-200:]}")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return {
        "duration": float(data.get("format", {}).get("duration") or 0.0),
        "width": int(video["width"]) if video and video.get("width") else 0,
        "height": int(video["height"]) if video and video.get("height") else 0,
        "has_video": video is not None,
        "has_audio": audio is not None,
        "sample_rate": int(audio["sample_rate"]) if audio and audio.get("sample_rate") else 44100,
    }


def verify_media(path, expected_width: int = 0, expected_height: int = 0,
                 require_audio: bool = False, min_duration: float = 0.3) -> Dict:
    """Probe a rendered file to verify streams, resolution, and duration (Probe -> Edit -> Verify)."""
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        raise FFmpegError(f"Output file was not created or is empty: {p.name}")
    info = probe(str(p))
    if not info["has_video"] or info["width"] <= 0 or info["height"] <= 0:
        raise FFmpegError(f"Rendered file has no valid video stream: {p.name}")
    if info["duration"] < min_duration:
        raise FFmpegError(f"Rendered file is too short ({info['duration']:.2f}s): {p.name}")
    if expected_width and info["width"] != expected_width:
        raise FFmpegError(f"Unexpected width {info['width']} (expected {expected_width}): {p.name}")
    if expected_height and info["height"] != expected_height:
        raise FFmpegError(f"Unexpected height {info['height']} (expected {expected_height}): {p.name}")
    if require_audio and not info["has_audio"]:
        raise FFmpegError(f"Rendered file is missing audio track: {p.name}")
    return info


def probe_duration(path: str, default: float = 0.0) -> float:
    try:
        return probe(path)["duration"] or default
    except Exception:
        return default


# --------------------------------------------------------------------------- text / fonts
_FONT_CANDIDATES = [
    os.environ.get("REELCRAFT_FONT", ""),
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def find_font() -> str:
    for c in _FONT_CANDIDATES:
        if c and Path(c).exists():
            return c
    raise FFmpegError("No bold TTF font found for text overlays. Set the REELCRAFT_FONT environment variable to a .ttf path.")


_DEVANAGARI_FONTS = [
    os.environ.get("REELCRAFT_DEVANAGARI_FONT", ""),
    "C:/Windows/Fonts/NirmalaB.ttf", "C:/Windows/Fonts/Nirmala.ttf", "C:/Windows/Fonts/mangalb.ttf",
    "/System/Library/Fonts/Supplemental/DevanagariMT.ttc", "/Library/Fonts/Devanagari Sangam MN.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf", "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
]


def find_devanagari_font() -> Optional[str]:
    """A font that really contains Devanagari (Windows: Nirmala UI / Mangal), or None."""
    for c in _DEVANAGARI_FONTS:
        if c and Path(c).exists():
            return c
    return None


def find_font_for(text: str) -> str:
    """Font for a caption: a Devanagari font when the text has Devanagari, otherwise the normal bold font."""
    if any("\u0900" <= ch <= "\u097F" for ch in text or ""):
        return find_devanagari_font() or find_font()
    return find_font()


def ass_font_name() -> str:
    if IS_WIN or IS_MAC:
        return "Arial"
    return "DejaVu Sans"


def filter_path(p) -> str:
    """Escape a filesystem path for use INSIDE an ffmpeg filter option (fontfile=, textfile=)."""
    s = str(p).replace("\\", "/")
    s = s.replace(":", r"\:").replace("'", r"\'")
    return s


# Arial/DejaVu have no emoji glyphs -> drawtext/libass would print empty boxes.
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0000FE0F\U0000200D\U000020E3\U0001F1E6-\U0001F1FF]+"
)


def strip_emoji(text: str) -> str:
    return re.sub(r"[ \t]{2,}", " ", _EMOJI_RE.sub("", text or "")).strip()


def wrap_text(text: str, width: int) -> List[str]:
    lines, cur, cur_len = [], [], 0
    for w in (text or "").split():
        if cur and cur_len + len(w) + 1 > width:
            lines.append(" ".join(cur))
            cur, cur_len = [w], len(w)
        else:
            cur.append(w)
            cur_len += len(w) + 1
    if cur:
        lines.append(" ".join(cur))
    return lines


def write_text_file(text: str, temp_dir: Path) -> Path:
    """drawtext reads this via textfile= -> no quoting/escaping problems with : % , ; [ ] \\ '"""
    temp_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(suffix=".txt", prefix="txt_", dir=str(temp_dir))
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return Path(name)


# --------------------------------------------------------------------------- subtitles (ASS)
def _ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def chunk_words(text: str, per_chunk: int = 4) -> List[str]:
    words = strip_emoji(text).split()
    return [" ".join(words[i:i + per_chunk]) for i in range(0, len(words), per_chunk)]


def even_cues(text: str, duration: float, per_chunk: int = 4) -> List[Tuple[float, float, str]]:
    """No transcript timings available -> spread word-chunks evenly over the clip."""
    chunks = chunk_words(text, per_chunk)
    if not chunks:
        return []
    step = duration / len(chunks)
    return [(i * step, (i + 1) * step, c) for i, c in enumerate(chunks)]


def write_ass(path: Path, cues: List[Tuple[float, float, str]], width: int, height: int,
              font_size: int, primary_hex: str, outline_hex: str = "#000000",
              margin_v: int = 330, upper: bool = False) -> Path:
    safe = []
    for s, e, txt in cues:
        t = txt.replace("{", "(").replace("}", ")").replace("\n", r"\N")
        safe.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},Main,,0,0,0,,{t.upper() if upper else t}")
    content = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        f"Style: Main,{ass_font_name()},{font_size},{_ass_color(primary_hex)},&H000000FF,{_ass_color(outline_hex)},"
        f"&H64000000,1,0,0,0,100,100,0,0,1,6,2,2,60,60,{margin_v},1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
        + "\n".join(safe) + "\n"
    )
    path.write_text(content, encoding="utf-8")
    return path


def write_ass_events(path: Path, events: Sequence[Tuple[float, float, str]], width: int, height: int,
                     font_size: int, primary_hex: str, secondary_hex: str = "#FFFFFF",
                     outline_hex: str = "#000000", margin_v: int = 330, font_name: Optional[str] = None) -> Path:
    safe = []
    for s, e, txt in events:
        t = txt.replace("\n", r"\N")
        safe.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},Main,,0,0,0,,{t}")
    content = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        f"Style: Main,{font_name or ass_font_name()},{font_size},{_ass_color(primary_hex)},{_ass_color(secondary_hex)},{_ass_color(outline_hex)},"
        f"&H64000000,1,0,0,0,100,100,0,0,1,6,2,2,60,60,{margin_v},1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
        + "\n".join(safe) + "\n"
    )
    path.write_text(content, encoding="utf-8")
    return path



# --------------------------------------------------------------------------- misc
def safe_unlink(*paths) -> None:
    for p in paths:
        try:
            if p:
                Path(p).unlink(missing_ok=True)
        except Exception:
            pass
