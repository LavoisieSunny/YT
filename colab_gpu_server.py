"""
ReelCraft Studio - Google Colab GPU Server (Demucs + Seed-VC + MusicGen-Melody)
================================================================================
HOW TO USE IN GOOGLE COLAB (Free T4 GPU):
1. Open https://colab.research.google.com -> New Notebook
2. Menu: Runtime -> Change runtime type -> T4 GPU -> Save
3. Paste Cell 1 (Install) into a cell and run it.
4. Paste Cell 2 (Run Server) into the next cell and run it.
5. Copy the `https://xxxxx.gradio.live` URL printed at the bottom
   and paste it into your `.env` file as:
   COLAB_API_URL=https://xxxxx.gradio.live
"""

# ==================== CELL 1: INSTALL (Run once per Colab session) ====================
# !pip install -q gradio demucs torch torchaudio transformers accelerate scipy soundfile librosa
# !git clone -q https://github.com/Plachtaa/seed-vc.git /content/seed-vc
# !pip install -q -r /content/seed-vc/requirements.txt

# ==================== CELL 2: START AI COVER SERVER ====================
import os
import sys
import subprocess
import tempfile
from pathlib import Path

import gradio as gr
import numpy as np
import soundfile as sf  # type: ignore[import-not-found]
import torch

SEED_VC_DIR = Path("/content/seed-vc")


def _run_demucs(audio_path: str, out_dir: Path):
    cmd = [
        sys.executable, "-m", "demucs",
        "--two-stems=vocals", "-n", "htdemucs",
        "-d", "cuda" if torch.cuda.is_available() else "cpu",
        "-o", str(out_dir), audio_path,
    ]
    subprocess.run(cmd, check=True)
    stem = Path(audio_path).stem
    vocals = next(out_dir.rglob(f"{stem}/vocals.wav"))
    no_vocals = next(out_dir.rglob(f"{stem}/no_vocals.wav"))
    return str(vocals), str(no_vocals)


def separate_stems(audio):
    if not audio:
        raise gr.Error("No audio file uploaded.")
    work = Path(tempfile.mkdtemp(prefix="rc_sep_"))
    return _run_demucs(audio, work)


def _run_seed_vc(src_vocals: str, ref_voice: str, out_dir: Path, pitch_shift: int = 0) -> str:
    if not SEED_VC_DIR.exists():
        raise RuntimeError("Seed-VC not found at /content/seed-vc. Run Cell 1 first.")
    cmd = [
        sys.executable, str(SEED_VC_DIR / "inference.py"),
        "--source", src_vocals,
        "--target", ref_voice,
        "--output", str(out_dir),
        "--diffusion-steps", "25",
        "--length-adjust", "1.0",
        "--semi-tone-shift", str(int(pitch_shift)),
        "--f0-condition", "True",
        "--auto-f0-adjust", "False",
    ]
    subprocess.run(cmd, cwd=str(SEED_VC_DIR), check=True)
    wavs = sorted(out_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not wavs:
        raise RuntimeError("Seed-VC produced no output wav.")
    return str(wavs[0])


def _run_musicgen_melody(ref_instrumental: str, style_prompt: str, out_wav: Path) -> str:
    """Generates brand-new background instruments conditioned on the original song's melody."""
    import librosa  # type: ignore[import-not-found]
    from transformers import AutoProcessor, MusicgenMelodyForConditionalGeneration

    device = "cuda" if torch.cuda.is_available() else "cpu"
    processor = AutoProcessor.from_pretrained("facebook/musicgen-melody")
    model = MusicgenMelodyForConditionalGeneration.from_pretrained("facebook/musicgen-melody").to(device)

    sr_target = 32000
    melody, _ = librosa.load(ref_instrumental, sr=sr_target, mono=True)
    total_sec = min(len(melody) / sr_target, 90.0)  # cap at 90s for T4 VRAM/speed
    chunk_sec = 28.0
    parts = []
    pos = 0
    while pos < int(total_sec * sr_target):
        end = min(len(melody), pos + int(chunk_sec * sr_target))
        seg = melody[pos:end]
        if len(seg) < sr_target * 2:
            break
        inputs = processor(
            audio=seg,
            sampling_rate=sr_target,
            text=[style_prompt or "warm acoustic worship piano, soft strings, gentle drums, studio quality"],
            padding=True,
            return_tensors="pt",
        ).to(device)
        max_tokens = int((len(seg) / sr_target) * 50)
        with torch.no_grad():
            audio_values = model.generate(**inputs, max_new_tokens=max(100, min(1500, max_tokens)))
        parts.append(audio_values[0, 0].cpu().numpy())
        pos = end

    del model
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    if not parts:
        return ref_instrumental
    full = np.concatenate(parts, axis=0)
    sf.write(str(out_wav), full, sr_target)
    return str(out_wav)


def ai_cover(song_audio, target_voice_ref, pitch_shift=0, generate_new_instruments=True, music_style_prompt=""):
    if not song_audio:
        raise gr.Error("Please provide a song audio file.")
    work = Path(tempfile.mkdtemp(prefix="rc_cover_"))
    demucs_dir = work / "demucs"
    vc_dir = work / "seedvc"
    demucs_dir.mkdir(parents=True, exist_ok=True)
    vc_dir.mkdir(parents=True, exist_ok=True)

    vocals, no_vocals = _run_demucs(song_audio, demucs_dir)
    if target_voice_ref and os.path.exists(target_voice_ref):
        new_vocals = _run_seed_vc(vocals, target_voice_ref, vc_dir, pitch_shift=int(pitch_shift or 0))
    else:
        new_vocals = vocals

    new_inst = no_vocals
    if generate_new_instruments:
        try:
            mg_wav = work / "musicgen_inst.wav"
            new_inst = _run_musicgen_melody(no_vocals, music_style_prompt, mg_wav)
        except Exception as e:
            print("MusicGen-Melody fallback to Demucs instrumental:", e)
            new_inst = no_vocals

    final_wav = work / "final_ai_cover.wav"
    subprocess.run([
        "ffmpeg", "-y", "-i", new_vocals, "-i", new_inst,
        "-filter_complex", "[0:a]volume=1.1[v];[1:a]volume=0.85[i];[v][i]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[o]",
        "-map", "[o]", "-ar", "44100", str(final_wav),
    ], check=True)
    return str(final_wav), str(new_vocals), str(new_inst)


with gr.Blocks(title="ReelCraft Colab GPU AI Cover") as demo:
    gr.Markdown("# ReelCraft Studio - GPU Stem & AI Cover Server")
    with gr.Tab("Stem Split"):
        a_in = gr.Audio(type="filepath", label="Input Song")
        btn_sep = gr.Button("Split Stems")
        v_out = gr.Audio(type="filepath", label="Vocals")
        i_out = gr.Audio(type="filepath", label="Instrumental")
        btn_sep.click(separate_stems, inputs=[a_in], outputs=[v_out, i_out], api_name="predict")

    with gr.Tab("AI Cover (New Singer + New Instruments)"):
        s_in = gr.Audio(type="filepath", label="Original Song")
        r_in = gr.Audio(type="filepath", label="Target Singer Reference")
        p_in = gr.Slider(-12, 12, value=0, step=1, label="Pitch Shift")
        g_in = gr.Checkbox(value=True, label="Generate New Background Instruments (MusicGen-Melody)")
        m_in = gr.Textbox(value="warm acoustic worship piano, soft strings, gentle drums", label="Music Style Prompt")
        btn_cov = gr.Button("Generate AI Cover")
        cov_out = gr.Audio(type="filepath", label="Final AI Cover")
        cv_out = gr.Audio(type="filepath", label="New Singer Vocals")
        ci_out = gr.Audio(type="filepath", label="New Instrumental")
        btn_cov.click(ai_cover, inputs=[s_in, r_in, p_in, g_in, m_in], outputs=[cov_out, cv_out, ci_out], api_name="ai_cover")


if __name__ == "__main__":
    demo.queue().launch(share=True, debug=False)
