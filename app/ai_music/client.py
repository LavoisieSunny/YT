import os
import sys
import time
import shutil
import logging
import re
import subprocess
import threading
from pathlib import Path
from typing import Dict, Any, Optional

from app.config import BUNDLE_DIR, get_settings
from app.utils.ffmpeg_utils import run_ffmpeg, heavy_job, safe_unlink, FFmpegError, probe

logger = logging.getLogger("ai_music")
logger.setLevel(logging.INFO)

# Preset accent / voice profiles for creators
PRESET_VOICE_PROFILES = [
    {
        "id": "american_pop",
        "name": "American Pop / Modern Clean",
        "gender": "Female",
        "accent": "American",
        "vibe": "Bright, studio crisp",
        "sample_phrase": "You are holy, worthy of all my praise.",
        "sample_url": "/static/voice_samples/american_pop.mp3",
        "ffmpeg_filter": "asetrate=44100*1.06,aresample=44100,equalizer=f=3500:t=q:w=1.2:g=2.5,treble=g=2.5:f=6000,highpass=f=90,volume=1.15"
    },
    {
        "id": "british_indie",
        "name": "British Indie / Alt Rock",
        "gender": "Male",
        "accent": "British (London)",
        "vibe": "Airy, raw emotional",
        "sample_phrase": "In the quiet stillness, my soul finds rest in Your love.",
        "sample_url": "/static/voice_samples/british_indie.mp3",
        "ffmpeg_filter": "asetrate=44100*0.97,aresample=44100,equalizer=f=2800:t=q:w=1.2:g=2.0,treble=g=2.5:f=5000,highpass=f=85,volume=1.15"
    },
    {
        "id": "rb_soul",
        "name": "R&B / Soul Vocalist",
        "gender": "Female",
        "accent": "Urban American",
        "vibe": "Warm, smooth presence",
        "sample_phrase": "Your grace and mercy carried me through the deepest storm.",
        "sample_url": "/static/voice_samples/rb_soul.mp3",
        "ffmpeg_filter": "asetrate=44100*1.03,aresample=44100,bass=g=2.0:f=220,equalizer=f=3000:t=q:w=1.2:g=2.0,highpass=f=80,volume=1.15"
    },
    {
        "id": "latin_acoustic",
        "name": "Latin / Spanish Acoustic",
        "gender": "Male",
        "accent": "Spanish / Latino",
        "vibe": "Passionate, rich timbre",
        "sample_phrase": "Gloria a Dios en las alturas, holy is Your name.",
        "sample_url": "/static/voice_samples/latin_acoustic.mp3",
        "ffmpeg_filter": "asetrate=44100*0.96,aresample=44100,bass=g=1.5:f=250,equalizer=f=3200:t=q:w=1.2:g=2.0,highpass=f=80,volume=1.15"
    },
    {
        "id": "baritone_cinematic",
        "name": "Deep Cinematic Baritone",
        "gender": "Male",
        "accent": "Neutral Mid-Atlantic",
        "vibe": "Deep, resonant, clear vocal",
        "sample_phrase": "The Lord is my rock, my fortress, and my deliverer.",
        "sample_url": "/static/voice_samples/baritone_cinematic.mp3",
        "ffmpeg_filter": "asetrate=44100*0.89,aresample=44100,bass=g=3.5:f=140,equalizer=f=2600:t=q:w=1.2:g=2.5,highpass=f=70,volume=1.2"
    },
    {
        "id": "desi_fusion",
        "name": "Desi / Indian Fusion",
        "gender": "Female",
        "accent": "Indian English",
        "vibe": "Expressive, clear melodic tone",
        "sample_phrase": "You are my shepherd, my everlasting light.",
        "sample_url": "/static/voice_samples/desi_fusion.mp3",
        "ffmpeg_filter": "asetrate=44100*1.05,aresample=44100,equalizer=f=3400:t=q:w=1.2:g=2.5,treble=g=2.0:f=5500,highpass=f=90,volume=1.15"
    },
    {
        "id": "lofi_chill",
        "name": "Lo-Fi Dream Pop",
        "gender": "Female",
        "accent": "Soft American",
        "vibe": "Warm, intimate, tape-smooth",
        "sample_phrase": "Peace like a river, washing over my spirit.",
        "sample_url": "/static/voice_samples/lofi_chill.mp3",
        "ffmpeg_filter": "asetrate=44100*1.01,aresample=44100,lowpass=f=7500,highpass=f=120,equalizer=f=2400:t=q:w=1.2:g=1.5,volume=1.15"
    },
    {
        "id": "cathedral_choir",
        "name": "Cathedral Worship Choir (Mixed Group)",
        "gender": "Choir Ensemble",
        "accent": "Holy Congregation",
        "vibe": "Wide stereo church congregation with crisp clarity",
        "sample_phrase": "Holy, Holy, Holy is the Lord God Almighty.",
        "sample_url": "/static/voice_samples/cathedral_choir.mp3",
        "ffmpeg_filter": "highpass=f=100,equalizer=f=3200:t=q:w=1.2:g=2.0,chorus=0.5:0.7:35:0.25:0.15:2,stereotools=slev=1.35,volume=1.15"
    },
    {
        "id": "gospel_mass_choir",
        "name": "Gospel Mass Choir (Dynamic Praise)",
        "gender": "Choir Ensemble",
        "accent": "Soulful Praise",
        "vibe": "Energetic multi-voice choir with punchy clarity",
        "sample_phrase": "Hallelujah, salvation and glory, honor and power unto our God!",
        "sample_url": "/static/voice_samples/gospel_mass_choir.mp3",
        "ffmpeg_filter": "highpass=f=90,bass=g=2.5:f=180,equalizer=f=3400:t=q:w=1.2:g=2.5,chorus=0.55:0.75:30:0.25:0.18:2,stereotools=slev=1.3,volume=1.2"
    },
    {
        "id": "heavenly_angel_choir",
        "name": "Heavenly Angelic Choir (High Harmonies)",
        "gender": "Choir Ensemble",
        "accent": "Sacred Shimmer",
        "vibe": "Bright high-register angelic shimmer",
        "sample_phrase": "Glory to the King of Kings, forever and ever, Amen.",
        "sample_url": "/static/voice_samples/heavenly_angel_choir.mp3",
        "ffmpeg_filter": "asetrate=44100*1.10,aresample=44100,highpass=f=110,equalizer=f=4000:t=q:w=1.2:g=3.0,chorus=0.5:0.7:35:0.2:0.15:2,stereotools=slev=1.35,volume=1.15"
    }
]

_PITCH_RE = re.compile(r"asetrate=44100\*([0-9.]+),aresample=44100")


def tempo_safe(filter_spec: str) -> str:
    """FIX (desync): `asetrate=44100*1.12,aresample=44100` changes pitch AND speed (verified: an 8.0 s
    vocal became 7.14 s) while the instrumental kept its length, so vocals drifted away from the music.
    Append atempo=1/factor so only the pitch moves, and force 44.1 kHz first so the maths is right for
    any input sample rate."""
    def rep(m):
        f = float(m.group(1))
        return f"aresample=44100,asetrate=44100*{f},aresample=44100,atempo={1.0 / f:.5f}"
    return _PITCH_RE.sub(rep, filter_spec)


def get_voice_profiles():
    return PRESET_VOICE_PROFILES

def ensure_voice_samples_in_background(static_dir: Path):
    """Old code ran this synchronously at import time of main.py: server start was blocked (and crashed
    on machines without pywin32).  The 10 shipped sample MP3s already exist, so this is normally a no-op."""
    threading.Thread(target=lambda: ensure_voice_samples_generated(static_dir), daemon=True).start()


_EDGE_SAMPLE_VOICES = {
    "american_pop": "en-US-JennyNeural",
    "british_indie": "en-GB-RyanNeural",
    "rb_soul": "en-US-AriaNeural",
    "latin_acoustic": "en-US-AndrewMultilingualNeural",
    "baritone_cinematic": "en-US-ChristopherNeural",
    "desi_fusion": "en-IN-NeerjaNeural",
    "lofi_chill": "en-US-AnaNeural",
    "cathedral_choir": "en-US-JennyNeural",
    "gospel_mass_choir": "en-US-AriaNeural",
    "heavenly_angel_choir": "en-GB-SoniaNeural",
}


def ensure_voice_samples_generated(static_dir: Path, force: bool = False):
    """
    Generates natural preview MP3 audio samples for each voice profile.
    Uses Edge-TTS neural voices when available (matching gender & accent),
    falling back to Windows SAPI if offline.
    """
    samples_dir = static_dir / "voice_samples"
    samples_dir.mkdir(parents=True, exist_ok=True)

    for profile in PRESET_VOICE_PROFILES:
        pid = profile["id"]
        target_mp3 = samples_dir / f"{pid}.mp3"
        if not force and target_mp3.exists() and target_mp3.stat().st_size > 1000:
            continue

        raw_tts = samples_dir / f"{pid}_raw.mp3"
        raw_wav = samples_dir / f"{pid}_raw.wav"
        try:
            src_file = None
            is_neural = False
            try:
                import asyncio
                import edge_tts  # type: ignore

                voice_name = _EDGE_SAMPLE_VOICES.get(pid, "en-US-JennyNeural")

                async def _synth():
                    comm = edge_tts.Communicate(profile["sample_phrase"], voice_name)
                    await asyncio.wait_for(comm.save(str(raw_tts)), timeout=8.0)

                asyncio.run(_synth())
                if raw_tts.exists() and raw_tts.stat().st_size > 500:
                    src_file = raw_tts
                    is_neural = True
            except Exception as e:
                logger.warning(f"Edge-TTS sample fallback for {pid}: {e}")

            if src_file is None:
                try:
                    from gtts import gTTS  # type: ignore
                    tld_map = {"british_indie": "co.uk", "desi_fusion": "co.in", "heavenly_angel_choir": "co.uk"}
                    gTTS(text=profile["sample_phrase"], lang="en", tld=tld_map.get(pid, "com")).save(str(raw_tts))
                    if raw_tts.exists() and raw_tts.stat().st_size > 500:
                        src_file = raw_tts
                        is_neural = True
                except Exception as e:
                    logger.warning(f"gTTS sample fallback for {pid}: {e}")

            if src_file is None:
                import win32com.client
                speaker = win32com.client.Dispatch("SAPI.SpVoice")
                stream = win32com.client.Dispatch("SAPI.SpFileStream")
                stream.Open(str(raw_wav), 3)
                speaker.AudioOutputStream = stream
                speaker.Speak(profile["sample_phrase"])
                stream.Close()
                src_file = raw_wav

            if is_neural:
                # Neural voice already has the right gender & accent: keep it natural without asetrate/atempo artifacts
                af = "chorus=0.5:0.7:35:0.2:0.15:2,stereotools=slev=1.25,loudnorm=I=-16:TP=-1.5:LRA=11" if "choir" in pid else "equalizer=f=3200:t=q:w=1.2:g=1.5,loudnorm=I=-16:TP=-1.5:LRA=11"
            else:
                af = tempo_safe(profile.get("ffmpeg_filter", "volume=1.0")) + ",loudnorm=I=-16:TP=-1.5:LRA=11"

            run_ffmpeg(["-i", str(src_file), "-af", af, "-ar", "44100", "-b:a", "192k", str(target_mp3)], what="Voice sample")
        except Exception as e:
            logger.warning(f"Could not generate sample for {pid}: {e}")
        finally:
            for tmp in (raw_tts, raw_wav):
                if tmp.exists():
                    try:
                        tmp.unlink(missing_ok=True)
                    except Exception:
                        pass

class CloudAIMusicClient:
    """
    Voice-style presets.  IMPORTANT (what this really does):
      * This is NOT neural voice conversion.  It applies pitch/EQ/chorus/reverb presets to the vocal.
      * Best result: separated stems.  Order tried: local Demucs (if `pip install demucs`, ~3 GB RAM, slow on
        CPU) -> cloud Demucs Space (free Spaces change/sleep often) -> NO separation.
      * With no separation the preset is applied to the whole mix.  The old fallback pretended to split
        stems with a band-pass / centre-cut and then mixed the processed copy back over the original,
        which doubled the song and desynchronised it.
    """
    def __init__(self):
        self.settings = get_settings()

    # -------------------------------------------------------------- stems
    def separate_stems_cloud(self, input_audio_path: str, output_dir: Path) -> Dict[str, str]:
        output_dir.mkdir(parents=True, exist_ok=True)

        # 0. Custom Colab GPU runner (if COLAB_API_URL is configured in .env or Settings)
        colab_url = (get_settings().get("colab_api_url") or "").strip().rstrip("/")
        if colab_url:
            try:
                from gradio_client import Client, handle_file
                client = Client(colab_url)
                try:
                    result = client.predict(handle_file(input_audio_path))
                except Exception:
                    result = client.predict(audio=handle_file(input_audio_path))
                if isinstance(result, (list, tuple)) and len(result) >= 2:
                    vp, ip = output_dir / "vocals.wav", output_dir / "instrumental.wav"
                    shutil.copy2(result[0], vp); shutil.copy2(result[1], ip)
                    return {"vocals": str(vp), "instrumental": str(ip), "method": "colab_gpu_demucs"}
            except Exception as e:
                logger.warning("Custom Colab endpoint unavailable (%s)", e)

        # 1. local demucs (opt-in by installing it)
        try:
            import demucs  # type: ignore  # noqa: F401
            tmp = output_dir / "demucs_tmp"
            cmd = [sys.executable, "-m", "demucs", "--two-stems=vocals", "-n", "htdemucs", "-d", "cpu",
                   "--segment", "7", "-j", "1", "-o", str(tmp), input_audio_path]
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if r.returncode == 0:
                stem = Path(input_audio_path).stem
                v = next(tmp.rglob(f"{stem}/vocals.wav"), None)
                n = next(tmp.rglob(f"{stem}/no_vocals.wav"), None)
                if v and n:
                    vp, ip = output_dir / "vocals.wav", output_dir / "instrumental.wav"
                    shutil.copy2(v, vp); shutil.copy2(n, ip); shutil.rmtree(tmp, ignore_errors=True)
                    return {"vocals": str(vp), "instrumental": str(ip), "method": "local_demucs"}
            logger.warning("local demucs failed: %s", (r.stderr or "")[-200:])
        except ImportError:
            pass
        except Exception as e:
            logger.warning("local demucs error: %s", e)

        # 2. cloud space
        try:
            from gradio_client import Client, handle_file
            client = Client("audio/demucs")
            result = client.predict(audio=handle_file(input_audio_path), api_name="/predict")
            if isinstance(result, (list, tuple)) and len(result) >= 2:
                vp, ip = output_dir / "vocals.wav", output_dir / "instrumental.wav"
                shutil.copy2(result[0], vp); shutil.copy2(result[1], ip)
                return {"vocals": str(vp), "instrumental": str(ip), "method": "cloud_demucs"}
        except Exception as e:
            logger.warning("Cloud stem separation unavailable (%s)", e)

        return {"vocals": input_audio_path, "instrumental": "", "method": "none_full_mix"}

    # -------------------------------------------------------------- effect chain
    @staticmethod
    def _vocal_filter(profile_id: str, pitch_shift: int) -> str:
        pitch_factor = round(2.0 ** (pitch_shift / 12.0), 4)
        prof = next((p for p in PRESET_VOICE_PROFILES if p["id"] == profile_id), None)
        base = tempo_safe(prof["ffmpeg_filter"]) if prof else "volume=1.0"
        user = ""
        if pitch_shift:
            user = (f"aresample=44100,asetrate=44100*{pitch_factor},aresample=44100,atempo={1.0 / pitch_factor:.5f},")
        return user + base

    def transform_voice(self, vocals_path: str, instrumental_path: str, profile_id: str,
                        pitch_shift: int, lyrics: str, output_dir: Path) -> str:
        output_dir.mkdir(parents=True, exist_ok=True)
        pitch_shift = max(-12, min(12, int(pitch_shift)))
        final = output_dir / f"remaster_{profile_id}_{int(time.time())}.mp3"
        vf = self._vocal_filter(profile_id, pitch_shift)
        with heavy_job():
            if not instrumental_path:                       # no stems: effect on the full mix, nothing else
                run_ffmpeg(["-i", vocals_path, "-vn", "-af", f"{vf},loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "44100", "-b:a", "320k", str(final)],
                           what="Voice preset")
            else:
                fc = (f"[0:a]{vf}[v];[1:a]volume=0.95[i];"
                      "[v][i]amix=inputs=2:duration=longest:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[out]")
                run_ffmpeg(["-i", vocals_path, "-i", instrumental_path, "-filter_complex", fc,
                            "-map", "[out]", "-ar", "44100", "-b:a", "320k", str(final)], what="Voice preset remix")
        return str(final)

    def generate_ai_cover_colab(
        self,
        input_audio_path: str,
        profile_id: str,
        pitch_shift: int = 0,
        new_instruments: bool = True,
        music_style: str = "",
        output_dir: Optional[Path] = None,
    ) -> Optional[Dict[str, str]]:
        """
        Full Colab GPU AI Cover (Demucs + Seed-VC new singer + optional MusicGen-Melody new instruments).
        Returns None if COLAB_API_URL is unset or does not expose `/ai_cover`.
        """
        colab_url = (get_settings().get("colab_api_url") or "").strip().rstrip("/")
        if not colab_url:
            return None

        out_dir = output_dir or Path(input_audio_path).parent
        out_dir.mkdir(parents=True, exist_ok=True)
        ref_path = BUNDLE_DIR / "app" / "static" / "voice_samples" / f"{profile_id}.mp3"
        if not ref_path.exists():
            ref_path = BUNDLE_DIR / "app" / "static" / "voice_samples" / "american_pop.mp3"

        style = (music_style or "").strip() or "warm acoustic worship piano, soft strings, gentle drums, studio quality"
        try:
            from gradio_client import Client, handle_file
            client = Client(colab_url)
            result = client.predict(
                song_audio=handle_file(input_audio_path),
                target_voice_ref=handle_file(str(ref_path)) if ref_path.exists() else None,
                pitch_shift=int(max(-12, min(12, pitch_shift))),
                generate_new_instruments=bool(new_instruments),
                music_style_prompt=style,
                api_name="/ai_cover",
            )
            cover_wav = result[0] if isinstance(result, (list, tuple)) else result
            if cover_wav and os.path.exists(str(cover_wav)):
                final_mp3 = out_dir / f"ai_cover_{profile_id}_{int(time.time())}.mp3"
                with heavy_job():
                    run_ffmpeg([
                        "-i", str(cover_wav), "-vn",
                        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
                        "-ar", "44100", "-b:a", "320k", str(final_mp3)
                    ], what="AI Cover export")
                method = "colab_seedvc_musicgen" if new_instruments else "colab_seedvc"
                return {"filepath": str(final_mp3), "method": method}
        except Exception as e:
            logger.warning("Colab /ai_cover unavailable (%s) - falling back to stem/preset mode", e)
        return None
