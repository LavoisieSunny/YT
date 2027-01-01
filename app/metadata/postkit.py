"""
The copy-paste POST KIT for one reel:  3 YouTube titles, 3 Instagram hook lines, YouTube description, Instagram caption
and a bank of 30 lowercase hashtags (+ the exact 15 / 5 subsets platforms actually use).
Offline by default; with a Claude key the wording is written by the model (validated + lowercased the same way).
"""
import json
import re
from collections import Counter
from typing import Dict, List, Optional, Sequence

import requests

from app.clipper.viral import GENERIC, MODEL, STOP, URL, hook_title_offline
from app.metadata.generator import NICHES, clean_tag

SUFFIX = {"general": ["tips", "explained", "lessons", "insights", "podcast", "clips", "facts", "advice"],
          "kids": ["forkids", "learning", "songs", "toddlers", "fun", "educational", "rhymes", "preschool"],
          "worship": ["worship", "prayer", "faith", "devotional", "gospel", "praise", "scripture", "blessed"],
          "motivation": ["motivation", "mindset", "success", "discipline", "growth", "habits", "wisdom", "inspiration"]}
BROAD = ["shorts", "reels", "viral", "fyp", "trending", "explore"]
CTA = {"general": "Follow for more clips like this.", "kids": "Subscribe for new songs every week.",
       "worship": "Share this with someone who needs it today.", "motivation": "Save this and follow for daily motivation."}


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[^\W\d_]{4,}", text.lower(), flags=re.UNICODE) if w not in STOP and w not in GENERIC]


def keywords(text: str, n: int = 12) -> List[str]:
    """Topic words: frequent, not generic, with a bonus for words that are capitalised mid-sentence (names, brands, places)."""
    counts = Counter(_words(text))
    caps = Counter(w.lower() for w in re.findall(r"(?<=[a-z,] )([A-Z][a-z]{3,})", text))
    scored = {w: c * (1 + 0.04 * min(len(w), 12)) + 1.5 * caps.get(w, 0) for w, c in counts.items()}
    return [w for w, _ in sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


def hashtag_bank(text: str, niche: str = "general", seeds: Sequence[str] = (), n: int = 30) -> List[str]:
    kws = keywords(text, 12)
    words = _words(text)
    bigrams = [a + b for (a, b), c in Counter(zip(words, words[1:])).most_common(12) if c >= 2 and a != b][:4]
    nt = NICHES.get(niche, NICHES["general"])["tags"]
    suffixes = SUFFIX.get(niche, SUFFIX["general"])
    longtail = [f"{kws[i]}{suffixes[i % len(suffixes)]}" for i in range(min(8, len(kws)))]
    ordered = list(seeds) + kws[:8] + bigrams + nt + longtail + kws[8:] + BROAD
    out, seen = [], set()
    for t in ordered:
        c = clean_tag(str(t))
        if c and c not in seen:
            seen.add(c); out.append(c)
    # pad from suffix-only tags if the video had very few distinct words
    for s in suffixes + nt:
        c = clean_tag(s)
        if len(out) >= n:
            break
        if c and c not in seen:
            seen.add(c); out.append(c)
    return ["#" + t for t in out[:n]]


def _cap(s: str) -> str:
    s = s.strip()
    return s[:1].upper() + s[1:]


def _takeaways(text: str, n: int = 3) -> List[str]:
    sents = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", text) if 4 <= len(s.split()) <= 24]
    scored = sorted(sents, key=lambda s: (len(_words(s)) / max(1, len(s.split())) + (0.3 if re.search(r"\d", s) else 0)), reverse=True)[:n]
    clean = lambda x: re.sub(r"^(?:first(?:ly)?|second(?:ly)?|third(?:ly)?|fourth|next|then|finally|lastly|and|but|so)[, ]+", "", x, flags=re.I)
    return [_cap(clean(s).rstrip(".")) for s in sorted(scored, key=sents.index)]


def _fit(t: str, n: int) -> str:
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= n else t[:n - 1].rsplit(" ", 1)[0].rstrip(" |:-,") + "…"


def build_postkit(hook_title: str, text: str, niche: str = "general", seeds: Sequence[str] = (),
                  ig_limit: int = 5, source_title: str = "") -> Dict:
    kws = keywords(text, 6)
    topic = _cap(kws[0]) if kws else "This"
    topic2 = " & ".join(_cap(k) for k in kws[:2]) if len(kws) > 1 else topic
    hook = (hook_title or hook_title_offline(text)).strip().rstrip("…")
    ords = len(re.findall(r"\b(first|second|third|fourth|step)\b", text, re.I))
    yt = [_fit(hook, 60),
          _fit(f"{topic2}: {hook}" if len(hook) < 38 else f"{topic2} — what nobody explains", 60),
          _fit(f"{ords if 2 <= ords <= 7 else 3} things about {topic.lower()} you need to hear" if ords >= 2 else f"Watch this before you decide on {topic.lower()}", 60)]
    yt = list(dict.fromkeys(t for t in yt if t))
    ig = [_fit(hook, 110), _fit(f"Save this if you care about {topic.lower()}", 110), _fit(f"Most people get {topic.lower()} wrong. Here's why.", 110)]
    ig = list(dict.fromkeys(ig))
    bank = hashtag_bank(text, niche, seeds, 30)
    take = _takeaways(text)
    cta = CTA.get(niche, CTA["general"])
    desc = f"{yt[0]}\n\n" + (("In this short:\n" + "\n".join("• " + t for t in take) + "\n\n") if take else "") + cta
    if source_title:
        desc += f"\n\nFrom: {source_title}"
    desc_tags = " ".join(["#shorts"] + [t for t in bank if t.lower() != "#shorts"][:4])   # 5 focused tags beat 15 diluted ones
    yt_description = f"{desc}\n\n{desc_tags}"
    ig_tags = bank[:max(1, ig_limit)]
    ig_caption = f"{ig[0]}\n\n" + ("\n".join("• " + t for t in take[:2]) + "\n\n" if take else "") + f"{cta}\n\n" + " ".join(ig_tags)
    return {"youtube": {"titles": yt, "description": yt_description, "hashtags_15": bank[:5], "pinned_comment": "What would you have done? Tell us below.", "tags_field": ",".join(t[1:] for t in bank)[:490]},
            "instagram": {"hooks": ig, "caption": ig_caption, "hashtags_limit": ig_tags},
            "hashtags_30": bank, "keywords": kws, "source": "offline"}


# ----------------------------------------------------------------------------- optional AI polish (Gemini or Claude)
GEMINI_POSTKIT_URL_TMPL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def build_postkit_ai(api_key: str = "", hook_title: str = "", text: str = "", niche: str = "general", seeds: Sequence[str] = (),
                     ig_limit: int = 5, source_title: str = "", provider: str = "auto", model: str = "", seo: Optional[Dict] = None) -> Dict:
    base = build_postkit(hook_title, text, niche, seeds, ig_limit, source_title)

    from app.config import get_settings
    settings = get_settings()

    gemini_key = (settings.get("gemini_api_key") or "").strip()
    anthropic_key = (settings.get("anthropic_api_key") or "").strip()
    gemini_model = model or settings.get("gemini_model") or "gemini-3.8-flash"
    anthropic_model = model or settings.get("anthropic_model") or MODEL

    effective_provider = provider
    effective_key = (api_key or "").strip()

    if not effective_key:
        if effective_provider == "gemini" and gemini_key:
            effective_key = gemini_key
        elif effective_provider == "anthropic" and anthropic_key:
            effective_key = anthropic_key
        else:
            if gemini_key:
                effective_provider, effective_key = "gemini", gemini_key
            elif anthropic_key:
                effective_provider, effective_key = "anthropic", anthropic_key

    if not effective_key:
        return base

    if effective_provider == "auto":
        if effective_key.startswith("sk-ant"):
            effective_provider = "anthropic"
        else:
            effective_provider = "gemini"

    niche_txt = {"worship": "worship / sermon", "kids": "kids songs", "motivation": "motivation"}.get(niche, "podcast clips")
    from app.clipper.playbook import prompt_block as _pb
    pb_block = _pb(("title", "description", "hashtags", "hook", "posting", "thumbnail"))
    seo_block = ""
    if seo and (seo.get("primary") or seo.get("show")):
        others = [p["name"] for p in seo.get("people", []) if p["name"] != seo.get("primary")]
        seo_block = (f"SEO FACTS (real, use them): main person in this clip: {seo.get('primary') or '-'}; also in the video: {', '.join(others) or '-'}; "
                     f"show/channel: {seo.get('show') or '-'} {seo.get('handle') or ''}; what people really search: {'; '.join(seo.get('phrases', [])[:8]) or '-'}.\n"
                     f"TITLE RULES: put the main person's name ({seo.get('primary') or seo.get('show')}) in the FIRST 40 characters of at least 3 of the 5 titles, "
                     "written naturally (e.g. 'Name on <topic>: <claim>'). Use the exact words people search. Description line 1 must hold the name and the main keyword.\n")
    prompt = f"""You are a YouTube Shorts and Instagram Reels growth editor for {niche_txt}. Write the posting kit for ONE vertical clip.
Language: same as the speech (Hindi speech -> Hinglish in Latin letters; English -> English). Be truthful: never promise what the clip does not show.
Clip hook: {hook_title}
{seo_block}{pb_block}Source: {source_title}
Transcript: {text[:2400]}
Rules:
- yt_titles: 5 options, each <=65 chars; vary the angle (claim, question, number, "why", named-person angle). The searchable topic keyword within the first 40 chars. A curiosity gap or bold claim the clip pays off. No ALL CAPS, at most one emoji.
- yt_description: <=600 chars. Line 1 = hook containing the keyword (it is all viewers see before 'more'). Then 2 short lines on what they will learn. Last line = one question that makes people comment. NO hashtags.
- ig_hooks: 3 scroll-stoppers <=110 chars. ig_caption: <=450 chars, strong first line, 2-3 short value lines, one save/share/follow call to action. NO hashtags.
- pinned_comment: one question to start replies, <=140 chars.
- hashtags: exactly 15, lowercase, no '#', most important first: 4 specific to this clip's topic, 4 for the audience/niche, 3 long-tail phrases, 2 broad, 2 in Hindi/Hinglish if the speech is Hindi. Never use #viral, #fyp, #trending or #follow.
Return ONLY JSON: {{"yt_titles":[],"ig_hooks":[],"yt_description":"","ig_caption":"","pinned_comment":"","hashtags":[]}}"""
    try:
        from app.clipper.viral import llm_json
        d = llm_json(effective_key, prompt, 45)
        source_label = "claude" if effective_key.startswith("sk-ant") else "gemini"
        tags, seen = [], set()
        for t in d.get("hashtags", []):
            cl = clean_tag(str(t))
            if cl and cl not in seen:
                seen.add(cl); tags.append("#" + cl)
        for t in base["hashtags_30"]:                                  # top up to 30 from the offline bank (tags field)
            if len(tags) >= 30:
                break
            if t not in tags:
                tags.append(t)
        titles = [_fit(str(t), 100) for t in d.get("yt_titles", []) if str(t).strip()][:3]
        hooks = [_fit(str(t), 125) for t in d.get("ig_hooks", []) if str(t).strip()][:3]
        if titles and hooks and d.get("yt_description"):
            topical = [t for t in tags if t.lower() not in ("#shorts", "#reels")]
            yt_tags = ["#shorts"] + topical[:4]                        # YouTube shows the first 3 above the title; more dilutes
            desc = str(d["yt_description"]).strip()[:700] + (f"\n\nFrom: {source_title}" if source_title else "") + "\n\n" + " ".join(yt_tags)
            cap = str(d.get("ig_caption", "")).strip()[:600] + "\n\n" + " ".join(topical[:max(1, ig_limit)])
            base.update(source=source_label, hashtags_30=tags[:30])
            base["youtube"].update(titles=titles, description=desc, hashtags_15=yt_tags, tags_field=",".join(t[1:] for t in topical)[:490],
                                   pinned_comment=str(d.get("pinned_comment", "")).strip()[:160])
            base["instagram"].update(hooks=hooks, caption=cap, hashtags_limit=topical[:max(1, ig_limit)])
    except Exception:
        pass                                                          # offline kit stays
    return base
