"""End-to-end test suite exercising every tab, option, endpoint, and agent tool in ReelCraft Studio."""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from fastapi.testclient import TestClient
import app.main as m
from app.clipper.transcript import save_cached, source_key
from app.utils.ffmpeg_utils import verify_media

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f" ({detail})" if detail else ""))


def _make_media(tmp: Path):
    wav = tmp / "tone.wav"
    mp4 = tmp / "clip.mp4"
    img = tmp / "frame.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:d=4", "-ac", "2", "-ar", "44100", str(wav)],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=5",
            "-f", "lavfi", "-i", "sine=frequency=330:d=5",
            "-filter_complex", "[1:a]volume=enable='between(t,1.5,3.2)':volume=0[a]",
            "-map", "0:v", "-map", "[a]", "-shortest", "-pix_fmt", "yuv420p", str(mp4),
        ],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=navy:s=640x360:d=1", "-frames:v", "1", str(img)],
        check=True,
    )
    return wav, mp4, img


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="rc_e2e_"))
    orig_dl = m.get_download_dir
    try:
        dl_root = tmp / "downloads"
        dl_root.mkdir(parents=True, exist_ok=True)
        m.get_download_dir = lambda ch="": (dl_root / ch if ch else dl_root)
        wav, mp4, img = _make_media(tmp)
        client = TestClient(m.app, base_url="http://127.0.0.1:8000")

        print("\n[1] UI Shell & Static Assets")
        r = client.get("/")
        check("GET / returns HTML", r.status_code == 200 and "REELCRAFT" in r.text)
        assets = re.findall(r'(?:src|href)="(/static/[^"?]+)', r.text)
        check("index.html references static assets", len(assets) >= 3)
        missing_assets = [a for a in assets if client.get(a).status_code != 200]
        check("all referenced static JS/CSS assets return 200", not missing_assets, str(missing_assets))

        print("\n[2] System, Storage, Diagnostics & Settings")
        check("GET /api/ping", client.get("/api/ping").status_code == 200)
        check("GET /api/health", client.get("/api/health").json().get("status") == "ok")
        check("GET /api/system/storage", "temp_mb" in client.get("/api/system/storage").json())
        check("POST /api/system/clean-temp", client.post("/api/system/clean-temp").status_code == 200)
        check("GET /api/system/log-tail", "lines" in client.get("/api/system/log-tail").json())
        ytd = client.get("/api/system/ytdlp")
        check("GET /api/system/ytdlp", ytd.status_code == 200 and "source" in ytd.json(), ytd.text[:120])
        check("GET /api/history", isinstance(client.get("/api/history").json(), list))
        sr = client.post("/api/settings", json={"tighten_pauses": True, "ig_hashtag_limit": 5})
        check("POST /api/settings accepts tighten_pauses", sr.status_code == 200 and sr.json().get("settings", {}).get("tighten_pauses") is True)
        client.post("/api/settings", json={"tighten_pauses": False})

        print("\n[3] Channels & Probe")
        ch = client.get("/api/channels").json()
        check("GET /api/channels", isinstance(ch, list) and len(ch) >= 3)
        pr_bad = client.post("/api/probe", json={"url": "not-a-valid-url-12345"})
        check("POST /api/probe handles invalid URL cleanly", pr_bad.status_code in (400, 422, 500) or "error" in pr_bad.text.lower())

        print("\n[4] Worship Audio Studio (all 4 mastering presets, harmony, vocal profiles, lyrics, loop)")
        presets = client.get("/api/audio/worship-presets").json()
        preset_ids = list(presets.keys()) if isinstance(presets, dict) else [p["id"] for p in presets]
        check("worship presets available", len(preset_ids) >= 4, str(preset_ids))
        for pid in preset_ids:
            mr = client.post("/api/audio/master-worship", json={
                "audio_path": str(wav), "preset": pid, "add_harmony": (pid == preset_ids[0]),
                "key_shift": 1 if pid == preset_ids[0] else 0, "background": False,
            })
            check(f"master-worship preset={pid}", mr.status_code == 200 and Path(mr.json().get("path", "")).exists(), mr.text[:120])

        profs = client.get("/api/ai/profiles").json()
        prof_ids = list(profs.keys()) if isinstance(profs, dict) else [p["id"] for p in profs]
        check("AI vocal profiles available", len(prof_ids) >= 2, str(prof_ids))
        for vpid in prof_ids[:4]:
            tr = client.post("/api/ai/transform", json={"audio_path": str(wav), "profile_id": vpid, "background": False})
            out_p = tr.json().get("filepath") or tr.json().get("path") or ""
            check(f"ai/transform profile={vpid}", tr.status_code == 200 and Path(out_p).exists(), tr.text[:120])

        check("GET /api/worship/verses", client.get("/api/worship/verses").status_code == 200)
        check("GET /api/audio/suggest-sections", client.get("/api/audio/suggest-sections", params={"path": str(wav)}).status_code == 200)
        lv = client.post("/api/worship/lyric-video", json={
            "audio_path": str(wav), "image_paths": [str(img)],
            "lyrics_timed": [{"time": 0.0, "text": "Grace and peace"}, {"time": 2.0, "text": "Forevermore"}],
            "title": "Test Worship", "background": False,
        })
        lv_p = lv.json().get("filepath") or lv.json().get("path") or ""
        check("POST /api/worship/lyric-video", lv.status_code == 200 and Path(lv_p).exists(), lv.text[:120])
        ll = client.post("/api/worship/long-loop", json={
            "audio_path": str(wav), "minutes": 0.1, "background": False,
        })
        ll_p = ll.json().get("filepath") or ll.json().get("path") or ""
        check("POST /api/worship/long-loop", ll.status_code == 200 and Path(ll_p).exists(), ll.text[:120])

        print("\n[5] AI Video Studio & Pro Editor")
        gs = client.post("/api/video/generate-scene", json={"prompt": "Peaceful sunrise over calm mountains", "style": "cinematic"})
        check("POST /api/video/generate-scene (200 or offline Pollinations)", gs.status_code == 200 or "Pollinations" in gs.text, gs.text[:120])
        vc = client.post("/api/video/create", json={
            "audio_path": str(wav), "image_paths": [str(img)], "title": "E2E Video", "aspect_ratio": "16:9", "background": False,
        })
        vc_p = vc.json().get("filepath") or vc.json().get("path") or ""
        check("POST /api/video/create", vc.status_code == 200 and Path(vc_p).exists(), vc.text[:120])
        p2v = client.post("/api/video/prompt-to-video", json={"prompt": "Calm ocean waves at dawn", "duration": 4, "aspect_ratio": "9:16", "background": False})
        check("POST /api/video/prompt-to-video (200 or offline Pollinations)", p2v.status_code == 200 or "Pollinations" in p2v.text, p2v.text[:120])
        check("GET /api/assets/library", client.get("/api/assets/library").status_code == 200)
        pe = client.post("/api/video/pro-edit", json={
            "video_path": str(mp4), "title": "Pro Edit Test", "add_sfx": False, "background": False,
        })
        pe_p = pe.json().get("filepath") or pe.json().get("path") or ""
        check("POST /api/video/pro-edit", pe.status_code == 200 and Path(pe_p).exists(), pe.text[:120])

        print("\n[6] Kids Rhyme Studio")
        ks = client.get("/api/kids/styles").json()
        check("GET /api/kids/styles", len(ks) >= 1)
        kgs = client.post("/api/kids/generate-scene", json={"prompt": "Happy little star in the night sky", "style_id": "pixar_3d"})
        check("POST /api/kids/generate-scene (200 or offline Pollinations)", kgs.status_code == 200 or "Pollinations" in kgs.text, kgs.text[:120])
        kvo = client.post("/api/kids/generate-voiceover", json={"lyrics": "Twinkle twinkle little star", "lang": "en"})
        kvo_p = kvo.json().get("filepath") or kvo.json().get("path") or ""
        check("POST /api/kids/generate-voiceover (offline SAPI or edge-tts)", kvo.status_code == 200 and Path(kvo_p).exists(), kvo.text[:120])
        kcv = client.post("/api/kids/create-video", json={
            "audio_path": str(wav), "image_paths": [str(img)], "title": "Kids Test", "lyrics": "Twinkle star", "background": False,
        })
        kcv_p = kcv.json().get("filepath") or kcv.json().get("path") or ""
        check("POST /api/kids/create-video", kcv.status_code == 200 and Path(kcv_p).exists(), kcv.text[:120])
        rep = client.post("/api/video/repeat", json={"filepath": str(mp4), "target_minutes": 0.2, "background": False})
        rep_p = rep.json().get("filepath") or rep.json().get("path") or ""
        check("POST /api/video/repeat", rep.status_code == 200 and Path(rep_p).exists(), rep.text[:120])

        print("\n[7] AI Shorts Clipper (all caption styles + tighten_pauses)")
        caps = client.get("/api/clipper/capabilities").json()
        check("GET /api/clipper/capabilities", "ffmpeg" in caps or "whisper" in caps)
        check("GET /api/clipper/folders", "folders" in client.get("/api/clipper/folders").json())
        for cstyle in ("karaoke_yellow", "bold_white", "cyan_pop", "box_dark"):
            rr = client.post("/api/clipper/render", json={
                "video_source": str(mp4), "start_time": 0.0, "duration": 5.0,
                "hook_title": f"Style {cstyle}", "layout": "speaker_full",
                "caption_style": cstyle, "caption_mode": "custom",
                "custom_text": "Hello world this is an end to end test",
                "draft": True, "background": False,
            })
            out_file = rr.json().get("filepath") or rr.json().get("path") or ""
            check(f"clipper/render caption_style={cstyle}", rr.status_code == 200 and Path(out_file).exists(), rr.text[:120])

        # Verify tighten_pauses end-to-end via render_reel directly on our paused mp4
        from app.clipper.reel import render_reel
        paced_out = tmp / "reel_tightened.mp4"
        notes_list = []
        paced_res = render_reel(
            str(mp4), 0.0, 5.0,
            [(0.1, 0.7, "First"), (0.7, 1.3, "part"), (3.4, 4.1, "second"), (4.1, 4.8, "part")],
            hook_title="Tighten", layout="speaker_full", draft=False,
            out_path=paced_out, notes=notes_list, tighten_pauses=True,
        )
        v_paced = verify_media(paced_out, expected_width=1080, expected_height=1920, require_audio=True)
        check("clipper render_reel tighten_pauses=True shortens & verifies",
              v_paced["duration"] < 4.5 and any("Removed" in n for n in notes_list),
              f"dur={v_paced['duration']} notes={notes_list}")

        print("\n[8] Agent Tools (/api/agent/tools & /api/agent/call)")
        tools_list = client.get("/api/agent/tools").json().get("tools", [])
        tnames = {t["name"] for t in tools_list}
        check("GET /api/agent/tools lists all tools", {"video_quick_edit", "transcript_search", "transcript_export", "kids_list_projects"}.issubset(tnames))

        qe_out = dl_root / "agent_qe.mp4"
        qe_call = client.post("/api/agent/call", json={
            "name": "video_quick_edit",
            "args": {"video_path": str(mp4), "out_path": str(qe_out), "remove_pauses": True, "vertical_9x16": True},
        })
        # Note: tmp is outside dl_root/home if Temp is in AppData? AppData IS inside Path.home() on Windows!
        check("agent video_quick_edit succeeds & verifies", qe_call.status_code == 200 and qe_call.json().get("width") == 1080, qe_call.text[:160])

        tkey = source_key(str(mp4), mp4.stat().st_size, mp4.stat().st_mtime)
        save_cached(tkey, {"words": [(0.1, 0.6, "Welcome"), (0.6, 1.2, "to"), (1.2, 1.8, "ReelCraft")], "language": "en", "source": "test"})
        ts_call = client.post("/api/agent/call", json={"name": "transcript_search", "args": {"transcript_key": tkey, "query": "to reelcraft"}})
        check("agent transcript_search returns timed hit", ts_call.status_code == 200 and ts_call.json().get("count") == 1, ts_call.text[:160])
        te_call = client.post("/api/agent/call", json={"name": "transcript_export", "args": {"transcript_key": tkey, "format": "srt"}})
        check("agent transcript_export returns SRT", te_call.status_code == 200 and "00:00:00,100 -->" in te_call.json().get("text", ""), te_call.text[:160])

        print("\n[9] Projects, Tracker, Thumbnail, Export, Trend Autocomplete")
        proj = client.post("/api/projects", json={"name": "E2E Proj", "channel": "clips", "stage": "draft"}).json()
        pid = proj["project"]["id"]
        check("projects CRUD", client.get(f"/api/projects/{pid}").status_code == 200 and client.delete(f"/api/projects/{pid}").status_code == 200)
        post = client.post("/api/posts", json={"title": "E2E Post", "channel": "clips", "views": 1200}).json()
        post_id = post.get("post", post).get("id")
        check("posts CRUD + summary", bool(post_id) and client.put(f"/api/posts/{post_id}", json={"views": 1500}).status_code == 200 and client.get("/api/posts/summary").status_code == 200 and client.delete(f"/api/posts/{post_id}").status_code == 200)
        th = client.post("/api/thumbnail", json={"video_path": str(mp4), "title": "E2E Thumb", "aspect_ratio": "16:9"})
        th_p = th.json().get("filepath") or th.json().get("path") or ""
        check("POST /api/thumbnail", th.status_code == 200 and Path(th_p).exists(), th.text[:120])
        ex = client.post("/api/export/pack", json={"video_path": str(mp4), "title": "E2E Pack", "description": "E2E test pack", "channel": "clips"})
        ex_f = ex.json().get("folder") or ex.json().get("pack_dir") or ""
        check("POST /api/export/pack", ex.status_code == 200 and Path(ex_f).exists(), ex.text[:120])

        print("\n[10] Live HTTP Server (uvicorn) Smoke Test")
        import uvicorn
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = uvicorn.Server(uvicorn.Config(m.app, host="127.0.0.1", port=port, log_level="warning"))
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        try:
            import urllib.request
            ok_live = False
            for _ in range(30):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:
                        if resp.status == 200:
                            ok_live = True
                            break
                except Exception:
                    time.sleep(0.2)
            check("live uvicorn server responds on /api/health", ok_live)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as resp:
                check("live uvicorn server serves / HTML", resp.status == 200)
        finally:
            srv.should_exit = True
            t.join(timeout=5)
    finally:
        m.get_download_dir = orig_dl
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\nE2E SUMMARY: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
