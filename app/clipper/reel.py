"""
Reel renderer: speaker on top, auto-generated diagram cards on the bottom, word-by-word captions, hook banner.

Layouts
  visual_split : top 50 % = speaker (face-tracked, wide crop so two people fit), bottom 50 % = timed diagram cards   (default)
  speaker_full : full-screen 9:16 face-tracked speaker + captions (no cards)
All geometry is computed from the real source size (works for 720p / 1080p / 4K / vertical sources).
"""
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from app import jobs
from app.clipper.broll import fetch_broll
from app.clipper.pacing import compact_clip_pauses
from app.clipper.reframe import plan_reframe, speaker_filters
from app.clipper.engine import _SUB_STYLES, _cues_from_words, _transcribe_words, detect_active_speaker_crop, get_temp_dir
from app.clipper.source import get_clip_source
from app.clipper.transcript import devanagari_to_hinglish
from app.clipper.visuals import plan_cards, render_card, _has_devanagari
from app.config import BASE_DIR, get_settings
from app.utils.ffmpeg_utils import (ensure_disk, even_cues, ffmpeg_threads, filter_path, find_font, heavy_job, probe,
                                    run_ffmpeg, safe_unlink, strip_emoji, verify_media, wrap_text, write_ass,
                                    write_ass_events, write_text_file)
from app.utils.sync_tools import karaoke_events

logger = logging.getLogger("clipper.reel")
FPS = 30


def _even(x: float) -> int:
    return int(x) // 2 * 2


def _hindi_font() -> Optional[str]:
    return "Nirmala UI" if __import__("sys").platform == "win32" else "Noto Sans Devanagari"


def _punch(src: str, out: str, w: int, h: int) -> str:
    """Punch-in zoom: zoomed for half of every period. Period and strength come from Settings (learned from a reference video)."""
    cfg = get_settings()
    every = int(cfg.get("style_zoom_every", 8) or 0)
    if every <= 0:
        return f"[{src}]null[{out}]"
    pct = max(2, min(20, int(cfg.get("style_zoom_percent", 8) or 8)))
    zw, zh = int(w * (1 + pct / 100)) // 2 * 2, int(h * (1 + pct / 100)) // 2 * 2
    return (f"[{src}]split[{out}a][{out}b];[{out}b]scale={zw}:{zh},crop={w}:{h}[{out}z];"
            f"[{out}a][{out}z]overlay=enable='gte(mod(t,{every}),{every / 2:g})':shortest=1[{out}]")


def render_reel(source: str, start: float, duration: float, words_abs: Sequence[Tuple[float, float, str]],
                hook_title: str = "", layout: str = "visual_split", caption_style: str = "karaoke_yellow",
                caption_mode: str = "auto", custom_text: str = "", visuals: bool = True,
                cards: Optional[List[Dict]] = None, out_path: Optional[Path] = None, draft: bool = False,
                face_track: bool = True, burn_hook: bool = True, notes: Optional[List[str]] = None,
                cache_dir: Optional[Path] = None, tighten_pauses: Optional[bool] = None) -> Dict:
    notes = notes if notes is not None else []
    duration = max(5.0, min(float(duration), 180.0))
    if draft:
        duration = min(duration, 10.0)
    temp = get_temp_dir(BASE_DIR)
    cache_dir = cache_dir or temp
    stamp = int(time.time() * 1000)
    OW, OH = (540, 960) if draft else (1080, 1920)
    TOP = OH // 2
    BOT = OH - TOP
    api_key = (get_settings().get("gemini_api_key") or get_settings().get("anthropic_api_key") or "").strip()
    made: List[Path] = []

    with heavy_job():
        src_tmp: List[Path] = []
        try:
            ensure_disk(out_path.parent if out_path else temp, 2.0)
            with jobs.span(0, 25):
                src, seek, src_tmp = get_clip_source(source, start, duration, cache_dir)
            info = probe(str(src))
            if not info["has_video"]:
                raise ValueError("The selected file has no video stream.")
            if info["duration"] and seek >= info["duration"] - 1.0:
                raise ValueError(f"This clip starts at {int(seek)}s but the video file is only {int(info['duration'])}s long. "
                                 "Re-run the analysis (the source may have changed).")
            W, H = info["width"], info["height"]

            # ---- words relative to the clip (convert Devanagari Hindi -> Hinglish so captions are crisp Hinglish)
            words = [(max(0.0, a - start), b - start, t) for a, b, t in words_abs if a >= start - 0.05 and b <= start + duration + 0.15]
            if not words and caption_mode == "auto" and not draft:
                words = _transcribe_words(src, seek, duration, get_settings().get("whisper_model", "base"), temp, notes)
            words = [(a, b, devanagari_to_hinglish(t) if _has_devanagari(t) else t) for a, b, t in words]
            if _has_devanagari(custom_text):
                custom_text = devanagari_to_hinglish(custom_text)
            if _has_devanagari(hook_title):
                hook_title = devanagari_to_hinglish(hook_title)
            hindi = False
            words = [(a, b, t.replace(">>", "").strip()) for a, b, t in words if t.replace(">>", "").strip()]
            do_tighten = bool(get_settings().get("tighten_pauses", False)) if tighten_pauses is None else bool(tighten_pauses)
            if do_tighten and words and not draft:
                paced_mp4 = temp / f"paced_{stamp}.mp4"
                new_src, new_seek, new_dur, new_words, n_gaps = compact_clip_pauses(
                    src, seek, duration, words, paced_mp4, has_audio=bool(info.get("has_audio"))
                )
                if n_gaps > 0:
                    made.append(paced_mp4)
                    src, seek, duration, words = new_src, new_seek, new_dur, new_words
                    notes.append(f"Removed {n_gaps} silent pause(s) with synced captions.")

            # ---- visual cards & B-roll PiP
            used_layout = layout
            card_files: List[Tuple[Path, float, float]] = []
            broll_file: Optional[Path] = None
            footage: Dict[int, Path] = {}
            fade_in: List[bool] = []
            if layout == "broll_pip":
                from app.video_studio.pro_editor import BROLL_DIR
                brolls = sorted(p for p in BROLL_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".mp4", ".mov")) if BROLL_DIR.exists() else []
                if brolls:
                    broll_file = brolls[int(start) % len(brolls)]
                else:
                    used_layout = "speaker_full"
            elif layout == "visual_split":
                plan = cards if cards else (plan_cards(words, duration, api_key, max_cards=max(8, min(20, round(duration / 4.5)))) if (visuals and words) else [])
                plan = sorted((dict(c) for c in plan), key=lambda c: float(c.get("start", 0)))
                for n, c in enumerate(plan):  # stretch cards so the bottom half is never blank
                    c["start"] = 0.3 if n == 0 else float(c.get("start", 0))
                    c["end"] = float(plan[n + 1].get("start", 0)) if n + 1 < len(plan) else duration - 0.1
                for i, c in enumerate(plan):
                    a, b = max(0.3, float(c.get("start", 0))), min(duration - 0.1, float(c.get("end", 0)))
                    if b - a < 1.5:
                        continue
                    png = temp / f"card_{stamp}_{i}.png"
                    if c.get("kind") == "broll":
                        clip = fetch_broll(c.get("query", ""), temp / f"broll_{stamp}_{i}.mp4")
                        if clip:
                            footage[len(card_files)] = clip; made.append(clip)
                        else:
                            c = dict(c, kind="stat", caption="")
                    elif get_settings().get("use_hyperframes") and not c.get("cont"):
                        from app.clipper.hyperframes import render_motion_card
                        hf_clip = render_motion_card(c, temp / f"hf_{stamp}_{i}.mp4", b - a, OW, BOT)
                        if hf_clip:
                            from PIL import Image
                            footage[len(card_files)] = hf_clip; made.append(hf_clip)
                            Image.new("RGBA", (OW, BOT), (0, 0, 0, 0)).save(png); made.append(png)
                            fade_in.append(False)
                            card_files.append((png, a, b))
                            continue
                    render_card(c, png); made.append(png)
                    fade_in.append(not c.get("cont"))
                    card_files.append((png, a, b))
                if not card_files:
                    used_layout = "speaker_full"
                    notes.append("No footage panel for this clip (needs an AI key and a Pexels key) - used the full-screen speaker layout.")
            else:
                used_layout = "speaker_full"
            split = used_layout == "visual_split"
            is_broll_pip = used_layout == "broll_pip" and broll_file is not None

            # ---- geometry
            if split:
                aspect = OW / TOP
                cw = min(W, _even(H * aspect)); ch = min(H, _even(cw / aspect)); cw = _even(ch * aspect) if ch < H else cw
            else:
                cw, ch = _even(H * 9 / 16), H
                if cw > W:
                    cw, ch = _even(W), _even(W * 16 / 9)
            cx = max(0, (W - cw) // 2)
            segs = None
            if face_track and W > cw + 4:
                with jobs.span(25, 30):
                    try:
                        segs = plan_reframe(src, seek, duration, W, H, cw, notes)
                    except Exception as e:
                        notes.append(f"Smart reframe failed ({e}); used one crop for the clip.")
                    if segs is None:
                        cx = detect_active_speaker_crop(src, seek, duration, W, H, notes, crop_w=cw)
            cy = max(0, (H - ch) // 2)
            chain = []
            warm = bool(get_settings().get("warm_grade", True)) and not draft
            spk_label = "spk_raw" if warm else "spk"
            if split:
                chain += speaker_filters(segs, cx, cw, ch, cy, OW, TOP, spk_label)
                if warm:
                    chain.append(f"[{spk_label}]eq=contrast=1.04:saturation=1.10:brightness=0.01,colorbalance=rs=0.03:gs=0.01:bs=-0.03[spk]")
                chain.append(_punch("spk", "top", OW, TOP))
                chain.append(f"color=c=0x0b0f1a:s={OW}x{BOT}:r={FPS}[panel]")
                prev = "panel"
                for k, (png, a, b) in enumerate(card_files):
                    if k in footage:
                        n_in = 1 + len(card_files) + list(footage).index(k)
                        chain.append(f"[{n_in}:v]scale={OW}:{BOT}:force_original_aspect_ratio=increase,crop={OW}:{BOT},fps={FPS},setsar=1,"
                                     f"setpts=PTS+{a:.2f}/TB,scale=w='trunc({OW}*(1.0+0.10*clip((t-{a:.2f})/{b - a:.2f},0,1))/2)*2':h=-2:eval=frame,"
                                     f"crop={OW}:{BOT}[b{k}]")
                        chain.append(f"[{prev}][b{k}]overlay=0:0:eof_action=pass:enable='between(t,{a:.2f},{b:.2f})'[pb{k}]")
                        prev = f"pb{k}"
                    fade = "fade=t=in:st=0:d=0.3:alpha=1," if fade_in[k] else ""
                    chain.append(f"[{k + 1}:v]format=rgba,scale={OW}:{BOT},{fade}setpts=PTS+{a:.2f}/TB[c{k}]")
                    slide = f"y='if(lt(t,{a + 0.3:.2f}),{BOT}*pow(max(0,1-(t-{a:.2f})/0.3),2),0)'" if fade_in[k] else "y=0"
                    chain.append(f"[{prev}][c{k}]overlay=x=0:{slide}:eof_action=pass[p{k}]")
                    prev = f"p{k}"
                chain.append(f"[top][{prev}]vstack=inputs=2:shortest=1[v1]")
            elif is_broll_pip:
                pip_d = _even(OW * 0.34)
                r = pip_d / 2.0
                px, py = OW - pip_d - int(OW * 0.05), int(OH * 0.14)
                chain.append(f"[1:v]scale={OW}:{OH}:force_original_aspect_ratio=increase,crop={OW}:{OH},setsar=1[bg]")
                chain.append(
                    f"[0:v]crop={min(W, H)}:{min(W, H)}:{max(0, (W - min(W, H)) // 2)}:{max(0, (H - min(W, H)) // 2)},"
                    f"scale={pip_d}:{pip_d},format=yuva420p,"
                    f"geq=lum='p(X,Y)':cb='p(X,Y)':cr='p(X,Y)':a='if(lte(hypot(X-{r:.1f},Y-{r:.1f}),{r - 2:.1f}),255,0)'[pip]"
                )
                chain.append(f"[bg][pip]overlay={px}:{py}:shortest=1[v1]")
            else:
                chain += speaker_filters(segs, cx, cw, ch, cy, OW, OH, spk_label)
                if warm:
                    chain.append(f"[{spk_label}]eq=contrast=1.04:saturation=1.10:brightness=0.01,colorbalance=rs=0.03:gs=0.01:bs=-0.03[spk]")
                chain.append(_punch("spk", "v1", OW, OH))
            cur = "v1"

            # ---- hook banner (first 3.5 s)
            hook_txt = None
            hook = strip_emoji(hook_title or "")
            if burn_hook and hook:
                hook_txt = write_text_file("\n".join(wrap_text(hook, 22)[:3]), temp); made.append(hook_txt)
                fs = int((64 if split else 72) * OW / 1080)
                y = int((70 if split else 260) * OH / 1920)
                chain.append(f"[{cur}]drawtext=fontfile='{filter_path(find_font())}':textfile='{filter_path(hook_txt)}':reload=0:expansion=none:"
                             f"fontsize={fs}:fontcolor=white:box=1:boxcolor=black@0.72:boxborderw={int(16 * OW / 1080)}:line_spacing=8:"
                             f"x=(w-text_w)/2:y={y}:enable='between(t,0,3.5)'[v_hook]")
                cur = "v_hook"

            # ---- captions
            ass = temp / f"subs_{stamp}.ass"; made.append(ass)
            color, size = _SUB_STYLES.get(caption_style, _SUB_STYLES["karaoke_yellow"])
            size = max(26, int(size * OW / 1080))
            margin_v = (BOT + int(34 * OH / 1920)) if split else int(330 * OH / 1920)
            font_name = _hindi_font() if hindi else None
            cap_kind = "none"
            if caption_mode == "custom" and custom_text.strip():
                write_ass(ass, even_cues(strip_emoji(custom_text), duration, 4), OW, OH, size, color, "#000000", margin_v=margin_v, upper=not hindi)
                cap_kind = "custom"
            elif caption_mode != "off" and words:
                up = [(a, b, t if hindi else t.upper()) for a, b, t in words]
                if caption_style.startswith("karaoke"):
                    write_ass_events(ass, karaoke_events(up, per_chunk=3), OW, OH, size, color, secondary_hex="#FFFFFF", margin_v=margin_v, font_name=font_name)
                else:
                    write_ass(ass, _cues_from_words(words), OW, OH, size, color, "#000000", margin_v=margin_v, upper=not hindi)
                cap_kind = "karaoke" if caption_style.startswith("karaoke") else "words"
            elif caption_mode != "off":
                notes.append("No transcript for this clip, so no captions were burned in.")
            if cap_kind != "none":
                chain.append(f"[{cur}]subtitles={ass.name}[v_sub]")
                cur = "v_sub"
            # ---- channel logo, faint, in a corner (Settings -> Logo)
            logo_idx = None
            lcfg = get_settings()
            lp = Path(str(lcfg.get("logo_path") or "").strip().strip('"'))
            if lp.is_file() and lp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                logo_idx = 1 + (1 if is_broll_pip and broll_file else 0) + len(card_files) + len(footage)
                op = max(5, min(100, int(lcfg.get("logo_opacity") or 22))) / 100
                lw = int(OW * max(6, min(40, int(lcfg.get("logo_scale") or 14))) / 100) // 2 * 2
                m = int(OW * 0.04)
                pos = {"top_left": f"x={m}:y={m}", "bottom_left": f"x={m}:y=H-h-{m}", "bottom_right": f"x=W-w-{m}:y=H-h-{m}"}.get(
                    str(lcfg.get("logo_position")), f"x=W-w-{m}:y={m}")
                chain.append(f"[{logo_idx}:v]format=rgba,scale={lw}:-1,colorchannelmixer=aa={op:.2f}[lg]")
                chain.append(f"[{cur}][lg]overlay={pos}[v_logo]")
                cur = "v_logo"
            # ---- sleek animated progress bar across the reel
            bar_y = (TOP - 4) if split else (OH - 10)
            # (drawbox cannot use the clock `t` on every FFmpeg build: `t` there means thickness, and some builds refuse to start.
            #  A thin coloured strip that slides in with overlay works everywhere.)
            chain.append(f"color=c=0xf59e0b:s={OW}x6:r={FPS}:d={duration:.2f},format=rgba,colorchannelmixer=aa=0.95[pbar]")
            chain.append(f"[{cur}][pbar]overlay=x='-w+w*t/{duration:.2f}':y={bar_y}:eof_action=pass[vout]")
            final_map = "[vout]"

            # ---- encode
            out_path = Path(out_path or (BASE_DIR / "downloads" / "Viral_Clips" / f"Reel_{stamp}.mp4"))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            audio = []
            if info.get("has_audio"):
                audio = (["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if not draft else []) + ["-c:a", "aac", "-b:a", "192k"]
            args = ["-ss", f"{seek:.3f}", "-i", str(Path(src).resolve())]
            if is_broll_pip and broll_file:
                args += ["-stream_loop", "-1", "-i", str(broll_file.resolve())]
            for png, a, b in card_files:
                args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{b - a:.2f}", "-i", str(png.resolve())]
            for n_card, clip in footage.items():
                length = card_files[n_card][2] - card_files[n_card][1]
                args += ["-stream_loop", "-1", "-t", f"{length:.2f}", "-i", str(clip.resolve())]
            if logo_idx is not None:
                args += ["-loop", "1", "-t", f"{duration:.2f}", "-i", str(lp.resolve())]
            args += ["-filter_complex", ";".join(chain), "-map", final_map, "-map", "0:a:0?", "-t", f"{duration:.2f}",
                     "-c:v", "libx264", "-preset", "ultrafast" if draft else "veryfast", "-crf", "30" if draft else "20",
                     "-pix_fmt", "yuv420p", "-r", str(FPS), *audio, "-movflags", "+faststart", "-threads", str(ffmpeg_threads()), str(out_path.resolve())]
            with jobs.span(30, 95):
                run_ffmpeg(args, what="Reel render", cwd=temp, expected=duration)
            verify_media(out_path, expected_width=OW, expected_height=OH, require_audio=bool(info.get("has_audio")))
            if info.get("has_audio") and not draft:
                try:
                    from app.video_studio.pro_editor import mix_sfx_at_timestamps, SFX_DIR
                    sfx_ts = [a for _, a, _ in card_files] if (split and card_files) else ([0.15] if burn_hook and hook else [])
                    sfx_name = "c01_transitions__01_silk_air_whoosh_fast.wav" if (split and card_files) else "c03_ui_pops__01_soft_wooden_pop.wav"
                    sfx_file = SFX_DIR / sfx_name
                    if sfx_ts and sfx_file.exists():
                        sfx_tmp = temp / f"reel_sfx_{stamp}.mp4"
                        made.append(sfx_tmp)
                        mix_sfx_at_timestamps(str(out_path), sfx_ts, sfx_tmp, str(sfx_file), sfx_gain=0.16)
                        if sfx_tmp.exists() and sfx_tmp.stat().st_size > 10000:
                            sfx_tmp.replace(out_path)
                except Exception as e:
                    logger.warning("Reel SFX mix skipped: %s", e)
            return {"path": str(out_path.resolve()), "layout": used_layout, "captions": cap_kind, "cards": len(card_files), "duration": duration}
        finally:
            safe_unlink(*made, *src_tmp)

