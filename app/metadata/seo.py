"""SEO for clips: who is in the video, what people search for, titles that carry the name, credit line, tags.

A clip titled only with the topic is invisible to people searching for the speaker.  This module finds the host, guest and
show (from the video's title, channel and transcript), learns real search phrases (YouTube autocomplete, free, cached),
and then makes sure every title, description, hashtag set and tags field actually contains them.
Nothing here can promise views: reach also depends on the hook, retention and consistency.
"""
import json
import logging
import os
import re
import time
from typing import Dict, List, Optional

import requests

from app.config import DATA_DIR
from app.utils.safejson import read_json

log = logging.getLogger("seo")
CACHE_TTL = 7 * 24 * 3600
_TITLE_SPLIT = re.compile(r"\s*(?:\||–|—|\s-\s|\bft\.?\s|\bfeat\.?\s|\bwith\b|\bw/\s)\s*", re.I)
_POWER = re.compile(r"\b(secret|truth|mistake|never|why|how|worst|best|real|exposed|warning|shocking|rule|reason|kaise|kyun|kyu|sach|raaz|galti|"
                    r"सच|राज़|राज|गलती|कैसे|क्यों|कभी)\b", re.I)
_DANGLING = {"to", "the", "a", "an", "of", "in", "on", "at", "for", "and", "or", "but", "you", "your", "that", "is", "are", "with", "from",
             "का", "की", "के", "में", "से", "और"}


# ----------------------------------------------------------------------------- names
def _is_name(part: str) -> bool:
    words = part.split()
    if not 2 <= len(words) <= 3 or any(ch.isdigit() for ch in part):
        return False
    if any(re.match(r"[A-Za-z]", w) for w in words):
        return all(w[:1].isupper() and w[1:].islower() for w in words if re.match(r"[A-Za-z]", w))
    return all("\u0900" <= w[0] <= "\u097F" for w in words)


def handle_from_meta(meta: Dict) -> str:
    h = str(meta.get("uploader_id") or "").strip()
    if h.startswith("@"):
        return h
    m = re.search(r"/(@[\w.\-]+)", str(meta.get("channel_url") or ""))
    return m.group(1) if m else ""


def offline_entities(meta: Dict) -> Dict:
    """People and show from the video title ('Topic | Guest Name | Show Host') and the channel name. No AI needed."""
    uploader = str(meta.get("uploader") or "").strip()
    uploader = "" if uploader in ("Content Creator", "Local Media") else uploader
    people: List[Dict] = []
    for part in _TITLE_SPLIT.split(str(meta.get("title") or "")):
        cleaned = " ".join(w for w in part.split() if not any(ch.isdigit() for ch in w)).strip()      # "FO599 Raj Shamani" -> "Raj Shamani"
        if _is_name(cleaned) and cleaned.lower() not in (p["name"].lower() for p in people):
            people.append({"name": cleaned, "role": "guest"})
    host = next((p for p in people if uploader and p["name"].lower() in uploader.lower()), None)
    if host:
        host["role"] = "host"
    elif uploader and _is_name(uploader):
        people.append({"name": uploader, "role": "host"})
    return {"people": people, "show": uploader, "keywords": [], "keywords_native": []}


def extract_entities(api_key: str, meta: Dict, text_head: str) -> Dict:
    ent = offline_entities(meta)
    if not api_key:
        return ent
    try:
        from app.clipper.viral import llm_json
        prompt = ("Read this video's details and list who appears and what it is about. Use ONLY names that appear in the title, channel, "
                  "description or transcript; never guess. 'name_native' = the name in Devanagari if the speech is Hindi, else ''. "
                  "keywords = 6 search phrases people would type to find this topic; keywords_native = the same in Devanagari for Hindi. "
                  'JSON only: {"people":[{"name":"","role":"host|guest|speaker","name_native":""}],"show":"","keywords":[],"keywords_native":[]}\n\n'
                  f"Title: {meta.get('title', '')}\nChannel: {meta.get('uploader', '')}\nDescription: {str(meta.get('description') or '')[:700]}\n"
                  f"Transcript start: {text_head[:1500]}")
        d = llm_json(api_key, prompt, 40)
        people = [{"name": " ".join(str(p.get("name", "")).split())[:40], "role": str(p.get("role") or "speaker")[:10], "name_native": str(p.get("name_native") or "")[:40]}
                  for p in d.get("people", []) if isinstance(p, dict) and str(p.get("name", "")).strip()]
        known = {p["name"].lower() for p in people}
        people += [p for p in ent["people"] if p["name"].lower() not in known]           # keep the title-derived names too
        return {"people": people[:5], "show": str(d.get("show") or ent["show"])[:60],
                "keywords": [str(k)[:50] for k in d.get("keywords", []) if str(k).strip()][:8],
                "keywords_native": [str(k)[:50] for k in d.get("keywords_native", []) if str(k).strip()][:8]}
    except Exception as e:
        log.warning("AI name extraction failed (%s); using names from the title", e)
        return ent


# ----------------------------------------------------------------------------- what people search
def search_suggestions(seed: str, hl: str = "en", limit: int = 8) -> List[str]:
    """YouTube's own autocomplete for a phrase: real searches. Free, no key, cached a week. Empty list if offline."""
    seed = " ".join(seed.split()).lower()
    if not seed:
        return []
    cache_file = DATA_DIR / "seo_cache.json"
    cache = read_json(cache_file, {}, dict)
    key = f"{hl}:{seed}"
    if key in cache and time.time() - cache[key].get("t", 0) < CACHE_TTL:
        return cache[key]["v"][:limit]
    try:
        r = requests.get("https://suggestqueries.google.com/complete/search",
                         params={"client": "firefox", "ds": "yt", "hl": hl, "q": seed}, timeout=4)
        r.raise_for_status()
        out = [str(s) for s in r.json()[1] if str(s).lower() != seed][:limit]
    except Exception:
        return []
    try:
        cache[key] = {"t": time.time(), "v": out}
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_name(cache_file.name + ".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cache_file)
    except OSError:
        pass
    return out


def build_seo(api_key: str, meta: Dict, text_head: str, language: str = "") -> Dict:
    """Everything the post kit needs: names, handle, show, link, search phrases. Built once per video."""
    ent = extract_entities(api_key, meta, text_head)
    people = ent["people"]
    primary = next((p["name"] for p in people if p["role"] == "guest"), None) or (people[0]["name"] if people else "")
    hl = "hi" if language.startswith("hi") else "en"
    seeds = [primary] + ([ent["show"]] if ent["show"] and ent["show"] != primary else [])
    seeds += [f"{primary} {k}" for k in ent["keywords"][:1]] if primary else []
    phrases: List[str] = []
    for s in seeds[:3]:
        phrases += search_suggestions(s, hl)
    return {"people": people, "primary": primary, "show": ent["show"], "handle": handle_from_meta(meta),
            "source_title": str(meta.get("title") or ""), "url": str(meta.get("source") or meta.get("webpage_url") or ""),
            "keywords": ent["keywords"], "keywords_native": ent["keywords_native"],
            "phrases": list(dict.fromkeys(phrases))[:12], "language": language}


# ----------------------------------------------------------------------------- titles
def ensure_name(title: str, name: str, limit: int = 70) -> str:
    """The name must be in the title, early. Shortens the title (never the name) to fit."""
    title = " ".join(str(title).split())
    if not name or name.lower() in title.lower():
        return title[:limit]
    room = limit - len(name) - 2
    if len(title) > room:
        title = title[:room].rsplit(" ", 1)[0] if " " in title[:room] else title[:room]
        while " " in title and title.rsplit(" ", 1)[1].lower().strip(",:-|") in _DANGLING:      # never end on "...in the person you want to"
            title = title.rsplit(" ", 1)[0]
        title = title.rstrip(" ,:-|")
    return f"{name}: {title}"


def score_title(title: str, name: str, keywords: List[str]) -> int:
    t = title.lower()
    score = 0
    score += 3 if name and name.lower() in t[:45] else (1 if name and name.lower() in t else 0)
    score += 2 if 30 <= len(title) <= 65 else (-2 if len(title) > 80 else 0)
    score += 2 if (re.search(r"\d", title) or "?" in title or _POWER.search(title)) else 0
    score += 2 if any(k.lower() in t for k in keywords if k) else 0
    score -= 2 if any(len(w) > 4 and w.isupper() for w in title.split()) else 0
    score -= 1 if len(re.findall(r"[^\w\s,.:?!'\-|&%]", title)) > 1 else 0         # emoji clutter
    return score


def _camel(name: str) -> str:
    return "#" + "".join(w.capitalize() if w.isascii() else w for w in re.sub(r"[^\w\s]", "", name).split())


def apply_seo(kit: Dict, seo: Optional[Dict]) -> Dict:
    """Puts the names, credit, hashtags and search phrases into an existing post kit (AI-written or offline)."""
    if not seo or not (seo.get("primary") or seo.get("show")):
        return kit
    name, show, handle = seo.get("primary", ""), seo.get("show", ""), seo.get("handle", "")
    people = [p["name"] for p in seo.get("people", [])]
    kws = list(seo.get("keywords", [])) + list(seo.get("phrases", []))
    yt, ig = kit.setdefault("youtube", {}), kit.setdefault("instagram", {})

    titles = [ensure_name(t, name) for t in (yt.get("titles") or []) if str(t).strip()]
    yt["titles"] = sorted(dict.fromkeys(titles), key=lambda t: score_title(t, name, kws), reverse=True)[:5]

    tags = [t for t in (name and _camel(name), show and show != name and _camel(show)) if t]
    old = [t for t in (kit.get("hashtags_30") or []) if t.lower() not in {x.lower() for x in tags}]
    kit["hashtags_30"] = (tags + old)[:30]
    topical = [t for t in old if t.lower() not in ("#shorts", "#reels")]
    yt["hashtags_15"] = ["#shorts"] + tags + topical[: max(0, 4 - len(tags))]
    ig["hashtags_limit"] = (tags + topical)[: max(1, len(ig.get("hashtags_limit") or [None] * 5))]

    credit = []
    if people:
        credit.append("Featuring: " + ", ".join(people[:3]))
    if seo.get("source_title") or show:
        credit.append(f"Clip from: {seo.get('source_title') or show}" + (f" ({show}{' ' + handle if handle else ''})" if show else (f" ({handle})" if handle else "")))
    if seo.get("url", "").startswith("http"):
        credit.append(f"Full episode: {seo['url']}")
    desc = str(yt.get("description") or "")
    body, _, last = desc.rpartition("\n\n")
    if not last.lstrip().startswith("#"):
        body = desc
    if name and name.lower() not in body[:140].lower():
        body = f"{name}: {body}"
    body = re.sub(r"\n\nFrom: [^\n]*", "", body)                            # replaced by the fuller credit below
    yt["description"] = "\n\n".join(x for x in (body.strip(), "\n".join(credit), " ".join(yt["hashtags_15"])) if x)
    cap, _, cap_tags = str(ig.get("caption") or "").rpartition("\n\n")
    if not cap_tags.lstrip().startswith("#"):
        cap = str(ig.get("caption") or "")
    if name and name.lower() not in cap[:140].lower():
        cap = f"{name}: {cap}"
    ig["caption"] = "\n\n".join(x for x in (cap.strip(), f"Credit: {name or show} {handle}".strip() if (name or show) else "", " ".join(ig["hashtags_limit"])) if x)

    variants = []
    for n in people[:2] or [name]:
        variants += [n, f"{n} podcast", f"{n} clips", f"{n} shorts", f"{n} interview"]
    variants += [show, f"{show} podcast"] if show else []
    variants += [p.get("name_native", "") for p in seo.get("people", []) if p.get("name_native")] + list(seo.get("keywords_native", []))
    ordered = list(dict.fromkeys(v.strip() for v in variants + list(seo.get("phrases", [])) + list(seo.get("keywords", [])) + str(yt.get("tags_field") or "").split(",") if v and v.strip()))
    field = ""
    for t in ordered:                                                      # YouTube's tags field allows about 500 characters
        if len(field) + len(t) + 1 > 490:
            break
        field += ("," if field else "") + t
    yt["tags_field"] = field
    kit["seo"] = {"name": name, "show": show, "handle": handle}
    return kit
