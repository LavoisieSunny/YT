import copy
import re
from typing import Dict, List, Optional
from app.config import get_settings, save_settings

NICHES = {"general", "kids", "worship", "motivation"}

DEFAULT_CHANNELS: List[Dict] = [
    {
        "id": "clips",
        "name": "Clips",
        "niche": "general",
        "aspect": "9:16",
        "sub_style": "hormozi_yellow",
        "hashtag_seed": [],
        "made_for_kids": False,
        "needs_music_rights": False,
        "ai_images": False,
    },
    {
        "id": "kids",
        "name": "Kids",
        "niche": "kids",
        "aspect": "16:9",
        "sub_style": "bubbly_yellow",
        "hashtag_seed": ["nurseryrhymes", "kidssongs"],
        "made_for_kids": True,
        "needs_music_rights": False,
        "ai_images": True,
    },
    {
        "id": "worship",
        "name": "Worship",
        "niche": "worship",
        "aspect": "9:16",
        "sub_style": "minimal_white",
        "hashtag_seed": ["worship", "faith"],
        "made_for_kids": False,
        "needs_music_rights": True,
        "ai_images": True,
    },
]

_ID = re.compile(r"^[a-z0-9_-]{1,24}$")


def list_channels() -> List[Dict]:
    saved = get_settings().get("channels") or []
    return saved if saved else copy.deepcopy(DEFAULT_CHANNELS)


def get_channel(cid: Optional[str]) -> Dict:
    for c in list_channels():
        if c["id"] == cid:
            return c
    return list_channels()[0]


def save_channels(items: List[Dict]) -> List[Dict]:
    clean, seen = [], set()
    for c in items[:10]:
        if not _ID.match(str(c.get("id", ""))) or c["id"] in seen or c.get("niche") not in NICHES:
            raise ValueError(f"Invalid channel: {c.get('id')!r}")
        seen.add(c["id"])
        clean.append({
            "id": c["id"],
            "name": str(c.get("name", c["id"]))[:40],
            "niche": c["niche"],
            "aspect": c.get("aspect") if c.get("aspect") in ("9:16", "16:9") else "9:16",
            "sub_style": str(c.get("sub_style", "hormozi_yellow"))[:30],
            "hashtag_seed": [str(t)[:30] for t in c.get("hashtag_seed", [])][:10],
            "made_for_kids": bool(c.get("made_for_kids")),
            "needs_music_rights": bool(c.get("needs_music_rights")),
            "ai_images": bool(c.get("ai_images")),
        })
    save_settings({"channels": clean})
    return clean
