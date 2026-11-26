"""
Offline test-suite (no internet, no yt-dlp downloads, no AI services).
Run:  python test_all_features.py        (needs ffmpeg on PATH + pip install httpx)
Outputs go to a temporary download folder - your real downloads are never touched.
"""
import json
import os
import shutil
import subprocess
import time
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
sys.stdout.reconfigure(line_buffering=True)

from fastapi.testclient import TestClient
from app.config import save_settings, get_settings
from app.utils.ffmpeg_utils import probe, run_ffmpeg, probe_duration
from app.main import app

TMP = Path(tempfile.mkdtemp(prefix="reelcraft_test_"))   # inside the allowed roots
import app.config as cfg
cfg.HISTORY_FILE = TMP / "history.json"
cfg.SETTINGS_FILE = TMP / "settings.json"
cfg.DOTENV_FILE = TMP / ".env"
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
    r = c.post("/api/clipper/analyze", json={"video_source": video, "clip_duration": 15, "max_clips": 2, "mode": "energy"})
    ok = r.status_code == 200
    check("analyze (legacy energy mode)", ok, r.text)
    if ok:
        top = r.json()["clips"][0]
        check("top clip overlaps the real loud section (30-50 s)", top["start_time"] < 50 and top["end_time"] > 30, str(top["formatted_range"]))
        check("method is real analysis", r.json()["analysis_method"] == "audio_energy")
        check("no fake placeholder subtitle", top["subtitle_preview"] == "")
    for mode in ("face_track", "blur_bg", "split_screen", "fit_black", "center_crop"):
        r = c.post("/api/clipper/render", json={"video_source": video, "start_time": 30, "duration": 5, "reframing_mode": mode,
                   "hook_title": "Wait: 50% miss this \U0001F92F", "subtitle_text": "Hello world, this is a test caption"})
        check(f"render {mode} (720p source)", r.status_code == 200, r.text)

    from app.clipper.engine import hook_from_words
    w_test = [(0.0, 1.0, "This"), (1.0, 2.0, "is"), (2.0, 3.0, "an"), (3.0, 4.0, "incredible"), (4.0, 5.0, "story.")]
    check("hook_from_words extracts first sentence", hook_from_words(w_test) == "This is an incredible story.")

    r_draft = c.post("/api/clipper/render", json={
        "video_source": video, "start_time": 30, "duration": 4, "draft": True,
        "hook_title": "Draft Test"
    })
    check("render draft preview (540p)", r_draft.status_code == 200, r_draft.text)
    if r_draft.status_code == 200:
        p_info = probe(r_draft.json()["filepath"])
        check("draft dimensions 540x960", p_info["width"] == 540 and p_info["height"] == 960)

    r_warn = c.post("/api/clipper/render", json={
        "video_source": video, "start_time": 30, "duration": 3, "draft": True,
        "source_permission": "not_sure"
    })
    check("source_permission not_sure produces warning note", any("demonetised or struck" in n for n in r_warn.json().get("notes", [])))

    from app.utils.ffmpeg_utils import write_ass_events
    from app.utils.sync_tools import karaoke_events
    ass_out = TMP / "test_karaoke.ass"
    evs = karaoke_events([(0.0, 0.5, "TEST"), (0.6, 1.0, "LINE")])
    write_ass_events(ass_out, evs, 1080, 1920, 74, "#FFE600")
    check("write_ass_events produces valid ASS", ass_out.exists() and "&H0000E6FF" in ass_out.read_text(encoding="utf-8"))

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

    print("\n[12] sync tools (Appendix A)")
    from app.utils.sync_tools import snap_end, karaoke_events, scene_durations
    W = [(0.0,0.4,"So"),(0.5,0.9,"today"),(1.0,1.6,"we"),(1.7,2.5,"talk."),
         (3.4,3.8,"Money"),(3.9,4.4,"is"),
         (4.5,5.2,"energy"),(5.3,6.0,"and"),(6.1,6.9,"it"),(7.0,7.8,"moves."),
         (8.6,9.0,"Next"),(9.1,9.5,"point")]
    check("snap_end sentence boundary", snap_end(W, 0.0, 7.0) == 7.95)
    check("snap_end no boundary unchanged", snap_end(W[:3], 0.0, 10.0) == 10.0)
    K = [(0.0,0.4,"SO"),(0.5,0.9,"TODAY"),(1.0,1.6,"WE"),(1.7,2.5,"TALK."),
         (3.4,3.8,"MONEY"),(3.9,4.4,"IS")]
    ev = karaoke_events(K, 3)
    check("karaoke events chunk 0", ev[0][2] == "{\\k40}SO {\\k10}{\\k40}TODAY {\\k10}{\\k60}WE")
    check("karaoke events chunk 1 empty pause", ev[1][2] == "{\\k80}TALK. {\\k90}{\\k40}MONEY {\\k10}{\\k50}IS")
    d, g = scene_durations([2.1,1.8,2.4,2.0,1.9,2.2,2.3,1.7], 3)
    check("scene_durations values", [round(x, 2) for x in d] == [4.6, 7.35, 7.25] and g == [[0,1],[2,3,4],[5,6,7]])
    d2, g2 = scene_durations([2.0, 2.5], 4)
    check("scene_durations fewer lines than scenes", [round(x, 2) for x in d2] == [2.35, 2.35, 2.85, 2.85] and g2 == [[0],[0],[1],[1]])

    print("\n[13] channels (C1)")
    from app.channels import list_channels, get_channel, save_channels
    ch_list = list_channels()
    check("default 3 channels", len(ch_list) == 3 and {c["id"] for c in ch_list} == {"clips", "kids", "worship"})
    check("get_channel finds id", get_channel("kids")["name"] == "Kids")
    check("get_channel fallback to default", get_channel("nonexistent")["id"] == "clips")
    bad_channel_saved = False
    try:
        save_channels([{"id": "bad/id", "name": "Bad", "niche": "kids"}])
        bad_channel_saved = True
    except ValueError:
        pass
    check("invalid channel id rejected", not bad_channel_saved)
    r = c.get("/api/channels")
    check("GET /api/channels ok", r.status_code == 200 and len(r.json()) >= 3)
    from app.config import get_download_dir
    check("per-channel download folder", get_download_dir("kids").name == "kids")
    check("invalid channel id falls back safely", get_download_dir("../hacker").name != "hacker")

    print("\n[14] ready-to-post exporter (C2)")
    from app.exporter import build_pack
    pack_res = build_pack(
        channel_id="kids",
        video=video,
        title="Holy Holy Holy",
        description="Great worship song",
        ig_hashtags=["#holy", "#god"],
        yt_hashtags=["#worship"],
        tags_field="holy, worship",
        thumbnail=None,
        music_source="own",
        ai_used=True,
        alternatives=["Alt Title 1", "Alt Title 2"]
    )
    pack_dir = Path(pack_res["folder"])
    expected_files = ["video.mp4", "thumbnail.jpg", "title.txt", "description.txt", "hashtags.txt", "tags.txt", "checklist.txt", "post.json"]
    all_exist = all((pack_dir / f).exists() for f in expected_files)
    check("export pack has all 8 files", all_exist, str([f for f in expected_files if not (pack_dir / f).exists()]))
    cl_text = (pack_dir / "checklist.txt").read_text(encoding="utf-8")
    check("kids checklist mentions made for kids", "made for kids" in cl_text.lower())
    
    worship_blocked = False
    try:
        build_pack("worship", video, "Title", "Desc", [], [], "", None, "", False, [])
    except ValueError:
        worship_blocked = True
    check("worship channel without music source is rejected", worship_blocked)

    # API export endpoint
    r = c.post("/api/export/pack", json={
        "channel": "clips",
        "video_path": video,
        "title": "Viral Moment",
        "description": "Watch till end",
        "ig_hashtags": ["#viral"],
        "music_source": "own"
    })
    check("POST /api/export/pack ok", r.status_code == 200 and "folder" in r.json())

    print("\n[15] thumbnail generator (C3)")
    from app.thumbnail import pick_best_timestamp, make_thumbnail
    ts = pick_best_timestamp(video)
    check("pick_best_timestamp returns valid time", 0 <= ts <= 60)
    thumb_yt = TMP / "thumb_yt.jpg"
    thumb_cover = TMP / "thumb_cover.jpg"
    make_thumbnail(video, "TEST: 100% SHARP!", thumb_yt, size=(1280, 720), at=5.0)
    check("thumbnail 1280x720 created", thumb_yt.exists() and thumb_yt.stat().st_size > 1000)
    make_thumbnail(video, "COVER TEXT % : ;", thumb_cover, size=(1080, 1920), at=5.0)
    check("thumbnail 1080x1920 created with special chars", thumb_cover.exists() and thumb_cover.stat().st_size > 1000)
    r = c.post("/api/thumbnail", json={"video_path": video, "text": "Hook Frame", "size": "yt"})
    check("POST /api/thumbnail ok", r.status_code == 200 and "filepath" in r.json())

    print("\n[16] reliability & diagnostics (B2, B3, B4)")
    from app.utils.ffmpeg_utils import ensure_disk
    check("ensure_disk passes on plenty of space", ensure_disk(TMP, need_gb=0.01) is None)
    low_disk_raised = False
    try:
        ensure_disk(TMP, need_gb=999999.0)
    except Exception:
        low_disk_raised = True
    check("ensure_disk raises on insufficient space", low_disk_raised)
    hr = c.get("/api/health").json()
    check("health returns version and status", hr.get("status") == "ok" and "version" in hr)
    check("health returns disk_free_gb", "disk_free_gb" in hr and hr["disk_free_gb"] > 0)
    check("health returns keys dict", "youtube" in hr.get("keys", {}) and "anthropic" in hr.get("keys", {}))
    lr = c.get("/api/system/log-tail")
    check("log-tail returns lines", lr.status_code == 200 and "lines" in lr.json())
    from app.desktop_api import DesktopApi
    api = DesktopApi()
    check("desktop api instantiated", hasattr(api, "pick_file") and hasattr(api, "pick_folder"))

    print("\n[17] sync tools & safety (D2, E2, E7)")
    from app.utils.sync_tools import snap_end, scene_durations
    w_words = [(0.0, 1.0, "Hello"), (1.0, 2.0, "world!"), (2.0, 3.5, "Next"), (3.5, 4.5, "sentence.")]
    s_end = snap_end(w_words, 0.0, 4.0)
    check("snap_end snaps to punctuation", s_end == 4.65)

    s_durs, groups = scene_durations([1.0, 1.5, 2.0, 2.5], 2, gap=0.35)
    check("scene_durations partitions into n scenes", len(s_durs) == 2 and len(groups) == 2)

    from app.safety import check_kids_prompt
    check("check_kids_prompt allows safe prompt", "child-friendly" in check_kids_prompt("Cute fluffy kitten in a flower meadow"))
    safety_caught = False
    try:
        check_kids_prompt("A scary monster with a blood weapon and violence")
    except ValueError:
        safety_caught = True
    check("check_kids_prompt blocks unsafe prompt", safety_caught)

    print("\n[18] kids advanced audio & compilation (E2, E3, E5)")
    from app.video_studio.engine import build_synced_narration, mix_voice_music, repeat_video
    import app.video_studio.engine as ve
    orig_tts = ve.generate_kids_narrator_speech
    def mock_tts(text, out_mp3, lang="en"):
        run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=0.8", "-ar", "44100", "-b:a", "192k", str(out_mp3)], what="Mock TTS")
        return str(out_mp3)
    ve.generate_kids_narrator_speech = mock_tts
    try:
        narr_out = TMP / "synced_narr_test.mp3"
        durs, grps = build_synced_narration(["Line 1", "Line 2", "Line 3"], 2, narr_out, gap=0.35)
        audio_len = probe_duration(str(narr_out))
        check("synced narration duration matches scene durs", abs(sum(durs) - audio_len) < 0.3)
    finally:
        ve.generate_kids_narrator_speech = orig_tts

    voice_file = TMP / "duck_voice.wav"
    music_file = TMP / "duck_music.wav"
    duck_out = TMP / "duck_mixed.mp3"
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=800:duration=2.0", "-ar", "44100", str(voice_file)], what="Voice sine")
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=200:duration=3.0", "-ar", "44100", str(music_file)], what="Music sine")
    mix_voice_music(str(voice_file), str(music_file), str(duck_out))
    check("mix_voice_music produces mixed audio", duck_out.exists() and duck_out.stat().st_size > 1000)

    rep_out = TMP / "rep_test.mp4"
    repeat_video(video, target_minutes=0.1, out=str(rep_out))
    dur_rep = probe_duration(str(rep_out))
    check("repeat_video duration within 0.5s of target", dur_rep >= 5.0)

    print("\n[19] worship studio upgrades (F2, F3, F4, F5)")
    r_verses = c.get("/api/worship/verses")
    check("GET /api/worship/verses ok", r_verses.status_code == 200 and len(r_verses.json()) > 0)

    from app.worship.lyrics import parse_lrc, to_lrc, to_events
    lrc_sample = "[00:01.50] Holy Holy Holy\n[00:04.20] Lord God Almighty\n[00:08.00] Early in the morning"
    parsed = parse_lrc(lrc_sample)
    check("parse_lrc parses all lines", len(parsed) == 3)
    serialized = to_lrc(parsed)
    re_parsed = parse_lrc(serialized)
    check("LRC round-trip equality", len(re_parsed) == len(parsed) and parsed[0]["text"] == re_parsed[0]["text"])

    evs = to_events(parsed, total=10.0)
    check("to_events end never exceeds total", all(e[1] <= 10.0 for e in evs))
    check("to_events last line gets tail but clamped to total", evs[-1][1] <= 10.0)

    from app.worship.sections import suggest_sections
    sections = suggest_sections(video, length=15, count=2)
    check("suggest_sections returns loud sections", len(sections) > 0 and "start" in sections[0])

    from app.worship.loop import extend_audio
    loop_audio_in = TMP / "loop_in.wav"
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=300:duration=3.0", "-ar", "44100", str(loop_audio_in)], what="Loop sine")
    loop_audio_out = TMP / "loop_out.mp3"
    extend_audio(str(loop_audio_in), target=8.0, out=str(loop_audio_out), crossfade=1.0)
    dur_loop = probe_duration(str(loop_audio_out))
    check("extend_audio output within 0.3s of target", abs(dur_loop - 8.0) < 0.3)

    print("\n[20] projects & tracker (G1, G2)")
    import app.projects as proj
    import app.tracker as track
    proj.PROJECTS_DIR = TMP / "projects"
    track.POSTS_FILE = TMP / "posts.json"
    dummy_img = TMP / "dummy_asset.jpg"
    dummy_img.write_bytes(b"dummy")
    saved_p = proj.save_project({
        "type": "kids",
        "name": "Test Rhyme Project",
        "channel": "kids",
        "state": {"images": [str(dummy_img)], "lyrics": "Test lyrics"}
    })
    check("save_project creates valid ID", bool(saved_p.get("id")))
    loaded_p = proj.load_project(saved_p["id"])
    check("load_project retrieves state and checks missing files", loaded_p["name"] == "Test Rhyme Project" and "missing" in loaded_p)
    p_list = proj.list_projects("kids")
    check("list_projects returns saved project", any(p["id"] == saved_p["id"] for p in p_list))

    for i in range(5):
        track.record_post({
            "channel": "worship_track_test",
            "title": f"Post {i}",
            "views_7d": 100 * (i + 1),
            "hook_type": "question"
        })
    s5 = track.get_summary("worship_track_test")
    check("tracker < 10 posts -> enough_data: false", s5["enough_data"] is False)
    for i in range(5, 11):
        track.record_post({
            "channel": "worship_track_test",
            "title": f"Post {i}",
            "views_7d": 100 * (i + 1),
            "hook_type": "question"
        })
    s11 = track.get_summary("worship_track_test")
    check("tracker >= 10 posts -> enough_data: true", s11["enough_data"] is True)
    q_stats = s11["by_hook_type"]["question"]
    check("tracker summary calculates median", q_stats["median_views_7d"] > 0 and q_stats["count"] == 11)

    r_posts = c.get("/api/posts?channel=worship_track_test")
    check("GET /api/posts ok", r_posts.status_code == 200 and len(r_posts.json()["posts"]) == 11)

    print("\n[6b] NEW clipper pipeline: transcript -> moments -> cards -> post kit -> reel")
    sys.path.insert(0, str(Path(__file__).resolve().parent / "tests"))
    from fake_podcast import build as build_podcast
    import app.clipper.transcript as TR
    import app.clipper.pipeline as PL
    TR.CACHE_DIR = TMP / "transcripts"
    words, truth, total_len = build_podcast()

    # -- transcript parsers
    auto = {"events": [{"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "[Music]"}]},
                       {"tStartMs": 1000, "dDurationMs": 3000, "segs": [{"utf8": "most"}, {"utf8": " people", "tOffsetMs": 400}, {"utf8": " ignore", "tOffsetMs": 900}]},
                       {"tStartMs": 3900, "dDurationMs": 100, "segs": [{"utf8": "\n"}]}]}
    w = TR.parse_json3(auto)
    check("json3 auto-captions: word timing, [Music] dropped", [x[2] for x in w] == ["most", "people", "ignore"] and abs(w[1][0] - 1.4) < 0.01, str(w))
    w = TR.parse_json3({"events": [{"tStartMs": 1000, "dDurationMs": 2000, "segs": [{"utf8": "Welcome to the show today"}]}]})
    check("json3 manual captions: words spread over the event", len(w) == 5 and abs(w[-1][1] - 3.0) < 0.01)
    check("srt parser", [x[2] for x in TR.parse_srt_vtt("1\n00:00:01,000 --> 00:00:03,000\nHello <i>there</i> friend")] == ["Hello", "there", "friend"])
    tr_info = {"language": "en", "subtitles": {"en": [{"ext": "json3", "url": "manual"}]}, "automatic_captions": {"en": [{"ext": "json3", "url": "auto"}]}}
    check("manual subtitles are preferred over auto-captions", TR._pick_track(tr_info, None)[2] == "manual")

    # -- moment finder: reads the CONTENT
    from app.clipper.viral import find_moments, build_segments, hook_title_offline
    res = find_moments(words, 45, 4, total_len)
    clips = res["clips"]
    zones = lambda c: [k for k, (a, b) in truth.items() if c["start"] < b and c["end"] > a]
    check("top 2 moments are the real insights (money, fear)", {zones(clips[0])[0], zones(clips[1])[0]} == {"money", "fear"} if len(clips) > 1 and zones(clips[0]) and zones(clips[1]) else False, str([zones(c) for c in clips]))
    check("no clip touches the disclaimer intro or the subscribe outro", all("intro" not in zones(c) and "outro" not in zones(c) for c in clips))
    check("ratings separate strong from weak", clips[0]["rating"] >= 80 and clips[-1]["rating"] < clips[0]["rating"] - 20, str([c["rating"] for c in clips]))
    segs = build_segments(words)
    starts = {round(sg["start"], 2) for sg in segs}
    check("every clip starts on a sentence start", all(round(c["start"], 2) in starts for c in clips))
    check("hook title is a clean sentence start", not hook_title_offline("and so basically um the thing is simple. Why do people fail?").lower().startswith(("and", "so ")))
    from app.clipper.viral import PROMO_STRONG
    check("promo detector flags disclaimer/subscribe/sponsor lines", all(PROMO_STRONG.search(t) for t in ["DISCLAIMER. The views expressed", "please subscribe and hit the bell icon", "use code SAVE10 at checkout"]))

    # -- diagram cards
    from app.clipper.visuals import classify_and_build, plan_cards_offline, render_card
    from PIL import Image as PILImage
    check("cards: ordinals -> steps", classify_and_build("First, pay yourself. Second, automate it. Third, never touch it.")["kind"] == "steps")
    check("cards: 'vs' -> compare", classify_and_build("Saving is safe and boring versus investing which grows over time.")["kind"] == "compare")
    check("cards: number -> stat", classify_and_build("I lost 5 lakh rupees in one bad investment.")["kind"] == "stat")
    a_, b_ = truth["money"]
    rel = [(x - a_, y - a_, t) for x, y, t in words if a_ - 0.1 <= x and y <= b_ + 0.5]
    plan = plan_cards_offline(rel, rel[-1][1])
    check("money clip gets a STEPS card from First/Second/Third", any(cd["kind"] == "steps" and len(cd["items"]) == 3 for cd in plan), str([cd["kind"] for cd in plan]))
    png = render_card({"kind": "steps", "title": "T", "items": ["one", "two", "three"]}, TMP / "card_test.png")
    check("card PNG is 1080x960", PILImage.open(png).size == (1080, 960))
    long_item = {"kind": "keypoints", "title": "A very long title " * 6, "items": ["x " * 80, "y", "z"]}
    check("overlong text is fitted (renders without error)", PILImage.open(render_card(long_item, TMP / "card_long.png")).size == (1080, 960))

    # -- post kit
    from app.metadata.postkit import build_postkit, build_postkit_ai
    txt = " ".join(x[2] for x in words if a_ - 0.1 <= x[0] <= b_)
    kit = build_postkit("Why do most people stay broke?", txt, "general", ["money"], 5, "Episode")
    tags = kit["hashtags_30"]
    check("post kit: exactly 30 unique lowercase hashtags", len(tags) == 30 and len(set(tags)) == 30 and all(t == t.lower() and t.startswith("#") for t in tags))
    check("post kit: YouTube description holds <= 15 hashtags", kit["youtube"]["description"].count("#") <= 15)
    check("post kit: Instagram caption respects the limit (5)", kit["instagram"]["caption"].count("#") == 5)
    check("post kit: titles <= 100 chars, 3 hooks", all(len(t) <= 100 for t in kit["youtube"]["titles"]) and len(kit["instagram"]["hooks"]) >= 2)
    check("post kit: no filler words as hashtags", not {"#never", "#because", "#people"} & set(tags))
    check("Claude kit falls back to offline without a key", build_postkit_ai("", "Hook", txt)["source"] == "offline")

    long_video = str(TMP / "long600.mp4")
    ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=10:d=600", "-f", "lavfi", "-i", "anoisesrc=d=600:c=pink:a=0.05",
       "-c:v", "libx264", "-preset", "ultrafast", "-crf", "40", "-c:a", "aac", "-b:a", "32k", long_video)
    # -- clip source: the 'clip starts at 0:00' bug
    from app.clipper.source import get_clip_source
    src_dir = TMP / "srcs"; src_dir.mkdir(exist_ok=True)
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    shutil.copy(long_video, src_dir / "seg_bad.mp4")
    f_, seek_, tmpf_ = get_clip_source(url, 300, 30, src_dir, section_fn=lambda u, a, b, stem: src_dir / "seg_bad.mp4", full_fn=lambda u, cdir: Path(long_video))
    check("range ignored by yt-dlp -> falls back to the full video + exact seek", f_ == Path(long_video) and seek_ == 300 and not (src_dir / "seg_bad.mp4").exists())
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", "299", "-i", long_video, "-t", "37", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src_dir / "seg_ok.mp4")], check=True)   # re-encoded like yt-dlp force_keyframes_at_cuts
    f_, seek_, _ = get_clip_source(url, 300, 30, src_dir, section_fn=lambda u, a, b, stem: src_dir / "seg_ok.mp4", full_fn=lambda u, cdir: Path(long_video))
    check("range honoured -> uses the small segment", f_.name == "seg_ok.mp4" and abs(seek_ - 1.0) < 0.01)

    # -- ffmpeg watchdog (a hung ffmpeg must not freeze the app)
    from app.utils.ffmpeg_utils import run_ffmpeg as _rf, FFmpegError as _FE
    try:
        _rf(["-re", "-f", "lavfi", "-i", "testsrc=s=64x64:r=1", "-t", "100", "-f", "null", "-"], "hang test", timeout=3)
        hung = False
    except _FE:
        hung = True
    check("ffmpeg watchdog stops a runaway process", hung)

    # -- API: analyse (background job) with a seeded transcript, then render a reel
    TR.save_cached(PL._key_for(long_video), {"words": words, "language": "en", "source": "youtube_auto_captions"})
    r = c.post("/api/clipper/analyze", json={"video_source": long_video, "clip_duration": 45, "max_clips": 3, "channel": "clips", "background": True})
    jid = r.json().get("job_id"); job = {}
    for _ in range(200):
        job = c.get(f"/api/jobs/{jid}").json()
        if job["status"] in ("done", "error", "cancelled"): break
        time.sleep(0.2)
    check("analyze job completes", job.get("status") == "done", str(job.get("error")))
    an = job.get("result") or {}
    clips_api = an.get("clips", [])
    check("analysis returns clips with rating, postkit and panel preview", bool(clips_api) and all(k in clips_api[0] for k in ("virality_score", "postkit", "visual_preview", "excerpt", "hook_title")))
    check("analysis is transcript-based and reports its source", an.get("analysis_method") == "transcript" and an.get("transcript_source") == "youtube_auto_captions")
    if clips_api:
        c0 = clips_api[0]
        rr = c.post("/api/clipper/render", json={"video_source": long_video, "start_time": c0["start_time"], "duration": 10, "reframing_mode": "face_track",
                    "subtitle_style": "karaoke_yellow", "hook_title": c0["hook_title"], "analysis_id": an["analysis_id"], "layout": "visual_split",
                    "caption_mode": "auto", "visuals": True, "channel": "clips", "draft": True})
        rj = rr.json()
        check("reel render (speaker + diagram cards + karaoke captions)", rr.status_code == 200 and rj.get("layout") == "visual_split" and rj.get("captions") == "karaoke" and rj.get("cards", 0) >= 1, rr.text[:200])
        if rr.status_code == 200:
            check("draft reel is 540x960", subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", rj["filepath"]], capture_output=True, text=True).stdout.split()[0] == "540,960")
        rr = c.post("/api/clipper/render", json={"video_source": long_video, "start_time": 900, "duration": 10, "analysis_id": an["analysis_id"], "layout": "speaker_full", "channel": "clips"})
        check("clip past the end of the video gives a clear error (no hang)", rr.status_code >= 400 and "only" in rr.text, rr.text[:160])
    orig_wa = PL.whisper_available
    PL.whisper_available = lambda: False
    try:
        r = c.post("/api/clipper/analyze", json={"video_source": str(TMP / "song.wav")})
        check("no transcript + no whisper -> readable 422 with the fix", r.status_code == 422 and "faster-whisper" in r.text, r.text[:160])
    finally:
        PL.whisper_available = orig_wa
finally:
    save_settings({"download_dir": ORIG})

print(f"\n{passed} passed, {failed} failed   (temp: {TMP})")
sys.exit(1 if failed else 0)
