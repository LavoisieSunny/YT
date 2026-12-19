"""Tools an agent can call (names + JSON schemas + a function each).  Add new capabilities here; the HTTP layer and a
future agent both read this one registry, so nothing else needs to change.

    GET  /api/agent/tools            -> [{name, description, input_schema}]
    POST /api/agent/call {name, args} -> result (long jobs return {"job_id": ...}; poll /api/jobs/<id>)
"""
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


TOOLS: Dict[str, Dict[str, Any]] = {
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
}


def list_tools() -> list:
    return [{"name": n, "description": t["description"], "input_schema": t["input_schema"]} for n, t in TOOLS.items()]


def call_tool(name: str, args: Dict[str, Any]) -> Any:
    if name not in TOOLS:
        raise ValueError(f"Unknown tool: {name}")
    return TOOLS[name]["run"](args or {})
