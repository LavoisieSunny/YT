from pathlib import Path
from typing import Optional, Tuple
from app.config import BASE_DIR
from app.utils.ffmpeg_utils import (
    filter_path, find_font, probe, run_ffmpeg, safe_unlink, strip_emoji, wrap_text, write_text_file
)


def pick_best_timestamp(video: str, samples: int = 12) -> float:
    dur = float(probe(video).get("duration", 0.0))
    fallback = round(dur * 0.30, 2)
    try:
        import cv2
        cap = cv2.VideoCapture(video)
        if not cap.isOpened():
            return fallback
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        use_faces = not cascade.empty()
        best_t, best = fallback, -1.0
        for i in range(samples):
            t = dur * (i + 1) / (samples + 1)
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(frame, (640, int(640 * frame.shape[0] / frame.shape[1])))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            light = 1.0 if 50 <= float(gray.mean()) <= 200 else 0.5
            face = 1.5 if (use_faces and len(cascade.detectMultiScale(gray, 1.1, 5, minSize=(40, 40)))) else 1.0
            if sharp * light * face > best:
                best, best_t = sharp * light * face, t
        cap.release()
        return round(best_t, 2)
    except Exception:
        return fallback


def make_thumbnail(video: str, text: str, out_path: Path, size: Tuple[int, int] = (1280, 720),
                   at: Optional[float] = None) -> str:
    w, h = size
    ts = at if at is not None else pick_best_timestamp(video)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    clean = strip_emoji(text).upper()
    txt = write_text_file("\n".join(wrap_text(clean, 14 if h > w else 20)[:3]), BASE_DIR / ".studio_temp") if clean else None
    try:
        vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
        if txt:
            fs = int(h * (0.075 if h > w else 0.12))
            vf += (
                f",drawtext=fontfile='{filter_path(find_font())}':textfile='{filter_path(txt)}':reload=0:expansion=none:"
                f"fontsize={fs}:fontcolor=white:borderw={max(4, fs // 10)}:bordercolor=black:line_spacing=10:"
                f"x=60:y=h-text_h-{int(h * 0.12)}"
            )
        run_ffmpeg(["-ss", str(ts), "-i", video, "-frames:v", "1", "-vf", vf,
                    "-q:v", "2", str(out_path)], what="Thumbnail")
        return str(out_path)
    finally:
        if txt:
            safe_unlink(txt)
