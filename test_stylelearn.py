"""Tests for the Style Learner (measure a reference video, apply the style).  Run: python test_stylelearn.py"""
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
ok_n = bad_n = 0
def check(name, ok):
    global ok_n, bad_n
    ok_n += bool(ok); bad_n += (not ok); print(("PASS " if ok else "FAIL ") + name)

FONT = next((f for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf") if Path(f).exists()), "")
tmp = Path(tempfile.mkdtemp(prefix="reelcraft_style_"))
def ff(*a): subprocess.run(["ffmpeg", "-v", "error", "-y", *a], check=True)
def make_ref(name, caption_colour, divider, cut_every=2.5, n=8, quiet=((4, 6),)):
    """A vertical reference with KNOWN edits: a cut every `cut_every` s, optional caption and divider, silent gaps."""
    srcs = ["testsrc2", "smptebars", "testsrc", "rgbtestsrc"]
    lst = []
    for i in range(n):
        ff("-f", "lavfi", "-i", f"{srcs[i % 4]}=s=540x960:r=30:d={cut_every}", "-pix_fmt", "yuv420p", str(tmp / f"{name}{i}.mp4")); lst.append(f"file {name}{i}.mp4")
    (tmp / f"{name}.txt").write_text("\n".join(lst))
    ff("-f", "concat", "-i", str(tmp / f"{name}.txt"), "-c", "copy", str(tmp / f"{name}_raw.mp4"))
    vf = []
    if divider: vf.append("drawbox=x=0:y=ih/2-3:w=iw:h=6:color=white:t=fill")
    if caption_colour:
        from app.utils.ffmpeg_utils import filter_path
        vf.append(f"drawtext=text='THIS IS THE CAPTION':fontfile='{filter_path(FONT)}':fontcolor={caption_colour}:fontsize=60:borderw=5:bordercolor=black:x=(w-text_w)/2:y=h*0.78")
    gate = "+".join(f"between(t,{a},{b})" for a, b in quiet)
    dur = cut_every * n
    ff("-i", str(tmp / f"{name}_raw.mp4"), "-f", "lavfi", "-i", f"sine=frequency=300:d={dur}", "-filter_complex",
       f"[0:v]{','.join(vf) or 'null'}[v];[1:a]volume=enable='{gate}':volume=0[a]", "-map", "[v]", "-map", "[a]", "-shortest", "-pix_fmt", "yuv420p", str(tmp / f"{name}.mp4"))
    return str(tmp / f"{name}.mp4"), dur
try:
    from app.clipper import stylelearn as sl
    ref, dur = make_ref("ref", "yellow", True)
    m = sl.analyze_style(ref)
    expect_cpm = (8 - 1) * 60 / dur
    check("pace: cuts per minute and shot length are measured correctly", abs(m["cuts_per_min"] - expect_cpm) <= 3 and abs(m["median_shot_s"] - 2.5) < 0.3)
    check("pace: a cut in the first 3 seconds is noticed", m["cuts_in_first_3s"] == 1)
    check("audio: the silent seconds are found (2 of 20 = 10%)", abs(m["silence_share"] - 0.10) < 0.04 and m["lufs"] is not None)
    check("captions: yellow text near the bottom", m["caption_colour"] == "yellow" and m["caption_position"] == "bottom")
    check("layout: a fixed divider means split screen", m["layout"] == "split" and m["vertical"])
    white, _ = make_ref("wh", "white", False)
    mw = sl.analyze_style(white)
    check("captions: white text -> white, and no divider -> full screen", mw["caption_colour"] == "white" and mw["layout"] == "full")
    plain, _ = make_ref("pl", None, False)
    mp = sl.analyze_style(plain)
    check("captions: a video with no captions is reported as none", mp["caption_colour"] == "none")

    fast = sl.recommend({"cuts_per_min": 30, "soft_changes_per_min": 10, "median_shot_s": 2.0, "caption_colour": "yellow", "layout": "split"})
    calm = sl.recommend({"cuts_per_min": 1, "soft_changes_per_min": 0, "median_shot_s": 30.0, "caption_colour": "none", "layout": "full"})
    check("recommend: fast edit -> short zoom period, stronger punch, yellow karaoke, split layout",
          fast["style_zoom_every"] == 4 and fast["style_zoom_percent"] == 10 and fast["style_caption_style"] == "karaoke_yellow" and fast["style_layout"] == "visual_split")
    check("recommend: calm video -> zoom off, captions left alone, full screen", calm["style_zoom_every"] == 0 and calm["style_caption_style"] == "" and calm["style_layout"] == "speaker_full")
    check("recommend: colours map to the app's caption styles", all(sl.recommend({"caption_colour": c_})["style_caption_style"] == s_ for c_, s_ in (("green", "mrbeast_green"), ("cyan", "tiktok_cyan"), ("white", "minimal_white"))))

    # the renderer really follows the settings
    from app.clipper import reel
    cfg = {"style_zoom_every": 0}
    reel.get_settings = lambda: cfg
    check("render: zoom 0 -> no punch-in filter", reel._punch("a", "b", 1080, 960) == "[a]null[b]")
    cfg.update(style_zoom_every=4, style_zoom_percent=10)
    f = reel._punch("a", "b", 1080, 960)
    check("render: zoom period and strength come from the settings", "mod(t,4)" in f and ",2)" in f and "scale=1188:1056" in f)
    ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=8", "-f", "lavfi", "-i", "sine=d=8", "-shortest", "-pix_fmt", "yuv420p", str(tmp / "src.mp4"))
    words = [(i * .5, i * .5 + .4, "hi") for i in range(14)]
    def frame(name, every, t):
        cfg.clear(); cfg.update(style_zoom_every=every, style_zoom_percent=10)
        out = tmp / f"{name}.mp4"; reel.render_reel(str(tmp / "src.mp4"), 0, 8, words, "", layout="speaker_full", out_path=out, draft=True, face_track=False, burn_hook=False, notes=[])
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(out), "-frames:v", "1", "-vf", "scale=108:192", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
        return raw
    import numpy as np
    a_on, a_off = frame("z4", 4, 3.0), frame("z0", 0, 3.0)
    b_on, b_off = frame("z4b", 4, 1.0), frame("z0b", 0, 1.0)
    d = lambda x, y: float(np.abs(np.frombuffer(x, np.uint8).astype(int) - np.frombuffer(y, np.uint8).astype(int)).mean())
    check("render: with zoom every 4 s the picture is zoomed at 3 s but not at 1 s", d(a_on, a_off) > 4 * d(b_on, b_off) + 1)

    # API: learn from a file, apply, settings stored
    import app.main as m_, app.kids.studio as ks, app.config as cf
    from fastapi.testclient import TestClient
    ks.get_download_dir = lambda *a, **k: tmp
    cf.SETTINGS_FILE = tmp / "settings.json"
    c = TestClient(m_.app, base_url="http://127.0.0.1:8000")
    r = c.post("/api/clipper/learn-style", json={"url": ref, "background": False}).json()
    check("api: learn-style returns metrics, a recommendation and notes", r["metrics"]["caption_colour"] == "yellow" and r["recommendation"]["notes"] and r["recommendation"]["style_layout"] == "visual_split")
    check("api: apply-style rejects unknown styles", c.post("/api/clipper/apply-style", json={**r["recommendation"], "style_caption_style": "nope"}).status_code == 400)
    ok = c.post("/api/clipper/apply-style", json=r["recommendation"]).json()
    s = cf.get_settings()
    check("api: apply-style saves the learned settings", ok["status"] == "applied" and s["style_caption_style"] == "karaoke_yellow" and s["style_layout"] == "visual_split" and s["style_zoom_every"] == r["recommendation"]["style_zoom_every"])
    check("api: learn-style refuses a file outside your folders", c.post("/api/clipper/learn-style", json={"url": "/etc/passwd", "background": False}).status_code >= 400)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{ok_n} passed, {bad_n} failed")
sys.exit(1 if bad_n else 0)
