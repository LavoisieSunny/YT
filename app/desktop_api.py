"""
pywebview bridge: native file picker (no more typing paths).
"""
from typing import Optional


class DesktopApi:
    def __init__(self):
        self.window = None

    def pick_file(self, kind: str = "media") -> Optional[str]:
        if not self.window:
            return None
        import webview
        types = {
            "audio": ("Audio (*.mp3;*.wav;*.m4a;*.flac;*.ogg)", "All files (*.*)"),
            "video": ("Video (*.mp4;*.mov;*.mkv;*.webm)", "All files (*.*)"),
            "image": ("Images (*.jpg;*.jpeg;*.png;*.webp)", "All files (*.*)"),
            "media": ("Media (*.mp3;*.wav;*.m4a;*.mp4;*.mov;*.mkv;*.webm;*.jpg;*.png)", "All files (*.*)"),
        }.get(kind, ("All files (*.*)",))
        # pywebview >= 5 renamed the constant; support both
        dialog = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or getattr(webview, "OPEN_DIALOG", 10)
        res = self.window.create_file_dialog(dialog, allow_multiple=False, file_types=types)
        return res[0] if res else None

    def pick_folder(self) -> Optional[str]:
        if not self.window:
            return None
        import webview
        dialog = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or getattr(webview, "FOLDER_DIALOG", 20)
        res = self.window.create_file_dialog(dialog, allow_multiple=False)
        return res[0] if res else None
