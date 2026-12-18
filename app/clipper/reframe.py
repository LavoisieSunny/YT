"""Per-shot smart reframing for podcast clips.

The old code picked ONE crop position for the whole clip.  Podcast cameras cut between speakers and wide shots, so
the crop kept landing on a microphone, a pair of hands or a black wall.  Here every shot gets its own crop that
follows the face, and shots with no visible face are shown whole (blurred fill) instead of cropped to nothing.
"""
import logging
import statistics
from typing import Dict, List, Optional, Tuple

log = logging.getLogger("clipper.reframe")

SAMPLE_FPS = 4.0          # face checks per second
MIN_FIT_RUN = 1.0         # a face-less gap shorter than this keeps the previous crop (blink, head turn)
MIN_FACE_RUN = 0.75       # a face shorter than this between face-less shots is ignored (no flicker)
JUMP = 0.18               # face centre moving > 18 % of frame width = camera cut / other speaker


def _detectors():
    import cv2
    base = cv2.data.haarcascades
    out = [cv2.CascadeClassifier(base + n) for n in ("haarcascade_frontalface_alt2.xml", "haarcascade_profileface.xml")]
    return out if not any(c.empty() for c in out) else None


def _face_x(cv2, dets, frame, min_frac: float = 0.05) -> Optional[float]:
    """x centre (0..1 of frame width) of the biggest face, or None."""
    h, w = frame.shape[:2]
    scale = 480.0 / w
    gray = cv2.equalizeHist(cv2.cvtColor(cv2.resize(frame, None, fx=scale, fy=scale), cv2.COLOR_BGR2GRAY))
    if gray.mean() < 12:                                   # black frame
        return None
    minsize = (int(480 * min_frac),) * 2
    faces = list(dets[0].detectMultiScale(gray, 1.1, 4, minSize=minsize))
    if not faces:                                          # turned head: profile looking either way
        faces = list(dets[1].detectMultiScale(gray, 1.1, 4, minSize=minsize))
        if not faces:
            flipped = dets[1].detectMultiScale(cv2.flip(gray, 1), 1.1, 4, minSize=minsize)
            faces = [(480 - x - fw, y, fw, fh) for x, y, fw, fh in flipped]
    if not faces:
        return None
    x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
    return (x + fw / 2) / 480.0


def plan_reframe(video, seek: float, duration: float, W: int, H: int, crop_w: int,
                 notes: Optional[List[str]] = None) -> Optional[List[Dict]]:
    """-> [{"t0", "t1", "mode": "face"|"fit", "x": crop left edge in source px}] covering 0..duration, or None."""
    try:
        import cv2
    except ImportError:
        return None
    dets = _detectors()
    if dets is None:
        if notes is not None:
            notes.append("Face-tracking files missing from OpenCV (use: pip install \"opencv-python-headless<5\"); used a centre crop.")
        return None
    # ffmpeg hands over just 4 small frames per second: several times faster than decoding every frame in OpenCV
    import subprocess
    import numpy as np
    fw, fh = 480, max(2, int(round(480.0 * H / W / 2)) * 2)
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{seek:.3f}", "-t", f"{duration:.2f}", "-i", str(video),
           "-vf", f"fps={SAMPLE_FPS},scale={fw}:{fh}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    try:
        raw = subprocess.run(cmd, capture_output=True, timeout=180).stdout
    except Exception:
        return None
    size = fw * fh * 3
    xs: List[Optional[float]] = []
    prev = None
    for i in range(0, len(raw) - size + 1, size):
        frame = np.frombuffer(raw[i:i + size], np.uint8).reshape(fh, fw, 3)
        tiny = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (48, 27)).astype(np.int16)
        if prev is not None and float(np.abs(tiny - prev).mean()) < 3.0:
            xs.append(xs[-1])                                 # same shot, nothing moved: reuse the last answer
        else:
            xs.append(_face_x(cv2, dets, frame))
        prev = tiny
    if len(xs) < 4:
        return None
    step, fps = 1, SAMPLE_FPS
    dt = step / fps                                       # real spacing between samples
    # 1) short face-less gaps keep the previous crop, long ones become "fit"
    kind = ["face" if x is not None else "fit" for x in xs]
    i = 0
    while i < len(xs):
        if kind[i] == "fit":
            j = i
            while j < len(xs) and kind[j] == "fit":
                j += 1
            if (j - i) * dt < MIN_FIT_RUN and i > 0:
                for k in range(i, j):
                    kind[k], xs[k] = "face", xs[i - 1]
            i = j
        else:
            i += 1
    # 2) isolated short face runs between fit shots are noise
    i = 0
    while i < len(xs):
        if kind[i] == "face":
            j = i
            while j < len(xs) and kind[j] == "face":
                j += 1
            if (j - i) * dt < MIN_FACE_RUN and (i == 0 or kind[i - 1] == "fit") and (j == len(xs) or kind[j] == "fit"):
                for k in range(i, j):
                    kind[k] = "fit"
            i = j
        else:
            i += 1
    # 3) cut into shots: face-less/face switch, or the face jumps sideways
    segs: List[Dict] = []
    for idx, (k, x) in enumerate(zip(kind, xs)):
        new = not segs or segs[-1]["mode"] != k or (k == "face" and abs(x - statistics.median(segs[-1]["xs"][-3:])) > JUMP)
        if new:
            segs.append({"t0": idx * dt, "mode": k, "xs": []})
        if k == "face":
            segs[-1]["xs"].append(x)
    for n, s in enumerate(segs):
        s["t1"] = segs[n + 1]["t0"] if n + 1 < len(segs) else duration
    # 4) tiny face shots take the crop of their longer neighbour instead of flickering
    for n, s in enumerate(segs):
        if s["mode"] == "face" and s["t1"] - s["t0"] < 0.5 and len(segs) > 1:
            nb = max((segs[m] for m in (n - 1, n + 1) if 0 <= m < len(segs) and segs[m]["mode"] == "face"),
                     key=lambda z: z["t1"] - z["t0"], default=None)
            if nb:
                s["xs"] = list(nb["xs"])
    last_x = None
    for s in segs:
        if s["mode"] == "face":
            cx = statistics.median(s["xs"]) * W if s["xs"] else (last_x if last_x is not None else W / 2)
            s["x"] = int(max(0, min(W - crop_w, cx - crop_w / 2))) // 2 * 2
            last_x = cx
        else:
            s["x"] = int(max(0, min(W - crop_w, (last_x if last_x is not None else W / 2) - crop_w / 2))) // 2 * 2
        s.pop("xs", None)
    # merge neighbours that ended up identical
    merged: List[Dict] = []
    for s in segs:
        if merged and merged[-1]["mode"] == s["mode"] and (s["mode"] == "fit" or abs(merged[-1]["x"] - s["x"]) < 40):
            merged[-1]["t1"] = s["t1"]
        else:
            merged.append(s)
    fit_s = sum(s["t1"] - s["t0"] for s in merged if s["mode"] == "fit")
    if notes is not None:
        notes.append(f"Smart reframe: {len(merged)} shots, {fit_s:.1f}s shown whole because no face was visible.")
    return merged


def speaker_filters(segs: Optional[List[Dict]], cx: int, cw: int, ch: int, cy: int, w: int, h: int, out: str) -> List[str]:
    """ffmpeg filters turning [0:v] into [out] (w x h): face-following crop, with whole-frame 'fit' shots."""
    if not segs:
        return [f"[0:v]crop={cw}:{ch}:{cx}:{cy},scale={w}:{h},setsar=1[{out}]"]
    expr = str(segs[-1]["x"])
    for s in reversed(segs[:-1]):
        expr = f"if(lt(t,{s['t1']:.2f}),{s['x']},{expr})"
    fits = [s for s in segs if s["mode"] == "fit"]
    if not fits:
        return [f"[0:v]crop={cw}:{ch}:x='{expr}':y={cy},scale={w}:{h},setsar=1[{out}]"]
    when = "+".join(f"between(t,{s['t0']:.2f},{s['t1']:.2f})" for s in fits)
    return [
        "[0:v]split=3[sa][sb][sc]",
        f"[sa]crop={cw}:{ch}:x='{expr}':y={cy},scale={w}:{h},setsar=1[face]",
        f"[sb]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=24:3,eq=brightness=-0.08[fbg]",
        f"[sc]scale={w}:{h}:force_original_aspect_ratio=decrease[ffg]",
        "[fbg][ffg]overlay=(W-w)/2:(H-h)/2[fit]",
        f"[face][fit]overlay=0:0:enable='{when}',setsar=1[{out}]",
    ]
