"""
Offline test-suite (no internet, no yt-dlp downloads, no AI services).
Run:  python test_all_features.py        (needs ffmpeg on PATH + pip install httpx)
Outputs go to a temporary download folder - your real downloads are never touched.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
sys.stdout.reconfigure(line_buffering=True)

from fastapi.testclient import TestClient
from app.config import save_settings, get_settings
from app.main import app

TMP = Path(tempfile.mkdtemp(prefix="reelcraft_test_"))   # inside the allowed roots
import app.config as cfg
cfg.HISTORY_FILE = TMP / "history.json"
cfg.SETTINGS_FILE = TMP / "settings.json"
ORIG = get_settings()["download_dir"]
save_settings({"download_dir": str(TMP / "out")})
c = TestClient(app, base_url="http://127.0.0.1")
passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1; print(f"  [PASS] {name}")
    else:
        failed += 1; print(f"  [FAIL] {name} {detail}")


def ff(*a):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *a], check=True)


def dur(p):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                                capture_output=True, text=True).stdout)


try:
    print("\n[1] system")
    r = c.get("/api/health"); check("health", r.status_code == 200 and r.json()["ffmpeg"], r.text)
    check("settings rejects unknown keys", "evil" not in c.post("/api/settings", json={"evil": 1}).json()["settings"])
    check("ig_hashtag_limit clamped", c.post("/api/settings", json={"ig_hashtag_limit": 50}).json()["settings"]["ig_hashtag_limit"] == 30)
    check("host header guard", TestClient(app, base_url="http://evil.example").get("/api/health").status_code == 400)

    # fixtures (made with ffmpeg only)
    song = str(TMP / "song.wav"); ff("-f", "lavfi", "-i", "anoisesrc=d=12:c=pink:a=0.2", "-ac", "2", song)
    video = str(TMP / "long.mp4")
    ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=60", "-f", "lavfi", "-i", "anoisesrc=d=60:c=brown:a=0.02",
       "-f", "lavfi", "-i", "anoisesrc=d=60:c=pink:a=0.5",
       "-filter_complex", "[2:a]volume=0:enable='not(between(t,30,50))'[b];[1:a][b]amix=inputs=2:normalize=0[a]",
       "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", video)
    imgs = []
    for i in range(3):
        p = str(TMP / f"s{i}.png"); ff("-f", "lavfi", "-i", f"testsrc2=s=1344x768:d=1,hue=h={i * 90}", "-frames:v", "1", p); imgs.append(p)

    print("\n[2] file-serving safety")
    check("stream media ok", c.get("/api/stream-file", params={"path": song}).status_code == 200)
    check("non-media blocked", c.get("/api/stream-file", params={"path": __file__}).status_code == 403)
    check("missing -> 404", c.get("/api/stream-file", params={"path": str(TMP / "nope.mp3")}).status_code == 404)

    print("\n[3] worship mastering")
    presets = c.get("/api/audio/worship-presets").json(); check("4 presets", len(presets) >= 4)
    r = c.post("/api/audio/master-worship", json={"audio_path": song, "preset_id": "cathedral_worship"})
    check("master ok", r.status_code == 200, r.text)
    if r.status_code == 200:
        check("master file exists", os.path.exists(r.json()["filepath"]))

    print("\n[4] trimmer")
    r = c.post("/api/media/trim", json={"filepath": song, "start_time": 1, "end_time": 3})
    check("trim wav", r.status_code == 200 and abs(dur(r.json()["filepath"]) - 2.0) < 0.1, r.text)
    r = c.post("/api/media/trim", json={"filepath": video, "start_time": 5, "end_time": 9})
    check("trim mp4 precise", r.status_code == 200 and abs(dur(r.json()["filepath"]) - 4.0) < 0.2, r.text)
    check("trim bad range -> 400", c.post("/api/media/trim", json={"filepath": song, "start_time": 3, "end_time": 1}).status_code == 400)

    print("\n[5] worship + kids video")
    r = c.post("/api/video/create", json={"image_paths": imgs, "audio_path": song, "aspect_ratio": "9:16", "max_duration": 6})
    check("worship video", r.status_code == 200 and abs(dur(r.json()["filepath"]) - 6.0) < 0.3, r.text)
    r = c.post("/api/kids/create-video", json={"image_paths": imgs, "audio_path": song, "aspect_ratio": "16:9",
               "lyrics": "Baa baa black sheep: have you any wool?\nYes sir, 100% full!\nThree bags full", "max_duration": 6,
               "motion_type": "joyful_pop_zoom", "subtitle_style": "rainbow_pop"})
    check("kids video", r.status_code == 200, r.text)

    print("\n[6] clipper")
    r = c.post("/api/clipper/analyze", json={"video_source": video, "clip_duration": 15, "max_clips": 2})
    ok = r.status_code == 200
    check("analyze", ok, r.text)
    if ok:
        top = r.json()["clips"][0]
        check("top clip overlaps the real loud section (30-50 s)", top["start_time"] < 50 and top["end_time"] > 30, str(top["formatted_range"]))
        check("method is real analysis", r.json()["analysis_method"] == "audio_energy")
        check("no fake placeholder subtitle", top["subtitle_preview"] == "")
    for mode in ("face_track", "blur_bg", "split_screen", "fit_black", "center_crop"):
        r = c.post("/api/clipper/render", json={"video_source": video, "start_time": 30, "duration": 5, "reframing_mode": mode,
                   "hook_title": "Wait: 50% miss this \U0001F92F", "subtitle_text": "Hello world, this is a test caption"})
        check(f"render {mode} (720p source)", r.status_code == 200, r.text)

    print("\n[7] history")
    h = c.get("/api/history").json(); check("history recorded", len(h) >= 5)

    print("\n[8] metadata generator")
    r = c.post("/api/metadata/generate", json={
        "topic": "Holy Spirit Fire",
        "transcript": "Let your presence fill this room and touch every heart",
        "niche": "worship",
        "is_short": True
    })
    check("metadata endpoint ok", r.status_code == 200, r.text)
    if r.status_code == 200:
        meta = r.json()
        check("titles generated", len(meta["youtube"]["titles"]) >= 1)
        check("hashtags generated", len(meta["instagram"]["hashtags"]) >= 1)
        check("description generated", len(meta["youtube"]["description"]) > 10)
        check("source is offline by default", meta.get("source") == "offline")

    from app.metadata.ai_titles import generate_with_ai
    ai_meta = generate_with_ai("sk-ant-invalid-test-key", "Worship Peace", "holy holy", "worship")
    check("ai fallback silently keeps result on bad key", len(ai_meta["youtube"]["titles"]) >= 1 and ai_meta.get("source") == "offline")

    print("\n[9] trend radar")
    from app.trends.radar import score_videos
    from datetime import datetime, timezone
    sample_videos = [
        {"id": "v1", "views": 400000, "likes": 25000, "comments": 2000, "subs": 3000,
         "published": "2026-11-20T12:00:00Z", "duration_s": 58},
        {"id": "v2", "views": 400000, "likes": 10000, "comments": 500, "subs": 2000000,
         "published": "2026-11-20T12:00:00Z", "duration_s": 58}
    ]
    ranked = score_videos(sample_videos, now=datetime.fromisoformat("2026-11-21T12:00:00+00:00"))
    check("small channel with huge views is ranked higher as outlier", ranked[0]["id"] == "v1")
    check("outlier why message generated", len(ranked[0]["why"]) >= 1)
    # API key check
    check("search without api key gives 400", c.get("/api/trends/search", params={"q": "worship"}).status_code == 400)
    check("autocomplete endpoint handles query safely", isinstance(c.get("/api/trends/suggest", params={"q": "worship"}).json(), list))

    print("\n[10] ytdlp updater")
    r = c.get("/api/system/ytdlp")
    check("ytdlp status endpoint ok", r.status_code == 200, r.text)
    if r.status_code == 200:
        info = r.json()
        check("ytdlp returns current version", "current" in info and info["current"] != "")
        check("ytdlp returns source", "source" in info)

    print("\n[11] background jobs & settings security")
    r = c.post("/api/media/trim", json={"filepath": song, "start_time": 1, "end_time": 3, "background": True})
    check("trim background job submitted", r.status_code == 200 and "job_id" in r.json(), r.text)
    if r.status_code == 200:
        jid = r.json()["job_id"]
        jr = c.get(f"/api/jobs/{jid}")
        check("get job status", jr.status_code == 200 and jr.json()["id"] == jid)
        cr = c.post(f"/api/jobs/{jid}/cancel")
        check("cancel job call", cr.status_code == 200)
    check("settings secret masking", c.get("/api/settings").json().get("youtube_api_key") == "")
finally:
    save_settings({"download_dir": ORIG})

print(f"\n{passed} passed, {failed} failed   (temp: {TMP})")
sys.exit(1 if failed else 0)
