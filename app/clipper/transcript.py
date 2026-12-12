"""
Transcript acquisition for the clipper.

Order (fastest first):
  1. cache            - the same video is never transcribed twice
  2. YouTube captions - manual subtitles, else auto-captions (json3 = word timings). No model, no CPU, ~2 s.
  3. faster-whisper   - local, CPU int8.  Used for local files and videos without captions.
                        'base' ~300 MB RAM; loaded -> used -> deleted (8 GB friendly).
Everything returns the same shape:  {"words": [(start, end, text), ...], "language": "en", "source": "..."}
"""
import gc
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from app.config import DATA_DIR
from app.utils.ffmpeg_utils import ffmpeg_threads

logger = logging.getLogger("clipper.transcript")
Word = Tuple[float, float, str]

CACHE_DIR = DATA_DIR / "transcripts"
_NOISE = re.compile(r"^\[.*\]$|^[♪♫\-–—]+$")                      # [Music] [Applause] ♪


# ----------------------------------------------------------------------------- cache
_YT_ID = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")


def source_key(source: str, size: int = 0, mtime: float = 0.0) -> str:
    m = _YT_ID.search(source or "")
    if m:
        return "yt_" + m.group(1)
    return "f_" + hashlib.sha1(f"{source}|{size}|{int(mtime)}".encode()).hexdigest()[:16]


def load_cached(key: str) -> Optional[Dict]:
    f = CACHE_DIR / f"{key}.json"
    if not f.exists():
        return None
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        d["words"] = [(float(a), float(b), str(t)) for a, b, t in d["words"]]
        return d if d["words"] else None
    except Exception:
        return None


def save_cached(key: str, data: Dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_DIR / f"{key}.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_DIR / f"{key}.json")


def clear_cache() -> int:
    n = 0
    if CACHE_DIR.exists():
        for f in CACHE_DIR.glob("*.json"):
            f.unlink(missing_ok=True); n += 1
    return n


# ----------------------------------------------------------------------------- json3 parsing
def _clean(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").replace("\u200b", "")).strip()


def parse_json3(data: Dict) -> List[Word]:
    """YouTube json3 captions -> word list.
    Auto-captions: every seg is ONE word with tOffsetMs (first seg has no offset = 0)  -> exact word timing.
    Manual captions: one seg holding the whole line, no offsets                         -> words spread evenly over the event."""
    words: List[Word] = []
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs:
            continue
        t0 = ev.get("tStartMs", 0) / 1000.0
        dur = ev.get("dDurationMs", 0) / 1000.0
        toks = [(_clean(s.get("utf8", "")), s.get("tOffsetMs")) for s in segs]
        toks = [(t, o) for t, o in toks if t]
        if not toks:
            continue
        has_offsets = any(o is not None and o > 0 for _, o in toks)
        if has_offsets and len(toks) > 1:
            starts = [t0 + (o or 0) / 1000.0 for _, o in toks]
            for i, (txt, _) in enumerate(toks):
                nxt = starts[i + 1] if i + 1 < len(toks) else max(starts[i] + 0.3, t0 + dur)
                words.append((starts[i], min(nxt, starts[i] + 1.2), txt))
        else:
            parts = [w for t, _ in toks for w in t.split()]
            if not parts:
                continue
            dur = dur if dur > 0 else 0.35 * len(parts)
            step = dur / len(parts)
            for i, w in enumerate(parts):
                words.append((t0 + i * step, t0 + (i + 1) * step, w))
    words = [w for w in words if not _NOISE.match(w[2])]
    words.sort(key=lambda w: w[0])
    out: List[Word] = []                                              # drop rolling-caption duplicates
    for w in words:
        if out and abs(w[0] - out[-1][0]) < 0.04 and w[2] == out[-1][2]:
            continue
        if out and w[0] < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][0] + 0.05, w[0]), out[-1][2])
        out.append(w)
    return out


def _candidate_tracks(info: Dict, prefer: Optional[str]) -> List[Tuple[str, str, str]]:
    """Returns candidate (kind, lang, url) json3 tracks in priority order.
    Manual subtitles beat auto-captions; original audio transcripts (*-orig) beat translated."""
    langs: List[str] = []
    base_langs = [l for l in [prefer, info.get("language"), "hi", "en", "en-US"] if l]
    for l in base_langs:
        orig = f"{l}-orig"
        if orig not in langs:
            langs.append(orig)
        if l not in langs:
            langs.append(l)

    tracks: List[Tuple[str, str, str]] = []
    seen = set()
    for kind, bucket in (("youtube_captions", info.get("subtitles") or {}),
                         ("youtube_auto_captions", info.get("automatic_captions") or {})):
        # Any *-orig track in the bucket is the true spoken language: put it ahead of non-orig fallbacks
        orig_keys = [k for k in bucket if k.endswith("-orig")]
        if prefer:
            pref_keys = [k for k in langs if k.startswith(prefer) and k in bucket]
            order = pref_keys + orig_keys + [k for k in langs if k in bucket] + list(bucket.keys())
        else:
            order = orig_keys + [k for k in langs if k in bucket] + list(bucket.keys())
        for lang in order:
            for fmt in bucket.get(lang, []) or []:
                if fmt.get("ext") == "json3" and fmt.get("url"):
                    u = fmt["url"]
                    if u not in seen:
                        seen.add(u)
                        tracks.append((kind, lang, u))
    return tracks


def _pick_track(info: Dict, prefer: Optional[str]) -> Optional[Tuple[str, str, str]]:
    """returns top (kind, lang, url) of a json3 track. Manual subtitles beat auto-captions."""
    tracks = _candidate_tracks(info, prefer)
    return tracks[0] if tracks else None


def fetch_youtube_captions(url: str, prefer_lang: Optional[str] = None) -> Optional[Dict]:
    try:
        import yt_dlp
        import requests
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True, "js_runtimes": {"node": {}}}) as ydl:
            info = ydl.extract_info(url, download=False)
            tracks = _candidate_tracks(info or {}, prefer_lang)
            if not tracks:
                return None

            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
            for kind, lang, turl in tracks:
                raw = None
                try:
                    raw = ydl.urlopen(turl).read()
                except Exception:
                    pass
                if not raw:
                    try:
                        r = requests.get(turl, headers=headers, timeout=12)
                        if r.status_code == 200 and r.content:
                            raw = r.content
                    except Exception:
                        pass
                if not raw:
                    continue
                try:
                    words = parse_json3(json.loads(raw.decode("utf-8", "replace")))
                    if len(words) >= 20:
                        return {"words": words, "language": lang.split("-")[0], "source": kind}
                except Exception:
                    continue
            return None
    except Exception as e:
        logger.warning("YouTube captions unavailable: %s", e)
        return None


# ----------------------------------------------------------------------------- faster-whisper
def whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def transcribe_audio(path: str, model_name: str = "base", language: Optional[str] = None,
                     on_progress: Optional[Callable[[float], None]] = None) -> Dict:
    """Local transcription with word timestamps.  CPU int8, greedy decoding = fastest and lowest RAM."""
    from faster_whisper import WhisperModel          # ImportError is handled by the caller with a clear message
    model = None
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=max(1, ffmpeg_threads()))
        segments, info = model.transcribe(path, language=language, word_timestamps=True, vad_filter=True,
                                          beam_size=1, condition_on_previous_text=False)
        total = float(getattr(info, "duration", 0) or 0)
        words: List[Word] = []
        for seg in segments:
            for w in (seg.words or []):
                t = _clean(w.word)
                if t and not _NOISE.match(t):
                    words.append((float(w.start), float(w.end), t))
            if on_progress and total:
                on_progress(min(1.0, float(seg.end) / total))
        return {"words": words, "language": getattr(info, "language", language or "en"), "source": "whisper"}
    finally:
        del model
        gc.collect()


# ----------------------------------------------------------------------------- srt/vtt import (optional, for local videos)
_TS = re.compile(r"(\d+):(\d+):(\d+)[.,](\d+)\s*-->\s*(\d+):(\d+):(\d+)[.,](\d+)")


def parse_srt_vtt(text: str) -> List[Word]:
    """Lets the user provide their own subtitle file for a local video (cue text spread evenly over the cue)."""
    words: List[Word] = []
    blocks = re.split(r"\n\s*\n", text.replace("\r", ""))
    for b in blocks:
        lines = [l for l in b.split("\n") if l.strip()]
        for i, l in enumerate(lines):
            m = _TS.search(l)
            if m:
                g = [int(x) for x in m.groups()]
                s = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
                e = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
                parts = re.sub(r"<[^>]+>", "", " ".join(lines[i + 1:])).split()
                if parts and e > s:
                    step = (e - s) / len(parts)
                    words += [(s + k * step, s + (k + 1) * step, p) for k, p in enumerate(parts)]
                break
    return [w for w in words if not _NOISE.match(w[2])]


def words_in_range(words: List[Word], start: float, end: float) -> List[Word]:
    return [w for w in words if w[0] >= start - 0.01 and w[1] <= end + 0.3]


# ----------------------------------------------------------------------------- Devanagari -> Hinglish
_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f", "य़": "y",
}
_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e",
}
_MATRA = {
    "ा": "a", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}


def devanagari_to_hinglish(text: str) -> str:
    """Fast phonetic Devanagari -> Hinglish transliterator (preserves word boundaries & timestamps)."""
    if not text or not any("\u0900" <= ch <= "\u097F" for ch in text):
        return text
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        # Nukta consonants (2-char sequence)
        if nxt == "\u093C" and (ch + nxt) in _CONS:
            ch = ch + nxt
            i += 1
            nxt = text[i + 1] if i + 1 < n else ""
        if ch in _CONS:
            out.append(_CONS[ch])
            if nxt == "\u094D":  # halant (virama): suppress inherent 'a'
                i += 1
            elif nxt in _MATRA:
                out.append(_MATRA[nxt])
                i += 1
            elif nxt and nxt not in (" ", "\t", "\n", ".", ",", "!", "?", "।", ":", ";", "-", "\"", "'"):
                out.append("a")
        elif ch in _VOWELS:
            out.append(_VOWELS[ch])
        elif ch in ("ं", "ँ"):
            out.append("n")
        elif ch == "ः":
            out.append("h")
        elif ch == "।":
            out.append(".")
        elif "०" <= ch <= "९":
            out.append(str(ord(ch) - ord("०")))
        elif "\u0900" <= ch <= "\u097F":
            pass
        else:
            out.append(ch)
        i += 1
    return "".join(out)
