"""
Keeps yt-dlp updatable INSIDE a packaged .exe (pip is not available there).

How it works
  yt-dlp publishes a self-contained zip ("yt-dlp" release asset, ~3 MB).  Python can import a package straight
  from a zip that is on sys.path, so we keep the newest zip in the user data folder and put it FIRST on sys.path.

Wire-up (3 places):
  1. run.py        -> `from app.ytdlp_updater import activate; activate()`  as the very FIRST thing (before anything imports yt_dlp)
  2. main.py       -> the two endpoints at the bottom of this docstring
  3. build_exe.py  -> add "--exclude-module=yt_dlp" and ship a first copy: --add-data=<yt_dlp_base.zip>;.
                      (PyInstaller's frozen importer beats sys.path, so a BUNDLED yt_dlp could never be overridden.)

    @app.get("/api/system/ytdlp")
    def api_ytdlp_status():  return ytdlp_updater.status()
    @app.post("/api/system/ytdlp/update")
    def api_ytdlp_update():
        try: return ytdlp_updater.update()
        except Exception as e: raise HTTPException(500, str(e))
"""
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Optional

BASE = "https://github.com/yt-dlp/yt-dlp/releases/latest"
UA = {"User-Agent": "ReelCraft-Studio"}


def _data_dir() -> Path:
    try:
        from app.config import DATA_DIR
        return DATA_DIR
    except Exception:
        return Path.home() / ".reelcraft"


def zip_path() -> Path:
    return _data_dir() / "yt_dlp_update.zip"


def _seed_from_bundle() -> None:
    """First run of the exe: copy the zip that was shipped inside the app to the user data folder."""
    z = zip_path()
    if z.exists():
        return
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    seed = root / "yt_dlp_base.zip"
    if seed.exists():
        z.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(seed, z)


def _older_than_installed(zpath) -> bool:
    """True when the saved zip is not newer than the pip-installed yt-dlp."""
    try:
        import re, zipfile
        from importlib.metadata import version
        with zipfile.ZipFile(zpath) as z:
            zipped = re.search(r"__version__ = '([\d.]+)'", z.read("yt_dlp/version.py").decode()).group(1)
        num = lambda v: tuple(int(x) for x in v.split("."))
        return num(zipped) <= num(version("yt-dlp"))
    except Exception:
        return False


def activate() -> Optional[str]:
    """Call BEFORE the first `import yt_dlp`.  Returns the zip path if it is being used."""
    _seed_from_bundle()
    z = zip_path()
    if z.exists() and zipfile.is_zipfile(z) and not _older_than_installed(z):
        if str(z) not in sys.path:
            sys.path.insert(0, str(z))
        return str(z)
    return None


def current_version() -> str:
    try:
        import yt_dlp.version as v
        return v.__version__
    except Exception:
        return "unknown"


def latest_version(timeout: float = 10.0) -> Optional[str]:
    """/releases/latest redirects to /releases/tag/<version>; no API key, no API rate limit."""
    try:
        r = urllib.request.urlopen(urllib.request.Request(BASE, headers=UA), timeout=timeout)
        return r.geturl().rsplit("/", 1)[-1]
    except Exception:
        return None


def status() -> Dict:
    cur, lat = current_version(), latest_version()
    return {"current": cur, "latest": lat, "update_available": bool(lat and cur != "unknown" and lat != cur),
            "source": "update zip" if "yt_dlp_update.zip" in str(getattr(sys.modules.get("yt_dlp"), "__file__", "")) else "installed package"}


def update() -> Dict:
    """Download -> verify -> atomically replace.  The running process keeps the old version until restart."""
    lat = latest_version()
    if not lat:
        raise RuntimeError("Cannot reach GitHub. Check your internet connection.")
    z = zip_path()
    z.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".zip", dir=str(z.parent))
    os.close(fd)
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + "/download/yt-dlp", headers=UA), timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        with zipfile.ZipFile(tmp) as zf:
            if zf.testzip() is not None or "yt_dlp/__init__.py" not in zf.namelist():
                raise RuntimeError("Downloaded file is not a valid yt-dlp package.")
        os.replace(tmp, z)                      # atomic; a failed download can never break the existing copy
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return {"updated_to": lat, "restart_required": True}
