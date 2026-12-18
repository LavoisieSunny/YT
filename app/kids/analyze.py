"""Learn a reference rhyme's STRUCTURE and FEEL (never its melody, words or recording).

Outputs tempo, major/minor mood, brightness, energy and the phrase/pause pattern.  The generator uses these only as
settings for an original song."""
import subprocess
from pathlib import Path
from typing import Dict, List

import numpy as np

SR, HOP = 11025, 220                    # 20 ms frames
TEMPOS = (80, 96, 100, 120)             # snap targets: 2 bars = 6 / 5 / 4.8 / 4 s, exact at 30 fps
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def _pcm(path: str, seconds: int = 240) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-t", str(seconds), "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                         capture_output=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float64) / 32768.0


def _bpm(env: np.ndarray) -> float:
    on = np.maximum(np.diff(env), 0)
    on -= on.mean()
    fps = SR / HOP
    lags = np.arange(int(fps * 60 / 160), int(fps * 60 / 70) + 1)
    best = max(lags, key=lambda k: float(np.dot(on[k:], on[:-k])))
    return 60 * fps / best


def _mode(a: np.ndarray) -> str:
    n = len(a) // 8192
    if n < 2:
        return "major"
    chroma = np.zeros(12)
    freqs = np.fft.rfftfreq(8192, 1 / SR)
    ok = (freqs > 80) & (freqs < 2000)
    pc = (np.round(12 * np.log2(freqs[ok] / 261.63)) % 12).astype(int)
    for i in range(n):
        mag = np.abs(np.fft.rfft(a[i * 8192:(i + 1) * 8192] * np.hanning(8192)))[ok]
        chroma += np.bincount(pc, weights=mag, minlength=12)
    score = lambda prof: max(np.corrcoef(np.roll(prof, k), chroma)[0, 1] for k in range(12))
    return "major" if score(_MAJOR) >= score(_MINOR) else "minor"


def _phrases(env: np.ndarray) -> List[List[float]]:
    """Sung phrases = stretches of energy separated by pauses (needs a vocal-forward reference)."""
    fps = SR / HOP
    thr = max(np.percentile(env, 10) * 3.0, 0.08 * np.percentile(env, 95))
    act = env > thr
    i, runs = 0, []
    while i < len(act):
        j = i
        while j < len(act) and act[j] == act[i]:
            j += 1
        runs.append([act[i], i, j])
        i = j
    for r in runs:                                          # a pause shorter than 0.2 s is just a breath inside a phrase
        if not r[0] and (r[2] - r[1]) / fps < 0.2:
            r[0] = True
    phrases: List[List[float]] = []
    for on, a, b in runs:
        if on:
            if phrases and a / fps - phrases[-1][1] < 0.01:
                phrases[-1][1] = b / fps
            else:
                phrases.append([a / fps, b / fps])
    return [p for p in phrases if p[1] - p[0] >= 0.6]


def analyze_reference(path: str) -> Dict:
    a = _pcm(path)
    if len(a) < SR * 5:
        raise ValueError("The reference audio is too short to learn from.")
    n = len(a) // HOP
    env = np.sqrt((a[:n * HOP].reshape(n, HOP) ** 2).mean(axis=1))
    raw = _bpm(env)
    bpm_val = raw / 2 if raw > 130 else raw
    bpm = min(TEMPOS, key=lambda t: abs(t - bpm_val))
    beat = 60.0 / bpm
    ph = _phrases(env)
    lens = [(b - a_) / beat for a_, b in ph]
    paused = 1.0 - sum(b - a_ for a_, b in ph) / (len(env) * HOP / SR)       # share of the song that is real silence
    if len(ph) >= 4 and paused >= 0.06 and 1.5 <= float(np.median(lens)) <= 12:
        source = "pauses"
        beats = [int(max(2, round(x))) for x in lens]
        beats = [b + (b % 2) for b in beats]                # nursery lines scan in even counts of beats
    else:                                                   # music bed never goes quiet: fall back to the classic 2-bar line
        source, beats = "standard", [8] * 12
    spec = np.abs(np.fft.rfft(a[:SR * 60].reshape(-1, 2048)[:, :2048] if len(a) >= SR * 60 else a[:2048 * 8].reshape(-1, 2048), axis=1))
    centroid = float((spec * np.fft.rfftfreq(2048, 1 / SR)).sum() / max(spec.sum(), 1e-9))
    return {"bpm": bpm, "bpm_detected": round(float(raw), 1), "mode": _mode(a),
            "brightness": "bright" if centroid > 1400 else "warm",
            "energy": "lively" if float(env.std() / max(env.mean(), 1e-9)) > 0.6 else "gentle",
            "phrase_beats": beats[:24], "n_phrases": len(ph), "structure_source": source}
