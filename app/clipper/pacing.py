"""Caption-synced pause/dead-air removal and one-call offline FFmpeg quick editor (Probe -> Edit -> Verify)."""
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from app.utils.ffmpeg_utils import ffmpeg_threads, probe, run_ffmpeg, verify_media
from app.utils.sync_tools import Word


def find_keep_segments(words: Sequence[Word], duration: float, min_gap: float = 0.75, pad: float = 0.10) -> List[Tuple[float, float]]:
    """Find speech segments (s, e) within 0..duration, dropping silent gaps >= min_gap.
    Returns [(0.0, duration)] if < 1.0 s would be saved or fewer than 2 segments remain."""
    if duration <= 2.0 or not words:
        return [(0.0, duration)]
    segs: List[List[float]] = []
    for a, b, _ in sorted(words, key=lambda w: w[0]):
        s = max(0.0, float(a) - pad)
        e = min(duration, float(b) + pad)
        if e <= s:
            continue
        if not segs or s - segs[-1][1] >= min_gap - 2 * pad:
            segs.append([s, e])
        else:
            segs[-1][1] = max(segs[-1][1], e)
    if len(segs) < 2:
        return [(0.0, duration)]
    kept = sum(e - s for s, e in segs)
    if duration - kept < 1.0 or kept < 2.0:
        return [(0.0, duration)]
    return [(round(s, 3), round(e, 3)) for s, e in segs]


def remap_words(words: Sequence[Word], keeps: Sequence[Tuple[float, float]]) -> List[Word]:
    """Remap word timestamps (a, b, text) onto the compressed timeline formed by `keeps`."""
    offsets: List[Tuple[float, float, float]] = []
    acc = 0.0
    for s, e in keeps:
        offsets.append((s, e, acc))
        acc += e - s
    out: List[Word] = []
    for a, b, t in words:
        mid = 0.5 * (a + b)
        for s, e, base in offsets:
            if s - 0.05 <= mid <= e + 0.05:
                na = max(0.0, base + max(0.0, a - s))
                nb = max(na + 0.04, base + min(e - s, b - s))
                out.append((round(na, 3), round(nb, 3), t))
                break
    return out


def compact_clip_pauses(src: str, seek: float, duration: float, words: Sequence[Word], out_mp4: Path,
                        min_gap: float = 0.75, has_audio: bool = True) -> Tuple[str, float, float, List[Word], int]:
    """Cut dead-air gaps >= min_gap from `src` (seek..seek+duration) and remap `words` in sync.
    Returns (new_src, new_seek, new_duration, remapped_words, removed_gaps)."""
    keeps = find_keep_segments(words, duration, min_gap=min_gap)
    if len(keeps) <= 1 and keeps[0] == (0.0, duration):
        return src, seek, duration, list(words), 0
    chains: List[str] = []
    inputs_v: List[str] = []
    inputs_a: List[str] = []
    for idx, (s, e) in enumerate(keeps):
        t0, t1 = seek + s, seek + e
        chains.append(f"[0:v]trim=start={t0:.3f}:end={t1:.3f},setpts=PTS-STARTPTS[v{idx}]")
        inputs_v.append(f"[v{idx}]")
        if has_audio:
            chains.append(f"[0:a]atrim=start={t0:.3f}:end={t1:.3f},asetpts=PTS-STARTPTS[a{idx}]")
            inputs_a.append(f"[a{idx}]")
    n = len(keeps)
    if has_audio:
        inter = "".join(inputs_v[i] + inputs_a[i] for i in range(n))
        chains.append(f"{inter}concat=n={n}:v=1:a=1[vout][aout]")
        maps = ["-map", "[vout]", "-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
    else:
        chains.append(f"{''.join(inputs_v)}concat=n={n}:v=1:a=0[vout]")
        maps = ["-map", "[vout]"]
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(["-i", str(Path(src).resolve()), "-filter_complex", ";".join(chains), *maps,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-threads", str(ffmpeg_threads()), str(out_mp4.resolve())], what="Pause compaction")
    new_dur = sum(e - s for s, e in keeps)
    verify_media(out_mp4, require_audio=has_audio, min_duration=max(0.5, new_dur - 1.0))
    return str(out_mp4.resolve()), 0.0, new_dur, remap_words(words, keeps), max(0, n - 1)


def _detect_speech_keeps(src: str, start: float, duration: float, min_silence: float = 0.7) -> List[Tuple[float, float]]:
    """Use FFmpeg silencedetect when no transcript words are available."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-ss", f"{start:.3f}", "-t", f"{duration:.3f}",
           "-i", str(src), "-vn", "-af", f"silencedetect=n=-32dB:d={min_silence:.2f}", "-f", "null", "-"]
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=300)
    txt = (p.stdout or "") + (p.stderr or "")
    silences: List[Tuple[float, float]] = []
    cur_s: Optional[float] = None
    for line in txt.splitlines():
        m1 = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        if m1:
            cur_s = max(0.0, float(m1.group(1)))
        m2 = re.search(r"silence_end:\s*(-?[\d.]+)", line)
        if m2 and cur_s is not None:
            silences.append((cur_s, min(duration, float(m2.group(1)))))
            cur_s = None
    if not silences:
        return [(0.0, duration)]
    keeps: List[Tuple[float, float]] = []
    pos = 0.0
    for s, e in silences:
        if s - pos > 0.2:
            keeps.append((round(pos, 3), round(min(duration, s + 0.08), 3)))
        pos = max(pos, e - 0.08)
    if duration - pos > 0.2:
        keeps.append((round(pos, 3), round(duration, 3)))
    return keeps if len(keeps) >= 2 and duration - sum(e - s for s, e in keeps) >= 1.0 else [(0.0, duration)]


def quick_edit_video(src: str, out_mp4: Path, start: float = 0.0, duration: float = 0.0,
                     remove_pauses: bool = False, vertical_9x16: bool = False, normalize_lufs: bool = True) -> Dict:
    """Offline Probe -> Edit -> Verify pipeline for AI agents: trim, cut pauses, 9:16 crop, -14 LUFS."""
    info = probe(src)
    if not info["has_video"]:
        raise ValueError("Input file has no video stream.")
    total = float(info["duration"] or 0.0)
    start = max(0.0, min(float(start or 0.0), max(0.0, total - 0.5)))
    dur = float(duration or 0.0)
    if dur <= 0:
        dur = max(0.5, total - start)
    else:
        dur = min(dur, max(0.5, total - start))

    keeps = _detect_speech_keeps(src, start, dur) if (remove_pauses and info["has_audio"]) else [(0.0, dur)]
    chains: List[str] = []
    vs: List[str] = []
    aus: List[str] = []
    for i, (s, e) in enumerate(keeps):
        t0, t1 = start + s, start + e
        chains.append(f"[0:v]trim=start={t0:.3f}:end={t1:.3f},setpts=PTS-STARTPTS[v{i}]")
        vs.append(f"[v{i}]")
        if info["has_audio"]:
            chains.append(f"[0:a]atrim=start={t0:.3f}:end={t1:.3f},asetpts=PTS-STARTPTS[a{i}]")
            aus.append(f"[a{i}]")
    n = len(keeps)
    if info["has_audio"]:
        chains.append(f"{''.join(vs[i] + aus[i] for i in range(n))}concat=n={n}:v=1:a=1[vc][ac]")
        if normalize_lufs:
            chains.append("[ac]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
            a_map = "[aout]"
        else:
            a_map = "[ac]"
    else:
        chains.append(f"{''.join(vs)}concat=n={n}:v=1:a=0[vc]")
        a_map = None

    if vertical_9x16:
        chains.append("[vc]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[vout]")
        exp_w, exp_h = 1080, 1920
    else:
        chains.append("[vc]setsar=1[vout]")
        exp_w, exp_h = info["width"], info["height"]

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    args = ["-i", str(Path(src).resolve()), "-filter_complex", ";".join(chains), "-map", "[vout]"]
    if a_map:
        args += ["-map", a_map, "-c:a", "aac", "-b:a", "192k"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", "-threads", str(ffmpeg_threads()), str(out_mp4.resolve())]
    run_ffmpeg(args, what="Quick video edit")
    verified = verify_media(out_mp4, expected_width=exp_w, expected_height=exp_h, require_audio=bool(info["has_audio"]))
    return {"path": str(out_mp4.resolve()), "pauses_removed": max(0, n - 1), **verified}
