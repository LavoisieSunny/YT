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
from app.clipper.transcript_tools import split_audio_at_pauses, validate_words
from app.utils.ffmpeg_utils import ffmpeg_threads, probe, run_ffmpeg, safe_unlink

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
    f = CACHE_DIR / f"{key}.v2.json"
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
    tmp.replace(CACHE_DIR / f"{key}.v2.json")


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


def original_language(info: Dict) -> Optional[str]:
    """Language actually SPOKEN by the people on screen (not a YouTube auto-dub)."""
    audio = [f for f in (info.get("formats") or []) if f.get("acodec") not in (None, "none") and f.get("language")]
    if audio:
        best = max(audio, key=lambda f: f.get("language_preference") or -1)
        if (best.get("language_preference") or -1) > 0:
            return best["language"].split("-")[0]
    lang = info.get("language")
    return lang.split("-")[0] if lang else None


def _candidate_tracks(info: Dict, prefer: Optional[str]) -> List[Tuple[str, str, str]]:
    """Returns candidate (kind, lang, url) json3 tracks in priority order.
    Manual subtitles beat auto-captions; original audio transcripts (*-orig) beat translated."""
    target = prefer or original_language(info)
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
        if target:
            # ONLY the spoken (or requested) language. Never fall back to a translation: no track -> Whisper.
            order = sorted([k for k in bucket if k.split("-")[0] == target], key=lambda k: not k.endswith("-orig"))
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


def _chunk_cache_path(audio_id: str, idx: int, model_name: str, language: Optional[str], prompt: str) -> Path:
    sig = hashlib.sha1(f"{audio_id}|{idx}|{model_name}|{language or ''}|{prompt}".encode()).hexdigest()[:16]
    return CACHE_DIR / "chunks" / f"{sig}.json"


def transcribe_audio(path: str, model_name: str = "base", language: Optional[str] = None,
                     on_progress: Optional[Callable[[float], None]] = None,
                     initial_prompt: Optional[str] = None, chunk_seconds: float = 600.0,
                     offline: bool = False) -> Dict:
    """Local transcription with word timestamps, optional initial_prompt, and resumable quiet-point chunking."""
    from faster_whisper import WhisperModel          # ImportError is handled by the caller with a clear message
    prompt = (initial_prompt or "").strip()
    info_probe = probe(path)
    total = float(info_probe.get("duration") or 0.0)
    kw: Dict = {"language": language, "word_timestamps": True, "vad_filter": True,
                "beam_size": 1, "condition_on_previous_text": False}
    if prompt:
        kw["initial_prompt"] = prompt

    model = None
    temp_wav: Optional[Path] = None
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8",
                             cpu_threads=max(1, ffmpeg_threads()), local_files_only=offline)

        # Long recordings (> 1.5x chunk_seconds): split at quiet points & cache each chunk for resume
        if chunk_seconds > 0 and total > chunk_seconds * 1.5:
            p = Path(path)
            st = p.stat() if p.exists() else None
            audio_id = source_key(str(p), st.st_size if st else 0, st.st_mtime if st else 0.0)
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            temp_wav = CACHE_DIR / f"tmp_{audio_id}_{int(time.time() * 1000)}.wav"
            run_ffmpeg(["-i", str(p.resolve()), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                        str(temp_wav)], what="Audio prep for chunked transcription")
            chunks = split_audio_at_pauses(temp_wav, chunk_seconds=chunk_seconds)
            all_words: List[Word] = []
            det_lang = language or "en"
            (CACHE_DIR / "chunks").mkdir(parents=True, exist_ok=True)
            for idx, (cs, ce) in enumerate(chunks):
                cpath = _chunk_cache_path(audio_id, idx, model_name, language, prompt)
                chunk_words: Optional[List[Word]] = None
                if cpath.exists():
                    try:
                        cdata = json.loads(cpath.read_text(encoding="utf-8"))
                        chunk_words = [(float(a), float(b), str(t)) for a, b, t in cdata.get("words", [])]
                        det_lang = cdata.get("language") or det_lang
                    except Exception:
                        chunk_words = None
                if chunk_words is None:
                    cwav = CACHE_DIR / f"tmp_{audio_id}_c{idx}.wav"
                    try:
                        run_ffmpeg(["-ss", f"{cs:.3f}", "-t", f"{max(0.1, ce - cs):.3f}", "-i", str(temp_wav),
                                    "-c", "copy", str(cwav)], what=f"Chunk {idx + 1}/{len(chunks)}")
                        segments, info = model.transcribe(str(cwav), **kw)
                        det_lang = getattr(info, "language", det_lang) or det_lang
                        chunk_words = []
                        for seg in segments:
                            for w in (seg.words or []):
                                t = _clean(w.word)
                                if t and not _NOISE.match(t):
                                    chunk_words.append((round(cs + float(w.start), 3), round(cs + float(w.end), 3), t))
                        cpath.write_text(json.dumps({"words": chunk_words, "language": det_lang}, ensure_ascii=False), encoding="utf-8")
                    finally:
                        safe_unlink(cwav)
                all_words.extend(chunk_words)
                if on_progress:
                    on_progress(min(1.0, (idx + 1) / max(1, len(chunks))))
            return {"words": validate_words(all_words, duration=total), "language": det_lang, "source": "whisper_chunked"}

        segments, info = model.transcribe(path, **kw)
        total = float(getattr(info, "duration", 0) or total or 0)
        words: List[Word] = []
        for seg in segments:
            for w in (seg.words or []):
                t = _clean(w.word)
                if t and not _NOISE.match(t):
                    words.append((float(w.start), float(w.end), t))
            if on_progress and total:
                on_progress(min(1.0, float(seg.end) / total))
        return {"words": validate_words(words, duration=total), "language": getattr(info, "language", language or "en"), "source": "whisper"}
    finally:
        if temp_wav is not None:
            safe_unlink(temp_wav)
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


_COMMON = dict(p.split(":") for p in (
    "है:hai हैं:hain में:mein मैं:main नहीं:nahi हूँ:hoon हूं:hoon क्यों:kyun क्योंकि:kyunki यह:yeh ये:ye वह:woh वो:woh "
    "और:aur को:ko की:ki का:ka के:ke से:se पर:par तो:toh भी:bhi ही:hi था:tha थे:the थी:thi क्या:kya कि:ki हाँ:haan हां:haan "
    "यहाँ:yahan वहाँ:wahan आप:aap बहुत:bahut लिए:liye रहा:raha रही:rahi रहे:rahe जाता:jaata आता:aata "
    "बात:baat साथ:saath ज़िंदगी:zindagi लड़की:ladki लड़का:ladka आपको:aapko आपका:aapka आपकी:aapki").split())
_VOWEL_SIGNS = set(_MATRA)
_NUKTA, _VIRAMA = "\u093C", "\u094D"


def _word_to_latin(word: str) -> str:
    units = []                                   # [consonant, vowel, is_inherent_vowel, nasal]
    i, n = 0, len(word)
    while i < n:
        ch = word[i]
        if i + 1 < n and word[i + 1] == _NUKTA:
            ch = {"क": "q", "ज": "z", "फ": "f", "ड": "r", "ढ": "rh"}.get(ch, _CONS.get(ch, ch))
            i += 1
            cons = ch
        else:
            cons = _CONS.get(ch)
        if cons:
            nxt = word[i + 1] if i + 1 < n else ""
            if nxt == _VIRAMA:
                units.append([cons, "", False, ""]); i += 1
            elif nxt in _VOWEL_SIGNS:
                units.append([cons, _MATRA[nxt], False, ""]); i += 1
            else:
                units.append([cons, "a", True, ""])
        elif ch in _VOWELS:
            units.append(["", _VOWELS[ch], False, ""])
        elif ch in ("ं", "ँ") and units:
            units[-1][3] = "n"
        elif ch == "ः" and units:
            units[-1][3] = "h"
        elif "०" <= ch <= "९":
            units.append([str(ord(ch) - ord("०")), "", False, ""])
        elif not "\u0900" <= ch <= "\u097F":
            units.append([ch, "", False, ""])
        elif ch == "।":
            units.append([".", "", False, ""])
        i += 1
    # schwa deletion: final 'a' is silent; a middle one too in vowel-consonant-[a]-consonant-vowel (करना -> karna)
    last = len(units) - 1
    while last >= 0 and not units[last][0].isalpha() and not units[last][1]:
        last -= 1
    if last > 0 and units[last][2] and not units[last][3]:
        units[last][1] = ""
    if last > 0 and units[last][1] == "ee" and not units[last][3]:
        units[last][1] = "i"
    for k in range(last - 1, 0, -1):
        c, v, inherent, nasal = units[k]
        if inherent and not nasal and units[k - 1][1] and units[k + 1][0] and units[k + 1][1]:
            units[k][1] = ""
    return "".join(c + v + nz for c, v, _, nz in units)


def devanagari_to_hinglish(text: str) -> str:
    """Devanagari -> readable Hinglish. Word boundaries (and so timestamps) are preserved."""
    if not text or not any("\u0900" <= ch <= "\u097F" for ch in text):
        return text

    def conv(m):
        w = m.group(0)
        return _COMMON.get(w) or _word_to_latin(w)
    return re.sub(r"[\u0900-\u0963\u0966-\u097F]+", conv, text).replace("।", ".")
