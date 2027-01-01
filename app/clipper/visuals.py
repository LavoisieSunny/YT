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

from app.config import get_settings
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app.clipper.viral import GENERIC, STOP, build_segments, MODEL, URL
from app.utils.ffmpeg_utils import strip_emoji
from app.utils.sync_tools import Word

logger = logging.getLogger("clipper.visuals")

W, H = 1080, 960
ACCENT = {"keypoints": (255, 176, 32), "steps": (34, 211, 238), "compare": (244, 114, 182), "stat": (52, 211, 153),
          "quote": (251, 191, 36), "flow": (129, 140, 248)}
TAG = {"keypoints": "KEY POINTS", "steps": "STEP BY STEP", "compare": "VERSUS", "stat": "BY THE NUMBERS", "flow": "HOW IT CONNECTS"}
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


def _glow(img: Image.Image, color) -> Image.Image:
    """Two soft colour glows behind the content: a flat navy slab looks cheap, this looks designed."""
    layer = Image.new("RGB", (W, H), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.ellipse((-260, -300, 520, 480), fill=tuple(int(c * 0.55) for c in color))
    d.ellipse((W - 520, H - 420, W + 280, H + 340), fill=tuple(int(c * 0.40) for c in color))
    layer = layer.filter(ImageFilter.GaussianBlur(140))
    return Image.blend(img, Image.composite(layer, img, Image.new("L", (W, H), 255)), 0.55)


def _arrow(d, a, b, color, w=10):
    import math
    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    tip = b
    d.line([a, (tip[0] - 26 * math.cos(ang), tip[1] - 26 * math.sin(ang))], fill=color, width=w)
    d.polygon([tip, (tip[0] - 46 * math.cos(ang - 0.45), tip[1] - 46 * math.sin(ang - 0.45)),
               (tip[0] - 46 * math.cos(ang + 0.45), tip[1] - 46 * math.sin(ang + 0.45))], fill=color)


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
    if kind == "broll":                      # transparent headline that sits over the footage
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rectangle((0, H - 300, W, H), fill=(5, 8, 18, 190))
        f, lines = fit_text(d, card.get("title", ""), pick_font_path(card.get("title", "")), W - 120, 2, 88, 48)
        y = H - 150 - (len(lines) - 1) * f.size * 0.6
        for ln in lines:
            d.text((W // 2, y), ln, font=f, fill=(255, 255, 255), anchor="mm"); y += int(f.size * 1.2)
        img.save(out_path)
        return str(out_path)
    color = ACCENT.get(kind, ACCENT["keypoints"])
    alltext = " ".join([card.get("title", "")] + list(card.get("items", [])) + [card.get("caption", "")] +
                       [x for side in ("left", "right") for x in ([card.get(side, {}).get("label", "")] + list(card.get(side, {}).get("items", [])))])
    path = pick_font_path(alltext)
    img = _glow(_gradient(), color)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 14, H), fill=color)                                     # accent bar
    M = 70
    if kind == "quote":                                                        # poster-style punchline, key word lit up
        words = strip_emoji(card.get("title", "")).split()
        hl = re.sub(r"\W", "", str(card.get("hl", "")).lower())
        d.text((M, 70), "\u201c", font=_font(path, 300), fill=color)
        for size in range(100, 49, -6):
            f = _font(path, size); lines, cur = [], []
            for w in words:
                if cur and d.textlength(" ".join(cur + [w]), font=f) > W - 2 * M:
                    lines.append(cur); cur = []
                cur.append(w)
            lines.append(cur)
            if len(lines) <= 5:
                break
        y = 330 + max(0, (5 - len(lines)) * f.size * 0.55)
        for ln in lines:
            x = M
            for w in ln:
                lit = hl and re.sub(r"\W", "", w.lower()) == hl
                d.text((x, y), w, font=f, fill=color if lit else (255, 255, 255))
                x += d.textlength(w + " ", font=f)
            y += int(f.size * 1.25)
        return _save(img, out_path)
    _chip(d, (70, 56), TAG.get(kind, "KEY POINTS"), _font(path, 26), color)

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

    if kind == "flow":                                                         # cause -> effect -> result diagram
        items = (card.get("items", []) + [" ", " "])[:3] if len(card.get("items", [])) != 2 else card.get("items", [])
        bw, bh = 400, 150
        pos = ([(W // 2, body_top + 90), (W // 2, body_top + 470)] if len(items) == 2 else
               [(W // 2, body_top + 80), (W - M - bw // 2, body_top + 480), (M + bw // 2, body_top + 480)])
        if len(pos) == 2:
            _arrow(d, (W // 2, pos[0][1] + bh // 2 + 14), (W // 2, pos[1][1] - bh // 2 - 14), color)
        else:
            A, B, C = pos
            _arrow(d, (A[0] + 90, A[1] + bh // 2 + 14), (B[0] + 40, B[1] - bh // 2 - 14), color)
            _arrow(d, (B[0] - bw // 2 - 12, B[1]), (C[0] + bw // 2 + 12, C[1]), color)
            _arrow(d, (C[0] - 40, C[1] - bh // 2 - 14), (A[0] - 90, A[1] + bh // 2 + 14), color)
        for i, (cx, cy) in enumerate(pos):
            d.rounded_rectangle((cx - bw // 2, cy - bh // 2, cx + bw // 2, cy + bh // 2), radius=30, fill=(26, 34, 60), outline=color, width=4)
            f, ls = fit_text(d, items[i], path, bw - 50, 3, 44, 26)
            ty = cy - int((len(ls) - 1) * f.size * 1.15 / 2)
            for ln in ls:
                d.text((cx, ty), ln, font=f, fill=(245, 247, 255), anchor="mm"); ty += int(f.size * 1.15)
    elif kind == "steps":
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


# ----------------------------------------------------------------------------- AI visual director
def plan_cards(words: Sequence[Word], clip_dur: float, api_key: str = "", max_cards: int = 8) -> List[Dict]:
    """Explanatory beats for the bottom panel. No AI -> [] (full screen speaker)."""
    if not api_key or not words:
        return []
    from app.clipper.viral import llm_json, _num
    from app.clipper import playbook
    cfg = get_settings()
    # Always allow stock B-roll beats: uses Pexels/Pixabay if keyed, else zero-key Wikimedia/local B-roll fallback
    stock = True
    speech = " ".join((f"[{a:.0f}s] " if i % 8 == 0 else "") + t for i, (a, b, t) in enumerate(words))
    spoken = " ".join(t for _, _, t in words)
    heard = set(re.sub(r"\W", "", t.lower()) for _, _, t in words)
    prompt = (f"Direct the bottom visual panel of a {clip_dur:.0f}s vertical video, like a top podcast-clip editor. Plan up to {max_cards} beats, "
              "each 3-5 s, and NEVER the same kind twice in a row. Illustrate the IDEA, do not transcribe the speech. Kinds: "
              + ("broll (real footage: 'query' = 2-4 concrete filmable English words, 'title' = headline of max 5 words; use for about half the beats), " if stock else "")
              + "quote (the single sharpest line, copied EXACTLY from the speech, 5-12 words, as 'title', plus 'hl' = the one word to light up; at most 2 per video), "
              "flow (3 items, each max 22 chars, showing cause -> effect -> result the speaker actually described), "
              "steps (title + 2-3 items), compare (left/right, label + up to 2 items), stat (title = a number actually said, caption). "
              "Never invent facts or numbers. Hindi/Hinglish speech: on-screen text in Hinglish. Items max 30 chars, no emoji. "
              'JSON only: {"cards":[{"start":0,"kind":"flow","title":"","hl":"","items":[],"query":"","caption":"","left":{"label":"","items":[]},"right":{"label":"","items":[]}}]}\n\n' + playbook.prompt_block(("editing", "captions", "retention")) + speech)
    try:
        raw = sorted((x for x in llm_json(api_key, prompt, 60).get("cards", []) if isinstance(x, dict)), key=lambda x: _num(x.get("start")))[:max_cards]
    except Exception as e:
        logger.warning("AI visual plan failed: %s", e)
        return []
    out: List[Dict] = []
    quotes = 0
    for n, card in enumerate(raw):
        kind = card.get("kind")
        if kind not in ("broll", "quote", "flow", "steps", "compare", "stat") or (kind == "broll" and not stock):
            continue
        a = max(0.3, _num(card.get("start")))
        b = _num(raw[n + 1].get("start")) if n + 1 < len(raw) else clip_dur - 0.1
        if kind == "stat":                     # no invented numbers: every digit must have been spoken
            digits = re.findall(r"\d+", str(card.get("title", "")))
            if not digits or any(d not in re.findall(r"\d+", spoken) for d in digits):
                continue
        if kind == "quote":                    # must really be said, and at most twice
            qw = [re.sub(r"\W", "", w.lower()) for w in str(card.get("title", "")).split()]
            if quotes >= 2 or len(qw) < 4 or sum(w in heard for w in qw) < 0.8 * len(qw):
                continue
            quotes += 1
        items = [strip_emoji(str(x))[:38] for x in card.get("items", [])][:3]
        if kind == "flow" and len(items) < 2:
            continue
        card.update(title=strip_emoji(str(card.get("title", "")))[:(110 if kind == "quote" else 34)], start=a, end=b)
        parts = len(items) if kind == "steps" and items and (b - a) / len(items) >= 1.6 else 1
        for k in range(parts):                      # steps appear one at a time
            step = (b - a) / parts
            out.append(dict(card, items=items[:k + 1] if parts > 1 else items, start=a + k * step, end=a + (k + 1) * step, cont=k > 0))
    return out
