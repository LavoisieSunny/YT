"""Offline title / description / hashtag generator (no model, ~0 MB RAM). All hashtags are lowercase."""
import re
import unicodedata
from collections import Counter
from typing import Dict, List, Optional

LIMITS = {"yt_title": 100, "yt_title_ideal": 60, "yt_hashtags": 15, "yt_tags_chars": 500,
          "ig_hook": 125, "ig_caption": 2200, "ig_hashtags": 5}   # ig_hashtags: make this a setting

STOP = set("""a an the and or but if so to of in on at for with from by is are was were be been it its this that these those
i you he she we they me my your our their his her them as not no do does did have has had will would can could should just
very really about into out up down over then than also more most some any all what when where who why how video clip
from here there get got one like song full new""".split())

NICHES = {
    "worship": {
        "tags": ["worship", "jesus", "christianmusic", "faith", "praise"],
        "titles": ["{k} | Worship Song That Will Bring You Peace", "{k} 🙏 Powerful Worship Moment",
                   "Listen To This {k} When You Feel Alone", "{k} | Let This Song Fill Your Heart"],
        "ig_hook": ["Play this when your heart feels heavy 🙏", "This one is for someone who needs hope today"],
    },
    "kids": {
        "tags": ["nurseryrhymes", "kidssongs", "toddlers", "kidslearning", "rhymesforkids"],
        "titles": ["{k} | Nursery Rhyme for Kids & Toddlers", "{k} Song 🎵 Fun Learning for Children",
                   "Sing Along: {k} | Kids Songs"],
        "ig_hook": ["Sing along with your little ones 🎶", "Your toddler will ask for this on repeat"],
    },
    "motivation": {
        "tags": ["motivation", "mindset", "success", "discipline", "inspiration"],
        "titles": ["{k}: The Truth Nobody Tells You", "Watch This Before You Give Up on {k}",
                   "{k} Changed How I Think (Listen Closely)"],
        "ig_hook": ["Save this for the day you want to quit", "Hear this before you scroll away"],
    },
    "general": {
        "tags": ["viral", "trending", "shorts", "reels", "fyp"],
        "titles": ["{k} (You Need To See This)", "The Moment That Changed {k}", "Wait For It: {k}"],
        "ig_hook": ["Watch till the end", "You won't expect this"],
    },
}


def _keep(ch: str) -> bool:
    # isalnum() drops Hindi vowel signs (category Mn/Mc) -> keep them explicitly
    return ch == "_" or ch.isalnum() or unicodedata.category(ch) in ("Mn", "Mc")


def clean_tag(s: str) -> str:
    t = "".join(ch for ch in (s or "").lower() if _keep(ch)).strip("_")
    return t if t and not t.isdigit() and 2 <= len(t) <= 30 else ""


def _words(text: str) -> List[str]:
    out, cur = [], []
    for ch in (text or "").lower() + " ":
        if _keep(ch) and ch != "_" and not ch.isdigit():
            cur.append(ch)
        else:
            if len(cur) >= 3:
                out.append("".join(cur))
            cur = []
    return out


def keywords(text: str, n: int = 8) -> List[str]:
    words = [w for w in _words(text) if w not in STOP]
    uni = Counter(words)
    bi = Counter(a + b for a, b in zip(words, words[1:]) if a != b)     # "holy holy" -> no junk "holyholy"
    ranked = [w for w, c in bi.most_common(3) if c >= 2] + [w for w, _ in uni.most_common(n)]
    out = []
    for w in ranked:
        if w not in out:
            out.append(w)
    return out[:n]


def _dedupe(tags: List[str], limit: int) -> List[str]:
    seen, out = set(), []
    for t in tags:
        c = clean_tag(t)
        if c and c not in seen:
            seen.add(c); out.append(c)
    return out[:limit]


def _fit(title: str, limit: int) -> str:
    title = re.sub(r"\s+", " ", title).strip()
    return title if len(title) <= limit else title[:limit - 1].rsplit(" ", 1)[0].rstrip(" |:-,") + "…"


def generate(topic: str, transcript: str = "", niche: str = "general", is_short: bool = True,
             extra_tags: Optional[List[str]] = None, ig_limit: int = LIMITS["ig_hashtags"]) -> Dict:
    n = NICHES.get(niche, NICHES["general"])
    kws = keywords(f"{topic} {topic} {transcript}")            # topic counted twice = weighted higher
    primary = (topic or (kws[0] if kws else "this")).strip()
    primary_title = primary.title() if primary.islower() else primary

    titles = [_fit(t.format(k=primary_title), LIMITS["yt_title"]) for t in n["titles"]]
    titles = [t for t in titles if len(t) <= 100]
    titles.sort(key=lambda t: (len(t) > LIMITS["yt_title_ideal"], abs(len(t) - 55)))   # prefer <= 60 chars (mobile)

    base = list(extra_tags or []) + kws[:5] + n["tags"]
    yt_tags = _dedupe(base + (["shorts"] if is_short else []), LIMITS["yt_hashtags"])
    yt_top3 = ([c for c in yt_tags if c == "shorts"] + [c for c in yt_tags if c != "shorts"])[:3] if is_short else yt_tags[:3]
    ig_tags = _dedupe(list(extra_tags or []) + kws[:2] + n["tags"][:2] + ["reels"], ig_limit)

    tags_csv, total = [], 0
    for t in yt_tags:                                           # YouTube "tags" field: 500 chars total
        if total + len(t) + 1 > LIMITS["yt_tags_chars"]:
            break
        tags_csv.append(t); total += len(t) + 1

    hook = n["ig_hook"][0]
    yt_desc = (f"{primary_title}\n\n{hook}\n\n" + " ".join("#" + t for t in yt_top3) +
               "\n\n" + " ".join("#" + t for t in yt_tags[:LIMITS["yt_hashtags"]]))[:5000]
    ig_caption = f"{hook}\n\n{primary_title}\n\n" + " ".join("#" + t for t in ig_tags)
    return {
        "youtube": {"titles": titles[:3], "description": yt_desc, "hashtags": ["#" + t for t in yt_tags],
                    "tags_field": ",".join(tags_csv)},
        "instagram": {"hook": hook[:LIMITS["ig_hook"]], "caption": ig_caption[:LIMITS["ig_caption"]],
                      "hashtags": ["#" + t for t in ig_tags]},
        "keywords": kws,
    }
