"""
Automatic visual panel ("diagram" cards) for the bottom half of a reel.

PLAN   : turn the clip's transcript into 3-5 timed cards - KEY POINTS, STEPS, COMPARE (A vs B) or a big STAT.
         Offline: rule-based (ordinals -> steps, "vs/instead of" -> compare, numbers -> stat, else key points).
         With a Claude key the same cards are written by the model (much cleaner wording).
RENDER : each card becomes a 1080x960 PNG (Pillow).  The reel renderer fades them in/out at the right seconds.
Cards never contain emoji (no glyphs), and every text is fitted/wrapped so nothing overflows.
"""
import json
import logging
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import requests
from PIL import Image, ImageDraw, ImageFont

from app.clipper.viral import GENERIC, STOP, build_segments, MODEL, URL
from app.utils.ffmpeg_utils import strip_emoji
from app.utils.sync_tools import Word

logger = logging.getLogger("clipper.visuals")

W, H = 1080, 960
ACCENT = {"keypoints": (255, 176, 32), "steps": (34, 211, 238), "compare": (244, 114, 182), "stat": (52, 211, 153)}
TAG = {"keypoints": "KEY POINTS", "steps": "STEP BY STEP", "compare": "VERSUS", "stat": "BY THE NUMBERS"}
BG_TOP, BG_BOT = (11, 15, 26), (20, 27, 48)
FILLER_LEAD = re.compile(r"^(?:(?:and|but|so|well|okay|ok|yeah|um|uh|like|then|now|see|look|right|i mean|you know|you see|basically|actually)[, ]+)+", re.I)
ORD = re.compile(r"\b(first(?:ly)?|second(?:ly)?|third(?:ly)?|fourth|step\s*\d|next|then|finally|lastly|number (?:one|two|three|four))\b", re.I)
VS = re.compile(r"\b(vs\.?|versus|instead of|rather than|compared (?:to|with)|the difference between|on the other hand|as opposed to)\b", re.I)
STAT = re.compile(r"(\$?\d[\d,\.]*\s?(?:%|percent|x\b|times|lakh|lakhs|crore|crores|million|billion|thousand|k\b|years?|months?|days?|hours?|minutes?|rupees?|dollars?)?)", re.I)


# ----------------------------------------------------------------------------- fonts
def _has_devanagari(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097F" for ch in text)


def _font_candidates(devanagari: bool) -> List[str]:
    env = os.environ.get("REELCRAFT_FONT", "")
    if devanagari:
        return [env, "C:/Windows/Fonts/NirmalaB.ttf", "C:/Windows/Fonts/Nirmala.ttf", "C:/Windows/Fonts/mangalb.ttf",
                "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf", "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
                "/System/Library/Fonts/Supplemental/DevanagariMT.ttc"]
    return [env, "C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]


def pick_font_path(text: str) -> Optional[str]:
    for c in _font_candidates(_has_devanagari(text)):
        if c and Path(c).exists():
            return c
    for c in _font_candidates(False):                                 # last resort (Devanagari glyphs may be missing)
        if c and Path(c).exists():
            return c
    return None


def _font(path: Optional[str], size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path, size) if path else ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default(size)


# ----------------------------------------------------------------------------- text helpers
def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> List[str]:
    lines, cur = [], ""
    for w in text.split():
        trial = (cur + " " + w).strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur); cur = w
    if cur:
        lines.append(cur)
    return lines


def fit_text(draw, text: str, path: Optional[str], max_w: int, max_lines: int, size: int, min_size: int = 26):
    """Largest font size (<= size) where the text wraps into <= max_lines lines; ellipsis only as a last resort."""
    text = strip_emoji(text).strip()
    s = size
    while s >= min_size:
        f = _font(path, s)
        lines = _wrap(draw, text, f, max_w)
        if len(lines) <= max_lines and all(draw.textlength(l, font=f) <= max_w for l in lines):
            return f, lines
        s -= 2
    f = _font(path, min_size)
    lines = _wrap(draw, text, f, max_w)[:max_lines]
    if lines:
        lines[-1] = lines[-1].rstrip(" .,;:") + "…"
    return f, lines


def _gradient() -> Image.Image:
    img = Image.new("RGB", (W, H), BG_TOP)
    px = ImageDraw.Draw(img)
    for y in range(H):
        t = y / (H - 1)
        px.line([(0, y), (W, y)], fill=tuple(int(BG_TOP[i] + (BG_BOT[i] - BG_TOP[i]) * t) for i in range(3)))
    return img


def _chip(draw, xy, text, font, color):
    x, y = xy
    tw = draw.textlength(text, font=font)
    draw.rounded_rectangle((x, y, x + tw + 44, y + 52), radius=26, fill=(color[0] // 6 + 14, color[1] // 6 + 14, color[2] // 6 + 20), outline=color, width=2)
    draw.text((x + 22, y + 26), text, font=font, fill=color, anchor="lm")


def _check(draw, cx, cy, r, color):
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color)
    draw.line([(cx - r * 0.45, cy + r * 0.02), (cx - r * 0.1, cy + r * 0.38), (cx + r * 0.5, cy - r * 0.34)], fill=(12, 16, 28), width=max(4, r // 4))


# ----------------------------------------------------------------------------- card renderers
def render_card(card: Dict, out_path: Path) -> str:
    kind = card.get("kind", "keypoints")
    color = ACCENT.get(kind, ACCENT["keypoints"])
    alltext = " ".join([card.get("title", "")] + list(card.get("items", [])) + [card.get("caption", "")] +
                       [x for side in ("left", "right") for x in ([card.get(side, {}).get("label", "")] + list(card.get(side, {}).get("items", [])))])
    path = pick_font_path(alltext)
    img = _gradient()
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 14, H), fill=color)                                     # accent bar
    _chip(d, (70, 56), TAG.get(kind, "KEY POINTS"), _font(path, 26), color)
    M = 70

    if kind == "stat":
        num = strip_emoji(card.get("title", "")).strip() or "—"
        f, lines = fit_text(d, num, path, W - 2 * M, 1, 250, 90)
        d.text((W // 2, 300), lines[0] if lines else num, font=f, fill=color, anchor="mm")
        d.rounded_rectangle((W // 2 - 120, 440, W // 2 + 120, 448), radius=4, fill=color)
        f2, l2 = fit_text(d, card.get("caption", "") or " ".join(card.get("items", [])), path, W - 2 * M - 40, 4, 62, 34)
        y = 520
        for ln in l2:
            d.text((W // 2, y), ln, font=f2, fill=(235, 238, 248), anchor="mm"); y += int(f2.size * 1.3)
        return _save(img, out_path)

    ft, tl = fit_text(d, card.get("title", ""), path, W - 2 * M, 2, 78, 44)
    y = 150
    for ln in tl:
        d.text((M, y), ln, font=ft, fill=(255, 255, 255)); y += int(ft.size * 1.18)
    body_top = max(y + 30, 300)

    if kind == "steps":
        items = card.get("items", [])[:4] or [" "]
        n = len(items); gap = 44
        bh = min(150, (H - body_top - 60 - gap * (n - 1)) // n)
        for i, txt in enumerate(items):
            top = body_top + i * (bh + gap)
            d.rounded_rectangle((M, top, W - M, top + bh), radius=26, fill=(26, 34, 60), outline=color, width=3)
            d.ellipse((M + 24, top + bh // 2 - 34, M + 92, top + bh // 2 + 34), fill=color)
            d.text((M + 58, top + bh // 2), str(i + 1), font=_font(path, 44), fill=(12, 16, 28), anchor="mm")
            f, ls = fit_text(d, txt, path, W - 2 * M - 150, 2, 46, 28)
            ty = top + bh // 2 - int(len(ls) * f.size * 1.2 / 2) + int(f.size * 0.6)
            for ln in ls:
                d.text((M + 120, ty), ln, font=f, fill=(240, 243, 252), anchor="lm"); ty += int(f.size * 1.2)
            if i < n - 1:                                                       # arrow to next step
                ax, ay = W // 2, top + bh + 6
                d.polygon([(ax - 22, ay), (ax + 22, ay), (ax, ay + gap - 12)], fill=color)
    elif kind == "compare":
        colw = (W - 2 * M - 90) // 2
        panel_bottom = min(H - 70, body_top + 470)
        for k, side in enumerate(("left", "right")):
            sd = card.get(side, {}) or {}
            x0 = M + k * (colw + 90)
            d.rounded_rectangle((x0, body_top, x0 + colw, panel_bottom), radius=28, fill=(26, 34, 60), outline=color if k == 0 else (148, 163, 184), width=3)
            fl, ll = fit_text(d, sd.get("label", ""), path, colw - 50, 2, 54, 30)
            yy = body_top + 36
            for ln in ll:
                d.text((x0 + colw // 2, yy), ln, font=fl, fill=color if k == 0 else (203, 213, 225), anchor="mt"); yy += int(fl.size * 1.2)
            yy += 18
            d.line([(x0 + 30, yy), (x0 + colw - 30, yy)], fill=(60, 72, 110), width=3); yy += 28
            for it in (sd.get("items") or [])[:3]:
                fi, li = fit_text(d, it, path, colw - 60, 3, 44, 26)
                for ln in li:
                    d.text((x0 + 30, yy), ln, font=fi, fill=(235, 238, 248)); yy += int(fi.size * 1.25)
                yy += 22
        cx, cy = W // 2, body_top + (panel_bottom - body_top) // 2
        d.ellipse((cx - 44, cy - 44, cx + 44, cy + 44), fill=color)
        d.text((cx, cy), "VS", font=_font(path, 40), fill=(12, 16, 28), anchor="mm")
    else:                                                                       # keypoints
        items = card.get("items", [])[:3] or [" "]
        n = len(items); gap = 34
        rh = min(190, (H - body_top - 60 - gap * (n - 1)) // n)
        for i, txt in enumerate(items):
            top = body_top + i * (rh + gap)
            d.rounded_rectangle((M, top, W - M, top + rh), radius=28, fill=(26, 34, 60))
            _check(d, M + 62, top + rh // 2, 32, color)
            f, ls = fit_text(d, txt, path, W - 2 * M - 160, 3, 52, 28)
            ty = top + rh // 2 - int((len(ls) - 1) * f.size * 1.2 / 2)
            for ln in ls:
                d.text((M + 120, ty), ln, font=f, fill=(240, 243, 252), anchor="lm"); ty += int(f.size * 1.2)
    return _save(img, out_path)


def _save(img: Image.Image, out_path: Path) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG", optimize=False)
    return str(out_path)


# ----------------------------------------------------------------------------- offline planner
def _content_words(text: str) -> List[str]:
    return [w for w in re.findall(r"[^\W\d_]{4,}", text.lower(), flags=re.UNICODE) if w not in STOP and w not in GENERIC]


def _short(phrase: str, max_words: int = 9, max_chars: int = 46) -> str:
    p = FILLER_LEAD.sub("", phrase.strip()).lstrip(" ,;:-—–")      # a leading comma would make the split below return ""
    p = re.split(r"[,;:—–]|\bbecause\b|\bwhich\b|\bwhen\b", p, maxsplit=1)[0].strip()
    allw = p.split()
    words = allw[:max_words]
    out = " ".join(words).strip(" .,!?-")
    cut = len(allw) > max_words
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0]; cut = True
    out = (out[:1].upper() + out[1:]) if out else ""
    return out + ("…" if cut and out else "")


def _sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?।])\s+", text) if len(s.split()) >= 3]


def _title_for(text: str) -> str:
    """A question becomes the title; otherwise the two most repeated topic words ('Money & Failure')."""
    first = (_sentences(text) or [text])[0]
    if first.rstrip().endswith("?") and len(first) <= 62:
        q = first.strip()
        return q[:1].upper() + q[1:]                                  # short question: keep it whole
    cw = [w for w, _ in Counter(_content_words(text)).most_common(6)]
    cw = sorted(cw[:2], key=lambda w: text.lower().find(w))
    if not cw:
        return "Key idea"
    return " & ".join(w[:1].upper() + w[1:] for w in cw)


def classify_and_build(text: str) -> Dict:
    sents = _sentences(text) or [text]
    ords = ORD.findall(text)
    vs = VS.search(text)
    if len(ords) >= 2:
        items = []
        for s in sents:
            if ORD.search(s):
                items.append(_short(ORD.sub("", s, count=1)))
        items = [i for i in items if i][:4]
        if len(items) >= 2:
            return {"kind": "steps", "title": "How it works" if len(items) > 2 else _title_for(text), "items": items}
    if vs:
        left, right = text[:vs.start()], text[vs.end():]
        L, R = _short(left[-60:], 4, 26) or "Before", _short(right[:60], 4, 26) or "After"
        return {"kind": "compare", "title": _title_for(text) + ": which one?",
                "left": {"label": L, "items": [_short(s) for s in _sentences(left)[-2:] if _short(s)][:2] or [L]},
                "right": {"label": R, "items": [_short(s) for s in _sentences(right)[:2] if _short(s)][:2] or [R]}}
    m = [x for x in STAT.finditer(text) if re.search(r"\d", x.group(0)) and (re.search(r"[%x$]|percent|times|lakh|crore|million|billion|thousand|k\b|years?|months?|rupees|dollars", x.group(0), re.I) or len(re.sub(r"\D", "", x.group(0))) >= 3)]
    if m:
        num = m[0].group(0).strip()
        sent = next((x for x in re.split(r"(?<=[.!?।])\s+", text) if num in x), text)
        cap = _short(re.sub(re.escape(num), "", sent, count=1), 10, 64)
        return {"kind": "stat", "title": num, "caption": cap or _title_for(text)}
    title = _title_for(text)
    tnorm = re.sub(r"\W+", " ", title.lower()).strip()
    pool = [x for x in sents if not re.sub(r"\W+", " ", x.lower()).strip().startswith(tnorm[:30])]   # do not repeat the title as a bullet
    pool = pool or sents
    ranked = sorted(pool, key=lambda s: len(_content_words(s)) / max(1, len(s.split())), reverse=True)[:3]
    items = [_short(x) for x in sorted(ranked, key=pool.index) if _short(x)][:3]
    return {"kind": "keypoints", "title": title, "items": items or [_short(text)]}


def plan_cards_offline(words: Sequence[Word], clip_dur: float, max_cards: int = 5, min_len: float = 5.5) -> List[Dict]:
    segs = build_segments(words)
    chunks: List[Dict] = []
    for s in segs:                                                           # greedy: each card covers >= min_len seconds of speech
        continues_list = bool(chunks) and bool(ORD.match(s["text"].strip())) and not re.match(r"(?i)^first", s["text"].strip())
        if chunks and (continues_list or chunks[-1]["end"] - chunks[-1]["start"] < min_len):
            chunks[-1]["end"] = s["end"]; chunks[-1]["text"] += " " + s["text"]
        else:
            chunks.append({"start": s["start"], "end": s["end"], "text": s["text"]})
    if len(chunks) > 1 and chunks[-1]["end"] - chunks[-1]["start"] < 3.0:
        chunks[-2]["end"] = chunks[-1]["end"]; chunks[-2]["text"] += " " + chunks[-1]["text"]; chunks.pop()
    while len(chunks) > max_cards:                                           # merge the two shortest neighbours
        k = min(range(len(chunks) - 1), key=lambda i: (chunks[i + 1]["end"] - chunks[i]["start"]))
        chunks[k]["end"] = chunks[k + 1]["end"]; chunks[k]["text"] += " " + chunks[k + 1]["text"]; del chunks[k + 1]
    cards = []
    for i, c in enumerate(chunks):
        card = classify_and_build(c["text"])
        start = c["start"] if i else max(0.8, c["start"] + 0.6)               # leave the opening seconds to the speaker + hook banner
        end = min(clip_dur - 0.2, (chunks[i + 1]["start"] if i + 1 < len(chunks) else c["end"] + 1.5))
        if end - start >= 2.5:
            card.update(start=round(start, 2), end=round(end, 2))
            cards.append(card)
    return cards


# ----------------------------------------------------------------------------- Claude planner (optional)
def plan_cards_llm(api_key: str, words: Sequence[Word], clip_dur: float, max_cards: int = 5) -> Optional[List[Dict]]:
    base = plan_cards_offline(words, clip_dur, max_cards)
    if not api_key or not base:
        return None
    chunks = []
    for k, c in enumerate(base):
        seg = " ".join(w[2] for w in words if c["start"] - 0.6 <= w[0] <= c["end"] + 0.3)
        chunks.append(f"[{k}] ({c['start']:.1f}s-{c['end']:.1f}s): {seg[:420]}")
    prompt = ("You design the bottom-half visual panel of a vertical short video. For each timed chunk of speech below, create ONE info card "
              "that explains the idea visually. If the speech is in Hindi or Hinglish, write ALL titles, items, and labels in crisp Hinglish (Roman script); otherwise use English. Texts must be very short and punchy.\n"
              "Allowed kinds: keypoints (title + up to 3 items), steps (title + 2-4 items in order), compare (title + left/right each with label + up to 2 items), "
              "stat (title = the number only, caption = what it means).\nLimits: title <= 30 chars, item <= 34 chars, label <= 22 chars, caption <= 60 chars. No emoji.\n\n"
              + "\n".join(chunks) + '\n\nReply ONLY with JSON: {"cards":[{"id":0,"kind":"keypoints","title":"...","items":["..."]}]}')
    try:
        if api_key.startswith("sk-ant"):
            r = requests.post(URL, timeout=40, headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                              json={"model": MODEL, "max_tokens": 1500, "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status()
            text = "".join(b.get("text", "") for b in r.json().get("content", []))
        else:
            from app.config import get_settings
            gmodel = get_settings().get("gemini_model") or "gemini-3.8-flash"
            gurl = f"https://generativelanguage.googleapis.com/v1beta/models/{gmodel}:generateContent"
            r = requests.post(gurl, timeout=40, headers={"x-goog-api-key": api_key}, json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"}
            })
            r.raise_for_status()
            cands_resp = r.json().get("candidates", [])
            text = cands_resp[0].get("content", {}).get("parts", [{}])[0].get("text", "") if cands_resp else ""
        if not text:
            return None
        text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
        data = json.loads(text[text.index("{"): text.rindex("}") + 1])
        out = []
        for it in data.get("cards", []):
            k = int(it["id"]); kind = it.get("kind")
            if not (0 <= k < len(base)) or kind not in ACCENT:
                continue
            card = {"kind": kind, "title": strip_emoji(str(it.get("title", "")))[:34], "start": base[k]["start"], "end": base[k]["end"]}
            if kind in ("keypoints", "steps"):
                card["items"] = [strip_emoji(str(x))[:38] for x in it.get("items", [])][: (3 if kind == "keypoints" else 4)]
                if not card["items"]:
                    continue
            elif kind == "compare":
                for side in ("left", "right"):
                    sd = it.get(side, {}) or {}
                    card[side] = {"label": strip_emoji(str(sd.get("label", "")))[:26], "items": [strip_emoji(str(x))[:38] for x in sd.get("items", [])][:2]}
            else:
                card["caption"] = strip_emoji(str(it.get("caption", "")))[:64]
            out.append(card)
        return out or None
    except Exception as e:
        logger.warning("LLM card planning failed (%s) - using offline cards", e)
        return None


def plan_cards(words: Sequence[Word], clip_dur: float, api_key: str = "", max_cards: int = 5) -> List[Dict]:
    return (plan_cards_llm(api_key, words, clip_dur, max_cards) if api_key else None) or plan_cards_offline(words, clip_dur, max_cards)
