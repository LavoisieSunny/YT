"""File and folder names that are valid on Windows, macOS and Linux."""
import re

_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(text: str, limit: int = 60, default: str = "Untitled") -> str:
    """Removes characters Windows forbids and trailing dots/spaces (Windows silently drops them, so the folder you
    created would not match the path the code uses), and avoids reserved names such as CON or NUL."""
    s = re.sub(r'[\\/*?:"<>|\x00-\x1f]+', "", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip(" .")[:limit].strip(" .")
    if not s:
        return default
    return f"{s}_" if s.split(".")[0].upper() in _RESERVED else s
