"""
Worship audio mastering (FFmpeg only - no models, ~35 MB RAM).

What changed vs. the original (all verified with ffmpeg 6.1):
  * "Cathedral reverb" used `aecho` (a single 80 ms slap echo).  Now: real convolution reverb
    (`afir`) with a synthetic stereo impulse response (RT60 up to 4.5 s) generated once with
    ffmpeg itself and cached - no IR download needed.
  * Loudness: single-pass `loudnorm` works in "dynamic" mode (can pump / miss the target on real
    music).  Now: measure first, then linear two-pass -> deterministic -14 LUFS, true-peak -1.5 dB
    (-1.5 not -1.0: MP3 encoding adds inter-sample overs).
  * `-vn` so a video file as input does not break MP3 output; explicit `-ar 44100`.
  * "Choir" is honest now: it is an ensemble/chorus *thickener*, not +3rd/+5th harmonies
    (a chorus filter cannot create new notes).
"""
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict

from app.config import CACHE_DIR
from app.utils.ffmpeg_utils import (
    FFmpegError, heavy_job, run_ffmpeg, run_ffmpeg_capture, safe_unlink, ffmpeg_threads,
)

logger = logging.getLogger("audio_studio")
logger.setLevel(logging.INFO)

# rt60  = reverb decay time in seconds, wet_db = reverb level (afir RMS-normalised IR, see _reverb_graph)
WORSHIP_PRESETS = {
    "cathedral_worship": {
        "name": "Cathedral Worship (Elevation / Bethel Style)",
        "description": "Large hall reverb (4.5 s tail), wide stereo pads, lifted vocal air",
        "rt60": 4.5, "wet_db": -35, "eq_bass": "+2", "eq_treble": "+3",
    },
    "cinematic_hans_zimmer": {
        "name": "Cinematic Holy Edits (Hans Zimmer Style)",
        "description": "Deep low-end, long dark reverb (5 s), cinematic width",
        "rt60": 5.0, "wet_db": -34, "eq_bass": "+5", "eq_treble": "+1.5",
    },
    "acoustic_devotional": {
        "name": "Intimate Devotional (Acoustic Prayer)",
        "description": "Small warm room (1.2 s), natural intimate vocal presence",
        "rt60": 1.2, "wet_db": -38, "eq_bass": "+1", "eq_treble": "+2",
    },
    "gospel_soul": {
        "name": "Gospel Soul & Power Choir",
        "description": "Punchy mids, lively medium hall (2 s)",
        "rt60": 2.0, "wet_db": -37, "eq_bass": "+3", "eq_treble": "+2.5",
    },
}


def get_worship_presets() -> Dict[str, Any]:
    return WORSHIP_PRESETS


# ---------------------------------------------------------------- impulse response
def _ensure_ir(rt60: float) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ir = CACHE_DIR / f"ir_rt{int(rt60 * 10)}.wav"
    if ir.exists() and ir.stat().st_size > 10_000:
        return ir
    dur = rt60 + 0.5
    decay = f"aeval='val(0)*exp(-6.9078*t/{rt60})':c=mono,lowpass=f=6000,highpass=f=120,aformat=sample_fmts=fltp:channel_layouts=mono"
    run_ffmpeg([
        "-f", "lavfi", "-i", f"anoisesrc=d={dur}:c=pink:r=44100:seed=11:a=0.5",
        "-f", "lavfi", "-i", f"anoisesrc=d={dur}:c=pink:r=44100:seed=29:a=0.5",   # different seed = decorrelated L/R
        "-filter_complex", f"[0:a]{decay}[l];[1:a]{decay}[r];[l][r]join=inputs=2:channel_layout=stereo[ir]",
        "-map", "[ir]", str(ir),
    ], what="Reverb impulse-response generation")
    return ir


# ---------------------------------------------------------------- loudness
_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)


def _two_pass_loudnorm(src_wav: Path, out_file: Path, target_lufs: float, fmt: str) -> None:
    tp = -1.5
    log = run_ffmpeg_capture([
        "-i", str(src_wav), "-af",
        f"loudnorm=I={target_lufs}:TP={tp}:LRA=11:print_format=json", "-f", "null", "-",
    ])
    m = _JSON_RE.search(log)
    if not m:
        raise FFmpegError("Could not measure loudness of the processed audio.")
    d = json.loads(m.group(0))
    af = (
        f"loudnorm=I={target_lufs}:TP={tp}:LRA=11:measured_I={d['input_i']}:measured_TP={d['input_tp']}:"
        f"measured_LRA={d['input_lra']}:measured_thresh={d['input_thresh']}:offset={d['target_offset']}:linear=true"
    )
    codec = {"mp3": ["-c:a", "libmp3lame", "-b:a", "320k"],
             "wav": ["-c:a", "pcm_s24le"],
             "flac": ["-c:a", "flac"]}[fmt]
    run_ffmpeg(["-i", str(src_wav), "-vn", "-af", af, "-ar", "44100", *codec, str(out_file)],
               what="Loudness normalisation")


# ---------------------------------------------------------------- main entry
def master_audio(
    input_path: str,
    output_dir: Path,
    preset_id: str = "cathedral_worship",
    add_choir: bool = True,
    target_lufs: float = -14.0,
    output_format: str = "mp3",
) -> str:
    output_format = output_format if output_format in ("mp3", "wav", "flac") else "mp3"
    target_lufs = max(-24.0, min(-8.0, float(target_lufs)))
    output_dir.mkdir(parents=True, exist_ok=True)
    preset = WORSHIP_PRESETS.get(preset_id, WORSHIP_PRESETS["cathedral_worship"])
    out_file = output_dir / f"WorshipMaster_{preset_id}_{int(time.time())}.{output_format}"
    stage = output_dir / f".stage_{int(time.time() * 1000)}.wav"

    with heavy_job():
        try:
            ir = _ensure_ir(float(preset["rt60"]))

            pre = [
                "aresample=44100",
                f"bass=g={preset['eq_bass']}:f=85",
                "equalizer=f=3200:t=q:w=1.2:g=1.5",          # vocal clarity & presence
                f"treble=g={preset['eq_treble']}:f=5500",
                "stereotools=mlev=1.0:slev=1.15",            # clean stereo width without phase smear
            ]

            # Dry/wet: keep low-end beats/bass 100% dry & punchy by high-passing the wet reverb return (280 Hz).
            # When add_choir is enabled, apply subtle ensemble thickening ONLY to the high-passed wet vocal/mid layer
            # so kick drums and basslines never get smeared or blurry.
            wet_chain = "[w]highpass=f=280,lowpass=f=7500"
            if add_choir:
                wet_chain += ",chorus=0.5:0.7:35:0.25:0.18:2"
            wet_chain += f"[w_clean];[w_clean][1:a]afir=gtype=4[wet0];[wet0]volume={preset['wet_db']}dB[wet]"

            fc = (
                f"[0:a]{','.join(pre)},apad=pad_dur={preset['rt60']},aformat=sample_fmts=fltp:channel_layouts=stereo,asplit[dry][w];"
                f"{wet_chain};"
                f"[dry][wet]amix=inputs=2:normalize=0:duration=longest,alimiter=limit=0.95:level=disabled[mix]"
            )
            run_ffmpeg([
                "-i", input_path, "-i", str(ir), "-vn",
                "-filter_complex", fc, "-map", "[mix]",
                "-c:a", "pcm_s24le", "-threads", str(ffmpeg_threads()), str(stage),
            ], what="Worship mastering chain")

            _two_pass_loudnorm(stage, out_file, target_lufs, output_format)
            if not out_file.exists() or out_file.stat().st_size == 0:
                raise FFmpegError("Mastered file was not created.")
            return str(out_file)
        finally:
            safe_unlink(stage)
