"""
Seamless ambient audio looper via recursive acrossfade.
"""
import time
from pathlib import Path

from app.config import BASE_DIR
from app.utils.ffmpeg_utils import probe_duration, run_ffmpeg, safe_unlink
from app.video_studio.engine import get_temp_dir


def extend_audio(src: str, target: float, out: str, crossfade: float = 3.0) -> str:
    temp = get_temp_dir(BASE_DIR)
    stamp = int(time.time() * 1000)
    length = probe_duration(src)
    cur = temp / f"loop_{stamp}_0.flac"
    run_ffmpeg(["-i", src, "-vn", "-c:a", "flac", str(cur)], what="Prepare loop")
    k = 0
    try:
        while length < target + crossfade:
            nxt = temp / f"loop_{stamp}_{k + 1}.flac"
            run_ffmpeg([
                "-i", str(cur), "-i", str(cur),
                "-filter_complex", f"[0:a][1:a]acrossfade=d={crossfade}:c1=tri:c2=tri[o]",
                "-map", "[o]", "-c:a", "flac", str(nxt)
            ], what="Extend loop")
            safe_unlink(cur)
            cur = nxt
            length = 2 * length - crossfade
            k += 1

        run_ffmpeg([
            "-i", str(cur), "-t", str(target),
            "-af", f"afade=t=out:st={max(0.0, target - 4.0)}:d=4",
            "-b:a", "192k", out
        ], what="Finish loop", expected=target)
    finally:
        safe_unlink(cur)
    return out


def make_long_ambient_video(slideshow_path: str, long_audio_path: str, out_path: str, target_duration: float) -> str:
    """Combines looped slideshow and ambient audio into long format video."""
    run_ffmpeg([
        "-stream_loop", "-1", "-i", slideshow_path,
        "-i", long_audio_path,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-t", str(target_duration),
        "-movflags", "+faststart", out_path
    ], what="Long video", expected=target_duration)
    return out_path
