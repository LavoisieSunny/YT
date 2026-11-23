# ReelCraft Studio

Local creator toolkit: media downloader, worship-audio mastering, slideshow music videos, kids rhyme videos,
long-video → vertical-Shorts clipper, precision trimmer. Runs on an 8 GB laptop (measured ≈ 300 MB total
during a 1080p render: ~56 MB Python + ~240 MB FFmpeg; only one heavy render runs at a time).

## Install (Windows)
1. `winget install Gyan.FFmpeg` (or drop `ffmpeg.exe` + `ffprobe.exe` into a `bin` folder next to `run.py`)
2. `pip install -r requirements.txt`
3. Double-click `start.bat` (or `python run.py --browser`)

Check `http://127.0.0.1:8765/api/health` to see which optional features are available.

## What each studio really does
| Studio | Reality |
|---|---|
| Downloader | yt-dlp. YouTube changes often – `pip install -U yt-dlp` if a link fails. Audio from YouTube is lossy (AAC/Opus); WAV is a decode of it, not "studio lossless". |
| Worship mastering | Real convolution reverb (up to 5 s tail), EQ, stereo widening, optional chorus thickening (not harmonies), two-pass loudness to −14 LUFS / −1.5 dB TP. |
| Voice presets | Pitch/EQ/chorus/reverb **presets**, not neural voice conversion. Best with separated stems (`pip install demucs`, ~3 GB RAM). |
| Video studios | Image slideshow with time-based camera motion. Scene images come from the free Pollinations service (rate-limited; retries built in). |
| Clipper | Ranks windows by measured audio energy/dynamics/activity (not an LLM). Subtitles: `pip install faster-whisper` for automatic word-timed captions, otherwise your typed text is spread over the clip. |
| Trimmer | `precise` = frame-accurate re-encode; `precise:false` = instant lossless stream copy (cuts snap to keyframes). |

## Tests
`pip install -r requirements-dev.txt && python test_all_features.py` (offline, uses a temp folder).

## Build an .exe
`python build_exe.py` (put FFmpeg in `bin/` first to bundle it). Data/downloads go to your user profile, not the app folder.

## Verification Status
- **Automated offline test suite**: Verified (42/42 tests pass).
- **UNVERIFIED until tested on live Windows target**: Real YouTube/Instagram downloads; Pollinations and edge-tts availability and Hindi voice names; faster-whisper on real speech and Hindi; pywebview native file dialog integration; PyInstaller built standalone exe execution.
