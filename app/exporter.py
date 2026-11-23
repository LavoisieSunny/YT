import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional
from app.config import get_download_dir
from app.channels import get_channel

MUSIC_SOURCES = {"own", "licensed", "public_domain", "none", "unknown"}


def _slug(s: str) -> str:
    s = re.sub(r"[^\w\- ]+", "", s.lower(), flags=re.UNICODE).strip().replace(" ", "-")
    return (s or "post")[:50]


def checklist(channel: Dict, music_source: str, ai_used: bool) -> List[str]:
    items = []
    if channel.get("made_for_kids"):
        items.append("YouTube Studio > Audience: choose 'Yes, it's made for kids' (comments and some features disabled).")
    else:
        items.append("YouTube Studio > Audience: choose 'No, it's not made for kids'.")
    if music_source == "unknown":
        items.append("WARNING: music rights unknown. Copyrighted songs usually get Content ID claims or strikes. Use your own, licensed or public-domain music.")
    if ai_used:
        items.append("If the video shows realistic AI-generated people/places/events, tick the 'altered or synthetic content' disclosure.")
    items += [
        "Title <= 100 characters (about 60 show on mobile). The first 3 hashtags appear above the title.",
        "Check the first 3 seconds: does it show the hook immediately?",
        "Do not upload near-identical templates daily: add something original (voice, commentary, new visuals).",
    ]
    return items


def build_pack(channel_id: str, video: str, title: str, description: str,
               ig_hashtags: List[str], yt_hashtags: List[str], tags_field: str,
               thumbnail: Optional[str], music_source: str, ai_used: bool,
               alternatives: List[str]) -> Dict:
    ch = get_channel(channel_id)
    if music_source not in MUSIC_SOURCES:
        raise ValueError("music_source must be one of: " + ", ".join(sorted(MUSIC_SOURCES)))
    if ch.get("needs_music_rights") and (not music_source or music_source == "none"):
        raise ValueError("Select the music source (own / licensed / public_domain / unknown).")
    src = Path(video)
    if not src.exists():
        raise FileNotFoundError(video)
    folder = get_download_dir(channel_id) / "Ready_To_Post" / f"{time.strftime('%Y-%m-%d')}_{_slug(title)}"
    folder.mkdir(parents=True, exist_ok=True)

    dest_video = folder / "video.mp4"
    try:
        os.link(src, dest_video)
    except Exception:
        shutil.copy2(src, dest_video)

    dest_thumb = folder / "thumbnail.jpg"
    if thumbnail and Path(thumbnail).exists():
        try:
            os.link(thumbnail, dest_thumb)
        except Exception:
            shutil.copy2(thumbnail, dest_thumb)
    else:
        dest_thumb.write_bytes(b"")

    (folder / "title.txt").write_text(title, encoding="utf-8")
    (folder / "description.txt").write_text(description, encoding="utf-8")
    (folder / "hashtags.txt").write_text(" ".join(ig_hashtags), encoding="utf-8")
    (folder / "tags.txt").write_text(tags_field, encoding="utf-8")
    cl = checklist(ch, music_source, ai_used)
    (folder / "checklist.txt").write_text("\n".join("[ ] " + c for c in cl), encoding="utf-8")
    meta = {
        "channel": channel_id,
        "title": title,
        "alternatives": alternatives,
        "music_source": music_source,
        "ai_used": ai_used,
        "created": time.time(),
        "checklist": cl,
    }
    (folder / "post.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        from app.tracker import record_post
        record_post({
            "channel": channel_id,
            "platform": "youtube",
            "title": title,
            "hashtags": yt_hashtags or ig_hashtags,
            "posted_at": time.strftime("%Y-%m-%dT%H:%M"),
            "notes": "Status: draft (Ready to post pack generated)"
        })
    except Exception:
        pass
    return {"folder": str(folder), "checklist": cl}
