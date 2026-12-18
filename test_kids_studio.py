"""Tests for the Kids Rhyme Studio (AI, voice and pictures are stood in for).  Run: python test_kids_studio.py"""
import shutil, sys, tempfile, wave
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).parent))
from PIL import Image
import app.kids.studio as st
import app.kids.rhyme_maker as rm
from app.kids.analyze import analyze_reference
from app.utils.ffmpeg_utils import probe_duration, run_ffmpeg

ok_n = bad_n = 0
def check(name, ok):
    global ok_n, bad_n
    ok_n += ok; bad_n += (not ok); print(("PASS " if ok else "FAIL ") + name)

tmp = Path(tempfile.mkdtemp(prefix="reelcraft_kids_"))
st.get_download_dir = lambda *a, **k: tmp          # the test files live here, so references inside it are allowed
try:
    sr, beat = 44100, 0.6                                        # 100 bpm, ten 4-beat phrases with 0.6 s pauses
    t = lambda d: np.arange(int(sr * d)) / sr
    parts = []
    for _ in range(10):
        ph = np.sin(2 * np.pi * 440 * t(2.4)) * np.minimum(1, t(2.4) * 50) * (0.5 + 0.5 * (np.sin(2 * np.pi * t(2.4) / beat) > 0))
        parts += [ph, np.zeros(int(sr * 0.6))]
    ref = tmp / "ref.wav"
    with wave.open(str(ref), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes((np.concatenate(parts) * 19000).astype(np.int16).tobytes())
    p = analyze_reference(str(ref))
    check("analyze: tempo 100 bpm", p["bpm"] == 100)
    check("analyze: 10 phrases of 4 beats learned from the pauses", p["structure_source"] == "pauses" and p["phrase_beats"][:3] == [4, 4, 4])
    bed = tmp / "bed.wav"
    tt = np.arange(sr * 40) / sr
    with wave.open(str(bed), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes((0.4 * np.sin(2 * np.pi * 330 * tt) * 32767).astype(np.int16).tobytes())
    check("analyze: constant music bed -> standard 2-bar lines", analyze_reference(str(bed))["structure_source"] == "standard")

    tl = [{"line": f"l{i}", "scene": "s", "action": i == 4, "img": f"i{i}", "chorus": i % 6 >= 4} for i in range(18)]
    for slot in (2.4, 4.8):
        sh = st.pick_shorts(tl, slot, want=2)
        ok = bool(sh) and all(15 <= (w["b"] - w["a"]) * slot <= 30 and w["a"] % 2 == 0 and (w["b"] - w["a"]) % 2 == 0 for w in sh)
        ok = ok and all(a["b"] <= b["a"] for a, b in zip(sh, sh[1:]))
        check(f"shorts: 15-30 s, whole rhyme pairs, no overlap (slot {slot}s)", ok)

    # the pipeline end to end with stand-ins
    st.get_settings = lambda: {"gemini_api_key": "k"}
    L = lambda s, a=False: {"line": s, "scene": f"elephant {s}", "action": a}
    st.llm_json = lambda *a, **k: {"title": "Gullu Claps", "characters": "Gullu, a blue baby elephant",
        "verses": [[L("a one"), L("a two"), L("clap clap", True), L("a four")]] * 3, "chorus": [L("sing along"), L("all day long")]}
    rm.generate_kids_narrator_speech = lambda text, out, lang="en": run_ffmpeg(["-f", "lavfi", "-i", "sine=d=2", str(out)], what="t")
    def img(pr, style, asp, out, character="", seed=None):
        Image.new("RGB", (1280, 720), (80, 160, 230)).save(out); return str(out)
    st.generate_kids_scene_image = img
    st.build_postkit_ai = lambda *a, **k: {"youtube": {"titles": ["T"], "description": "D"}, "instagram": {"caption": "c", "hooks": ["H1", "H2"]}, "hashtags_30": ["#kidssongs", "#nurseryrhymes"]}
    r = st.create_project(str(ref), "", "en", 3, "16:9", 3, tmp / "out", tmp / "work")
    pod = Path(r["folder"])
    full = pod / r["full_video"]
    check("studio: one full video, 18 lines x 2.4 s", full.exists() and abs(probe_duration(str(full)) - 43.2) < 0.6)
    check("studio: 2-3 vertical reels by default, each 10-30 s", 2 <= len(r["reels"]) <= 3 and all(
        10 <= probe_duration(str(pod / x["file"])) <= 30.5 for x in r["reels"]))
    from docx import Document
    guide = Document(str(pod / r["guide"]))
    text = "\n".join(p_.text for p_ in guide.paragraphs)
    check("guide: Word doc covers the full video and every reel", "Full video" in text and all(f"Reel {i}" in text for i in range(1, len(r["reels"]) + 1)))
    check("guide: titles, taglines, hashtags, description present", all(k in text for k in ("YouTube title", "Taglines", "All hashtags", "YouTube description")))
    desk = (pod / "UPLOAD_DESK.html").read_text(encoding="utf-8")
    check("desk: made-for-kids reminder, no per-clip text clutter", "made for kids" in desk.lower() and not list(pod.glob("youtube_*.txt")))
    check("folder is simple: videos + guide + desk + lyrics", {x.name for x in pod.iterdir() if x.is_file()} >= {r["full_video"], r["guide"], "UPLOAD_DESK.html", "lyrics.txt", "project.json"})
    check("project.json: every step recorded", st.load_project(str(pod))["done"] == ["learn", "write", "song", "draw", "full", "reels", "guide"])
    again = st.recut_reels(str(pod), 2)
    check("agent: re-cut to 2 reels and refresh the guide", len(again["reels"]) == 2 and len(list(pod.glob("* - Reel *.mp4"))) == 2)
    check("agent: projects listed", [x["id"] for x in st.list_projects(tmp / "out")] == [pod.name])
    from app.agent_tools import list_tools
    check("agent: tool registry has create / list / get / recut", {t["name"] for t in list_tools()} >= {"kids_create_project", "kids_list_projects", "kids_get_project", "kids_recut_reels"})
    five = st.pick_shorts([{"line": "x", "action": False, "chorus": i % 6 >= 4} for i in range(18)], 2.4, want=3)
    check("reels: always finds 3 even in a short song", len(five) == 3)
    # singing server: sends the structured lyrics, falls back safely
    sent = {}
    class Resp:
        content = b"RIFF" + b"0" * 20000
        def raise_for_status(self): pass
    st.requests.post = lambda url, **k: (sent.update(url=url, **k), Resp())[1]
    plan = {"x": 1}; song = st.sing_remote("https://x.example", plan, [{"line": "a", "chorus": False}, {"line": "b", "chorus": True}], p, "hi", tmp / "s.wav", 30)
    check("singing: posts tagged lyrics, language and bpm", song and sent["json"]["lyrics"] == "[verse]\na\n[chorus]\nb" and sent["json"]["language"] == "hi" and sent["json"]["bpm"] == 100)
    st.requests.post = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
    check("singing: server down -> None (chant is used)", st.sing_remote("https://x.example", plan, [{"line": "a", "chorus": False}], p, "en", tmp / "s2.wav", 30) is None)

    # ---- hardening: names, references, resume, logo, agent tools
    from app.utils.names import safe_name
    check("names: trailing dot/space, reserved and illegal characters", safe_name("Baa Baa.  ") == "Baa Baa" and safe_name("CON") == "CON_" and safe_name('a:b?c') == "abc" and safe_name("...") == "Untitled")
    for bad in ("/etc/passwd", str(tmp / "nope.mp3")):
        try:
            st._check_reference(bad); ok = False
        except ValueError:
            ok = True
        check(f"reference: rejects {Path(bad).name}", ok)
    st._check_reference(str(ref)); check("reference: file inside the user folders is accepted", True)
    st.probe_video_metadata = lambda u: {"duration": 10800, "title": "3 hours of rhymes"}
    try:
        st.create_project("https://youtu.be/x", "", "en", 2, "16:9", 2, tmp / "o2", tmp / "w2"); ok = False
    except ValueError as e:
        ok = "10 minutes" in str(e)
    check("reference: a 3-hour compilation is refused before downloading", ok)
    calls = {"img": 0, "tts": 0}
    real_img = st.generate_kids_scene_image
    def flaky(pr, style, asp, out, character="", seed=None):
        calls["img"] += 1
        if calls["img"] == 3:
            raise RuntimeError("rate limited")
        return real_img(pr, style, asp, out, character=character, seed=seed)
    real_tts = rm.generate_kids_narrator_speech
    def counting_tts(text, out, lang="en"):
        calls["tts"] += 1
        return real_tts(text, out, lang)
    st.generate_kids_scene_image, rm.generate_kids_narrator_speech = flaky, counting_tts
    try:
        st.create_project(str(ref), "", "en", 2, "16:9", 2, tmp / "o3", tmp / "w3"); ok = False
    except RuntimeError:
        ok = True
    pod2 = next((tmp / "o3").iterdir())
    m2 = st.load_project(str(pod2))
    check("resume: failure is recorded with the step that failed", ok and m2["status"] == "failed" and m2["failed_step"] == "draw" and "song" in m2["done"])
    check("resume: listed as stopped", [x["status"] for x in st.list_projects(tmp / "o3")] == ["failed"])
    tts_before, img_before = calls["tts"], calls["img"]
    st.generate_kids_scene_image = real_img
    done = st.resume_project(str(pod2))
    check("resume: finishes without repeating the song or finished pictures", done["status"] == "done" and calls["tts"] == tts_before and (pod2 / done["guide"]).exists() and len(done["reels"]) >= 2)
    import app.utils.branding as br
    Image.new("RGBA", (200, 200), (255, 0, 0, 255)).save(tmp / "logo.png")
    br.get_settings = lambda: {"logo_path": str(tmp / "logo.png"), "logo_opacity": 100, "logo_position": "top_right", "logo_scale": 20}
    clip = tmp / "plain.mp4"
    run_ffmpeg(["-f", "lavfi", "-i", "color=c=black:s=640x360:d=1", "-pix_fmt", "yuv420p", str(clip)], what="t")
    applied = br.add_logo(clip)
    run_ffmpeg(["-i", str(clip), "-frames:v", "1", "-vf", "crop=4:4:580:30,format=rgb24", "-f", "rawvideo", str(tmp / "px.raw")], what="px")
    r_, g_, b_ = (tmp / "px.raw").read_bytes()[:3]
    check("logo: burned into the top-right corner of a kids video", applied and r_ > 150 and g_ < 80)
    br.get_settings = lambda: {}
    check("logo: no logo set -> video untouched", br.add_logo(clip) is False)
    from app.agent_tools import list_tools
    names = {t["name"] for t in list_tools()}
    check("agent: job, resume and clipper tools registered", names >= {"job_status", "job_cancel", "kids_resume_project", "clipper_analyze", "clipper_download_all"})
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{ok_n} passed, {bad_n} failed")
sys.exit(1 if bad_n else 0)
