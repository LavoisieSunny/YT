"""
ReelCraft Kids Studio - Google Colab SINGING server (ACE-Step 1.5)
===================================================================
STATUS: written from the public ACE-Step 1.5 / diffusers documentation. NOT yet run on a GPU, so expect to adjust
the model id or call below on first use. The app falls back to its built-in chant if this server is unreachable.

HOW TO USE (Colab, free T4 GPU):
1. Runtime -> Change runtime type -> T4 GPU.
2. Cell 1:   !pip install -q -U fastapi uvicorn diffusers transformers accelerate soundfile torch
             !wget -q https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -O cf && chmod +x cf
3. Cell 2:   paste this whole file and run it. It prints a  https://xxxx.trycloudflare.com  address.
4. In the app: Settings / .env  ->  SONG_API_URL=https://xxxx.trycloudflare.com
"""
import io
import os
import re
import subprocess
import threading

import soundfile as sf
import torch
import uvicorn
from fastapi import FastAPI
from fastapi.responses import Response
from pydantic import BaseModel

MODEL = os.environ.get("ACE_MODEL", "ACE-Step/acestep-v15-xl-turbo-diffusers")    # check the exact id on huggingface.co/ACE-Step
app = FastAPI()
_pipe = None


def pipe():
    global _pipe
    if _pipe is None:
        from diffusers import AceStepPipeline
        _pipe = AceStepPipeline.from_pretrained(MODEL, torch_dtype=torch.float16).to("cuda")   # T4 has no fast bfloat16
    return _pipe


class Song(BaseModel):
    prompt: str
    lyrics: str
    duration: int = 60
    bpm: int = 100
    language: str = "en"


@app.post("/song")
def song(req: Song):
    p = pipe()
    out = p(prompt=req.prompt, lyrics=req.lyrics, audio_duration=float(max(10, min(req.duration, 240))), bpm=req.bpm,
            vocal_language=req.language)
    audio = out.audios if hasattr(out, "audios") else out
    a = audio[0]
    if getattr(a, "ndim", 2) == 3:
        a = a[0]
    buf = io.BytesIO()
    sf.write(buf, a.T.cpu().float().numpy(), p.sample_rate, format="WAV")
    return Response(buf.getvalue(), media_type="audio/wav")


@app.get("/health")
def health():
    return {"ok": True, "model": MODEL}


def _tunnel():
    proc = subprocess.Popen(["./cf", "tunnel", "--url", "http://localhost:8000"], stderr=subprocess.PIPE, text=True)
    for line in proc.stderr:
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
        if m:
            print("\nSONG_API_URL=" + m.group(0) + "\n")
            break


if __name__ == "__main__" or "get_ipython" in globals():
    threading.Thread(target=_tunnel, daemon=True).start()
    uvicorn.run(app, host="0.0.0.0", port=8000)
