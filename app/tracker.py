"""
Post-content analytics tracker: tracks performance across channels, hook types, and durations.
Uses atomic writes and thread locks.
"""
import json
import os
import re
import statistics
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import DATA_DIR

POSTS_FILE = DATA_DIR / "posts.json"
_lock = threading.Lock()


def _read_posts() -> List[Dict[str, Any]]:
    if not POSTS_FILE.exists():
        return []
    try:
        return json.loads(POSTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _write_posts(posts: List[Dict[str, Any]]) -> None:
    POSTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = POSTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(posts, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, POSTS_FILE)


def list_posts(channel: str = "") -> List[Dict[str, Any]]:
    with _lock:
        posts = _read_posts()
    if channel:
        posts = [p for p in posts if p.get("channel") == channel]
    return sorted(posts, key=lambda x: x.get("posted_at", ""), reverse=True)


def get_post(post_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        posts = _read_posts()
    for p in posts:
        if p.get("id") == post_id:
            return p
    return None


def record_post(post_data: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        posts = _read_posts()
        pid = post_data.get("id") or uuid.uuid4().hex[:12]
        entry = {
            "id": pid,
            "channel": post_data.get("channel", "general"),
            "platform": post_data.get("platform", "youtube"),
            "title": post_data.get("title", ""),
            "hook_type": post_data.get("hook_type", "none"),
            "duration_s": post_data.get("duration_s", 0),
            "hashtags": post_data.get("hashtags", []),
            "posted_at": post_data.get("posted_at", time.strftime("%Y-%m-%dT%H:%M")),
            "url": post_data.get("url", ""),
            "views_24h": post_data.get("views_24h"),
            "views_7d": post_data.get("views_7d"),
            "likes": post_data.get("likes"),
            "comments": post_data.get("comments"),
            "retention_pct": post_data.get("retention_pct"),
            "notes": post_data.get("notes", ""),
        }
        idx = next((i for i, p in enumerate(posts) if p.get("id") == pid), -1)
        if idx >= 0:
            posts[idx].update(entry)
            result = posts[idx]
        else:
            posts.append(entry)
            result = entry
        _write_posts(posts)
        return result


def update_post(post_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    with _lock:
        posts = _read_posts()
        idx = next((i for i, p in enumerate(posts) if p.get("id") == post_id), -1)
        if idx < 0:
            return None
        posts[idx].update(updates)
        _write_posts(posts)
        return posts[idx]


def delete_post(post_id: str) -> bool:
    with _lock:
        posts = _read_posts()
        orig_len = len(posts)
        posts = [p for p in posts if p.get("id") != post_id]
        if len(posts) < orig_len:
            _write_posts(posts)
            return True
        return False


def get_summary(channel: str = "") -> Dict[str, Any]:
    with _lock:
        posts = _read_posts()
    if channel:
        posts = [p for p in posts if p.get("channel") == channel]

    total_count = len(posts)
    enough_data = total_count >= 10

    def duration_bucket(sec: float) -> str:
        if sec <= 20:
            return "<=20"
        elif sec <= 40:
            return "21-40"
        elif sec <= 60:
            return "41-60"
        return ">60"

    def hour_bucket(posted_at: str) -> str:
        m = re.search(r"T(\d{2})", posted_at or "")
        if m:
            h = int(m.group(1))
            if 0 <= h < 6:
                return "00-06"
            elif 6 <= h < 12:
                return "06-12"
            elif 12 <= h < 18:
                return "12-18"
            return "18-24"
        return "unknown"

    def group_stats(group_posts: List[Dict[str, Any]]) -> Dict[str, Any]:
        views_7d = [p["views_7d"] for p in group_posts if p.get("views_7d") is not None]
        avg_v = round(statistics.mean(views_7d), 1) if views_7d else 0.0
        med_v = round(statistics.median(views_7d), 1) if views_7d else 0.0
        return {
            "count": len(group_posts),
            "avg_views_7d": avg_v,
            "median_views_7d": med_v,
        }

    by_hook: Dict[str, List[Dict[str, Any]]] = {}
    by_dur: Dict[str, List[Dict[str, Any]]] = {}
    by_hour: Dict[str, List[Dict[str, Any]]] = {}

    for p in posts:
        ht = p.get("hook_type") or "none"
        by_hook.setdefault(ht, []).append(p)
        db = duration_bucket(p.get("duration_s", 0))
        by_dur.setdefault(db, []).append(p)
        hb = hour_bucket(p.get("posted_at", ""))
        by_hour.setdefault(hb, []).append(p)

    return {
        "channel": channel,
        "total_posts": total_count,
        "enough_data": enough_data,
        "by_hook_type": {k: group_stats(v) for k, v in by_hook.items()},
        "by_duration": {k: group_stats(v) for k, v in by_dur.items()},
        "by_hour": {k: group_stats(v) for k, v in by_hour.items()},
    }
