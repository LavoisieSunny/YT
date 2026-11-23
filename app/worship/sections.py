"""
Find loudest sustained sections (often chorus) for Shorts.
"""
from typing import Dict, List
from app.clipper.engine import _loudness_per_second, _pick_windows, _score_windows


def suggest_sections(audio: str, length: int = 30, count: int = 3) -> List[Dict]:
    lv = _loudness_per_second(audio)
    if len(lv) < length + 5:
        return []
    rows = _score_windows(lv, length)
    picks = _pick_windows(rows, lv, length, count)
    return [{"start": p["start"], "end": p["start"] + length, "score": round(p["score"], 2)} for p in picks]
