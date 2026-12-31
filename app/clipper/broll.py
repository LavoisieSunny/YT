"""Free stock footage for the bottom panel (Pexels or Pixabay API)."""
import logging
from pathlib import Path
from typing import Optional

import requests

from app.config import get_settings

log = logging.getLogger("clipper.broll")


def _download_mp4(url: str, out: Path) -> Path:
    with requests.get(url, stream=True, timeout=60) as d:
        d.raise_for_status()
        with open(out, "wb") as fh:
            for block in d.iter_content(1 << 20):
                fh.write(block)
    return out


def _fetch_pexels(key: str, query: str, out: Path) -> Optional[Path]:
    words = query.split()
    videos = []
    for q in dict.fromkeys([query, " ".join(words[-2:]), words[0]]):
        r = requests.get("https://api.pexels.com/videos/search", headers={"Authorization": key},
                         params={"query": q, "per_page": 3, "orientation": "landscape"}, timeout=20)
        r.raise_for_status()
        videos = r.json().get("videos", [])
        if videos:
            break
    for video in videos:
        files = [f for f in video["video_files"] if f.get("file_type") == "video/mp4" and 600 <= (f.get("width") or 0) <= 1920]
        if files:
            url = min(files, key=lambda f: abs(f["width"] - 1280))["link"]
            return _download_mp4(url, out)
    return None


def _fetch_pixabay(key: str, query: str, out: Path) -> Optional[Path]:
    words = query.split()
    hits = []
    for q in dict.fromkeys([query, " ".join(words[-2:]), words[0]]):
        r = requests.get("https://pixabay.com/api/videos/",
                         params={"key": key, "q": q, "per_page": 3, "safesearch": "true"}, timeout=20)
        r.raise_for_status()
        hits = r.json().get("hits", [])
        if hits:
            break
    for hit in hits:
        vids = hit.get("videos") or {}
        for size in ("medium", "large", "small"):
            url = (vids.get(size) or {}).get("url")
            if url:
                return _download_mp4(url, out)
    return None


def fetch_broll(query: str, out: Path) -> Optional[Path]:
    if not query:
        return None
    cfg = get_settings()
    pexels_key = (cfg.get("pexels_api_key") or "").strip()
    pixabay_key = (cfg.get("pixabay_api_key") or "").strip()
    if not pexels_key and not pixabay_key:
        return None
    try:
        if pexels_key:
            res = _fetch_pexels(pexels_key, query, out)
            if res:
                return res
        if pixabay_key:
            res = _fetch_pixabay(pixabay_key, query, out)
            if res:
                return res
    except Exception as e:
        log.warning("Stock footage failed for %r: %s", query, e)
    return None
