"""Learn the EDITING STYLE of a reference video (cut pace, punch-ins, caption colour/position, layout, loudness, pauses, framing)
and turn it into settings for this app's reel renderer.

It measures only; nothing of the reference (footage, audio, words) is reused.  Caption and layout detection are
pixel heuristics: they are estimates, shown as such.
"""
import re
import statistics
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from app.utils.ffmpeg_utils import probe


def _run(args: List[str], timeout: int = 600) -> str:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", *args], capture_output=True, text=True, timeout=timeout)
    return (p.stdout or "") + (p.stderr or "")


# ----------------------------------------------------------------------------- cuts
def detect_cuts(path: str) -> List[Tuple[float, float]]:
    """[(time_s, scene_score)] for every visual change above 0.10. Hard cuts score high; zoom jumps and fast motion score lower."""
    out = _run(["-i", path, "-an", "-vf", "fps=10,scale=320:-2,select='gt(scene,0.10)',metadata=print:file=-", "-f", "null", "-"])
    t, cuts = None, []
    for line in out.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
        m = re.search(r"lavfi\.scene_score=([\d.]+)", line)
        if m and t is not None:
            cuts.append((t, float(m.group(1))))
            t = None
    return cuts


# ----------------------------------------------------------------------------- audio
def audio_stats(path: str) -> Dict:
    out = _run(["-i", path, "-vn", "-af", "ebur128=peak=true,silencedetect=n=-35dB:d=0.35", "-f", "null", "-"])
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", out)
    lra = re.findall(r"LRA:\s+(-?[\d.]+) LU", out)
    silent = 0.0
    start: Optional[float] = None
    for line in out.splitlines():
        m = re.search(r"silence_start: (-?[\d.]+)", line)
        if m:
            start = max(0.0, float(m.group(1)))
        m = re.search(r"silence_end: (-?[\d.]+) \| silence_duration: ([\d.]+)", line)
        if m:
            silent += float(m.group(2)); start = None
    return {"lufs": float(lufs[-1]) if lufs else None, "lra": float(lra[-1]) if lra else None, "silence_s": silent}


# ----------------------------------------------------------------------------- frames
def _frames(path: str, w: int, h: int, fps: float, limit: int) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-an", "-vf", f"fps={fps},scale={w}:{h}", "-frames:v", str(limit),
                          "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True).stdout
    n = len(raw) // (w * h * 3)
    return np.frombuffer(raw[: n * w * h * 3], np.uint8).reshape(n, h, w, 3)


def _text_mask(frames: np.ndarray):
    """Caption-like pixels: bright and saturated (or white) AND touching a dark outline/shadow AND present in many frames.
    Coloured backgrounds rarely have all three; burned-in captions nearly always do."""
    import cv2
    hsv = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2HSV) for f in frames])
    v, s, h = hsv[..., 2], hsv[..., 1], hsv[..., 0]
    kernel = np.ones((5, 5), np.uint8)
    near_dark = np.stack([cv2.dilate((x < 60).astype(np.uint8), kernel) for x in v]).astype(bool)
    def keep(m):
        m = m & near_dark
        stable = m.mean(axis=0) > 0.25                       # the same pixel is caption-coloured in over a quarter of the frames
        return m & cv2.dilate(stable.astype(np.uint8), kernel).astype(bool)[None]
    yellow = keep((h >= 18) & (h <= 38) & (s > 150) & (v > 200))
    green = keep((h >= 45) & (h <= 85) & (s > 150) & (v > 200))
    cyan = keep((h >= 85) & (h <= 105) & (s > 150) & (v > 200))
    white = keep((s < 40) & (v > 235))
    return yellow, green, cyan, white


def visual_stats(path: str, vertical: bool) -> Dict:
    import cv2
    w, h = (216, 384) if vertical else (384, 216)
    fr = _frames(path, w, h, 2.0, 160)
    if len(fr) < 4:
        return {}
    yellow, green, cyan, white = _text_mask(fr)
    px = float(fr.shape[0] * w * h)
    share = {"yellow": yellow.sum() / px, "green": green.sum() / px, "cyan": cyan.sum() / px, "white": white.sum() / px}
    colour = max(("yellow", "green", "cyan"), key=lambda k: share[k])
    if share[colour] < 0.0015:
        colour = "white" if share["white"] > 0.004 else "none"
    # where is the text: thin bright strokes only (edge density of the bright mask) per third of the frame
    mask = (yellow | green | cyan | white) if colour in ("none", "white") else {"yellow": yellow, "green": green, "cyan": cyan}[colour]
    edge = np.abs(np.diff(mask.astype(np.int8), axis=2)).sum(axis=(0, 2))              # per row, summed over frames
    thirds = [edge[: h // 3].sum(), edge[h // 3: 2 * h // 3].sum(), edge[2 * h // 3:].sum()]
    pos = ["top", "middle", "bottom"][int(np.argmax(thirds))] if max(thirds) > 3 * len(fr) else "none"
    # split layout: a horizontal divider that stays put in the middle of the frame
    gray = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in fr]).astype(np.int16)
    rowgrad = np.abs(np.diff(gray, axis=1)).mean(axis=(0, 2))
    rowstd = np.abs(np.diff(gray, axis=1)).mean(axis=2).std(axis=0)
    lo, hi = int(h * 0.35), int(h * 0.65)
    peak = lo + int(np.argmax(rowgrad[lo:hi]))
    split = bool(vertical and rowgrad[peak] > 4 * (np.median(rowgrad) + 0.5) and rowstd[peak] < 0.6 * rowgrad[peak])
    energy = float(np.abs(np.diff(gray, axis=0)).mean())
    # framing: how often a face is on screen and how big
    faces = 0
    fh: List[float] = []
    try:
        from app.clipper.reframe import _detectors
        dets = _detectors()
        if dets:
            for f in fr[:: max(1, len(fr) // 40)]:
                g = cv2.equalizeHist(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY))
                found = dets[0].detectMultiScale(g, 1.1, 4, minSize=(int(w * 0.08),) * 2)
                if len(found):
                    faces += 1
                    fh.append(max(x[3] for x in found) / h)
    except Exception:
        pass
    sampled = len(fr[:: max(1, len(fr) // 40)])
    return {"caption_colour": colour, "caption_position": pos, "layout": "split" if split else "full", "visual_energy": round(energy, 2),
            "face_share": round(faces / sampled, 2) if sampled else 0.0, "face_height": round(statistics.median(fh), 2) if fh else 0.0}


# ----------------------------------------------------------------------------- everything
def analyze_style(path: str, words: Optional[List] = None) -> Dict:
    info = probe(path)
    dur = float(info.get("duration") or 0)
    if dur < 3:
        raise ValueError("The reference video is too short to analyse.")
    vertical = (info.get("height") or 0) > (info.get("width") or 0)
    cuts = detect_cuts(path)
    hard = [t for t, s in cuts if s >= 0.30]
    soft = [t for t, s in cuts if 0.10 <= s < 0.30]
    times = sorted(t for t, _ in cuts)
    gaps = [b - a for a, b in zip([0.0] + hard, hard + [dur])]
    a = audio_stats(path)
    v = visual_stats(path, vertical)
    wpm = round(len(words) / max(1.0, (words[-1][1] - words[0][0]) / 60.0)) if words and len(words) > 10 else None
    return {"duration": round(dur, 1), "vertical": vertical, "cuts_per_min": round(len(hard) * 60 / dur, 1),
            "soft_changes_per_min": round(len(soft) * 60 / dur, 1), "median_shot_s": round(statistics.median(gaps), 1) if gaps else dur,
            "cuts_in_first_3s": sum(1 for t in times if t <= 3.0), "lufs": a["lufs"], "lra": a["lra"],
            "silence_share": round(a["silence_s"] / dur, 2), "words_per_min": wpm, **v}


def recommend(m: Dict) -> Dict:
    """Settings for this app, with the reason for each, and honest notes on what it cannot copy."""
    shot = max(1.0, float(m.get("median_shot_s") or 6))
    events = (m.get("cuts_per_min") or 0) + (m.get("soft_changes_per_min") or 0)
    zoom_every = int(max(3, min(10, round(2 * shot)))) if events >= 4 else 0            # punch-in toggles about every shot length
    zoom_pct = 10 if (m.get("soft_changes_per_min") or 0) >= 8 else 8
    caption = {"yellow": "karaoke_yellow", "green": "mrbeast_green", "cyan": "tiktok_cyan", "white": "minimal_white"}.get(m.get("caption_colour"), "")
    layout = "visual_split" if m.get("layout") == "split" else "speaker_full"
    notes: List[str] = []
    notes.append(f"Pace: {m.get('cuts_per_min')} hard cuts and {m.get('soft_changes_per_min')} soft changes per minute (a shot lasts about {shot:g} s). "
                 + (f"Punch-in zoom will alternate about every {zoom_every // 2 or 1} s." if zoom_every else "Few cuts: punch-in zoom is switched off."))
    if m.get("caption_colour") not in (None, "none"):
        notes.append(f"Captions look {m['caption_colour']} and sit in the {m.get('caption_position')} of the frame (estimate). This app places captions near the lower-middle.")
    notes.append(f"Layout looks like {'a split screen' if m.get('layout') == 'split' else 'one full-screen picture'}; faces are on screen in "
                 f"{round((m.get('face_share') or 0) * 100)}% of sampled frames.")
    if m.get("lufs") is not None:
        notes.append(f"Loudness {m['lufs']} LUFS (range {m.get('lra')} LU); this app normalises reels to -14 LUFS.")
    if (m.get("silence_share") or 0) >= 0.12:
        notes.append(f"{round(m['silence_share'] * 100)}% of the reference is silence/pauses. Pause trimming is NOT built yet, so this app keeps natural pauses.")
    elif m.get("silence_share") is not None:
        notes.append("The reference is tightly paced (few pauses): pick clips that start on the hook and avoid long silences.")
    if (m.get("cuts_in_first_3s") or 0) >= 1:
        notes.append("It changes picture within the first 3 seconds: keep the hook banner on and start clips on the hook line.")
    if m.get("words_per_min"):
        notes.append(f"Speech pace about {m['words_per_min']} words per minute.")
    return {"style_zoom_every": zoom_every, "style_zoom_percent": zoom_pct, "style_caption_style": caption, "style_layout": layout, "notes": notes}
