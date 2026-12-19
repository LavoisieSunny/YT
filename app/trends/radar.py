"""
Trend Radar - finds videos that are over-performing RIGHT NOW so YOU can decide what to make.
Uses the official YouTube Data API v3 (free key: Google Cloud Console -> enable "YouTube Data API v3").
Quota: 10,000 units/day free. One radar search costs ~102 units (search=100 + videos=1 + channels=1) -> ~90 searches/day.
Results are cached for 1 hour to save quota.
"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import requests

from app.utils.safejson import read_json

API = "https://www.googleapis.com/youtube/v3"
_HINTS = {"quotaExceeded": "Today's free YouTube quota is used up (it resets at midnight Pacific time).",
          "keyInvalid": "The YouTube API key is not valid.", "accessNotConfigured": "Enable 'YouTube Data API v3' for this key in Google Cloud Console.",
          "ipRefererBlocked": "This key is restricted to other websites or IPs; remove the restriction."}


def _get(url: str, params: Dict) -> requests.Response:
    """GET that never puts the API key into an error message (requests' own errors quote the full URL, key included)."""
    r = requests.get(url, params=params, timeout=15)
    if r.status_code >= 400:
        reason = ""
        try:
            e = r.json().get("error", {})
            reason = (e.get("errors") or [{}])[0].get("reason") or e.get("status", "")
        except Exception:
            pass
        raise RuntimeError(f"YouTube API error {r.status_code}" + (f" ({reason})" if reason else "") + ". " + _HINTS.get(reason, ""))
    return r
CACHE_TTL = 3600


def _iso_duration(s: str) -> int:
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    h, mi, se = (int(x or 0) for x in m.groups()) if m else (0, 0, 0)
    return h * 3600 + mi * 60 + se


def score_videos(items: List[Dict], now: Optional[datetime] = None) -> List[Dict]:
    """
    items: dicts with views, likes, comments, subs, published (ISO string), duration_s.
    Three signals (all computable from public data):
      vph      views per hour since upload      -> is it growing NOW?
      outlier  views / channel subscribers      -> did it beat the channel's normal audience? (the best viral signal)
      engage   (likes + comments) / views       -> do people actually react?
    Each is converted to a percentile inside the batch, then combined 45/40/15.
    """
    now = now or datetime.now(timezone.utc)
    for v in items:
        pub = datetime.fromisoformat(v["published"].replace("Z", "+00:00"))
        hours = max(1.0, (now - pub).total_seconds() / 3600)
        v["age_hours"] = round(hours, 1)
        v["vph"] = round(v["views"] / hours, 1)
        v["outlier"] = round(v["views"] / max(v["subs"], 500), 2)       # floor 500: tiny channels don't give absurd ratios
        v["engage"] = round((v["likes"] + v["comments"]) / max(v["views"], 1), 4)
        v["is_short"] = v["duration_s"] <= 180

    def pct(key):
        order = sorted(range(len(items)), key=lambda i: items[i][key])
        rank = [0.0] * len(items)
        for r, i in enumerate(order):
            rank[i] = r / max(1, len(items) - 1)
        return rank

    if items:
        a, b, c = pct("vph"), pct("outlier"), pct("engage")
        for i, v in enumerate(items):
            v["trend_score"] = round(100 * (0.45 * a[i] + 0.40 * b[i] + 0.15 * c[i]))
            v["why"] = []
            if v["outlier"] >= 5:
                v["why"].append(f"{v['outlier']}x its channel's subscriber count - audience came from the algorithm")
            if v["vph"] >= 1000:
                v["why"].append(f"{int(v['vph']):,} views/hour")
            if v["engage"] >= 0.06:
                v["why"].append(f"{v['engage'] * 100:.1f}% like+comment rate")
    return sorted(items, key=lambda x: x["trend_score"], reverse=True)


def search_radar(api_key: str, query: str, region: str = "IN", hours: int = 72, shorts_only: bool = True,
                 max_results: int = 25, cache_dir: Optional[Path] = None) -> List[Dict]:
    key = f"{query}|{region}|{hours}|{shorts_only}|{max_results}"
    cache_file = (cache_dir / "radar_cache.json") if cache_dir else None
    cache = read_json(cache_file, {}, dict) if cache_file else {}
    if key in cache and time.time() - cache[key].get("t", 0) < CACHE_TTL:
        return cache[key]["data"]

    after = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    p = {"key": api_key, "part": "snippet", "q": query, "type": "video", "order": "viewCount", "publishedAfter": after,
         "regionCode": region, "maxResults": min(max_results, 50)}
    if shorts_only:
        p["videoDuration"] = "short"          # API 'short' = under 4 min
    r = _get(f"{API}/search", p)
    ids = [i["id"]["videoId"] for i in r.json().get("items", [])]
    if not ids:
        return []

    r = _get(f"{API}/videos", {"key": api_key, "id": ",".join(ids), "part": "snippet,statistics,contentDetails"})
    vids = r.json().get("items", [])
    chan_ids = list({v["snippet"]["channelId"] for v in vids})
    r = _get(f"{API}/channels", {"key": api_key, "id": ",".join(chan_ids), "part": "statistics"})
    subs = {c["id"]: int(c["statistics"].get("subscriberCount", 0) or 0) for c in r.json().get("items", [])}

    items = []
    for v in vids:
        st, sn = v.get("statistics", {}), v["snippet"]
        items.append({
            "id": v["id"], "url": f"https://www.youtube.com/watch?v={v['id']}", "title": sn["title"],
            "channel": sn["channelTitle"], "published": sn["publishedAt"], "tags": sn.get("tags", [])[:15],
            "thumbnail": sn["thumbnails"].get("medium", {}).get("url", ""),
            "views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
            "comments": int(st.get("commentCount", 0)), "subs": subs.get(sn["channelId"], 0),
            "duration_s": _iso_duration(v["contentDetails"]["duration"]),
        })
    data = score_videos(items)
    if cache_file:
        cache[key] = {"t": time.time(), "data": data}
        tmp = cache_file.with_name(cache_file.name + ".tmp")           # atomic: a crash mid-write cannot leave a half file
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cache_file)
    return data


def autocomplete(query: str) -> List[str]:
    """Unofficial YouTube search-suggest endpoint (what people actually type). May change - always wrap in try/except."""
    r = requests.get("https://suggestqueries.google.com/complete/search",
                     params={"client": "firefox", "ds": "yt", "q": query}, timeout=8)
    return r.json()[1][:10]
