"""
pywebview bridge & native file dialog helpers (no more typing paths).
Supports pywebview window dialogs as well as Tkinter-based native OS dialogs.
"""
from typing import Optional


def pick_file_native(kind: str = "media") -> Optional[str]:
    """Opens the OS native open file dialog using tkinter (clean, fast, works on all platforms)."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        types = {
            "audio": [("Audio Files", "*.mp3 *.wav *.m4a *.flac *.ogg"), ("All Files", "*.*")],
            "video": [("Video Files", "*.mp4 *.mov *.mkv *.webm"), ("All Files", "*.*")],
            "image": [("Image Files", "*.jpg *.jpeg *.png *.webp"), ("All Files", "*.*")],
            "media": [("Media Files", "*.mp3 *.wav *.m4a *.mp4 *.mov *.mkv *.webm *.jpg *.png"), ("All Files", "*.*")],
        }.get(kind, [("All Files", "*.*")])
        path = filedialog.askopenfilename(filetypes=types)
        root.destroy()
        return path or None
    except Exception:
        return None


def pick_folder_native() -> Optional[str]:
    """Opens the OS native folder picker dialog using tkinter."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        folder = filedialog.askdirectory()
        root.destroy()
        return folder or None
    except Exception:
        return None


class DesktopApi:
    def __init__(self):
        self.window = None

    def pick_file(self, kind: str = "media") -> Optional[str]:
        if not self.window:
            return pick_file_native(kind)
        try:
            import webview
            types = {
                "audio": ("Audio (*.mp3;*.wav;*.m4a;*.flac;*.ogg)", "All files (*.*)"),
                "video": ("Video (*.mp4;*.mov;*.mkv;*.webm)", "All files (*.*)"),
                "image": ("Images (*.jpg;*.jpeg;*.png;*.webp)", "All files (*.*)"),
                "media": ("Media (*.mp3;*.wav;*.m4a;*.mp4;*.mov;*.mkv;*.webm;*.jpg;*.png)", "All files (*.*)"),
            }.get(kind, ("All files (*.*)",))
            dialog = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or getattr(webview, "OPEN_DIALOG", 10)
            res = self.window.create_file_dialog(dialog, allow_multiple=False, file_types=types)
            return res[0] if res else None
        except Exception:
            return pick_file_native(kind)

    def pick_folder(self) -> Optional[str]:
        if not self.window:
            return pick_folder_native()
        try:
            import webview
            dialog = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or getattr(webview, "FOLDER_DIALOG", 20)
            res = self.window.create_file_dialog(dialog, allow_multiple=False)
            return res[0] if res else None
        except Exception:
            return pick_folder_native()
