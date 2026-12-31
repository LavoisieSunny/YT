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


def _fetch_wikimedia(query: str, out: Path) -> Optional[Path]:
    """Zero-key, zero-login public-domain stock video search via Wikimedia Commons."""
    words = query.split()
    headers = {"User-Agent": "ReelCraftStudio/1.0 (local desktop tool)"}
    for q in dict.fromkeys([query, " ".join(words[-2:]), words[0]]):
        r = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            headers=headers,
            params={
                "action": "query",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrsearch": f"filetype:video {q}",
                "gsrlimit": 5,
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
                "format": "json",
            },
            timeout=15,
        )
        r.raise_for_status()
        pages = (r.json().get("query") or {}).get("pages") or {}
        for page in pages.values():
            for info in page.get("imageinfo") or []:
                mime = str(info.get("mime") or "")
                size = int(info.get("size") or 0)
                url = info.get("url") or ""
                if url and ("mp4" in mime or "webm" in mime) and 50_000 <= size <= 25_000_000:
                    ext = ".webm" if "webm" in mime else ".mp4"
                    target = out.with_suffix(ext)
                    with requests.get(url, headers=headers, stream=True, timeout=60) as d:
                        d.raise_for_status()
                        with open(target, "wb") as fh:
                            for block in d.iter_content(1 << 20):
                                fh.write(block)
                    return target
    return None


def _fetch_local_broll(query: str, out: Path) -> Optional[Path]:
    """Fallback to local B-roll folder if user has placed clips in app/assets/broll."""
    try:
        from app.video_studio.pro_editor import BROLL_DIR
        if not BROLL_DIR.exists():
            return None
        clips = sorted(p for p in BROLL_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".mp4", ".mov", ".webm"))
        if not clips:
            return None
        q_words = [w.lower() for w in query.split() if len(w) > 2]
        for c in clips:
            if any(w in c.stem.lower() for w in q_words):
                return c
        return clips[hash(query) % len(clips)]
    except Exception:
        return None


def fetch_broll(query: str, out: Path) -> Optional[Path]:
    if not query:
        return None
    cfg = get_settings()
    pexels_key = (cfg.get("pexels_api_key") or "").strip()
    pixabay_key = (cfg.get("pixabay_api_key") or "").strip()
    try:
        if pexels_key:
            res = _fetch_pexels(pexels_key, query, out)
            if res:
                return res
        if pixabay_key:
            res = _fetch_pixabay(pixabay_key, query, out)
            if res:
                return res
        res = _fetch_wikimedia(query, out)
        if res:
            return res
    except Exception as e:
        log.warning("Stock footage failed for %r: %s", query, e)
    return _fetch_local_broll(query, out)
