"""
Optional: better titles/captions from Google Gemini or Anthropic Claude API, with automatic fallback to the offline generator.
You paste your API key in Settings ("gemini_api_key" or "anthropic_api_key") or .env.
Everything the model returns is VALIDATED: hashtags forced to lowercase + cleaned, titles cut to platform limits.
"""
import json
import re
from typing import Dict, List, Optional

import requests

from app.metadata.generator import LIMITS, _fit, clean_tag, generate

ANTHROPIC_MODEL = "claude-haiku-4-5"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
GEMINI_DEFAULT_MODEL = "gemini-3.8-flash"
GEMINI_URL_TMPL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

NICHE_BRIEF = {
    "worship": "Christian worship / devotional content. Warm, reverent, hopeful. Never clickbait about God; no fake miracles.",
    "kids": "Nursery rhymes and learning for toddlers. Playful, simple words, parents are the buyers of the click.",
    "motivation": "Clips from long talks. Curiosity-driven but truthful to what is actually said.",
    "general": "General short-form video.",
}


def _prompt(topic: str, transcript: str, niche: str, ig_limit: int) -> str:
    return f"""You write YouTube + Instagram metadata for a short video.
Channel type: {NICHE_BRIEF.get(niche, NICHE_BRIEF['general'])}
Topic: {topic}
What is said/sung (may be empty): {transcript[:2500]}

Rules:
- 5 YouTube titles. Max 60 characters each (hard limit 100). Put the main keyword in the first 40 characters. No ALL CAPS words, no emoji spam (max 1), must be TRUE to the content.
- 1 Instagram hook line (max 110 characters) that stops the scroll.
- {ig_limit} Instagram hashtags and 12 YouTube hashtags. Lowercase, no spaces, mix 1-2 broad + the rest specific to the topic.
- Hashtags must be about the real content. No #fyp #viral spam.
Reply with ONLY valid JSON, no markdown:
{{"titles":["..."],"ig_hook":"...","ig_hashtags":["..."],"yt_hashtags":["..."]}}"""


def _parse(text: str) -> Optional[Dict]:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        return json.loads(text[text.index("{"): text.rindex("}") + 1])
    except Exception:
        return None


def _tags(raw, limit):
    out, seen = [], set()
    for t in raw or []:
        c = clean_tag(str(t))
        if c and c not in seen:
            seen.add(c); out.append("#" + c)
    return out[:limit]


def _call_gemini(key: str, model: str, prompt: str) -> Optional[Dict]:
    model_name = model or GEMINI_DEFAULT_MODEL
    url = GEMINI_URL_TMPL.format(model=model_name, key=key)
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json"}
    }
    r = requests.post(url, timeout=30, headers={"x-goog-api-key": key}, json=payload)
    r.raise_for_status()
    data = r.json()
    cands = data.get("candidates", [])
    if not cands:
        return None
    txt = cands[0].get("content", {}).get("parts", [{}])[0].get("text", "")
    return _parse(txt)


def _call_claude(key: str, model: str, prompt: str) -> Optional[Dict]:
    model_name = model or ANTHROPIC_MODEL
    r = requests.post(ANTHROPIC_URL, timeout=30, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"
    }, json={"model": model_name, "max_tokens": 700, "messages": [{"role": "user", "content": prompt}]})
    r.raise_for_status()
    return _parse("".join(b.get("text", "") for b in r.json().get("content", [])))


def generate_with_ai(api_key: str = "", topic: str = "", transcript: str = "", niche: str = "general",
                     is_short: bool = True, extra_tags: Optional[List[str]] = None,
                     ig_limit: int = LIMITS["ig_hashtags"],
                     provider: str = "auto", model: str = "") -> Dict:
    """Always returns the same shape as generator.generate(); `source` says which engine produced it."""
    base = generate(topic, transcript, niche, is_short, extra_tags=extra_tags, ig_limit=ig_limit)
    base["source"] = "offline"

    # Auto-resolve provider & key if not explicitly given
    from app.config import get_settings
    settings = get_settings()

    gemini_key = (settings.get("gemini_api_key") or "").strip()
    anthropic_key = (settings.get("anthropic_api_key") or "").strip()
    gemini_model = model or settings.get("gemini_model") or GEMINI_DEFAULT_MODEL
    anthropic_model = model or settings.get("anthropic_model") or ANTHROPIC_MODEL

    effective_provider = provider
    effective_key = api_key.strip()

    if not effective_key:
        if effective_provider == "gemini" and gemini_key:
            effective_key = gemini_key
        elif effective_provider == "anthropic" and anthropic_key:
            effective_key = anthropic_key
        else:
            # Auto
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

    prompt_text = _prompt(topic, transcript, niche, ig_limit)
    try:
        if effective_provider == "gemini":
            data = _call_gemini(effective_key, gemini_model, prompt_text)
            source_label = f"gemini ({gemini_model})"
        else:
            data = _call_claude(effective_key, anthropic_model, prompt_text)
            source_label = "claude"

        if not data:
            return base

        titles = [_fit(str(t), LIMITS["yt_title"]) for t in data.get("titles", []) if str(t).strip()][:5]
        yt, ig = _tags(data.get("yt_hashtags"), LIMITS["yt_hashtags"]), _tags(data.get("ig_hashtags"), ig_limit)
        if titles:
            base["youtube"]["titles"] = titles
        if yt:
            base["youtube"]["hashtags"] = yt
            base["youtube"]["tags_field"] = ",".join(t[1:] for t in yt)[:LIMITS["yt_tags_chars"]]
        if ig:
            hook = str(data.get("ig_hook") or base["instagram"]["hook"])[:LIMITS["ig_hook"]]
            base["instagram"].update(hook=hook, hashtags=ig, caption=(hook + "\n\n" + topic + "\n\n" + " ".join(ig))[:LIMITS["ig_caption"]])
        base["source"] = source_label
    except Exception:
        pass                                   # no internet / bad key / quota -> silently keep the offline result
    return base
