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
    _orig_which = hf.shutil.which
    hf.shutil.which = lambda *a: None
    try:
        check("hyperframes: returns None cleanly when Node/CLI is not installed", hf.render_motion_card({"kind": "stat", "title": "3x"}, tmp / "hf.mp4", 3.0) is None)
    finally:
        hf.shutil.which = _orig_which

    # Probe->Edit->Verify, caption-synced pause removal, and quick_edit_video
    from app.clipper.pacing import find_keep_segments, remap_words, compact_clip_pauses, quick_edit_video
    from app.utils.ffmpeg_utils import verify_media, FFmpegError
    keeps = find_keep_segments([(0.2, 1.5, "hello"), (4.0, 5.5, "world")], 6.0, min_gap=0.75)
    remapped = remap_words([(0.2, 1.5, "hello"), (4.0, 5.5, "world")], keeps)
    check("pacing: pause > 0.75s removed and word timestamps remapped in sync", len(keeps) == 2 and remapped[1][0] < 2.0)
    src_p = tmp / "pauses.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=6",
                    "-f", "lavfi", "-i", "sine=frequency=440:d=6", "-filter_complex",
                    "[1:a]volume=enable='between(t,1.8,3.8)':volume=0[a]", "-map", "0:v", "-map", "[a]",
                    "-shortest", "-pix_fmt", "yuv420p", str(src_p)], check=True)
    _, _, new_d, rw, n_g = compact_clip_pauses(str(src_p), 0.0, 6.0, [(0.2, 1.5, "first"), (4.0, 5.5, "second")], tmp / "paced.mp4")
    check("pacing: compact_clip_pauses shortens video and verifies output", n_g == 1 and new_d < 4.5 and len(rw) == 2)
    qe = quick_edit_video(str(src_p), tmp / "qe.mp4", start=0.0, duration=6.0, remove_pauses=True, vertical_9x16=True)
    check("quick_edit: trims pauses, crops 9:16, normalizes, and passes verify_media", qe["width"] == 1080 and qe["height"] == 1920 and qe["pauses_removed"] >= 1)
    try:
        verify_media(tmp / "missing.mp4"); v_err = False
    except FFmpegError:
        v_err = True
    check("verify_media: rejects missing output file", v_err)
    from app.clipper.reel import render_reel
    split_out = tmp / "split_card.mp4"
    render_reel(str(src_p), 0.0, 4.0, [(0.2, 1.5, "first"), (1.5, 3.0, "second")],
                hook_title="Split", layout="visual_split",
                cards=[{"kind": "quote", "start": 0.3, "end": 3.8, "quote": "first second", "highlight": "first"}],
                out_path=split_out, face_track=False)
    check("reel: visual_split with quote card renders without NameError", split_out.exists() and split_out.stat().st_size > 1000)

    from app.agent_tools import list_tools
    tool_names = {t["name"] for t in list_tools()}
    check("agent: video_quick_edit, transcript_search, transcript_export registered",
          {"video_quick_edit", "transcript_search", "transcript_export"}.issubset(tool_names))

    # Transcription-skill features: search, vocab/corrections, validation, export, quiet-point chunking
    from app.clipper.transcript_tools import (
        apply_corrections, build_initial_prompt, export_transcript, find_in_transcript, split_audio_at_pauses, validate_words
    )
    sample_w = [(0.1, 0.5, "Raj"), (0.5, 0.9, "Shamani,"), (0.9, 1.4, "welcomes"), (1.4, 2.0, "Gaurav"), (2.0, 2.5, "Gill.")]
    hits_norm = find_in_transcript(sample_w, "raj shamani")
    hits_fuzz = find_in_transcript(sample_w, "gorav gil", fuzzy=0.7)
    check("transcript_search: exact/normalized & fuzzy phrase search",
          len(hits_norm) == 1 and hits_norm[0]["start"] == 0.1 and hits_norm[0]["end"] == 0.9 and len(hits_fuzz) == 1)
    pr = build_initial_prompt(title="How Raj Shamani built Figuring Out", uploader="Raj Shamani")
    corr_w, n_corr = apply_corrections(sample_w, [{"from": "Gaurav", "to": "Gaurav"}])
    corr_w2, n_corr2 = apply_corrections(sample_w, [{"from": "Gill", "to": "Gil"}])
    check("transcript_vocab: initial_prompt & post-ASR corrections",
          "Raj" in pr and "Figuring" in pr and n_corr == 0 and n_corr2 == 1 and corr_w2[4][2] == "Gil.")
    vw = validate_words([(-0.5, -0.1, "bad"), (1.0, 0.8, "flip"), (1.5, 2.2, "ok")], duration=2.0)
    check("transcript_validate: clamps negative/inverted/out-of-bounds timestamps",
          len(vw) == 3 and vw[0][0] == 0.0 and vw[1][1] > vw[1][0] and vw[2][1] == 2.0)
    srt_txt = export_transcript(sample_w, "srt")
    vtt_txt = export_transcript(sample_w, "vtt")
    check("transcript_export: produces valid SRT and WebVTT",
          "00:00:00,100 -->" in srt_txt and vtt_txt.startswith("WEBVTT") and "00:00:00.100 -->" in vtt_txt)
    wav_p = tmp / "long_silence.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:d=5",
                    "-af", "volume=enable='between(t,2.0,3.0)':volume=0", "-ac", "1", "-ar", "16000", str(wav_p)], check=True)
    c_bounds = split_audio_at_pauses(wav_p, chunk_seconds=2.5, search_seconds=1.0, window_seconds=0.2)
    check("transcript_chunking: splits at quiet gap near target boundary",
          len(c_bounds) >= 2 and 1.8 <= c_bounds[0][1] <= 3.2 and c_bounds[1][0] == c_bounds[0][1])
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
