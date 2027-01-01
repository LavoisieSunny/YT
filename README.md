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


---------------------------------------------------------------------------------------------------
## Shorts & Reels Studio (clipper) - how it really works

Paste a YouTube link (or choose a video file) and press **Find best moments**:

1. **Transcript** - YouTube captions are used when they exist (no model, ~2 s). Otherwise the audio is transcribed locally with
   `faster-whisper` (CPU, int8; the model downloads on first use). A `.srt` next to a local video is used automatically.
2. **Moment finder** - reads the TEXT: splits it into sentences, builds clips that start and end on sentence boundaries, discards
   ads / sponsor reads / disclaimers / intro chatter, and scores hook, clarity, value, flow and focus. Weak candidates (< 40) are hidden.
   With a Claude API key (Settings) the best candidates are re-ranked and the hook titles are written by the model.
3. **Reel** - speaker on top (face-tracked), automatic diagram cards on the bottom (steps / key points / compare / big number, timed to
   what is being said), word-by-word highlighted captions from the real transcript, hook banner, loudness-normalised audio.
4. **Post kit** - 3 YouTube titles, 3 Instagram hooks, YouTube description, Instagram caption and 30 lowercase hashtags
   (+ the 15 YouTube / 5 Instagram subsets). One click copies each.

Limits (be aware):
- The rating is an ESTIMATE from the transcript. It cannot see the video or predict the algorithm.
- Offline titles/cards are rule-based. A Claude key makes them noticeably cleaner.
- Diagram cards are generated info-cards (text + shapes), not AI-drawn illustrations.
- Download safeguard: clips are cut from a verified section download, or from the full cached video with an exact seek.
- UNVERIFIED on a real machine: live YouTube caption fetching, local Whisper speed/accuracy, Claude calls, Hindi card fonts
  (needs a Devanagari font such as Nirmala UI), face tracking on Windows.

## Kids Rhyme Studio (Kids tab, top card)
Paste a rhyme link and/or a topic, pick Hindi or English, press **Create video and reels**. You get, in `Kids_Rhymes/<title>/`:
- `<title> - Full Video.mp4`
- `<title> - Reel 1.mp4` ... (2-3 vertical reels, 15-30 s)
- `<title> - Post Guide.docx` (titles, taglines, hashtags, description for the video and every reel) and `UPLOAD_DESK.html` (same text with Copy buttons)
- `project.json` and `_assets/` (lets a run be re-cut or resumed)

Real singing needs the optional Colab server (`colab_song_server.py`, set `SONG_API_URL`); without it a spoken chant is used.

### For a future agent
`app/agent_tools.py` is the single registry of callable tools (`kids_create_project`, `kids_list_projects`, `kids_get_project`, `kids_recut_reels`, `kids_resume_project`, `job_status`, `job_cancel`, `clipper_analyze`, `clipper_download_all`).
`GET /api/agent/tools` lists them with JSON schemas, `POST /api/agent/call {"name", "args"}` runs one (long ones return a `job_id`; poll `/api/jobs/<id>`). Add new capabilities by adding an entry there.

## Titles, tags and credit (SEO)
During analysis the app finds who is in the video (host, guest, show, channel handle) from the title, channel and transcript, asks YouTube
autocomplete what people really search, then makes every clip's titles, description, hashtags and tags field carry those names
(`app/metadata/seo.py`). Download All writes the Word guide and upload desk **first**, then renders the clips you choose (Top 5/8/12/All).

## Learn an edit style from a viral video
Shorts tab -> "Learn the edit style of a viral video": paste a link (or a file in your user folder). The app measures the cut pace, soft zoom
changes, caption colour/position, split-vs-full layout, loudness, pauses and (if captions exist) speech pace
(`app/clipper/stylelearn.py`), then **Apply** sets the punch-in zoom period/strength, default caption style and default layout for new reels.
It measures style only; caption colour and layout are pixel estimates. It does not copy footage, audio or words.

## HyperFrames motion-graphics (optional)
`app/clipper/hyperframes.py` can render animated HTML5/CSS explainer cards (`flow`, `stat`, `quote`, `steps`, `compare`) using
[heygen-com/hyperframes](https://github.com/heygen-com/hyperframes) when Node.js >= 22.19 and `hyperframes` are installed (`USE_HYPERFRAMES=true`).
Without Node/HyperFrames (including `.exe` builds), the app uses its built-in Pillow + FFmpeg renderer automatically.

## My viral playbook
Shorts tab -> "My viral playbook". Paste a video link (its captions are read) or paste a transcript / your own notes. The app lists the concrete
rules the speaker gives; you tick the ones to keep. Saved, enabled rules are added to the prompts that pick clips, judge them, plan the visuals and
write titles/descriptions/hashtags (`app/clipper/playbook.py`), and the posting/thumbnail rules appear as a checklist at the top of the upload desk
and the Word guide. Rules are stored in `app_data/playbook.json`; switch any off or delete it.
