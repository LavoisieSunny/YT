"""Offline transcript utilities adapted from kajisho5/transcription-skill:
- Phrase & fuzzy search (exact, NFKC/casefold normalized, fuzzy SequenceMatcher)
- Domain vocabulary initial_prompt builder & post-ASR corrections
- Timestamp validation (finite, non-negative, monotonic)
- Multi-format export (SRT, WebVTT, TXT, TSV)
- Quiet-point audio chunking for resumable long-form transcription
"""
from __future__ import annotations

import difflib
import math
import re
import unicodedata
import wave
from array import array
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

Word = Tuple[float, float, str]

_COMMON_WORDS = frozenset(
    "about above across after again against almost along already also although always among another answer anyone "
    "anything around because become been before being below between both could during every everyone everything "
    "first from further great have having here however into just know large last later least like little local long "
    "made make many might more most much must never next nothing other others over part people perhaps place point "
    "present problem program project question quite rather really right same second section several shall should "
    "since small some something speaker still study such system take talk than thank thanks that their them then "
    "there these they thing things think third this those three through time times today together topic total toward "
    "under until upon used using very want well were what when where whether which while whole will with within "
    "without work would year years".split()
)


def validate_words(words: Sequence[Word], duration: float = 0.0) -> List[Word]:
    """Ensure finite, non-negative, monotonic word timestamps; drop empty tokens."""
    out: List[Word] = []
    prev_end = 0.0
    max_t = float(duration) if duration and duration > 0 else 0.0
    for a, b, t in words:
        text = str(t or "").strip()
        if not text:
            continue
        fa, fb = float(a), float(b)
        if not (math.isfinite(fa) and math.isfinite(fb)):
            continue
        fa = max(0.0, fa)
        fb = max(fa + 0.02, fb)
        if max_t > 0:
            if fa >= max_t:
                continue
            fb = min(max_t, fb)
            if fb <= fa:
                continue
        if fa < prev_end - 0.05:
            fa = prev_end
            fb = max(fa + 0.02, fb)
        prev_end = fb
        out.append((round(fa, 3), round(fb, 3), text))
    return out


def build_initial_prompt(title: str = "", uploader: str = "", terms: Optional[Sequence[str]] = None,
                         max_chars: int = 400) -> str:
    """Extract proper nouns and domain terms from metadata to guide Whisper's decoder."""
    seen: set = set()
    picked: List[str] = []

    def _add(tok: str) -> None:
        clean = " ".join(tok.split()).strip(".,:;!?\"'()[]")
        if len(clean) < 3 or clean.lower() in _COMMON_WORDS:
            return
        k = clean.lower()
        if k not in seen:
            seen.add(k)
            picked.append(clean)

    for t in (terms or []):
        _add(str(t))
    if uploader:
        _add(uploader)
    for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9'’\-]{1,}", title or ""):
        if tok[0].isupper() or any(c.isdigit() for c in tok) or len(tok) >= 7:
            _add(tok)

    out = ""
    for item in picked:
        cand = f"{out}, {item}" if out else item
        if len(cand) > max_chars:
            break
        out = cand
    return out


def apply_corrections(words: Sequence[Word], corrections: Sequence[Dict[str, str]]) -> Tuple[List[Word], int]:
    """Apply deterministic {from -> to} post-ASR replacements while preserving word timestamps."""
    rules: List[Tuple[str, str, bool]] = []
    for c in corrections or []:
        src = str(c.get("from") or "").strip()
        dst = str(c.get("to") or "").strip()
        if not src or src == dst:
            continue
        substr = str(c.get("match") or "word").lower() == "substring"
        rules.append((src, dst, substr))
    if not rules:
        return list(words), 0

    out: List[Word] = []
    applied = 0
    for a, b, t in words:
        nt = t
        for src, dst, substr in rules:
            if substr:
                if src.lower() in nt.lower():
                    nt = re.sub(re.escape(src), dst, nt, flags=re.IGNORECASE)
                    applied += 1
            else:
                pat = rf"\b{re.escape(src)}\b"
                if re.search(pat, nt, flags=re.IGNORECASE):
                    nt = re.sub(pat, dst, nt, flags=re.IGNORECASE)
                    applied += 1
        out.append((a, b, nt))
    return out, applied


def _fold(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in nfkc if unicodedata.category(ch)[0] not in ("Z", "P", "C") and not ch.isspace())


def find_in_transcript(words: Sequence[Word], query: str, fuzzy: float = 0.0,
                       context_words: int = 5) -> List[Dict[str, Any]]:
    """Find every occurrence of `query` across word-level transcript (exact, normalized, or fuzzy)."""
    q_raw = " ".join((query or "").split())
    q_fold = _fold(q_raw)
    if not q_fold or not words:
        return []

    stream = ""
    char_to_word: List[int] = []
    for idx, (_, _, text) in enumerate(words):
        folded = _fold(text)
        if not folded:
            continue
        stream += folded
        char_to_word.extend([idx] * len(folded))

    if not stream:
        return []

    hits: List[Dict[str, Any]] = []
    used_spans: List[Tuple[int, int]] = []

    def _record(cs: int, ce: int, kind: str, ratio: float) -> None:
        wi = char_to_word[cs]
        wj = char_to_word[ce - 1]
        for ui, uj in used_spans:
            if not (wj < ui or wi > uj):
                return
        used_spans.append((wi, wj))
        c0 = max(0, wi - context_words)
        c1 = min(len(words), wj + context_words + 1)
        hits.append({
            "start": round(float(words[wi][0]), 3),
            "end": round(float(words[wj][1]), 3),
            "text": " ".join(words[k][2] for k in range(wi, wj + 1)),
            "context": " ".join(words[k][2] for k in range(c0, c1)),
            "word_start": wi,
            "word_end": wj,
            "match": kind,
            "ratio": round(ratio, 4),
        })

    # 1. Exact & normalized substring scan
    pos = 0
    q_nospace = re.sub(r"\s+", "", q_raw)
    while True:
        found = stream.find(q_fold, pos)
        if found < 0:
            break
        ce = found + len(q_fold)
        wi, wj = char_to_word[found], char_to_word[ce - 1]
        raw_span = "".join(words[k][2] for k in range(wi, wj + 1))
        kind = "exact" if re.sub(r"\s+", "", raw_span) == q_nospace else "normalized"
        _record(found, ce, kind, 1.0)
        pos = ce

    # 2. Optional fuzzy scan
    if fuzzy and 0.5 <= fuzzy <= 1.0 and len(q_fold) <= 64 and not hits:
        win = len(q_fold)
        step = max(1, win // 3)
        for i in range(0, max(1, len(stream) - win + 1), step):
            sub = stream[i:i + win]
            r = difflib.SequenceMatcher(None, q_fold, sub).ratio()
            if r >= fuzzy:
                _record(i, i + len(sub), "approximate", r)

    hits.sort(key=lambda h: h["start"])
    return hits


def _fmt_ts(sec: float, vtt: bool = False) -> str:
    ms = max(0, int(round(sec * 1000)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    sep = "." if vtt else ","
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def export_transcript(words: Sequence[Word], fmt: str = "srt", words_per_cue: int = 6) -> str:
    """Export word-level transcript to srt, vtt, txt, or tsv."""
    fmt = (fmt or "srt").lower().strip()
    if fmt == "txt":
        return " ".join(w[2] for w in words).strip()

    cues: List[Tuple[float, float, str]] = []
    buf: List[Word] = []
    for w in words:
        buf.append(w)
        if len(buf) >= words_per_cue or w[2].endswith((".", "!", "?", "।")) or (buf[-1][1] - buf[0][0] >= 3.5):
            cues.append((buf[0][0], buf[-1][1], " ".join(x[2] for x in buf)))
            buf = []
    if buf:
        cues.append((buf[0][0], buf[-1][1], " ".join(x[2] for x in buf)))

    if fmt == "tsv":
        return "\n".join(f"{s:.3f}\t{e:.3f}\t{t}" for s, e, t in cues)
    if fmt == "vtt":
        lines = ["WEBVTT", ""]
        for s, e, t in cues:
            lines.append(f"{_fmt_ts(s, vtt=True)} --> {_fmt_ts(e, vtt=True)}")
            lines.append(t)
            lines.append("")
        return "\n".join(lines)
    if fmt == "srt":
        lines = []
        for idx, (s, e, t) in enumerate(cues, 1):
            lines.append(str(idx))
            lines.append(f"{_fmt_ts(s)} --> {_fmt_ts(e)}")
            lines.append(t)
            lines.append("")
        return "\n".join(lines)
    raise ValueError(f"Unsupported transcript export format: {fmt}")


def split_audio_at_pauses(wav_path: Path, chunk_seconds: float = 600.0,
                          search_seconds: float = 60.0, window_seconds: float = 0.3) -> List[Tuple[float, float]]:
    """Split a 16-bit mono PCM WAV at quiet points near `chunk_seconds` intervals.
    Returns [(start_sec, end_sec), ...] covering the audio without gaps."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)
    if nframes == 0 or sr <= 0:
        return []
    samples = array("h")
    samples.frombytes(raw)
    if nch > 1:
        samples = samples[::nch]
    size = len(samples)
    step = int(chunk_seconds * sr)
    search = int(min(search_seconds, chunk_seconds * 0.2) * sr)
    window = max(1, int(window_seconds * sr))
    if step <= 0 or size <= step:
        return [(0.0, round(size / sr, 3))]

    bounds: List[Tuple[float, float]] = []
    start = 0
    while size - start > step:
        target = start + step
        low = max(start + step // 2, target - search)
        high = min(size - window, target + search)
        cut = target
        if high > low:
            energy = sum(float(samples[i]) * float(samples[i]) for i in range(low, low + window))
            best, best_k = energy, 0
            for k in range(1, high - low + 1):
                ov, iv = float(samples[low + k - 1]), float(samples[low + k + window - 1])
                energy += iv * iv - ov * ov
                if energy < best:
                    best, best_k = energy, k
            cut = low + best_k + window // 2
        bounds.append((round(start / sr, 3), round(cut / sr, 3)))
        start = cut
    if start < size:
        bounds.append((round(start / sr, 3), round(size / sr, 3)))
    return bounds
