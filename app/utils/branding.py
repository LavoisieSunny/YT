"""Channel logo, shown faintly in a corner (Settings -> Channel logo).  Used by clipper reels and kids videos."""
from pathlib import Path

from app.config import get_settings
from app.utils.ffmpeg_utils import probe, run_ffmpeg

_POS = {"top_left": "x={m}:y={m}", "bottom_left": "x={m}:y=H-h-{m}", "bottom_right": "x=W-w-{m}:y=H-h-{m}"}


def logo_file() -> "Path | None":
    p = Path(str(get_settings().get("logo_path") or "").strip().strip('"'))
    return p if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else None


def add_logo(video: Path) -> bool:
    """Burns the logo into `video` in place.  False when no logo is set."""
    lp = logo_file()
    if not lp:
        return False
    cfg = get_settings()
    width = probe(str(video))["width"] or 1080
    opacity = max(5, min(100, int(cfg.get("logo_opacity") or 22))) / 100
    lw = int(width * max(6, min(40, int(cfg.get("logo_scale") or 14))) / 100) // 2 * 2
    m = int(width * 0.04)
    pos = _POS.get(str(cfg.get("logo_position")), "x=W-w-{m}:y={m}").format(m=m)
    tmp = video.with_name(video.stem + ".logo.mp4")
    run_ffmpeg(["-i", str(video), "-i", str(lp), "-filter_complex",
                f"[1:v]format=rgba,scale={lw}:-1,colorchannelmixer=aa={opacity:.2f}[lg];[0:v][lg]overlay={pos},format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "copy", "-movflags", "+faststart", str(tmp)],
               what="Add logo")
    tmp.replace(video)
    return True
