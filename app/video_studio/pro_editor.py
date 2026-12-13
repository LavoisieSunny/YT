"""
Pro Video Editor utilities inspired by AI Video Edit - Assets:
  1. FFT cross-correlation A/V sync (camera video + external clean mic audio -> -14 LUFS)
  2. Silence & retake auto-cutter (FFmpeg silencedetect + 30ms fades)
  3. Circular PiP compositor (LR / LL floating circular talking-head over B-roll or visual)
  4. Studio SFX mixer (mixes real .wav whoosh/pop/chime effects at timestamps)
"""
import logging
import re
import time
import wave
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from app import jobs
from app.config import BASE_DIR, BUNDLE_DIR
from app.utils.ffmpeg_utils import (
    FFmpegError, ffmpeg_threads, heavy_job, probe, probe_duration,
    run_ffmpeg, run_ffmpeg_capture, safe_unlink,
)

logger = logging.getLogger("video_studio.pro_editor")

ASSETS_DIR = BUNDLE_DIR / "app" / "assets"
SFX_DIR = ASSETS_DIR / "sound_effects"
BROLL_DIR = ASSETS_DIR / "b_rolls"
STYLES_16X9_DIR = ASSETS_DIR / "styles_16x9"
STYLES_9X16_DIR = ASSETS_DIR / "styles_9x16"


def list_assets() -> Dict[str, List[Dict[str, str]]]:
    def _scan(d: Path, exts: Tuple[str, ...]) -> List[Dict[str, str]]:
        if not d.exists():
            return []
        return [
            {"name": p.name, "path": str(p.resolve()), "size_kb": round(p.stat().st_size / 1024, 1)}
            for p in sorted(d.iterdir())
            if p.is_file() and not p.name.startswith("._") and p.suffix.lower() in exts
        ]

    return {
        "sound_effects": _scan(SFX_DIR, (".wav", ".mp3")),
        "b_rolls": _scan(BROLL_DIR, (".mp4", ".mov", ".webm")),
        "styles_16x9": _scan(STYLES_16X9_DIR, (".png", ".jpg", ".jpeg")),
        "styles_9x16": _scan(STYLES_9X16_DIR, (".png", ".jpg", ".jpeg")),
    }


def _read_mono_16k(media_path: str, work_dir: Path, tag: str, max_sec: int = 120) -> np.ndarray:
    wav = work_dir / f"sync_{tag}_{int(time.time() * 1000)}.wav"
    try:
        run_ffmpeg(["-i", media_path, "-t", str(max_sec), "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", str(wav)],
                   what=f"Extract sync audio ({tag})")
        with wave.open(str(wav), "rb") as w:
            raw = w.readframes(w.getnframes())
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        if arr.size == 0:
            return np.zeros(16000, dtype=np.float32)
        return arr / (np.max(np.abs(arr)) + 1e-6)
    finally:
        safe_unlink(wav)


def compute_av_sync_offset(video_path: str, external_audio_path: str, work_dir: Path) -> float:
    """
    Returns offset in seconds (positive = external audio starts AFTER camera video,
    so we delay external audio or trim camera video accordingly).
    """
    a_vid = _read_mono_16k(video_path, work_dir, "cam")
    a_mic = _read_mono_16k(external_audio_path, work_dir, "mic")
    # Envelope at 100 Hz (160 samples per frame) for fast, noise-robust FFT correlation
    hop = 160
    e_vid = np.sqrt(np.mean(a_vid[: (len(a_vid) // hop) * hop].reshape(-1, hop) ** 2, axis=1))
    e_mic = np.sqrt(np.mean(a_mic[: (len(a_mic) // hop) * hop].reshape(-1, hop) ** 2, axis=1))
    e_vid -= np.mean(e_vid)
    e_mic -= np.mean(e_mic)
    n = 1 << int(np.ceil(np.log2(len(e_vid) + len(e_mic))))
    corr = np.fft.irfft(np.fft.rfft(e_vid, n=n) * np.conj(np.fft.rfft(e_mic, n=n)), n=n)
    # Shift so lag 0 is centered
    max_lag = min(len(e_vid), len(e_mic), 3000)  # up to +-30s
    pos = corr[:max_lag]
    neg = corr[-max_lag:]
    best_pos = int(np.argmax(pos))
    best_neg = int(np.argmax(neg))
    if pos[best_pos] >= neg[best_neg]:
        return round(best_pos / 100.0, 3)
    return round(-(max_lag - best_neg) / 100.0, 3)


def sync_external_audio(video_path: str, external_audio_path: str, out_path: Path,
                        work_dir: Path, target_lufs: float = -14.0) -> str:
    """Aligns external mic audio to camera video via FFT cross-correlation and normalizes to -14 LUFS."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    offset = compute_av_sync_offset(video_path, external_audio_path, work_dir)
    logger.info("Computed A/V sync offset: %.3fs", offset)
    if offset >= 0:
        # External audio starts later than video -> delay audio
        delay_ms = int(round(offset * 1000))
        af = f"adelay={delay_ms}|{delay_ms},loudnorm=I={target_lufs}:TP=-1.5:LRA=11"
        audio_in = ["-i", external_audio_path]
    else:
        # External audio starts earlier -> trim its start
        af = f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11"
        audio_in = ["-ss", f"{abs(offset):.3f}", "-i", external_audio_path]

    run_ffmpeg([
        "-i", video_path, *audio_in,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy", "-af", af, "-c:a", "aac", "-b:a", "256k",
        "-shortest", "-movflags", "+faststart", str(out_path),
    ], what="Sync external mic audio")
    return str(out_path)


_SIL_START = re.compile(r"silence_start:\s*([\d.]+)")
_SIL_END = re.compile(r"silence_end:\s*([\d.]+)")


def cut_silences(input_path: str, out_path: Path, noise_db: float = -35.0,
                 min_silence: float = 0.75, pad: float = 0.12) -> Tuple[str, int]:
    """Removes dead silences/retakes using FFmpeg silencedetect with smooth 25ms audio fades."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    dur = probe_duration(input_path)
    if dur <= 2.0:
        raise ValueError("Video is too short to trim silences.")
    log = run_ffmpeg_capture([
        "-i", input_path, "-vn", "-af", f"silencedetect=noise={noise_db}dB:d={min_silence}", "-f", "null", "-"
    ])
    silences: List[Tuple[float, float]] = []
    cur_s: Optional[float] = None
    for line in log.splitlines():
        ms = _SIL_START.search(line)
        if ms:
            cur_s = float(ms.group(1))
        me = _SIL_END.search(line)
        if me and cur_s is not None:
            silences.append((cur_s, float(me.group(1))))
            cur_s = None
    if cur_s is not None:
        silences.append((cur_s, dur))

    # Invert silences -> active speech segments
    keep: List[Tuple[float, float]] = []
    pos = 0.0
    for s0, s1 in silences:
        a = max(0.0, pos - pad) if pos > 0 else 0.0
        b = min(dur, s0 + pad)
        if b - a >= 0.4:
            keep.append((a, b))
        pos = s1
    if dur - pos >= 0.4:
        keep.append((max(0.0, pos - pad), dur))

    if not keep or len(keep) == 1 and keep[0][0] <= 0.1 and keep[0][1] >= dur - 0.1:
        # Nothing significant to cut
        run_ffmpeg(["-i", input_path, "-c", "copy", str(out_path)], what="Copy video (no long silences)")
        return str(out_path), 0

    keep = keep[:40]  # cap filter_complex size for 8 GB RAM safety
    parts, v_labels, a_labels = [], [], []
    for i, (a, b) in enumerate(keep):
        seg_d = max(0.1, b - a)
        fade_out_st = max(0.0, seg_d - 0.025)
        parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(
            f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.025,afade=t=out:st={fade_out_st:.3f}:d=0.025[a{i}]"
        )
        v_labels.append(f"[v{i}]")
        a_labels.append(f"[a{i}]")
    n = len(keep)
    parts.append(f"{''.join(v_labels)}concat=n={n}:v=1:a=0[vout]")
    parts.append(f"{''.join(a_labels)}concat=n={n}:v=0:a=1[aout]")

    run_ffmpeg([
        "-i", input_path, "-filter_complex", ";".join(parts),
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        "-threads", str(ffmpeg_threads()), str(out_path),
    ], what="Cut silences & retakes", expected=sum(b - a for a, b in keep))
    return str(out_path), len(silences)


def render_circular_pip(fg_video_path: str, bg_media_path: str, out_path: Path,
                        side: str = "LR", scale_pct: float = 0.28) -> str:
    """Composites talking-head speaker into a circular PiP (LR/LL) over a B-roll video or image."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fg_info = probe(fg_video_path)
    W = fg_info["width"] or 1920
    H = fg_info["height"] or 1080
    dur = fg_info["duration"] or 30.0
    bg_info = probe(bg_media_path)
    is_bg_img = not bg_info["has_video"] or Path(bg_media_path).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")

    pip_d = int(min(W, H) * max(0.18, min(0.42, scale_pct))) // 2 * 2
    margin = int(min(W, H) * 0.04)
    x_pos = (W - pip_d - margin) if side.upper() != "LL" else margin
    y_pos = H - pip_d - margin

    bg_args = ["-loop", "1", "-t", f"{dur:.2f}", "-i", bg_media_path] if is_bg_img else ["-stream_loop", "-1", "-i", bg_media_path]
    # Center-crop fg to 1:1 square, apply circular alpha mask via geq, overlay on scaled bg
    r = pip_d / 2.0
    fc = (
        f"[1:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[bg];"
        f"[0:v]crop=min(iw\\,ih):min(iw\\,ih),scale={pip_d}:{pip_d},format=yuva420p,"
        f"geq=lum='p(X,Y)':cb='p(X,Y)':cr='p(X,Y)':a='if(lte(hypot(X-{r:.1f},Y-{r:.1f}),{r - 2:.1f}),255,0)'[pip];"
        f"[bg][pip]overlay={x_pos}:{y_pos}:shortest=1[vout]"
    )
    run_ffmpeg([
        "-i", fg_video_path, *bg_args,
        "-filter_complex", fc,
        "-map", "[vout]", "-map", "0:a:0?",
        "-t", f"{dur:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        "-threads", str(ffmpeg_threads()), str(out_path),
    ], what="Circular PiP composite", expected=dur)
    return str(out_path)


def mix_sfx_at_timestamps(video_path: str, timestamps: List[float], out_path: Path,
                          sfx_path: Optional[str] = None, sfx_gain: float = 0.22) -> str:
    """Mixes a studio SFX (.wav) at each timestamp without re-encoding video."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not sfx_path:
        cand = SFX_DIR / "c01_transitions__01_silk_air_whoosh_fast.wav"
        sfx_path = str(cand) if cand.exists() else ""
    if not sfx_path or not Path(sfx_path).exists() or not timestamps:
        run_ffmpeg(["-i", video_path, "-c", "copy", str(out_path)], what="Copy video")
        return str(out_path)

    ts_list = [t for t in timestamps if t >= 0][:12]
    args = ["-i", video_path]
    chains, labels = [], ["[0:a]"]
    for i, t in enumerate(ts_list):
        args += ["-i", sfx_path]
        ms = int(round(t * 1000))
        chains.append(f"[{i + 1}:a]volume={sfx_gain},adelay={ms}|{ms}[s{i}]")
        labels.append(f"[s{i}]")
    chains.append(f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0,alimiter=limit=0.95[aout]")
    run_ffmpeg([
        *args, "-filter_complex", ";".join(chains),
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out_path),
    ], what="Mix studio SFX")
    return str(out_path)
