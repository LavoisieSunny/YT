"""One folder per podcast: every clip in its own sub-folder with copy-ready text files, plus an UPLOAD_DESK.html page."""
import html
import re
from pathlib import Path
from typing import Dict, List, Tuple

E = html.escape


def _fields(kit: Dict, c: Dict, credit: str) -> List[Tuple[str, str]]:
    yt, ig = kit.get("youtube") or {}, kit.get("instagram") or {}
    titles = yt.get("titles") or [c.get("hook_title") or ""]
    tags = kit.get("hashtags_30") or c.get("hashtags") or []
    out = [("YouTube title (best)", titles[0])]
    out += [(f"Title option {i}", t) for i, t in enumerate(titles[1:], 2)]
    if kit.get("notes"):
        out.append(("Before you upload", kit["notes"]))
    if (kit.get("instagram") or {}).get("hooks"):
        out.append(("Taglines (hooks)", "\n".join(kit["instagram"]["hooks"])))
    out += [("YouTube description", yt.get("description", "")), ("Pinned comment", yt.get("pinned_comment", "")),
            ("Instagram caption", ig.get("caption", "")), ("YouTube tags field", yt.get("tags_field", "")),
            ("All hashtags", " ".join(map(str, tags))), ("Credit line", credit)]
    return [(k, v) for k, v in out if str(v).strip()]


CHECKLIST_AREAS = ("posting", "thumbnail", "hashtags", "title", "description")


def checklist_rules() -> List[str]:
    """Enabled playbook rules that are about uploading (not about picking clips), for the pre-upload checklist."""
    from app.clipper import playbook
    return [r["text"] for r in playbook.load() if r.get("enabled", True) and r.get("area") in CHECKLIST_AREAS]


def write_pack(out_dir: Path, entries: List[Tuple[int, str, Dict]], title: str, source: str, creator: str, write_txt: bool = True) -> Path:
    rules = checklist_rules()
    checklist_html = ("<section><h2>Before you upload (your playbook)</h2>" + "".join(f'<label class="done"><input type="checkbox"> {E(r)}</label>' for r in rules) + "</section>") if rules else ""
    credit = f"Original: {creator} - {source}" if creator else f"Original: {source}"
    cards = []
    for idx, rel, c in entries:
        fields = _fields(c.get("postkit") or {}, c, credit)
        clip_dir = (out_dir / rel).parent
        for name, text in (fields if write_txt else []):   # plain .txt files, one per field
            fn = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") + ".txt"
            (clip_dir / fn).write_text(str(text), encoding="utf-8")
        rows = "".join(
            f'<div class="f"><div class="h"><b>{E(k)}</b><button onclick="cp(this)">Copy</button></div>'
            f'<pre>{E(str(v))}</pre></div>' for k, v in fields)
        cards.append(f'<section data-id="{idx}"><h2>{idx:02d}. {E(str(c.get("hook_title") or rel))} '
                     f'<small>{E(str(c.get("formatted_range", "")))}</small></h2><div class="g">'
                     f'<video src="{E(rel.replace(chr(92), "/"))}" controls preload="metadata"></video><div>{rows}</div></div>'
                     f'<label class="done"><input type="checkbox" onchange="mark(this)"> Uploaded</label></section>')
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Upload desk - {E(title)}</title><style>
:root{{--bg:#fff;--card:#f4f5f8;--tx:#14171f;--mut:#5b6272;--ac:#d97706}}
@media(prefers-color-scheme:dark){{:root{{--bg:#0d1017;--card:#171b26;--tx:#eef0f6;--mut:#9aa3b8;--ac:#fbbf24}}}}
body{{margin:0;background:var(--bg);color:var(--tx);font:15px/1.5 system-ui,sans-serif;padding:24px;max-width:1100px;margin-inline:auto}}
h1{{font-size:22px}}section{{background:var(--card);border-radius:12px;padding:16px;margin:18px 0}}h2{{font-size:17px;margin:0 0 12px}}
small{{color:var(--mut);font-weight:400}}.g{{display:grid;grid-template-columns:240px 1fr;gap:16px}}video{{width:100%;border-radius:8px;background:#000}}
.f{{margin-bottom:10px}}.h{{display:flex;justify-content:space-between;align-items:center}}button{{background:var(--ac);color:#111;border:0;border-radius:6px;padding:4px 12px;cursor:pointer;font-weight:600}}
pre{{white-space:pre-wrap;word-break:break-word;margin:4px 0 0;background:var(--bg);padding:8px 10px;border-radius:6px;font:13px/1.45 ui-monospace,monospace}}
.done{{display:block;margin-top:8px;color:var(--mut)}}section.ok{{opacity:.5}}@media(max-width:720px){{.g{{grid-template-columns:1fr}}}}</style></head><body>
<h1>{E(title)}</h1><p style="color:var(--mut)">{len(entries)} clips. Click Copy, paste into YouTube or Instagram, tick Uploaded.</p>{checklist_html}{''.join(cards)}
<script>
function cp(b){{var t=b.closest('.f').querySelector('pre').innerText;(navigator.clipboard?navigator.clipboard.writeText(t):Promise.reject()).catch(function(){{var a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove()}});var o=b.textContent;b.textContent='Copied';setTimeout(function(){{b.textContent=o}},1200)}}
var K='desk:'+document.title;function mark(c){{c.closest('section').classList.toggle('ok',c.checked);try{{var s=JSON.parse(localStorage.getItem(K)||'{{}}');s[c.closest('section').dataset.id]=c.checked;localStorage.setItem(K,JSON.stringify(s))}}catch(e){{}}}}
try{{var s=JSON.parse(localStorage.getItem(K)||'{{}}');document.querySelectorAll('section').forEach(function(x){{if(s[x.dataset.id]){{x.classList.add('ok');x.querySelector('input').checked=true}}}})}}catch(e){{}}
</script></body></html>"""
    desk = out_dir / "UPLOAD_DESK.html"
    desk.write_text(page, encoding="utf-8")
    return desk


def write_docx(path: Path, title: str, entries: List[Tuple[int, str, Dict]], credit: str = "") -> Path:
    """One Word guide: titles, taglines, descriptions and hashtags for every video, ready to copy."""
    from docx import Document
    doc = Document()
    doc.add_heading(title, 0)
    doc.add_paragraph("Copy each block into YouTube / Instagram when you upload.")
    for idx, label, c in entries:
        doc.add_heading(label + (f"  ({c['formatted_range']})" if c.get("formatted_range") else ""), 1)
        for name, text in _fields(c.get("postkit") or {}, c, credit):
            doc.add_heading(name, 3)
            doc.add_paragraph(str(text))
    doc.save(str(path))
    return path
