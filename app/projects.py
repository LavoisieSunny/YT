"""
Project persistence: saves project state JSON and copies temp assets into project asset folders.
"""
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from app.utils.safejson import read_json
from app.config import BASE_DIR, DATA_DIR, get_download_dir

PROJECTS = DATA_DIR / "projects"
PROJECTS.mkdir(parents=True, exist_ok=True)
TEMP = (BASE_DIR / ".studio_temp").resolve()


def _persist_assets(paths: List[str], assets: Path) -> List[str]:
    assets.mkdir(parents=True, exist_ok=True)
    out = []
    for p in paths:
        src = Path(p).resolve()
        if TEMP in src.parents and src.exists():  # only copy things that live in temp
            dst = assets / src.name
            shutil.copy2(src, dst)
            out.append(str(dst))
        else:
            out.append(str(src))
    return out


def save_project(proj: Dict) -> Dict:
    pid = proj.get("id") or uuid.uuid4().hex[:10]
    channel = proj.get("channel", "")
    folder = get_download_dir(channel) / "Projects" / pid
    state = proj.get("state", {})
    if "images" in state and isinstance(state["images"], list):
        state["images"] = _persist_assets(state["images"], folder / "assets")
    data = {
        "id": pid,
        "type": proj.get("type", "kids"),
        "channel": channel,
        "name": str(proj.get("name", "Untitled"))[:80],
        "seed": proj.get("seed"),
        "state": state,
        "updated": time.time(),
        "created": proj.get("created", time.time())
    }
    tmp = PROJECTS / f"{pid}.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, PROJECTS / f"{pid}.json")  # atomic
    return data


def list_projects(channel: str = "") -> List[Dict]:
    items = []
    for f in PROJECTS.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if not channel or d.get("channel") == channel:
                items.append({k: d[k] for k in ("id", "type", "channel", "name", "updated") if k in d})
        except Exception:
            pass
    return sorted(items, key=lambda x: x.get("updated", 0), reverse=True)


def load_project(pid: str) -> Dict:
    p_file = PROJECTS / f"{pid}.json"
    if not p_file.exists():
        raise FileNotFoundError(f"Project {pid} not found")
    d = read_json(p_file, None, dict)
    if d is None:
        raise FileNotFoundError(f"Project {pid} is damaged (a copy was kept next to it)")
    d["missing"] = [p for p in d.get("state", {}).get("images", []) if not Path(p).exists()]
    return d


def delete_project(pid: str) -> bool:
    p_file = PROJECTS / f"{pid}.json"
    if p_file.exists():
        p_file.unlink()
        return True
    return False
