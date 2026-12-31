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

    # ---- round 3: cancel, damaged project, radar cache, voice-swap notice
    import app.downloader.engine as de
    de.ACTIVE_JOBS["j1"] = {"id": "j1", "status": "queued", "progress": 0}
    check("download: a queued job can be cancelled", de.cancel_job("j1") is True and de.ACTIVE_JOBS["j1"]["cancel"] is True)
    ran = []
    de._execute_download = lambda *a: ran.append(a)
    de._queued_download("j1", "u", "f", tmp)
    check("download: cancelled while queued -> never starts, status 'cancelled'", de.ACTIVE_JOBS["j1"]["status"] == "cancelled" and not ran)
    check("download: finished jobs cannot be cancelled", de.cancel_job("j1") is False and de.cancel_job("missing") is False)
    try:
        de._raise_if_cancelled({"cancel": True}); hook_ok = False
    except de.DownloadCancelled:
        hook_ok = True
    check("download: progress hook stops yt-dlp when cancelled", hook_ok)
    de.ACTIVE_JOBS["j2"] = {"id": "j2", "status": "downloading", "progress": 10}
    c2 = TestClient(m.app, base_url="http://127.0.0.1:8000") if "TestClient" in dir() else None
    from fastapi.testclient import TestClient as TC
    c2 = TC(m.app, base_url="http://127.0.0.1:8000")
    check("download: cancel endpoint works, unknown id -> 404", c2.post("/api/download/j2/cancel").json() == {"cancelled": True} and c2.post("/api/download/zzz/cancel").status_code == 404)

    import app.projects as pj
    pj.PROJECTS = tmp / "projects"; pj.PROJECTS.mkdir()
    (pj.PROJECTS / "bad.json").write_text("{oops", encoding="utf-8")
    try:
        pj.load_project("bad"); msg = ""
    except FileNotFoundError as e:
        msg = str(e)
    check("projects: damaged file -> clear message and a kept copy, not a crash", "damaged" in msg and list(pj.PROJECTS.glob("bad.json.corrupt-*")))

    import app.trends.radar as rd
    cf = tmp / "radar_cache.json"; cf.write_text("{nope", encoding="utf-8")
    class OK:
        status_code = 200
        def __init__(self, body): self.body = body
        def json(self): return self.body
    def fake_get(url, params=None, timeout=0):
        if url.endswith("/search"):
            return OK({"items": [{"id": {"videoId": "v1"}}]})
        if url.endswith("/videos"):
            return OK({"items": [{"id": "v1", "snippet": {"title": "t", "channelTitle": "c", "channelId": "ch", "publishedAt": "2026-12-01T00:00:00Z", "thumbnails": {}},
                                  "statistics": {"viewCount": "10"}, "contentDetails": {"duration": "PT30S"}}]})
        return OK({"items": [{"id": "ch", "statistics": {"subscriberCount": "100"}}]})
    rd.requests.get = fake_get
    r1 = rd.search_radar("k", "q", cache_dir=tmp)
    check("radar: damaged cache file is set aside and rebuilt atomically", bool(r1) and json.loads(cf.read_text(encoding="utf-8")) and list(tmp.glob("radar_cache.json.corrupt-*")) and not list(tmp.glob("*.tmp")))

    check("voice swap: real swap has no notice, fallbacks explain themselves",
          m._voice_swap_notice("colab_seedvc") == "" and "not a new singer" in m._voice_swap_notice("local_demucs") and "separated" in m._voice_swap_notice("none_full_mix"))

    # ---- rights reminder in Download All when the source is not yours
    import app.clipper.transcript as tsx2, app.clipper.reel as rl2
    from PIL import Image as _I
    m.get_download_dir = lambda ch="": tmp / "dlr"
    m._history = lambda *a, **k: None
    m.render_reel = lambda **k: (Path(k["out_path"]).write_bytes(b"x"), {})[1]
    m.load_transcript = lambda a: {"words": []}
    c3 = TestClient(m.app, base_url="http://127.0.0.1:8000")
    body = {"analysis_id": "x", "video_source": "u", "video_title": "Pod", "background": False, "clips": [{"hook_title": "A", "start_time": 0, "end_time": 20, "postkit": {"youtube": {"titles": ["T"], "description": "D"}, "instagram": {"caption": "c"}, "hashtags_30": ["#a"]}}]}
    own = c3.post("/api/clipper/download-all", json={**body, "source_permission": "own"}).json()
    other = c3.post("/api/clipper/download-all", json={**body, "video_title": "Pod2", "source_permission": "not_sure"}).json()
    d_own = (Path(own["folder"]) / "UPLOAD_DESK.html").read_text(encoding="utf-8")
    d_other = (Path(other["folder"]) / "UPLOAD_DESK.html").read_text(encoding="utf-8")
    check("rights: own video -> no warning; not-yours -> warning on every desk card", "Rights check" not in d_own and "Rights check" in d_other)

    # ---- round 4: tolerant AI answers, bad key, kids plan cleanup
    import logging, app.clipper.viral as vv, app.kids.studio as ks, app.clipper.visuals as vz
    logging.disable(logging.CRITICAL)
    vv.time = None
    import time as _t
    _real_sleep = _t.sleep; _t.sleep = lambda x: None
    P = vv.parse_llm_json
    check("parser: code fence, chatter, trailing comma, python quotes", all(P(x) == {"clips": [{"a": 1}]} for x in ('```json\n{"clips":[{"a":1}]}\n```', 'Here:\n{"clips":[{"a":1}]}\nBye', '{"clips":[{"a":1},]}', "{'clips': [{'a': 1}]}")))
    check("parser: bare list keeps every item and is wrapped", P('[{"start_id":1,"end_id":2},{"start_id":5,"end_id":8}]') == {"clips": [{"start_id": 1, "end_id": 2}, {"start_id": 5, "end_id": 8}]})
    check("parser: cut-off answers keep the complete items", P('{"clips":[{"a":1},{"a":2},{"a":3') == {"clips": [{"a": 1}, {"a": 2}]} and P('{"clips":[{"t":"ok"},{"t":"cut off he') == {"clips": [{"t": "ok"}]})
    class Rsp:
        def __init__(s, t, code=200): s.t, s.status_code, s.text = t, code, t
        def raise_for_status(s): pass
        def json(s): return {"candidates": [{"content": {"parts": [{"text": s.t}]}}]}
    n = [0]
    vv.requests.post = lambda url, **k: (n.__setitem__(0, n[0] + 1), Rsp("I cannot help"))[1]
    try:
        vv.llm_json("AIza-x", "p"); ok = False
    except ValueError:
        ok = True
    check("llm: an unreadable answer costs 2 calls, not 15", ok and n[0] == 2)
    vv.requests.post = lambda url, **k: Rsp("x", 403)
    try:
        vv.llm_json("AIza-x", "p"); msg = ""
    except RuntimeError as e:
        msg = str(e)
    check("llm: rejected key fails at once with a clear message", "rejected the API key" in msg)
    _t.sleep = _real_sleep; logging.disable(logging.NOTSET)
    vv.llm_json = lambda *a, **k: {"clips": ["junk", 5, None, {"start_id": 0, "end_id": 3, "hook": 9, "payoff": 9, "emotion": 8, "standalone": 9}], "ranked": ["x", {"id": 0, "score": 80, "title": "t"}]}
    r = vv.find_moments([(i * .5, i * .5 + .4, "word." if i % 10 == 9 else "word") for i in range(600)], 45, 5, 300, api_key="k")
    check("clipper: non-dict items in the AI answer are skipped, not fatal", r["engine"] in ("gemini", "claude") and len(r["clips"]) == 1)
    vz.get_settings = lambda: {"pexels_api_key": "x"}
    vv.llm_json = lambda *a, **k: {"cards": ["junk", None, {"start": 0, "kind": "flow", "title": "T", "items": ["a", "b", "c"]}]}
    check("cards: junk items skipped", [c_["kind"] for c_ in vz.plan_cards([(i * .5, i * .5 + .4, "w") for i in range(30)], 15, "k")] == ["flow"])
    prof = {"mode": "major", "brightness": "bright", "energy": "lively", "phrase_beats": [8] * 12, "bpm": 100}
    ks.get_settings = lambda: {"gemini_api_key": "k"}
    LL = lambda s: {"line": s, "scene": "x " + s, "action": False}
    shapes = {"strings": {"verses": [["a", "b", "c", "d"]], "chorus": ["s", "t"]}, "chorus dict": {"verses": [[LL("a"), LL("b")]], "chorus": LL("s")},
              "no scene": {"verses": [[{"line": "a"}, {"line": "b"}]], "chorus": [{"line": "s"}]}, "flat": {"verses": [LL("a"), LL("b"), LL("c"), LL("d")], "chorus": [LL("s")]},
              "odd verse": {"verses": [[LL("a"), LL("b"), LL("c")]], "chorus": [LL("s"), LL("t")]}}
    good = 0
    for name, plan in shapes.items():
        ks.llm_json = lambda *a, plan=plan, **k: plan
        tl2 = ks.build_timeline(ks.plan_song(prof, "claps", "en", 2, ""))
        good += len(tl2) % 2 == 0 and all(x["line"] and x["scene"] for x in tl2)
    check("kids plan: 5 odd AI shapes all become whole rhyme pairs with scenes", good == 5)
    ks.llm_json = lambda *a, **k: {"verses": [[{"line": "", "scene": ""}]], "chorus": [LL("s")]}
    try:
        ks.plan_song(prof, "claps", "en", 2, ""); ok = False
    except ValueError:
        ok = True
    check("kids plan: an empty rhyme gives a clear error", ok)

    # ---- progress bar must work on every FFmpeg build and really move
    import subprocess as _sp
    from app.clipper import reel as _reel
    from PIL import Image as _Im
    _reel.get_settings = lambda: {}
    black = tmp / "black.mp4"
    _sp.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=30:d=6", "-f", "lavfi", "-i", "sine=d=6", "-shortest", "-pix_fmt", "yuv420p", str(black)], check=True)
    pb = tmp / "pbar.mp4"
    _reel.render_reel(str(black), 0, 6, [(i * .5, i * .5 + .4, "hi") for i in range(10)], "Hook", layout="speaker_full", out_path=pb, draft=False, face_track=False, notes=[])
    def _cover(t_):
        _sp.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t_), "-i", str(pb), "-frames:v", "1", "-vf", "crop=1080:4:0:1911", str(tmp / "pb.png")], check=True)
        im = _Im.open(tmp / "pb.png").convert("RGB")
        xs = [x for x in range(im.size[0]) if im.getpixel((x, 1))[0] > 200 and im.getpixel((x, 1))[2] < 80]
        return (max(xs) + 1) / im.size[0] if xs else 0.0
    a_, b_ = _cover(1.5), _cover(4.5)
    check("reel: progress bar renders on this FFmpeg and grows with time (25% -> 75%)", abs(a_ - 0.25) < 0.05 and abs(b_ - 0.75) < 0.05)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{ok_n} passed, {bad_n} failed")
sys.exit(1 if bad_n else 0)
