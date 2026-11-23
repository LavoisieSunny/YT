# Fix log – every change, where, and why
(✔ = reproduced before fixing and verified after, with ffmpeg 6.1 / Python 3.12)

## A. Crashes / wrong results
| # | File | Problem | Fix |
|---|---|---|---|
| 1 ✔ | app/main.py | `time` never imported → 13 endpoints raised NameError (trim, video create, kids, clipper render, history…) | `import time` (file rewritten) |
| 2 ✔ | app/main.py `/api/video/create` | validated/fetched `audio_path` but passed `req.audio_path` → YouTube-URL soundtracks always failed | uses the resolved path |
| 3 ✔ | clipper/engine.py | hard-coded `crop=608:1080:656:0` → ffmpeg error on any non-1080p source | crop width = `ih*9/16`, x from real width/height |
| 4 ✔ | video_studio/engine.py trim | `.webm/.flac/.ogg/.opus` crashed (libx264 into WebM; audio files treated as video by extension) | ffprobe decides audio/video; safe container fallback; real path returned |
| 5 ✔ | video_studio/engine.py | zoom/pan formulas finished after ~3 s → picture frozen rest of scene (frames at 6 s & 11 s PSNR 49.8 dB) | progress-based `on/frames` motion over whole scene |
| 6 | video_studio/engine.py | `scale=W:H` stretched images of another aspect ratio | `force_original_aspect_ratio=increase,crop` |
| 7 ✔ | ai_music/client.py + video | `asetrate` pitch change also changed speed (8.0 s → 7.14 s) → vocals drifted from instrumental | `atempo=1/f` compensation (all 10 presets keep length) |
| 8 | ai_music/client.py | "stem fallback" was a band-pass + centre-cut; result = doubled, de-synced song | real Demucs (local/cloud) or honest full-mix effect, `stem_method` reported |
| 9 | video_studio narrator | SAPI sample rate assumed 44.1 kHz (usually 22.05) → chipmunk; `win32com` crash on non-Windows | reads real rate; edge-tts first; clear error |
| 10 | downloader | `x.com` substring matched dropbox.com/netflix.com | hostname matching |
| 11 | downloader/clipper | no `noplaylist` → `watch?v=…&list=…` resolved/downloaded the whole playlist | `noplaylist: True` everywhere |
| 12 | clipper | segment template without `%(ext)s` → unpredictable output name | proper template + `merge_output_format` |
| 13 | main/video | temp dir = `output.parent.parent` → "Clean cache" missed temp files when download folder was customised | single temp root (`BASE_DIR/.studio_temp`) |
| 14 | config.py | frozen exe wrote downloads/history inside `_internal`; history read-modify-write race; non-atomic JSON | per-user data dir, lock, atomic `os.replace` |
| 15 | run.py | auto mode started a 2nd server on the same port if WebView failed; fixed 1.2 s sleep; `--windowed` exe crashed on uvicorn logging | single server, port probe/health wait, log file |

## B. Performance / 8 GB RAM
| File | Change |
|---|---|
| main.py | `async def` + blocking ffmpeg froze the whole server → plain `def` (thread pool) |
| ffmpeg_utils.py | `heavy_job()` semaphore: one heavy render at a time; ffmpeg BELOW_NORMAL priority on Windows; threads = cores−1 (max 4) |
| clipper | blur at ¼ resolution then upscale: 19.7 s → 8.5 s per 10 s clip ✔; face detection on 640 px frames; `veryfast` |
| video studio | pre-scale 1.5× not 2×; clips encoded `veryfast crf20` (they ARE the final stream-copied video; ultrafast made files 2–3× bigger) |
| clipper analysis | per-second loudness via ffmpeg (0.5 s for a 2-min video), no numpy |
| faster-whisper | optional, `base` int8, loaded per clip and freed (≈300 MB) |

## C. Quality
| File | Change |
|---|---|
| mastering.py | `aecho` slap-delay → real `afir` convolution reverb with generated stereo IR (tail verified); single-pass → measured linear two-pass loudnorm; `-vn`; TP −1.5 |
| clipper | emoji stripped (Arial has no glyphs → boxes); text via `textfile=` (no `: % , ; [ ] \` breakage); ASS subtitles with real timing; Linux/macOS fonts |
| clipper | **fake AI removed**: hard-coded scores/positions replaced by measured energy ranking; placeholder text no longer burned into videos |
| ffmpeg errors | `run_ffmpeg()` shows ffmpeg's own message instead of "exit status 1" |
| images | Pollinations: retries, content-type + size validation |
| labels | removed false claims ("24-bit WAV", "lossless", "0 % loss", "60 fps" (it is 30), "AI vocal style transfer") |

## D. Security
| File | Change |
|---|---|
| static/js/app.js | history list injected YouTube titles via `innerHTML` (stored XSS) → `escapeHtml` |
| main.py | `/api/stream-file` served ANY file → media extensions only, inside home/app/download folders; TrustedHost (DNS-rebinding) guard; `explorer` shell strings → argument lists, cross-platform; settings whitelist |

## E. Tests / packaging
* test_all_features.py was out of sync (expected fields that never existed, needed internet) → rewritten, offline, 24 checks.
* requirements: added opencv-headless, pywin32 (Windows only), edge-tts; pyinstaller moved to dev; ffmpeg check in start.bat/run.py.
* Removed from the zip: personal download history (contains your Windows username), `__pycache__`, sample output video.

## NOT verified here (needs your machine)
Real YouTube/Instagram downloads, Pollinations/Hugging Face availability, edge-tts, faster-whisper, local Demucs, WebView2 window, PyInstaller build, face model on Windows.
