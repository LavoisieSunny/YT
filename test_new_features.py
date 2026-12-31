"""Tests for the reframer, upload desk, AI-answer parsing, judge, card planner and post kit.  Run: python test_new_features.py"""
import re, shutil, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from app.clipper import viral, visuals
from app.clipper.reframe import plan_reframe
from app.clipper.uploadpack import write_pack
from app.metadata.postkit import build_postkit

passed = failed = 0
def check(name, ok):
    global passed, failed
    passed += ok; failed += (not ok)
    print(("PASS " if ok else "FAIL ") + name)

tmp = Path(tempfile.mkdtemp(prefix="reelcraft_new_"))
try:
    # reframer: a clip with no face must be shown whole, never cropped to nothing
    black = tmp / "black.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=30:d=6", str(black)], check=True)
    notes = []
    segs = plan_reframe(black, 0, 6, 1280, 720, 810, notes)
    check("reframe: face-less video -> one 'fit' shot", bool(segs) and [s["mode"] for s in segs] == ["fit"])
    # AI answers that are not numbers must never crash selection
    check("_num: '8/10' -> 8", viral._num("8/10") == 8.0)
    check("_num: 'curiosity' -> default", viral._num("curiosity", 5.0) == 5.0)
    words = [(i * .5, i * .5 + .4, "word." if i % 10 == 9 else "word") for i in range(600)]
    def fake(key, prompt, *a):
        if "shortlisted" in prompt:
            return {"ranked": [{"id": "0", "score": "82/100", "title": "ok", "reason": "r"}, {"id": 1, "score": 30}]}
        return {"clips": [{"start_id": 0, "end_id": 3, "hook": "8/10", "payoff": 9, "emotion": "curiosity", "standalone": 9}, {"start_id": "x"}]}
    viral.llm_json = fake
    r = viral.find_moments(words, 45, 5, 300, api_key="k")
    check("judge: weak clip (30) dropped, strong kept", r["engine"] in ("gemini", "claude") and [c["rating"] for c in r["clips"]] == [82])
    check("never longer than the maximum", all(c["duration"] <= 45 for c in r["clips"]))
    # card planner: invented numbers and fake quotes are rejected
    visuals.get_settings = lambda: {}
    viral.llm_json = lambda *a, **k: {"cards": [{"start": 0, "kind": "stat", "title": "100%"},
        {"start": 3, "kind": "quote", "title": "completely made up sentence here now", "hl": "made"},
        {"start": 6, "kind": "flow", "title": "Chain", "items": ["a", "b", "c"]}]}
    kinds = [c["kind"] for c in visuals.plan_cards([(i * .5, i * .5 + .4, "ready") for i in range(30)], 15, "k")]
    check("cards: invented stat and unspoken quote rejected, flow kept", kinds == ["flow"])
    check("cards: no AI key -> full screen (no cards)", visuals.plan_cards([(0, 1, "x")] * 5, 10, "") == [])
    # post kit: 5 focused hashtags in the YouTube description, not 15
    kit = build_postkit("Red flags on a first date", "first date red flags relationship advice psychology " * 12, "general", [], 5, "Podcast")
    desc_tags = re.findall(r"#\w+", kit["youtube"]["description"].split("\n\n")[-1])
    check("postkit: 5 hashtags in description, #shorts first", len(desc_tags) == 5 and desc_tags[0].lower() == "#shorts")
    # upload desk: clip folders, copy files, html-escaped
    out = tmp / "Pod"; (out / "01_a").mkdir(parents=True); (out / "01_a" / "a.mp4").write_bytes(b"x")
    desk = write_pack(out, [(1, "01_a/a.mp4", {"hook_title": "Red <b>flags</b>", "postkit": kit})], "Show <x>", "https://youtu.be/x", "Host")
    page = desk.read_text(encoding="utf-8")
    check("desk: written with copy buttons", desk.name == "UPLOAD_DESK.html" and "Copy" in page)
    check("desk: titles are HTML-escaped", "<b>flags</b>" not in page and "&lt;b&gt;" in page)
    check("desk: per-clip text files", (out / "01_a" / "youtube_description.txt").exists())

    # hyperframes optional motion-graphics bridge
    from app.clipper import hyperframes as hf
    q_html = hf.card_to_html({"kind": "quote", "title": "Fear is unexamined preparation", "hl": "Fear"}, 4.0)
    f_html = hf.card_to_html({"kind": "flow", "title": "Loop", "items": ["Fear", "Prep", "Calm"]}, 4.0)
    check("hyperframes: generates animated HTML for quote and flow cards", "hyperframes:duration" in q_html and "w hl" in q_html and "flow-box" in f_html)
    hf.shutil.which = lambda *a: None
    check("hyperframes: returns None cleanly when Node/CLI is not installed", hf.render_motion_card({"kind": "stat", "title": "3x"}, tmp / "hf.mp4", 3.0) is None)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
