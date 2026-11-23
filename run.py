import json
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))

from app.ytdlp_updater import activate
activate()

HOST = "127.0.0.1"
PREFERRED_PORT = 8765


def _setup_stdio_for_windowed_exe():
    """PyInstaller --windowed sets sys.stdout/stderr to None; uvicorn's logger then crashes on start
    ('NoneType' object has no attribute 'isatty').  Send them to a log file instead."""
    if sys.stdout is None or sys.stderr is None:
        from app.config import DATA_DIR
        log = open(DATA_DIR / "reelcraft.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((HOST, port)) != 0


def _is_our_app(port: int) -> bool:
    for endpoint in ("/api/ping", "/api/health"):
        try:
            req = urllib.request.Request(f"http://{HOST}:{port}{endpoint}", headers={"User-Agent": "ReelCraft"})
            with urllib.request.urlopen(req, timeout=2.5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
    return False


def _pick_port() -> int:
    for p in range(PREFERRED_PORT, PREFERRED_PORT + 20):
        if _port_free(p):
            return p
    raise RuntimeError("No free port found between 8765 and 8784.")


def _wait_until_up(port: int, timeout: float = 30.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if _is_our_app(port):
            return True
        time.sleep(0.2)
    return False


def _start_server(port: int) -> threading.Thread:
    import uvicorn
    from app.main import app

    config = uvicorn.Config(app, host=HOST, port=port, log_level="warning", log_config=None)
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    return t


def _check_ffmpeg():
    from app.utils.ffmpeg_utils import ffmpeg_available
    if not ffmpeg_available():
        print("\n!! FFmpeg not found - downloads (merge/convert) and ALL studios need it.\n"
              "   Windows:  winget install Gyan.FFmpeg     then restart this app.\n"
              "   Or put ffmpeg.exe + ffprobe.exe into the 'bin' folder next to run.py.\n")


def main():
    _setup_stdio_for_windowed_exe()
    is_frozen = bool(getattr(sys, "frozen", False))
    if "--browser" in sys.argv:
        mode = "browser"
    elif "--desktop" in sys.argv:
        mode = "desktop"
    else:
        # Default: packaged .exe uses desktop window; command-line run defaults to browser
        # to ensure 100% responsiveness without WinForms/pythonnet STA thread locks.
        mode = "desktop" if is_frozen else "browser"

    if _is_our_app(PREFERRED_PORT):
        print(f"\n ReelCraft Studio is already running at http://{HOST}:{PREFERRED_PORT}")
        print(" Opening in your default web browser...\n")
        webbrowser.open(f"http://{HOST}:{PREFERRED_PORT}")
        return

    _check_ffmpeg()
    port = _pick_port()
    url = f"http://{HOST}:{port}"
    server_thread = _start_server(port)
    if not _wait_until_up(port):
        print("Server did not start - see .app_data/reelcraft.log")
        return

    print("=" * 60)
    print(f" ReelCraft Studio running at {url}")
    print("=" * 60)

    if mode == "desktop":
        try:
            import webview
            from app.desktop_api import DesktopApi
            api = DesktopApi()
            window = webview.create_window(
                "ReelCraft Studio", url, width=1180, height=780,
                min_size=(900, 600), background_color="#0b0d11", js_api=api
            )
            api.window = window
            webview.start(debug=False)
            return
        except Exception as e:
            print(f"Desktop window unavailable ({e}); opening your browser instead.")

    print(f"Opening browser at {url} (Press Ctrl+C to stop)...")
    webbrowser.open(url)
    try:
        while server_thread.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping ReelCraft Studio...")


if __name__ == "__main__":
    main()

