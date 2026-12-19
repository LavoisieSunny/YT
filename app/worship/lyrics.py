"""
Worship lyric video generator: LRC parser, ASS generator, and video burner.
"""
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Tuple

from app.config import BASE_DIR
from app.utils.ffmpeg_utils import (
    probe_duration, run_ffmpeg, safe_unlink, strip_emoji, wrap_text, write_ass_events
)
from app.video_studio.engine import get_temp_dir

_LRC = re.compile(r"^\[(\d+):(\d+(?:\.\d+)?)\](.*)$")


def parse_lrc(text: str) -> List[Dict]:
    out = []
    for ln in text.splitlines():
        m = _LRC.match(ln.strip())
        if m and m.group(3).strip():
            out.append({
                "t": round(int(m.group(1)) * 60 + float(m.group(2)), 2),
                "text": m.group(3).strip()
            })
    return sorted(out, key=lambda x: x["t"])


def to_lrc(timed: List[Dict]) -> str:
    return "\n".join(f"[{int(l['t'] // 60):02d}:{l['t'] % 60:05.2f}] {l['text']}" for l in timed)


def to_events(timed: List[Dict], total: float, min_show: float = 1.2, tail: float = 4.0, wrap: int = 28) -> List[Tuple[float, float, str]]:
    ev = []
    for i, ln in enumerate(timed):
        start = float(ln["t"])
        end = float(timed[i + 1]["t"]) if i + 1 < len(timed) else min(total, start + tail)
        end = max(end, start + min_show)
        txt = r"\N".join(wrap_text(strip_emoji(ln["text"]), wrap))
        ev.append((start, min(end, total), r"{\fad(250,250)}" + txt))
    return ev


def burn_lyrics(video_in: str, events: List[Tuple[float, float, str]], out: str, width: int, height: int) -> str:
    temp = get_temp_dir(BASE_DIR)
    ass = temp / f"lyr_{int(time.time() * 1000)}.ass"
    hindi = any("\u0900" <= ch <= "\u097F" for _, _, t in events for ch in t)       # Arial has no Devanagari: name a font that does
    font = ("Nirmala UI" if sys.platform == "win32" else "Noto Sans Devanagari") if hindi else None
    write_ass_events(ass, events, width, height, font_size=int(height * 0.045), primary_hex="#FFFFFF", margin_v=int(height * 0.12), font_name=font)
    dur = probe_duration(video_in)
    try:
        run_ffmpeg([
            "-i", video_in, "-vf", f"subtitles={ass.name}", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20", "-c:a", "copy", "-movflags", "+faststart", out
        ], what="Burn lyrics", cwd=temp, expected=dur)
    finally:
        safe_unlink(ass)
    return out
