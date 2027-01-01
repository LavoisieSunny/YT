"""Tools an agent can call (names + JSON schemas + a function each).  Add new capabilities here; the HTTP layer and a
future agent both read this one registry, so nothing else needs to change.

    GET  /api/agent/tools            -> [{name, description, input_schema}]
    POST /api/agent/call {name, args} -> result (long jobs return {"job_id": ...}; poll /api/jobs/<id>)
"""
import time
from pathlib import Path
from typing import Any, Callable, Dict

from app import jobs
from app.kids import studio


def _root() -> Path:
    from app.config import get_download_dir
    return get_download_dir("kids") / "Kids_Rhymes"


def _work() -> Path:
    from app.main import BASE_DIR, get_temp_dir
    return get_temp_dir(BASE_DIR)


def _folder(pid: str) -> str:
    if "/" in pid or "\\" in pid or not (_root() / pid / "project.json").exists():
        raise ValueError(f"Unknown project: {pid}")
    return str(_root() / pid)


def _main():
    import app.main as m
    return m


def _quick_edit(a: Dict[str, Any]) -> Dict[str, Any]:
    from app.clipper.pacing import quick_edit_video
    from app.config import get_download_dir

    src_raw = str(a.get("video_path") or "").strip()
    if not src_raw:
        raise ValueError("video_path is required")
    src_path = Path(src_raw).expanduser().resolve()
    allowed_roots = [Path.home().resolve(), get_download_dir().resolve()]
    if not any(src_path == root or root in src_path.parents for root in allowed_roots):
        raise ValueError("video_path must be inside your user folder or download folder")
    if not src_path.is_file():
        raise ValueError(f"Video file not found: {src_path}")

    out_raw = str(a.get("out_path") or "").strip()
    if out_raw:
        out_mp4 = Path(out_raw).expanduser().resolve()
        if not any(out_mp4 == root or root in out_mp4.parents for root in allowed_roots):
            raise ValueError("out_path must be inside your user folder or download folder")
    else:
        out_mp4 = get_download_dir() / "Quick_Edits" / f"{src_path.stem}_edit_{int(time.time())}.mp4"

    return quick_edit_video(
        str(src_path),
        out_mp4,
        start=float(a.get("start") or 0),
        duration=float(a.get("duration") or 0),
        remove_pauses=bool(a.get("remove_pauses", False)),
        vertical_9x16=bool(a.get("vertical_9x16", False)),
        normalize_lufs=bool(a.get("normalize_lufs", True)),
    )


def _load_words(a: Dict[str, Any]):
    from app.clipper.transcript import load_cached, source_key
    key = str(a.get("transcript_key") or "").strip()
    if not key:
        src = str(a.get("source") or "").strip()
        if not src:
            raise ValueError("source or transcript_key is required")
        p = Path(src)
        if p.exists() and p.is_file():
            st = p.stat()
            key = source_key(str(p), st.st_size, st.st_mtime)
        else:
            key = source_key(src)
    cached = load_cached(key)
    if not cached or not cached.get("words"):
        raise ValueError(f"No cached transcript found for key: {key}")
    return key, cached["words"]


def _transcript_search(a: Dict[str, Any]) -> Dict[str, Any]:
    from app.clipper.transcript_tools import find_in_transcript
    key, words = _load_words(a)
    hits = find_in_transcript(words, str(a.get("query") or ""), fuzzy=float(a.get("fuzzy") or 0.0),
                              context_words=int(a.get("context_words", 5)))
    return {"transcript_key": key, "count": len(hits), "hits": hits}


def _transcript_export(a: Dict[str, Any]) -> Dict[str, Any]:
    from app.clipper.transcript_tools import export_transcript
    from app.config import get_download_dir
    key, words = _load_words(a)
    fmt = str(a.get("format") or "srt").lower().strip()
    text = export_transcript(words, fmt=fmt)
    out_raw = str(a.get("out_path") or "").strip()
    if out_raw:
        out_p = Path(out_raw).expanduser().resolve()
        allowed_roots = [Path.home().resolve(), get_download_dir().resolve()]
        if not any(out_p == root or root in out_p.parents for root in allowed_roots):
            raise ValueError("out_path must be inside your user folder or download folder")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text, encoding="utf-8")
        return {"transcript_key": key, "format": fmt, "path": str(out_p), "chars": len(text)}
    return {"transcript_key": key, "format": fmt, "text": text}


TOOLS: Dict[str, Dict[str, Any]] = {
    "playbook_list": {
        "description": "The user's viral playbook: rules (hook, title, editing...) collected from creators they trust, and whether each is enabled.",
        "input_schema": {"type": "object", "properties": {}},
        "run": lambda a: {"rules": __import__("app.clipper.playbook", fromlist=["load"]).load()}},
    "job_status": {
        "description": "Progress of a background job: status (queued/running/done/error/cancelled), message and result.",
        "input_schema": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]},
        "run": lambda a: _main().api_job(a["job_id"])},
    "job_cancel": {
        "description": "Cancel a running job. Kids projects stay resumable.",
        "input_schema": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]},
        "run": lambda a: {"cancelled": jobs.cancel(a["job_id"])}},
    "kids_resume_project": {
        "description": "Finish a kids project that stopped part-way. Finished steps are not repeated. Returns a job id.",
        "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
        "run": lambda a: {"job_id": jobs.submit(lambda: studio.resume_project(_folder(a["id"])), "Resume kids rhyme")}},
    "clipper_analyze": {
        "description": "Find the best moments of a long video (YouTube link or local file). clip_duration 0 = any length up to 90 s, max_clips 0 = every strong moment. Returns a job id; the result has the analysis id and the clips.",
        "input_schema": {"type": "object", "properties": {"video_source": {"type": "string"}, "clip_duration": {"type": "integer"},
                         "max_clips": {"type": "integer"}, "language": {"type": "string"}}, "required": ["video_source"]},
        "run": lambda a: _main().api_clipper_analyze(_main().AnalyzeClipperRequest(
            video_source=a["video_source"], clip_duration=int(a.get("clip_duration", 0)), max_clips=int(a.get("max_clips", 0)),
            language=a.get("language", ""), background=True))},
    "clipper_download_all": {
        "description": "Render every clip of an analysis into one folder with the Word guide and upload desk. Pass the clips exactly as analyze returned them. Returns a job id.",
        "input_schema": {"type": "object", "properties": {"analysis_id": {"type": "string"}, "video_source": {"type": "string"},
                         "video_title": {"type": "string"}, "clips": {"type": "array", "items": {"type": "object"}}},
                         "required": ["analysis_id", "video_source", "clips"]},
        "run": lambda a: _main().api_clipper_download_all(_main().DownloadAllClipsRequest(
            analysis_id=a["analysis_id"], video_source=a["video_source"], video_title=a.get("video_title", ""),
            clips=a["clips"], background=True))},
    "video_quick_edit": {
        "description": "Offline FFmpeg edit (Probe -> Edit -> Verify, no cloud/API keys): trim, remove silent pauses, normalize loudness (-14 LUFS), and optionally crop to 9:16 vertical. Returns a job id.",
        "input_schema": {"type": "object", "properties": {
            "video_path": {"type": "string"}, "start": {"type": "number"}, "duration": {"type": "number"},
            "remove_pauses": {"type": "boolean"}, "vertical_9x16": {"type": "boolean"}, "normalize_lufs": {"type": "boolean"},
            "out_path": {"type": "string"}}, "required": ["video_path"]},
        "run": lambda a: {"job_id": jobs.submit(lambda: _quick_edit(a), "Quick video edit")}},
    "kids_create_project": {
        "description": "Make a kids rhyme: learn a reference link, write an original rhyme, sing it, draw it, render one full video "
                       "and 2-3 vertical reels, and write the titles/hashtags/descriptions guide. Returns a job id.",
        "input_schema": {"type": "object", "properties": {
            "reference": {"type": "string", "description": "YouTube link or audio file to learn tempo, pauses and mood from (optional)"},
            "topic": {"type": "string", "description": "What the rhyme is about (optional if a reference is given)"},
            "lang": {"type": "string", "enum": ["hi", "en"]}, "verses": {"type": "integer", "minimum": 1, "maximum": 4},
            "reels": {"type": "integer", "minimum": 1, "maximum": 5}, "aspect_ratio": {"type": "string", "enum": ["16:9", "9:16"]},
            "caption_script": {"type": "string", "enum": ["devanagari", "hinglish"], "description": "Hindi captions in Devanagari or Roman letters"}}},
        "run": lambda a: {"job_id": jobs.submit(lambda: studio.create_project(
            a.get("reference", ""), a.get("topic", ""), a.get("lang", "hi"), int(a.get("verses", 3)), a.get("aspect_ratio", "16:9"),
            int(a.get("reels", 3)), _root(), _work(), a.get("caption_script", "devanagari")), "Kids rhyme studio")}},
    "kids_list_projects": {
        "description": "List finished kids rhyme projects (newest first).", "input_schema": {"type": "object", "properties": {}},
        "run": lambda a: {"projects": studio.list_projects(_root())}},
    "kids_get_project": {
        "description": "Full details of one project: lyrics, plan, files and reels.",
        "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
        "run": lambda a: studio.load_project(_folder(a["id"]))},
    "kids_recut_reels": {
        "description": "Re-make the vertical reels of a project (different count, or explicit line ranges) and refresh its guide. Returns a job id.",
        "input_schema": {"type": "object", "properties": {"id": {"type": "string"}, "reels": {"type": "integer"},
                         "windows": {"type": "array", "items": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}}}},
                         "required": ["id"]},
        "run": lambda a: {"job_id": jobs.submit(lambda: studio.recut_reels(_folder(a["id"]), int(a.get("reels", 3)), a.get("windows")), "Re-cut reels")}},
    "video_quick_edit": {
        "description": "Offline FFmpeg quick edit (Probe -> Edit -> Verify): trim, remove silent pauses, crop to 9:16 vertical, and normalize to -14 LUFS.",
        "input_schema": {
            "type": "object",
            "properties": {
                "video_path": {"type": "string", "description": "Path to local video file"},
                "out_path": {"type": "string", "description": "Optional output .mp4 path"},
                "start": {"type": "number", "description": "Start time in seconds (default 0)"},
                "duration": {"type": "number", "description": "Duration in seconds (0 = until end)"},
                "remove_pauses": {"type": "boolean", "description": "Cut silent gaps >= 0.7s"},
                "vertical_9x16": {"type": "boolean", "description": "Center-crop to 1080x1920 vertical"},
                "normalize_lufs": {"type": "boolean", "description": "Normalize audio to -14 LUFS (default true)"},
            },
            "required": ["video_path"],
        },
        "run": _quick_edit,
    },
    "transcript_search": {
        "description": "Search a cached transcript for exact, normalized, or fuzzy phrase hits with start/end timestamps.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "YouTube URL or local file path"},
                "transcript_key": {"type": "string", "description": "Cached transcript key (optional if source is given)"},
                "query": {"type": "string", "description": "Phrase to search for"},
                "fuzzy": {"type": "number", "description": "Optional similarity threshold (0.5-1.0) for approximate hits"},
                "context_words": {"type": "integer", "description": "Surrounding words to include (default 5)"},
            },
            "required": ["query"],
        },
        "run": _transcript_search,
    },
    "transcript_export": {
        "description": "Export a cached transcript to SRT, WebVTT, TXT, or TSV.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "YouTube URL or local file path"},
                "transcript_key": {"type": "string", "description": "Cached transcript key (optional if source is given)"},
                "format": {"type": "string", "enum": ["srt", "vtt", "txt", "tsv"]},
                "out_path": {"type": "string", "description": "Optional output file path"},
            },
        },
        "run": _transcript_export,
    },
}


def list_tools() -> list:
    return [{"name": n, "description": t["description"], "input_schema": t["input_schema"]} for n, t in TOOLS.items()]


def call_tool(name: str, args: Dict[str, Any]) -> Any:
    if name not in TOOLS:
        raise ValueError(f"Unknown tool: {name}")
    return TOOLS[name]["run"](args or {})
