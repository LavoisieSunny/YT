"""
Content-aware moment finder.

WHY THE OLD VERSION PICKED "RANDOM" PARTS
  It only measured loudness, so it could not tell a disclaimer, an ad read or small talk from a real insight.
THIS VERSION READS THE TRANSCRIPT
  1. split the speech into sentences/utterances (pauses + punctuation)
  2. build candidate clips that START at a sentence start and END at a sentence end
  3. throw away promos / disclaimers / intros / outros
  4. score each candidate: HOOK (first seconds), CLARITY (makes sense alone), VALUE (insight, numbers, story,
     emotion), FLOW (speech pace, fillers, audio energy), FOCUS (one topic)
  5. optional: Claude re-ranks the best candidates and writes the hook titles (better, but needs your API key)
The score is an ESTIMATE of short-form potential from the text - it cannot see the video or predict the algorithm.
"""
import json
import logging
import math
import re
from collections import Counter
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import requests

from app import jobs
from app.clipper import playbook

from app.utils.sync_tools import Word

logger = logging.getLogger("clipper.viral")

# ----------------------------------------------------------------------------- word lists
STOP = set("""a an the and or but if so to of in on at for with from by is are was were be been it its this that these those i you he she
we they me my your our their his her them as not no do does did have has had will would can could should just very really about into out up
down over then than also more most some any all what when where who why how here there get got one like yeah okay right know mean kind sort
thing things going gonna want need say said says""".split())

PROMO_STRONG = re.compile(
    r"(disclaimer|sponsor(ed)?|brought to you by|use (the )?(code|coupon)|promo code|discount code|link (is )?in the (description|bio)|"
    r"subscribe|hit the bell|bell icon|like (and|&) share|like, share|thanks for watching|thank you for watching|"
    r"don't forget to (like|subscribe)|follow us|follow me on|check out (my|our) (channel|course|website)|"
    r"views expressed|opinions expressed|no (offence|offense) (is )?intended|private limited|all rights reserved|"
    r"does not (intend|constitute)|for (general )?information(al)? (purposes )?only|terms and conditions)", re.I)
PROMO_WEAK = re.compile(r"\b(welcome (back )?to|today's (episode|video|guest)|in this (episode|video)|before we (begin|start|get started)|"
                        r"introduce|my guest|joining us|stay tuned|coming up|without further ado)\b", re.I)

# generic spoken-English words that are never good topics / hashtags (kept separate from STOP so scoring is unchanged)
GENERIC = set("""never always because people person stay stays staying entire whole every everything everyone everybody something anything nothing
someone anyone nobody still after before again during while though although since until between among against around through across
other others another such same different many much more most less least several enough almost already maybe perhaps probably actually
really truly simply exactly definitely certainly basically literally honestly generally usually often sometimes today tomorrow yesterday
always first second third fourth last next finally lastly start started starting stop stopped begin began take took taken taking make made
making give gave given giving come came coming goes went gone doing done think thought thinking feel felt feeling look looked looking
tell told telling talk talked talking speak spoke speaking show showed shown showing keep kept keeping seem seems seemed become became
becomes believe believed understand understood happen happened happens happening matter matters able able better best worse worst
little bigger smaller still ever even only just quite rather pretty very real good great bad nice well long short high low right wrong
true false sure different possible important necessary able need needs needed want wants wanted like likes liked love loved hate hated
know knows knew known mean means meant guess guessed remember remembered understand place places time times year years month months
week weeks hour hours minute minutes moment moments life lives world thing things way ways part parts kind kinds sort sorts lot lots
bit bits point points case cases fact facts reason reasons idea ideas problem problems question questions answer answers""".split())

CONTINUATION = {"and", "but", "so", "because", "which", "that", "or", "then", "also", "cause", "plus", "anyway", "however", "yet"}
DANGLING = {"this", "that", "it", "they", "he", "she", "those", "these", "them", "him", "her"}
Q_START = {"how", "why", "what", "when", "who", "which", "is", "are", "do", "does", "did", "can", "will", "would", "should", "have", "ever"}
HOOK_WORDS = {"never", "nobody", "everyone", "stop", "mistake", "mistakes", "wrong", "myth", "truth", "secret", "actually", "biggest",
              "worst", "best", "only", "nothing", "everything", "always", "hardest", "easiest", "lie", "lies", "scared", "afraid",
              "regret", "dangerous", "shocking", "unbelievable", "crazy", "insane",
              # Hinglish / Hindi
              "kyun", "kaise", "kya", "sach", "galti", "raaz", "kabhi", "koi", "क्यों", "कैसे", "क्या", "सच", "गलती", "राज़", "कभी"}
IMPERATIVE = {"listen", "imagine", "look", "remember", "think", "consider", "picture", "stop", "start", "try", "ask", "here's", "heres"}
VALUE_LIST = {"first", "second", "third", "step", "rule", "tip", "lesson", "reason", "principle", "formula", "habit", "framework"}
VALUE_EXPLAIN = {"because", "means", "reason", "example", "instance", "therefore", "why", "result", "cause", "difference", "how"}
VALUE_INSIGHT = {"realize", "realised", "realized", "learn", "learned", "learnt", "truth", "mistake", "secret", "key", "important",
                 "principle", "understand", "discovered", "changed", "matters", "problem", "solution"}
EMOTION = {"love", "fear", "hate", "afraid", "angry", "proud", "cry", "cried", "pain", "struggle", "struggled", "failed", "failure",
           "lost", "alone", "happy", "sad", "scared", "dream", "dreams", "hope", "regret", "grateful", "ashamed"}
FILLERS = {"um", "uh", "umm", "uhh", "erm", "hmm", "basically", "literally", "actually", "honestly"}

# Hindi equivalents, so a Hindi transcript is not scored as "no value"
VALUE_LIST |= {"पहला", "पहली", "दूसरा", "दूसरी", "तीसरा", "नियम", "तरीका", "कारण"}
VALUE_EXPLAIN |= {"क्योंकि", "मतलब", "इसलिए", "उदाहरण", "फर्क", "यानी"}
VALUE_INSIGHT |= {"सच", "गलती", "राज़", "समझ", "सीखा", "ज़रूरी", "जरूरी", "समस्या"}
EMOTION |= {"प्यार", "डर", "गुस्सा", "दर्द", "अकेला", "खुश", "दुख", "सपना", "उम्मीद"}
CONTINUATION |= {"और", "लेकिन", "तो", "क्योंकि", "पर", "या", "फिर"}

_NUM = re.compile(r"\d")


def _norm(w: str) -> str:
    return re.sub(r"[^\w'\u0900-\u0963]", "", w.lower(), flags=re.UNICODE)


# ----------------------------------------------------------------------------- segmentation
def build_segments(words: Sequence[Word], gap: float = 0.55, max_words: int = 22) -> List[Dict]:
    """Utterances: split at pauses, sentence punctuation, or when too long."""
    segs: List[Dict] = []
    cur: List[Word] = []
    prev_punct = True
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = w[2].rstrip().endswith((".", "?", "!", "।", "…"))
        if nxt is None or end_punct or (nxt[0] - w[1]) >= gap or len(cur) >= max_words:
            segs.append({"start": cur[0][0], "end": cur[-1][1], "words": cur, "text": " ".join(x[2] for x in cur),
                         "gap_before": (cur[0][0] - words[i - len(cur)][1]) if i - len(cur) >= 0 else 9.0,
                         "gap_after": (nxt[0] - cur[-1][1]) if nxt else 9.0, "punct_end": end_punct,
                         "prev_punct": prev_punct})
            prev_punct = end_punct
            cur = []
    return segs


# ----------------------------------------------------------------------------- features
def hook_score(text: str, first_seg_words: int) -> float:
    toks = [_norm(w) for w in text.split()]
    first = toks[0] if toks else ""
    s = 0.0
    if "?" in text or first in Q_START:
        s += 0.35
    if _NUM.search(text):
        s += 0.20
    if any(w in HOOK_WORDS for w in toks):
        s += 0.25
    if "you" in toks or "your" in toks:
        s += 0.10
    if first in IMPERATIVE:
        s += 0.15
    if first_seg_words <= 16:
        s += 0.10
    if first in CONTINUATION or first in DANGLING:
        s -= 0.20                                   # starts mid-thought: weak hook
    return max(0.0, min(1.0, s))


def value_score(toks: List[str], text: str) -> float:
    n = max(1, len(toks))
    hits = sum(1 for w in toks if w in VALUE_LIST) * 1.5
    hits += sum(1 for w in toks if w in VALUE_EXPLAIN)
    hits += sum(1 for w in toks if w in VALUE_INSIGHT) * 1.5
    hits += sum(1 for w in toks if w in EMOTION)
    hits += len(_NUM.findall(text)) * 0.5
    hits += len(re.findall(r"\b(when i|i was|one day|my (father|mother|friend|wife|husband|boss))\b", text.lower())) * 2
    return min(1.0, (hits / n * 100) / 12.0)


def flow_score(toks: List[str], dur: float, energy: Optional[float]) -> float:
    wps = len(toks) / max(dur, 1)
    pace = 1.0 - min(1.0, abs(wps - 2.8) / 2.0)
    filler = sum(1 for w in toks if w in FILLERS) / max(1, len(toks))
    s = pace - min(0.3, filler * 3)
    if energy is not None:
        s = 0.7 * s + 0.3 * energy
    return max(0.0, min(1.0, s))


def focus_score(toks: List[str]) -> float:
    content = [w for w in toks if len(w) >= 4 and w not in STOP]
    if len(content) < 8:
        return 0.2
    top3 = sum(c for _, c in Counter(content).most_common(3))
    return min(1.0, top3 / len(content) * 4.0)


def clarity_score(first: Dict, last: Dict) -> float:
    s = 0.15
    f0 = _norm(first["words"][0][2]) if first["words"] else ""
    if first["gap_before"] >= 0.5 or first["prev_punct"]:
        s += 0.35                                   # the clip starts right after a finished thought
    if f0 not in CONTINUATION:
        s += 0.25
    if f0 in DANGLING:
        s -= 0.15
    if last["punct_end"] or last["gap_after"] >= 0.8:
        s += 0.25
    return max(0.0, min(1.0, s))


def promo_hits(text: str) -> Tuple[int, int]:
    return len(PROMO_STRONG.findall(text)), len(PROMO_WEAK.findall(text))


# ----------------------------------------------------------------------------- candidates
def generate_candidates(segs: List[Dict], target: float, total_dur: float,
                        energy_at: Optional[Callable[[float, float], float]] = None) -> List[Dict]:
    min_len, max_len = min(12.0, target), min(180.0, target)
    # pre-compute per-segment promo flags so a whole region around a disclaimer is excluded
    bad = []
    for i, s in enumerate(segs):
        strong, weak = promo_hits(s["text"])
        bad.append(strong >= 1)
    cands: List[Dict] = []
    # Hindi auto-captions often carry no punctuation: then any utterance end may close a clip
    unpunctuated = sum(s["punct_end"] for s in segs) < 0.05 * max(1, len(segs))
    for i, first in enumerate(segs):
        ends: List[Tuple[int, float]] = []
        j = i
        while j < len(segs):
            dur = segs[j]["end"] - first["start"]
            if dur > max_len:
                break
            if dur >= min_len and (unpunctuated or segs[j]["punct_end"] or segs[j]["gap_after"] >= 0.8):
                ends.append((j, dur))
            j += 1
        for jj, dur in ends[:8]:                                   # every natural end point is its own candidate
            win = segs[i:jj + 1]
            text = " ".join(s["text"] for s in win)
            strong, weak = promo_hits(text)
            if strong >= 1 or weak >= 3 or any(bad[i:jj + 1]):
                continue                                          # promo / disclaimer / intro chatter: never a clip
            toks = [_norm(w) for s in win for _, _, w in s["words"]]
            head = " ".join(s["text"] for s in win[:2])
            h = hook_score(head, len(win[0]["words"]))
            v = value_score(toks, text)
            en = energy_at(first["start"], segs[jj]["end"]) if energy_at else None
            f = flow_score(toks, dur, en)
            c = clarity_score(first, segs[jj])
            fo = focus_score(toks)
            raw = 0.34 * h + 0.20 * c + 0.22 * v + 0.14 * f + 0.10 * fo
            raw *= 0.45 + 0.55 * min(1.0, v / 0.30)                # no insight / story / numbers = never a "strong" clip
            if weak >= 1:
                raw *= 0.85
            if first["start"] < 45:
                raw *= 0.6                                        # cold-open / intro zone
            if segs[jj]["end"] > total_dur - 60:
                raw *= 0.7                                        # outro zone
            cands.append({"start": first["start"], "end": segs[jj]["end"], "duration": dur, "text": text, "raw": raw,
                          "hook": h, "value": v, "flow": f, "clarity": c, "focus": fo, "i": i, "j": jj,
                          "words": [w for s in win for w in s["words"]]})
    return cands


def pick_top(cands: List[Dict], n: int, min_gap: float = 5.0) -> List[Dict]:
    out: List[Dict] = []
    for c in sorted(cands, key=lambda x: x["raw"], reverse=True):
        if len(out) >= n:
            break
        if any(c["start"] < o["end"] + min_gap and c["end"] > o["start"] - min_gap for o in out):
            continue
        out.append(c)
    return out


def reason_for(c: Dict) -> str:
    bits = []
    if c["hook"] >= 0.45:
        bits.append("strong opening line")
    if c["clarity"] >= 0.75:
        bits.append("makes sense on its own")
    if c["value"] >= 0.45:
        bits.append("packed with insight / numbers / story")
    elif c["value"] >= 0.25:
        bits.append("some concrete value")
    if c["flow"] >= 0.6:
        bits.append("good speaking pace")
    if c["focus"] >= 0.6:
        bits.append("sticks to one topic")
    return ("Why: " + ", ".join(bits) + ".") if bits else "Why: decent standalone segment, weaker hook - consider editing the title."


def tier_for(rating: int) -> Tuple[str, str]:
    if rating >= 85:
        return "Top Pick", "badge-viral"
    if rating >= 70:
        return "Strong", "badge-high"
    if rating >= 55:
        return "Decent", "badge-strong"
    return "Weak", "badge-good"


# ----------------------------------------------------------------------------- hook title (offline)
def hook_title_offline(text: str, max_chars: int = 60) -> str:
    sents = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", text) if s.strip()]
    if not sents:
        return text[:max_chars]
    # prefer the first sentence that is a question / has a hook word, among the first 3; else the first
    def score(s):
        toks = [_norm(w) for w in s.split()]
        return hook_score(s, len(toks)) - (0.15 if len(s) > 90 else 0)
    # the banner shows in the first 3 s, so it must match what is said first: the opening sentence gets a bonus
    best = max(sents[:2], key=lambda s: score(s) + (0.15 if s is sents[0] else 0.0))
    best = re.sub(r"^(and|but|so|because|well|okay|ok|yeah|um|uh)[, ]+", "", best, flags=re.I).strip()
    if len(best) <= max_chars:
        return best[:1].upper() + best[1:]
    cut = best[:max_chars].rsplit(" ", 1)[0].rstrip(",;:-")
    return (cut[:1].upper() + cut[1:]) + "…"


# ----------------------------------------------------------------------------- optional LLM re-rank (Claude)
MODEL = "claude-haiku-4-5"          # default; Settings "anthropic_model" overrides
URL = "https://api.anthropic.com/v1/messages"


def _llm_prompt(cands: List[Dict], niche_hint: str) -> str:
    items = "\n\n".join(f"[{k}] ({int(c['start'])}s-{int(c['end'])}s)\n{c['text'][:1600]}\nAFTER THE CLIP (not included): {c.get('after', '')[:250]}" for k, c in enumerate(cands))
    return f"""You are an expert short-form video editor (YouTube Shorts / Instagram Reels).
Below are candidate segments cut from one long video{(' (' + niche_hint + ')') if niche_hint else ''}.
Rate each for STANDALONE viral potential. Be VERY STRICT:
- Boring small-talk, vague filler, greetings, or slow rambling MUST score 25-55.
- Only score 80+ if there is a sharp hook in the first 3 seconds, a concrete insight/story/secret/number, or high emotional punch.
- Write a punchy hook title (max 55 chars, truthful to what is said). If the segment is Hindi/Hinglish, write the hook title in crisp Hinglish (Roman script).

{items}

Reply ONLY with JSON (no markdown): {{"clips":[{{"id":0,"score":0-100,"hook_title":"...","reason":"max 140 chars"}}]}}"""


PAYOFF_RULE = ('Also return "payoff": true or false in every item. True only if the answer or punchline is INSIDE '
               'the clip, not only in the AFTER THE CLIP text.')


def llm_rerank(api_key: str, cands: List[Dict], niche_hint: str = "", timeout: int = 45) -> Optional[Dict[int, Dict]]:
    if not api_key or not cands:
        return None
    prompt = _llm_prompt(cands, niche_hint) + "\n" + PAYOFF_RULE
    try:
        if api_key.startswith("sk-ant"):
            r = requests.post(URL, timeout=timeout, headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                              "content-type": "application/json"},
                              json={"model": MODEL, "max_tokens": 1800, "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status()
            text = "".join(b.get("text", "") for b in r.json().get("content", []))
        else:
            from app.config import get_settings
            gmodel = get_settings().get("gemini_model") or "gemini-3.8-flash"
            gurl = f"https://generativelanguage.googleapis.com/v1beta/models/{gmodel}:generateContent"
            r = requests.post(gurl, headers={"x-goog-api-key": api_key}, timeout=timeout, json={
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
        out: Dict[int, Dict] = {}
        for it in data.get("clips", []):
            k = int(it["id"])
            if 0 <= k < len(cands):
                out[k] = {"score": max(0, min(100, int(it["score"]))), "hook_title": str(it.get("hook_title", ""))[:70].strip(),
                          "reason": str(it.get("reason", ""))[:160].strip(),
                          "payoff": str(it.get("payoff", True)).lower() != "false"}
        return out or None
    except Exception as e:
        logger.warning("LLM re-rank failed (%s) - using offline scores", e)
        return None


# ----------------------------------------------------------------------------- main entry
def _num(v, default: float = 0.0) -> float:
    """The model sometimes answers 'curiosity' or '8/10' where a number belongs: never let that crash the run."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?", str(v))
    return float(m.group()) if m else default


def _as_dict(obj) -> Dict:
    """A bare list (some models skip the wrapper object) is wrapped under the key the caller expects."""
    if isinstance(obj, dict):
        return obj
    first = next((x for x in obj if isinstance(x, dict)), {}) if isinstance(obj, list) else {}
    key = "clips" if "start_id" in first else "ranked" if ("score" in first and "id" in first) else "cards" if "kind" in first else "items"
    return {key: [x for x in obj if isinstance(x, dict)]}


def _salvage(t: str) -> str:
    """A cut-off answer: keep everything up to the last complete element and close the brackets."""
    stack, in_str, esc, snap = [], False, False, None
    for i, ch in enumerate(t):
        if in_str:
            in_str = not (ch == '"' and not esc)
            esc = (ch == "\\" and not esc)
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
            snap = (i + 1, "".join(reversed(stack)))
    if not snap:
        raise ValueError("no complete JSON element")
    return re.sub(r",\s*$", "", t[:snap[0]]) + snap[1]


def parse_llm_json(text: str) -> Dict:
    """Tolerates code fences, chatter around the JSON, trailing commas, python-style quotes, cut-off answers and bare lists."""
    t = re.sub(r"```(?:json)?", "", text or "").strip()
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if not starts:
        raise ValueError("The AI answer contained no JSON")
    t = t[min(starts):]
    dec = json.JSONDecoder()
    fixed = re.sub(r",\s*([}\]])", r"\1", t)
    for cand in (t, fixed):
        try:
            return _as_dict(dec.raw_decode(cand)[0])
        except ValueError:
            pass
    try:
        import ast
        py = re.sub(r"\bnull\b", "None", re.sub(r"\bfalse\b", "False", re.sub(r"\btrue\b", "True", fixed)))
        return _as_dict(ast.literal_eval(py[: py.rindex("}") + 1] if py.lstrip().startswith("{") else py[: py.rindex("]") + 1]))
    except (ValueError, SyntaxError):
        pass
    return _as_dict(dec.raw_decode(re.sub(r",\s*([}\]])", r"\1", _salvage(t)))[0])


def llm_json(api_key: str, prompt: str, timeout: int = 90) -> Dict:
    """One call to Claude or Gemini that returns parsed JSON. Busy servers are retried; a bad key fails at once;
    an unreadable answer is retried on one other model only (it used to walk the whole model list three times)."""
    from app.config import get_settings
    import time
    if api_key.startswith("sk-ant"):
        last: Optional[Exception] = None
        for attempt in range(3):
            if attempt:
                time.sleep(4 * attempt)
            r = requests.post(URL, timeout=timeout, headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                              json={"model": get_settings().get("anthropic_model") or MODEL, "max_tokens": 4000,
                                    "messages": [{"role": "user", "content": prompt}]})
            if r.status_code in (429, 500, 502, 503, 529):
                last = requests.HTTPError(f"{r.status_code}: {r.text[:120]}", response=r)
                continue
            if r.status_code in (401, 403):
                raise RuntimeError(f"Claude rejected the API key ({r.status_code}). Check it in Settings.")
            r.raise_for_status()
            return parse_llm_json("".join(b.get("text", "") for b in r.json()["content"]))
        raise last or RuntimeError("Claude is busy; try again in a minute")

    primary = get_settings().get("gemini_model") or "gemini-3.8-flash"
    candidates: List[str] = []
    for m in (primary, "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-flash-latest"):
        if m and m not in candidates:
            candidates.append(m)
    last_err: Optional[Exception] = None
    unreadable = 0
    for attempt in range(3):                 # a busy service is usually fine again a few seconds later
        if attempt:
            time.sleep(4 * attempt)
        for idx, model in enumerate(candidates):
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": api_key}, timeout=min(timeout, 40) if idx == 0 and len(candidates) > 1 else timeout,
                    json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}},
                )
                if r.status_code in (401, 403):
                    raise RuntimeError(f"Gemini rejected the API key ({r.status_code}). Check the key in Settings.") from None
                if r.status_code in (404, 429, 500, 502, 503, 504):
                    last_err = requests.HTTPError(f"{r.status_code} for {model}: {r.text[:160]}", response=r)
                    logger.warning("Gemini model %s returned %s, trying fallback...", model, r.status_code)
                    continue
                r.raise_for_status()
                try:
                    return parse_llm_json(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                except (ValueError, KeyError, IndexError) as e:
                    last_err, unreadable = e, unreadable + 1
                    logger.warning("Gemini model %s gave an unreadable answer (%s)", model, e)
                    if unreadable >= 2:
                        raise ValueError(f"The AI answered twice in a format that could not be read ({e}). Try again.") from None
            except RuntimeError:
                raise
            except ValueError:
                raise
            except Exception as e:
                last_err = e
                logger.warning("Gemini model %s failed (%s), trying fallback...", model, e)
    raise last_err or RuntimeError("All Gemini models failed")


def scout(api_key: str, segs: List[Dict], max_len: float, want: int, niche: str = "") -> List[Dict]:
    """The AI reads the WHOLE transcript and picks complete moments, each no longer than max_len."""
    lines = [f"{i}|{s['start']:.0f}-{s['end']:.0f}s|{s['text'].replace('>>', '').strip()}" for i, s in enumerate(segs)]
    chunks, cur, size = [], [], 0
    for line in lines:
        cur.append(line); size += len(line)
        if size > 25000:
            chunks.append(cur); cur, size = cur[-15:], sum(map(len, cur[-15:]))
    chunks.append(cur)
    out: List[Dict] = []
    last_err: Optional[Exception] = None
    for n, chunk in enumerate(chunks):
        jobs.message(f"AI is reading the video ({n + 1}/{len(chunks)})")
        prompt = (f"You are a ruthless short-video editor{' for ' + niche if niche else ''}. Transcript lines are 'id|seconds|text'. "
                  f"Find up to {want} moments that BOTH stop a stranger from scrolling in the first 1.5 seconds AND deliver high informational value. "
                  f"Each must be AT MOST {max_len:.0f} seconds (30-60s sweet spot). "
                  "Grade every clip 0-10 on these 5 exact parameters (9+ is rare): "
                  "(1) hook: 1.5-second scroll-stopping opening at start_id (specific, surprising, or contrarian claim, bold number, confession, or sharp question — NEVER vague openers, 'and he wrote to him', 'so one day', host lead-ins, or inside jokes); "
                  "(2) value: concrete informational/practical takeaway, framework, mistake to avoid, or surprising fact a viewer can use — NEVER plain 'this happened then that happened' narration; "
                  "(3) quotability: at least one punchy, standalone line someone could screenshot and post without context; "
                  "(4) rhythm: build-up-to-payoff emotional arc completed by end_id (never cut off an unfinished thought, never loud laughter without setup); "
                  "(5) standalone: 100% clear to a stranger with zero prior episode context. "
                  "Reject greetings, sponsors, generic advice, and plain storytelling with no lesson. Return fewer, or none, rather than filler. "
                  "Titles for Hindi/Hinglish speech must be in Hinglish. "
                  'JSON only: {"clips":[{"start_id":0,"end_id":0,"hook":0,"value":0,"quotability":0,"rhythm":0,"standalone":0,"title":"max 55 chars","reason":"max 140 chars"}]}\n\n'
                  + playbook.prompt_block(("hook", "selection", "retention", "editing")) + "\n".join(chunk))
        try:
            items = llm_json(api_key, prompt).get("clips", [])
        except Exception as e:
            last_err = e
            logger.warning("Scout chunk %d/%d failed: %s", n + 1, len(chunks), e)
            continue
        for it in (x for x in items if isinstance(x, dict)):
            try:
                i, j = int(_num(it["start_id"], -1)), int(_num(it["end_id"], -1))
            except (KeyError, TypeError):
                continue
            if not 0 <= i <= j < len(segs):
                continue
            start, end = segs[i]["start"], segs[j]["end"]
            if end - start > max_len or end - start < min(10.0, max_len):
                continue                       # never cut a moment in half to make it fit
            h = max(0.0, min(10.0, _num(it.get("hook"), 0.0)))
            v = max(0.0, min(10.0, _num(it.get("value"), 6.0)))
            q = max(0.0, min(10.0, _num(it.get("quotability"), _num(it.get("payoff"), 6.0))))
            r = max(0.0, min(10.0, _num(it.get("rhythm"), _num(it.get("emotion"), 5.0))))
            s = max(0.0, min(10.0, _num(it.get("standalone"), 0.0)))
            rating = int(round(10 * (0.30 * h + 0.28 * v + 0.18 * q + 0.14 * r + 0.10 * s)))
            if min(h, v, q, s) < 6:
                rating = min(rating, 50)
            win = segs[i:j + 1]
            out.append({"start": start, "end": end, "duration": end - start, "text": " ".join(x["text"] for x in win),
                        "words": [w for x in win for w in x["words"]], "raw": rating, "rating": max(20, min(99, rating)),
                        "hook": h / 10, "value": v / 10, "flow": r / 10, "clarity": q / 10, "focus": s / 10,
                        "i": i, "j": j, "hook_title": str(it.get("title", ""))[:70], "reason": "Why: " + str(it.get("reason", ""))[:160]})
    if not out and last_err is not None:
        raise last_err
    return out


def judge(api_key: str, cands: List[Dict], keep: int) -> List[Dict]:
    """Second opinion: compare the shortlisted moments against EACH OTHER and throw out the weak ones."""
    body = "\n\n".join(f"[{k}] {c['duration']:.0f}s\n{c['text'][:1500]}" for k, c in enumerate(cands))
    prompt = ("These are shortlisted clips from one podcast. You are a ruthless Reels/Shorts viewer with your thumb ready to swipe in 1.5 seconds. "
              "Grade and rank them on these 5 parameters: "
              "(1) 1.5s hook strength (specific/contrarian claim on the very first line); "
              "(2) Informational value (concrete takeaway, framework, or surprising fact — NEVER plain narration); "
              "(3) Quotability (a standalone line worth screenshotting/sharing); "
              "(4) Build-and-release rhythm (30-60s sweet spot, complete payoff); "
              "(5) Standalone clarity (zero prior context needed). "
              "REJECT any clip that starts with weak narration ('and then he said...', 'his loan was rejected...'), loud laughter without setup, inside jokes, unfinished thoughts, or filler. "
              "Returning none is better than passing boring narration. 'title' must say exactly what the speaker claims, never more; Hinglish if Hindi speech. "
              "'score' 0-99: above 85 ONLY when all 5 parameters (hook, value, quotability, rhythm, standalone) are exceptional. "
              'JSON only: {"ranked":[{"id":0,"score":0,"title":"max 55 chars","reason":"max 140 chars"}]}\n\n' + playbook.prompt_block(("hook", "selection", "retention")) + body)
    out: List[Dict] = []
    for it in (x for x in llm_json(api_key, prompt).get("ranked", []) if isinstance(x, dict)):
        k, score = int(_num(it.get("id"), -1)), max(0, min(99, int(_num(it.get("score"), 0))))
        if 0 <= k < len(cands) and score >= 60:
            out.append(dict(cands[k], rating=score, raw=score, hook_title=str(it.get("title", ""))[:70],
                            reason="Why: " + str(it.get("reason", ""))[:160]))
    return sorted(out, key=lambda c: c["rating"], reverse=True)[:keep]


def find_moments(words: Sequence[Word], clip_duration: int, max_clips: int, total_dur: float,
                 energy_at: Optional[Callable[[float, float], float]] = None,
                 api_key: str = "", niche_hint: str = "") -> Dict:
    segs = build_segments(words)
    note = "No AI key set: these are keyword guesses, not judged for interest."
    if api_key:
        try:
            found = pick_top(scout(api_key, segs, float(clip_duration), min(max(max_clips * 3, 12), 10), niche_hint), min(30, max(14, max_clips * 2)))
            found = judge(api_key, found, max_clips) if found else []
            if found:
                return {"clips": found, "engine": "claude" if api_key.startswith("sk-ant") else "gemini", "note": ""}
            return {"clips": [], "engine": "ai", "note": "The AI found no moment good enough within this length. Try a longer limit."}
        except Exception as e:
            logger.warning("AI selection failed: %s", e)
            note = f"AI failed ({str(e)[:120]}). These are keyword guesses, not judged for interest."
    cands = generate_candidates(segs, float(clip_duration), total_dur, energy_at)
    if not cands:
        return {"clips": [], "engine": "offline", "note": "No clean standalone moment found (all candidates looked like intro/promo or were too short)."}
    results = []
    for c in pick_top(cands, max(max_clips * 2, 8)):
        rating = min(65, int(round(100 * max(0.0, c["raw"]))))       # keywords alone can never be a "Top Pick"
        c.update(rating=max(20, rating), hook_title=hook_title_offline(c["text"]), reason="Not AI-checked. " + reason_for(c))
        results.append(c)
    results.sort(key=lambda x: x["rating"], reverse=True)
    return {"clips": results[:max_clips], "engine": "offline", "note": note}
