"""
Timing helpers shared by clipper / kids / worship.  Pure functions -> easy
to unit-test (no ffmpeg needed).
"""
from typing import List, Sequence, Tuple

Word = Tuple[float, float, str]          # (start_s, end_s, text)


def snap_end(words: Sequence[Word], start: float, target_dur: float,
             max_extend: float = 6.0, max_shrink: float = 4.0, min_gap: float = 0.6) -> float:
    """Clip DURATION whose end falls on a sentence end / natural pause, close to target_dur."""
    target_end = start + target_dur
    bounds: List[float] = []
    for i, (s, e, t) in enumerate(words):
        nxt = words[i + 1][0] if i + 1 < len(words) else None
        if t.rstrip().endswith((".", "?", "!", " । ", "…")) or (nxt is not None and nxt - e >= min_gap):
            bounds.append(e)
    cands = [b for b in bounds if target_end - max_shrink <= b <= target_end + max_extend and b > start + 3]
    if not cands:
        return target_dur
    best = min(cands, key=lambda b: abs(b - target_end))
    return round(best - start + 0.15, 2)          # +0.15 s tail so the last syllable is not clipped


def karaoke_events(words: Sequence[Word], per_chunk: int = 3) -> List[Tuple[float, float, str]]:
    """Group words into short lines; text carries ASS \\k tags so the spoken word is highlighted."""
    events = []
    for i in range(0, len(words), per_chunk):
        grp = words[i:i + per_chunk]
        t0, t1 = grp[0][0], grp[-1][1] + 0.12
        text, cursor = "", t0
        for s, e, txt in grp:
            if s - cursor > 0.02:                              # pause: empty \\k so the highlight WAITS
                text += "{\\k%d}" % round((s - cursor) * 100)
            text += "{\\k%d}%s " % (max(1, round((e - s) * 100)), txt)
            cursor = e
        events.append((t0, t1, text.strip()))
    for k in range(len(events) - 1):                          # never overlap the next line
        s, e, t = events[k]
        events[k] = (s, min(e, events[k + 1][0]), t)
    return events


def scene_durations(line_durs: Sequence[float], n_scenes: int, gap: float = 0.35) -> Tuple[List[float], List[List[int]]]:
    """Kids sync: spread lyric lines over scenes; a scene lasts as long as its lines (+ gap)."""
    L, n = len(line_durs), max(1, n_scenes)
    groups: List[List[int]] = []
    for i in range(n):
        a = i * L // n
        b = max((i + 1) * L // n, a + 1)
        groups.append(list(range(a, min(b, L))))
    durs = [sum(line_durs[j] + gap for j in g) for g in groups]
    return durs, groups
