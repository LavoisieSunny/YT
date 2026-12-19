"""Tests: corrupt-file safety, settings, radar key leak, downloader names, Devanagari captions, agent guard.  Run: python test_hardening.py"""
import json, os, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
ok_n = bad_n = 0
def check(name, ok):
    global ok_n, bad_n
    ok_n += bool(ok); bad_n += (not ok); print(("PASS " if ok else "FAIL ") + name)

tmp = Path(tempfile.mkdtemp(prefix="reelcraft_hard_"))
try:
    from app.utils.safejson import read_json
    f = tmp / "x.json"; f.write_text("{not json", encoding="utf-8")
    check("safejson: corrupt file moved aside, not wiped", read_json(f, {}, dict) == {} and not f.exists() and len(list(tmp.glob("x.json.corrupt-*"))) == 1)
    f.write_text("[1]", encoding="utf-8")
    check("safejson: wrong type also moved aside", read_json(f, {}, dict) == {} and len(list(tmp.glob("x.json.corrupt-*"))) >= 1)

    import app.config as cfg
    cfg.SETTINGS_FILE = tmp / "settings.json"; cfg.HISTORY_FILE = tmp / "history.json"
    cfg._load_dotenv = lambda: {"gemini_api_key": "FROM-ENV-KEY"}
    cfg.save_settings({"logo_opacity": 30})
    saved = json.loads(cfg.SETTINGS_FILE.read_text(encoding="utf-8"))
    check("settings: key that came from .env is NOT copied into settings.json", saved.get("gemini_api_key") == "" and saved["logo_opacity"] == 30)
    check("settings: .env key still available at runtime", cfg.get_settings()["gemini_api_key"] == "FROM-ENV-KEY")
    cfg.SETTINGS_FILE.write_text("{broken", encoding="utf-8")
    cfg.get_settings(); cfg.save_settings({"logo_opacity": 40})
    check("settings: corrupt file is kept as a backup", len(list(tmp.glob("settings.json.corrupt-*"))) == 1)
    cfg.HISTORY_FILE.write_text("oops", encoding="utf-8"); cfg.add_to_history({"id": "a"})
    check("history: corrupt file kept as backup, new entry saved", len(list(tmp.glob("history.json.corrupt-*"))) == 1 and cfg.get_history()[0]["id"] == "a")

    import app.tracker as tr
    tr.POSTS_FILE = tmp / "posts.json"; tr.POSTS_FILE.write_text("garbage", encoding="utf-8")
    tr.record_post({"channel": "c", "title": "t"})
    check("tracker: corrupt posts file kept as backup", len(list(tmp.glob("posts.json.corrupt-*"))) == 1 and len(tr.list_posts()) == 1)

    import app.trends.radar as radar
    class R:
        status_code = 403
        def json(self): return {"error": {"errors": [{"reason": "quotaExceeded"}], "message": "x"}}
    radar.requests.get = lambda url, params=None, timeout=0: R()
    try:
        radar.search_radar("AIza-SECRET-KEY-123", "q"); msg = ""
    except Exception as e:
        msg = str(e)
    check("radar: quota error is explained and never contains the API key", "quota" in msg.lower() and "SECRET" not in msg)

    from app.downloader.engine import clean_filename
    check("downloader: file names are Windows-safe", clean_filename("Song: a/b?.  ") == "Song ab" and clean_filename("NUL") == "NUL_")

    from app.utils.ffmpeg_utils import find_font_for, find_devanagari_font, run_ffmpeg
    check("fonts: Latin text keeps the normal font", "Devanagari" not in find_font_for("Hello"))
    font = os.environ.get("REELCRAFT_DEVANAGARI_FONT") or (find_devanagari_font() or "")
    if font and Path(font).exists():
        import app.utils.ffmpeg_utils as fu
        fu._DEVANAGARI_FONTS.insert(0, font)
        check("fonts: Devanagari text gets the Devanagari font", find_font_for("\u0928\u092e\u0938\u094d\u0924\u0947") == font)
        from PIL import Image
        from app.video_studio.engine import create_kids_motion_clip
        Image.new("RGB", (1280, 720), (60, 120, 200)).save(tmp / "i.jpg")
        out = tmp / "cap.mp4"
        create_kids_motion_clip(str(tmp / "i.jpg"), 2.0, "zoom_in", "16:9", out, "\u092c\u093e\u0932 \u0916\u093f\u0932\u0924\u0947 \u0939\u0948\u0902", "bubbly_yellow")
        run_ffmpeg(["-ss", "1", "-i", str(out), "-frames:v", "1", str(tmp / "cap.png")], what="frame")
        check("captions: Devanagari kids caption renders", (tmp / "cap.png").stat().st_size > 5000)
    else:
        print("SKIP Devanagari render (set REELCRAFT_DEVANAGARI_FONT to a Devanagari .ttf)")

    import app.worship.lyrics as wl
    seen = []
    wl.write_ass_events = lambda *a, **k: seen.append(k.get("font_name")) or a[0]
    wl.run_ffmpeg = lambda *a, **k: None
    wl.probe_duration = lambda p: 5.0
    wl.safe_unlink = lambda *a, **k: None
    try:
        wl.burn_lyrics("v.mp4", [(0, 2, "\u0928\u092e\u0938\u094d\u0924\u0947")], str(tmp / "o.mp4"), 1280, 720)
        wl.burn_lyrics("v.mp4", [(0, 2, "Hello")], str(tmp / "o.mp4"), 1280, 720)
    except Exception as e:
        print("worship test error:", e)
    check("worship: Hindi lyric videos name a Devanagari font, English ones do not", len(seen) == 2 and seen[0] in ("Nirmala UI", "Noto Sans Devanagari") and seen[1] is None)
    import app.main as m
    from fastapi.testclient import TestClient
    c = TestClient(m.app, base_url="http://127.0.0.1:8000")
    m.get_settings = lambda: {"agent_token": "s3cret", "agent_hourly_limit": 2}
    m.DATA_DIR = tmp
    check("agent: wrong or missing token -> 401", c.get("/api/agent/tools").status_code == 401 and c.get("/api/agent/tools", headers={"X-Agent-Token": "bad"}).status_code == 401)
    h = {"X-Agent-Token": "s3cret"}
    check("agent: right token lists tools", c.get("/api/agent/tools", headers=h).status_code == 200)
    m.api_clipper_download_all = lambda req: {"job_id": "x"}
    codes = [c.post("/api/agent/call", headers=h, json={"name": "kids_resume_project", "args": {"id": "nope"}}).status_code for _ in range(3)]
    check("agent: costly tools capped per hour (2 allowed, 3rd -> 429)", codes[2] == 429 and codes[0] != 429)
    check("agent: calls are logged", "kids_resume_project" in (tmp / "agent_calls.log").read_text(encoding="utf-8"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{ok_n} passed, {bad_n} failed")
sys.exit(1 if bad_n else 0)
