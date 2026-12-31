"""Optional HyperFrames (heygen-com/hyperframes) motion-graphics bridge.

Generates self-contained animated HTML5/CSS compositions for bottom-panel explainer cards (flow diagrams,
counting stats, kinetic quotes, steps, comparisons) and renders them to MP4 via `hyperframes render` when
Node.js >= 22.19 and the HyperFrames CLI are installed.  Returns None when unavailable so the built-in
Pillow + FFmpeg renderer handles everything seamlessly (including inside standalone .exe builds).
"""
import html
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Optional

log = logging.getLogger("clipper.hyperframes")
_E = html.escape

_ACCENT = {
    "keypoints": "#ffb020",
    "steps": "#22d3ee",
    "compare": "#f472b6",
    "stat": "#34d399",
    "quote": "#fbbf24",
    "flow": "#818cf8",
}


def hyperframes_available() -> bool:
    """True when both `node` and `hyperframes` (or `npx`) are on PATH."""
    return bool(shutil.which("node") and (shutil.which("hyperframes") or shutil.which("npx")))


def card_to_html(card: Dict, duration: float, width: int = 1080, height: int = 960) -> str:
    """Build a self-contained HyperFrames-compatible animated HTML composition for a card."""
    kind = card.get("kind", "keypoints")
    accent = _ACCENT.get(kind, "#ffb020")
    title = _E(str(card.get("title") or ""))
    dur = max(1.5, float(duration or 4.0))

    if kind == "quote":
        hl = str(card.get("hl") or "").strip().lower()
        words_html = " ".join(
            f'<span class="w{" hl" if hl and w.strip(".,!?;:\'\"()-").lower() == hl else ""}" '
            f'style="animation-delay:{0.08 + i * 0.05:.2f}s">{_E(w)}</span>'
            for i, w in enumerate(str(card.get("title") or "").split())
        )
        body = f'<div class="quote-mark">&ldquo;</div><div class="quote-text">{words_html}</div>'
    elif kind == "stat":
        cap = _E(str(card.get("caption") or " ".join(card.get("items") or [])))
        body = (
            f'<div class="chip">BY THE NUMBERS</div>'
            f'<div class="stat-num">{title or "&mdash;"}</div>'
            f'<div class="stat-bar"></div>'
            f'<div class="stat-cap">{cap}</div>'
        )
    elif kind == "flow":
        items = list(card.get("items") or [])[:3]
        nodes = "".join(
            f'<div class="flow-box" style="animation-delay:{i * 0.35:.2f}s">{_E(str(it))}</div>'
            + (f'<div class="flow-arrow" style="animation-delay:{i * 0.35 + 0.18:.2f}s">&#8595;</div>' if i + 1 < len(items) else "")
            for i, it in enumerate(items)
        )
        body = f'<div class="chip">HOW IT CONNECTS</div><h1 class="title">{title}</h1><div class="flow-col">{nodes}</div>'
    elif kind == "compare":
        left = card.get("left") or {}
        right = card.get("right") or {}
        li = "".join(f'<li>{_E(str(x))}</li>' for x in (left.get("items") or [])[:2])
        ri = "".join(f'<li>{_E(str(x))}</li>' for x in (right.get("items") or [])[:2])
        body = (
            f'<div class="chip">VERSUS</div><h1 class="title">{title}</h1>'
            f'<div class="cmp"><div class="cmp-col l"><h3>{_E(str(left.get("label") or ""))}</h3><ul>{li}</ul></div>'
            f'<div class="cmp-col r"><h3>{_E(str(right.get("label") or ""))}</h3><ul>{ri}</ul></div></div>'
        )
    else:
        items = list(card.get("items") or [])[:4]
        rows = "".join(
            f'<div class="step" style="animation-delay:{i * 0.28:.2f}s">'
            f'<span class="num">{i + 1}</span><span>{_E(str(it))}</span></div>'
            for i, it in enumerate(items)
        )
        body = f'<div class="chip">STEP BY STEP</div><h1 class="title">{title}</h1><div class="steps">{rows}</div>'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width={width},initial-scale=1">
<meta name="hyperframes:duration" content="{dur:.2f}">
<meta name="hyperframes:fps" content="30">
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:{width}px;height:{height}px;overflow:hidden;font-family:system-ui,-apple-system,Segoe UI,sans-serif;
background:radial-gradient(circle at 15% 15%,{accent}33,transparent 48%),radial-gradient(circle at 85% 85%,{accent}24,transparent 48%),linear-gradient(180deg,#0b0f1a,#141b30);
color:#f5f7ff;padding:56px 70px;border-left:14px solid {accent};display:flex;flex-direction:column;justify-content:center}}
@keyframes up{{from{{opacity:0;transform:translateY(26px)}}to{{opacity:1;transform:none}}}}
@keyframes pop{{from{{opacity:0;transform:scale(.82)}}to{{opacity:1;transform:scale(1)}}}}
@keyframes sweep{{from{{transform:scaleX(0)}}to{{transform:scaleX(1)}}}}
.chip{{display:inline-block;align-self:flex-start;padding:8px 18px;border-radius:999px;border:2px solid {accent};color:{accent};font:700 22px/1 system-ui;letter-spacing:.08em;margin-bottom:26px;animation:up .35s ease both}}
.title{{font-size:58px;line-height:1.15;font-weight:800;margin-bottom:32px;animation:up .4s ease both}}
.steps{{display:grid;gap:22px}}
.step{{display:flex;align-items:center;gap:22px;background:#1a223c;border:3px solid {accent};border-radius:24px;padding:22px 28px;font-size:38px;font-weight:600;animation:up .45s ease both}}
.num{{width:58px;height:58px;border-radius:50%;background:{accent};color:#0c101c;display:grid;place-items:center;font-weight:800;flex:none}}
.flow-col{{display:grid;gap:14px;justify-items:center}}
.flow-box{{width:72%;text-align:center;background:#1a223c;border:3px solid {accent};border-radius:26px;padding:24px;font-size:40px;font-weight:700;animation:up .45s ease both}}
.flow-arrow{{font-size:44px;color:{accent};font-weight:900;animation:up .3s ease both}}
.stat-num{{font-size:170px;font-weight:900;color:{accent};text-align:center;line-height:1;animation:pop .5s cubic-bezier(.2,1.3,.4,1) both}}
.stat-bar{{width:240px;height:8px;background:{accent};border-radius:4px;margin:28px auto;transform-origin:center;animation:sweep .45s ease .15s both}}
.stat-cap{{font-size:46px;text-align:center;color:#ebeff8;line-height:1.3;animation:up .45s ease .2s both}}
.quote-mark{{font-size:210px;line-height:.6;color:{accent};margin-bottom:10px;animation:pop .4s ease both}}
.quote-text{{font-size:66px;line-height:1.24;font-weight:800}}
.w{{display:inline-block;margin-right:14px;animation:up .35s ease both}}
.w.hl{{color:{accent}}}
.cmp{{display:grid;grid-template-columns:1fr 1fr;gap:24px}}
.cmp-col{{background:#1a223c;border:3px solid {accent};border-radius:24px;padding:28px;animation:up .45s ease both}}
.cmp-col h3{{font-size:36px;color:{accent};margin-bottom:16px}}
.cmp-col li{{font-size:32px;margin:10px 0 0 24px;line-height:1.3}}
</style></head><body>{body}</body></html>"""


def render_motion_card(card: Dict, out_mp4: Path, duration: float, width: int = 1080, height: int = 960) -> Optional[Path]:
    """Render an animated card to MP4 via HyperFrames when installed; returns None otherwise."""
    if not hyperframes_available():
        return None
    cli = shutil.which("hyperframes")
    base_cmd = [cli] if cli else [shutil.which("npx") or "npx", "--yes", "hyperframes"]
    with tempfile.TemporaryDirectory(prefix="hf_card_") as td:
        work = Path(td)
        (work / "index.html").write_text(card_to_html(card, duration, width, height), encoding="utf-8")
        try:
            r = subprocess.run([*base_cmd, "render", str(work), "--output", str(out_mp4)], capture_output=True, text=True, timeout=180)
            if r.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 5_000:
                return out_mp4
        except Exception as e:
            log.warning("HyperFrames render skipped (%s)", e)
    return None
