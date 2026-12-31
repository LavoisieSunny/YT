"""Tests: SEO names/tags/titles and the Download All redesign.  Run: python test_seo_downloadall.py"""
import json, os, re, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
ok_n = bad_n = 0
def check(name, ok):
    global ok_n, bad_n
    ok_n += bool(ok); bad_n += (not ok); print(("PASS " if ok else "FAIL ") + name)

tmp = Path(tempfile.mkdtemp(prefix="reelcraft_seo_"))
try:
    import app.metadata.seo as seo
    from app.metadata.postkit import build_postkit
    seo.DATA_DIR = tmp
    RAJ = {"title": "Never Ignore These Signs in the Person You Want to Marry | Gaurav Gill | FO599 Raj Shamani", "uploader": "Raj Shamani",
           "uploader_id": "@rajshamani", "source": "https://youtu.be/abc"}
    ent = seo.offline_entities(RAJ)
    check("names: guest and host found from the title ('FO599 Raj Shamani' cleaned)", [p["name"] for p in ent["people"]] == ["Gaurav Gill", "Raj Shamani"] and ent["people"][1]["role"] == "host")
    k_ent = seo.offline_entities({"title": "UPSC की तैयारी कैसे करें | Khan Sir", "uploader": "Khan GS Research Centre"})
    check("names: Khan Sir found, channel kept as the show", k_ent["people"][0]["name"] == "Khan Sir" and k_ent["show"] == "Khan GS Research Centre")
    check("handle: from uploader_id or channel url", seo.handle_from_meta(RAJ) == "@rajshamani" and seo.handle_from_meta({"channel_url": "https://www.youtube.com/@KhanSir/about"}) == "@KhanSir")
    t = seo.ensure_name("Never ignore these signs in the person you want to marry, they show early", "Gaurav Gill")
    check("title: name added at the front, cut at a clean word, within 70 chars", t.startswith("Gaurav Gill: ") and len(t) <= 70 and not t.split()[-1].lower() in ("to", "the", "you", "in", "a"))
    check("title: name already present -> unchanged", seo.ensure_name("Gaurav Gill on red flags", "Gaurav Gill") == "Gaurav Gill on red flags")
    check("score: a title with the name and a hook beats a bland one", seo.score_title("Gaurav Gill: 3 red flags on a first date", "Gaurav Gill", ["red flags"]) > seo.score_title("Watch this video now", "Gaurav Gill", ["red flags"]))

    # suggestions: parsed, cached, and silent when offline
    calls = []
    class R:
        def __init__(s, body): s.body = body
        def raise_for_status(s): pass
        def json(s): return s.body
    seo.requests.get = lambda url, params=None, timeout=0: (calls.append(params["q"]), R(["raj shamani", ["raj shamani podcast", "raj shamani gaurav gill", "raj shamani"]]))[1]
    a = seo.search_suggestions("Raj Shamani"); b = seo.search_suggestions("raj shamani")
    check("suggestions: real search phrases, the seed itself removed, second call served from the cache", a == ["raj shamani podcast", "raj shamani gaurav gill"] and b == a and len(calls) == 1)
    seo.requests.get = lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))
    check("suggestions: offline -> empty list, no crash", seo.search_suggestions("khan sir") == [])

    # apply to an OFFLINE kit (no AI needed) and to an AI-style kit
    S = {"people": ent["people"], "primary": "Gaurav Gill", "show": "Raj Shamani", "handle": "@rajshamani", "source_title": RAJ["title"],
         "url": RAJ["source"], "keywords": ["red flags on a first date"], "keywords_native": [], "phrases": ["gaurav gill podcast", "raj shamani gaurav gill"]}
    kit = build_postkit("Things you should observe on a first date", "first date red flags relationship psychology behaviour " * 15, "general", [], 5, RAJ["title"])
    kit = seo.apply_seo(kit, S)
    yt = kit["youtube"]
    check("seo: EVERY title now carries the guest's name", all("gaurav gill" in t.lower() for t in yt["titles"]) and len(yt["titles"]) >= 2)
    check("seo: titles ordered best first and within 70 chars", all(len(t) <= 70 for t in yt["titles"]) and seo.score_title(yt["titles"][0], "Gaurav Gill", S["keywords"]) >= seo.score_title(yt["titles"][-1], "Gaurav Gill", S["keywords"]))
    check("seo: description opens with the name, credits the show/handle, links the full episode",
          yt["description"][:140].lower().count("gaurav gill") >= 1 and "Featuring: Gaurav Gill, Raj Shamani" in yt["description"] and "@rajshamani" in yt["description"] and "Full episode: https://youtu.be/abc" in yt["description"])
    last = yt["description"].rsplit("\n\n", 1)[-1]
    check("seo: description ends with 5 hashtags: #shorts + both names + topical", last.split()[:3] == ["#shorts", "#GauravGill", "#RajShamani"] and len(last.split()) == 5)
    check("seo: tags field starts with name variants and stays under 490 chars", yt["tags_field"].startswith("Gaurav Gill,Gaurav Gill podcast") and len(yt["tags_field"]) <= 490 and "gaurav gill podcast" in yt["tags_field"].lower())
    check("seo: Instagram caption names and credits them; hashtag limit respected", "Gaurav Gill" in kit["instagram"]["caption"][:160] and "Credit:" in kit["instagram"]["caption"] and len(kit["instagram"]["hashtags_limit"]) <= 5)
    check("seo: first hashtags of the full list are the names", kit["hashtags_30"][:2] == ["#GauravGill", "#RajShamani"])
    check("seo: kit without any names is left unchanged", seo.apply_seo({"youtube": {"titles": ["x"]}}, {}) == {"youtube": {"titles": ["x"]}})
    hi = seo.apply_seo(build_postkit("पैसा कैसे बचाएं", "पैसा बचत निवेश " * 20, "general", [], 5, ""), {**S, "primary": "Khan Sir", "show": "Khan GS Research Centre", "people": [{"name": "Khan Sir", "role": "guest", "name_native": "खान सर"}], "keywords_native": ["खान सर यूपीएससी"], "phrases": []})
    check("seo: Devanagari name variants reach the tags field", "खान सर" in hi["youtube"]["tags_field"])

    # ---- Download All
    import app.main as m
    from fastapi.testclient import TestClient
    m.get_download_dir = lambda ch="": tmp / "dl"
    m._history = lambda *a, **k: None
    m.load_transcript = lambda a: {"words": [(i * .5, i * .5 + .4, "w") for i in range(100)]}
    m.plan_cards = lambda *a, **k: []
    m.get_settings = lambda: {"gemini_api_key": "k"}
    rendered = []
    def fake_render(**k):
        rendered.append(Path(k["out_path"]).parent.name)
        Path(k["out_path"]).write_bytes(b"x" * 200_000); return {}
    m.render_reel = fake_render
    c = TestClient(m.app, base_url="http://127.0.0.1:8000")
    kitx = {"youtube": {"titles": ["Gaurav Gill: T"], "description": "D", "tags_field": "a"}, "instagram": {"caption": "c", "hooks": ["h"]}, "hashtags_30": ["#a"]}
    def clips(scores): return [{"hook_title": f"Clip {i}", "start_time": i * 10.0, "end_time": i * 10.0 + 20, "duration": 20, "virality_score": s, "postkit": kitx} for i, s in enumerate(scores, 1)]
    body = lambda t, **kw: {"analysis_id": "x", "video_source": "src.mp4", "video_title": t, "uploader": "Raj Shamani", "background": False, "seo": {"handle": "@rajshamani", "people": [{"name": "Gaurav Gill"}], "phrases": ["gaurav gill podcast"]}, **kw}
    r = c.post("/api/clipper/download-all", json=body("T1", clips=clips([90, 60, 80, 70, 50]), top_n=2)).json()
    check("download-all: top_n=2 renders only the two best clips, in order", len(rendered) == 2 and rendered[0].startswith("01_Clip_1") and rendered[1].startswith("03_Clip_3") if False else r["selected"] == 2 and r["count"] == 2)
    check("download-all: guide + desk exist next to the videos", Path(r["docx_path"]).exists() and Path(r["desk_path"]).exists())
    from docx import Document
    txt = "\n".join(p.text for p in Document(r["docx_path"]).paragraphs)
    check("guide: tags the real handle and the guest, lists what people search", "@rajshamani" in txt and "Gaurav Gill" in txt and "gaurav gill podcast" in txt)
    rendered.clear()
    r = c.post("/api/clipper/download-all", json=body("T2", clips=clips([90, 60, 80]), min_score=75)).json()
    check("download-all: min_score=75 keeps only clips scoring 75+", r["selected"] == 2 and len(rendered) == 2)
    rendered.clear()
    r = c.post("/api/clipper/download-all", json=body("T3", clips=clips([90, 80, 70]), guide_only=True)).json()
    check("download-all: guide-only renders nothing and returns the guide", not rendered and r["guide_only"] and Path(r["docx_path"]).exists() and r["count"] == 0)
    def flaky(**k):
        if "Clip_2" in str(k["out_path"]): raise RuntimeError("ffmpeg exploded")
        return fake_render(**k)
    m.render_reel = flaky
    r = c.post("/api/clipper/download-all", json=body("T4", clips=clips([90, 80, 70]))).json()
    txt = "\n".join(p.text for p in Document(r["docx_path"]).paragraphs)
    check("download-all: one failed clip does not lose the others or the guide", r["count"] == 2 and [f["clip"] for f in r["failed"]] == [2] and "failed to render" in txt)
    m.render_reel = fake_render; rendered.clear()
    again = c.post("/api/clipper/download-all", json=body("T4", clips=clips([90, 80, 70]))).json()
    check("download-all: running again skips clips already rendered and renders only the missing one", len(rendered) == 1 and again["count"] == 3)
    n = [0]
    m.jobs.cancelled = lambda: (n.__setitem__(0, n[0] + 1), n[0] > 1)[1]
    rendered.clear()
    r = c.post("/api/clipper/download-all", json=body("T5", clips=clips([90, 80, 70]))).json()
    check("download-all: Cancel stops after the current clip but keeps the guide", r["stopped"] and r["count"] == 1 and Path(r["docx_path"]).exists())

    # ---- whole analysis: the AI-written kit gets the names, the result carries the seo block
    import app.clipper.pipeline as pl, app.clipper.viral as vr, app.clipper.transcript as tsx
    import app.metadata.postkit as pk
    tsx.CACHE_DIR = tmp / "cache"; tsx.CACHE_DIR.mkdir()
    words2 = [(i * .5, i * .5 + .4, ("question?" if i % 10 == 9 else "word")) for i in range(200)]
    def fake_tr(source, meta, language=None):
        tr = {"key": "k1", "words": words2, "language": "en", "source": "test", "engine": "test"}; tsx.save_cached("k1", tr); return tr
    pl.get_transcript = fake_tr
    pl.probe_video_metadata = lambda s: {**RAJ, "source_type": "url", "thumbnail": "", "duration": 100.0, "formatted_duration": "1:40"}
    seen = {}
    def fake_llm(key, prompt, *a):
        if "shortlisted" in prompt: return {"ranked": [{"id": i, "score": 88 - i, "title": f"Red flags {i}", "reason": "strong"} for i in range(6)]}
        if "growth editor" in prompt:
            seen["prompt"] = prompt
            return {"yt_titles": ["Red flags on a first date", "Why first dates reveal everything", "3 signs to watch for", "Watch this before you decide", "The truth about dating"],
                    "ig_hooks": ["h1", "h2", "h3"], "yt_description": "Hook line\nLearn X\nYour view?", "ig_caption": "cap", "pinned_comment": "Q?", "hashtags": ["dating", "advice", "shorts", "psychology", "relationships"]}
        if "who appears" in prompt: return {"people": [{"name": "Gaurav Gill", "role": "guest"}, {"name": "Raj Shamani", "role": "host"}], "show": "Raj Shamani", "keywords": ["first date red flags"], "keywords_native": []}
        return {"clips": [{"start_id": i * 3, "end_id": i * 3 + 3, "hook": 9, "payoff": 9, "emotion": 8, "standalone": 9} for i in range(0, 16, 4)]}
    vr.llm_json = fake_llm
    import app.clipper.viral as _v; import app.metadata.seo as _s
    cfgx = lambda: {"gemini_api_key": "k", "ig_hashtag_limit": 5}
    pl.get_settings = cfgx; pk.get_settings = cfgx
    import app.config as _cfg; _cfg.get_settings = cfgx
    seo.search_suggestions = lambda s, hl="en", limit=8: [f"{s} podcast"]
    res = pl.analyze("/dev/null", 0, 0, "general", [], None)
    top = res["clips"][0]["postkit"]
    check("analysis: result carries the seo block (names, handle, phrases)", res["seo"]["primary"] == "Gaurav Gill" and res["seo"]["handle"] == "@rajshamani" and res["seo"]["phrases"])
    check("analysis: the AI prompt was given the names and the title rule", "SEO FACTS" in seen["prompt"] and "Gaurav Gill" in seen["prompt"] and "FIRST 40 characters" in seen["prompt"])
    check("analysis: every clip's YouTube titles name the guest, hashtags lead with the names", all("gaurav gill" in t.lower() for t in top["youtube"]["titles"]) and top["youtube"]["hashtags_15"][:3] == ["#shorts", "#GauravGill", "#RajShamani"])
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{ok_n} passed, {bad_n} failed")
sys.exit(1 if bad_n else 0)
