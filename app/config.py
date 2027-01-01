import copy
import json
import os
import re
import sys
import threading
from pathlib import Path
from app.utils.safejson import read_json

APP_DIR = Path(__file__).resolve().parent
FROZEN = bool(getattr(sys, "frozen", False))

# Read-only resources shipped with the app (static/ lives here)
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR.parent)) if FROZEN else APP_DIR.parent


def _user_data_home() -> Path:
    """Writable per-user folder. The old code used BASE_DIR = <bundle dir>, which for a
    PyInstaller build is the read-only/temporary _internal folder -> downloads and history
    were written inside the app bundle (lost on update, fails under Program Files)."""
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return root / "ReelCraft Studio"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ReelCraft Studio"
    return Path.home() / ".local" / "share" / "reelcraft-studio"


# BASE_DIR = writable root for data/temp. Dev runs keep the original layout.
BASE_DIR = _user_data_home() if FROZEN else BUNDLE_DIR
try:
    BASE_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

if FROZEN:
    _videos = Path.home() / "Videos"
    DEFAULT_DOWNLOAD_DIR = (_videos if _videos.exists() else Path.home()) / "ReelCraft Studio"
else:
    DEFAULT_DOWNLOAD_DIR = BASE_DIR / "downloads"
try:
    DEFAULT_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

DATA_DIR = BASE_DIR / ".app_data"
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

CACHE_DIR = DATA_DIR / "cache"
HISTORY_FILE = DATA_DIR / "download_history.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
_exe_env = (Path(sys.executable).resolve().parent / ".env") if FROZEN else (BUNDLE_DIR / ".env")
DOTENV_FILE = _exe_env if _exe_env.exists() else (BUNDLE_DIR / ".env")

_io_lock = threading.RLock()

# key -> (type, default).  Anything not listed here is rejected by save_settings().
_SETTINGS_SCHEMA = {
    "download_dir": (str, str(DEFAULT_DOWNLOAD_DIR)),
    "preferred_video_quality": (str, "best"),
    "preferred_audio_format": (str, "mp3_320"),
    "auto_paste_clipboard": (bool, True),
    "colab_api_url": (str, ""),
    "use_cloud_gpu": (bool, True),
    "use_hyperframes": (bool, False),     # optional HTML5 motion cards (requires Node >= 22 + hyperframes CLI)
    "tighten_pauses": (bool, True),       # cut dead-air pauses inside Reels while keeping captions in sync
    "warm_grade": (bool, True),           # subtle warm color grade on speaker video
    "auto_subtitles": (bool, True),     # clipper: transcribe with faster-whisper when installed
    "whisper_model": (str, "base"),     # tiny / base / small  (base int8 ~ 300 MB RAM)
    "ig_hashtag_limit": (int, 5),
    "youtube_api_key": (str, ""),
    "pexels_api_key": (str, ""),
    "pixabay_api_key": (str, ""),
    "song_api_url": (str, ""),
    "style_zoom_every": (int, 8),          # punch-in zoom toggles twice per period, in seconds (0 = off)
    "style_zoom_percent": (int, 8),
    "style_caption_style": (str, ""),      # learned from a reference video; empty = app default
    "style_layout": (str, ""),
    "agent_token": (str, ""),
    "agent_hourly_limit": (int, 10),
    "logo_path": (str, ""),
    "logo_opacity": (int, 22),
    "logo_position": (str, "top_right"),
    "logo_scale": (int, 14),
    "gemini_api_key": (str, ""),
    "gemini_model": (str, "gemini-3.8-flash"),
    "anthropic_api_key": (str, ""),
    "anthropic_model": (str, "claude-haiku-4-5"),
    "ai_provider": (str, "auto"),
    "channels": (list, []),
}


def _atomic_write_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)   # atomic: a crash can never leave a half-written JSON file


def _load_dotenv() -> dict:
    """Reads key=value pairs from a .env file in the project root or next to the exe if present."""
    env_file = DOTENV_FILE
    if not env_file.exists() and FROZEN:
        exe_env = Path(sys.executable).resolve().parent / ".env"
        if exe_env.exists():
            env_file = exe_env
    if not env_file.exists():
        return {}
    res = {}
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            res[k.strip().lower()] = v.strip().strip("'\"")
    except Exception:
        pass
    return res


def _stored_settings() -> dict:
    """Only what is in settings.json (valid keys and types). A corrupt file is moved aside, never wiped."""
    stored = read_json(SETTINGS_FILE, {}, dict)
    return {k: v for k, v in stored.items() if k in _SETTINGS_SCHEMA and isinstance(v, _SETTINGS_SCHEMA[k][0])}


def get_settings() -> dict:
    settings = {k: copy.deepcopy(v[1]) for k, v in _SETTINGS_SCHEMA.items()}
    with _io_lock:
        settings.update(_stored_settings())

    # Allow .env file or OS environment variables to populate settings
    dotenv_vals = _load_dotenv()
    for k in _SETTINGS_SCHEMA:
        # Check .env first, then os.environ (case-insensitive: e.g. YOUTUBE_API_KEY or youtube_api_key)
        val = dotenv_vals.get(k) or os.environ.get(k.upper()) or os.environ.get(k)
        if val is not None and not settings.get(k):
            expected_type = _SETTINGS_SCHEMA[k][0]
            try:
                if expected_type is bool:
                    settings[k] = str(val).lower() in ("1", "true", "yes")
                elif expected_type is int:
                    settings[k] = int(val)
                elif expected_type is str:
                    settings[k] = str(val)
            except Exception:
                pass

    return settings


def save_settings(new_values: dict) -> dict:
    # Start from the saved file only: values that come from .env or the OS environment must not be copied into settings.json.
    with _io_lock:
        current = {k: copy.deepcopy(v[1]) for k, v in _SETTINGS_SCHEMA.items()}
        current.update(_stored_settings())
    for k, v in (new_values or {}).items():
        if k not in _SETTINGS_SCHEMA:
            continue                                    # ignore unknown keys instead of storing junk
        if not isinstance(v, _SETTINGS_SCHEMA[k][0]):
            continue
        if k == "ig_hashtag_limit":
            v = max(1, min(30, int(v)))
        if k == "download_dir":
            p = Path(v).expanduser()
            try:
                p.mkdir(parents=True, exist_ok=True)
                if not os.access(p, os.W_OK):
                    raise PermissionError(str(p))
            except Exception as e:
                raise ValueError(f"Download folder is not writable: {e}")
            v = str(p)
        current[k] = v
    with _io_lock:
        _atomic_write_json(SETTINGS_FILE, current)
    return get_settings()


def get_history() -> list:
    with _io_lock:
        return read_json(HISTORY_FILE, [], list)


def add_to_history(item: dict) -> None:
    # Lock covers read-modify-write: two finishing jobs used to overwrite each other's entry.
    with _io_lock:
        history = get_history()
        history.insert(0, item)
        _atomic_write_json(HISTORY_FILE, history[:100])


def get_download_dir(channel_id: str = "") -> Path:
    base = Path(get_settings().get("download_dir") or DEFAULT_DOWNLOAD_DIR)
    if channel_id and re.fullmatch(r"[a-z0-9_-]{1,24}", channel_id):
        base = base / channel_id
    base.mkdir(parents=True, exist_ok=True)
    return base

