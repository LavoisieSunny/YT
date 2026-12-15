"""Free stock footage for the bottom panel (Pexels API)."""
import logging
from pathlib import Path
from typing import Optional

import requests

from app.config import get_settings

log = logging.getLogger("clipper.broll")


def fetch_broll(query: str, out: Path) -> Optional[Path]:
    key = (get_settings().get("pexels_api_key") or "").strip()
    if not key or not query:
        return None
    words = query.split()
    try:
        for q in dict.fromkeys([query, " ".join(words[-2:]), words[0]]):       # broaden the search until something matches
            r = requests.get("https://api.pexels.com/videos/search", headers={"Authorization": key},
                             params={"query": q, "per_page": 3, "orientation": "portrait" if False else "landscape"}, timeout=20)
            r.raise_for_status()
            videos = r.json().get("videos", [])
            if videos:
                break
        for video in videos:
            files = [f for f in video["video_files"] if f.get("file_type") == "video/mp4" and 600 <= (f.get("width") or 0) <= 1920]
            if files:
                url = min(files, key=lambda f: abs(f["width"] - 1280))["link"]
                with requests.get(url, stream=True, timeout=60) as d:
                    d.raise_for_status()
                    with open(out, "wb") as fh:
                        for block in d.iter_content(1 << 20):
                            fh.write(block)
                return out
    except Exception as e:
        log.warning("Stock footage failed for %r: %s", query, e)
    return None
