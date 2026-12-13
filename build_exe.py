import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent

YTDLP_NEEDS = """asyncio atexit sqlite3 ssl http.client http.cookiejar http.cookies http.server html.parser
html.entities email.header email.message email.utils xml.etree.ElementTree hmac secrets uuid mimetypes netrc
optparse getpass ctypes ctypes.wintypes msvcrt quopri fileinput pkgutil concurrent.futures zipimport
importlib.resources sysconfig locale calendar bisect heapq tokenize zlib shlex textwrap""".split()


def ensure_seed(path: Path):
    if path.exists() and path.stat().st_size > 1_000_000:
        return
    import urllib.request
    print("Downloading yt-dlp seed zip...")
    urllib.request.urlretrieve("https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp", path)
    if path.stat().st_size < 1_000_000:
        raise SystemExit("yt_dlp_base.zip download failed - build stopped.")


def build_executable():
    sep = ";" if sys.platform == "win32" else ":"
    static_dir = ROOT_DIR / "app" / "static"
    assets_dir = ROOT_DIR / "app" / "assets"
    data_dir = ROOT_DIR / "app" / "data"
    bin_dir = ROOT_DIR / "bin"          # put ffmpeg.exe + ffprobe.exe here to ship them inside the app
    seed = ROOT_DIR / "yt_dlp_base.zip"
    ensure_seed(seed)

    cmd = [
        sys.executable, "-m", "PyInstaller", "--name=ReelCraft-Studio", "--noconfirm", "--clean", "--windowed",
        f"--add-data={static_dir}{sep}app/static",
        f"--add-data={seed}{sep}.",
        "--collect-submodules=uvicorn", "--collect-submodules=app",
        "--exclude-module=yt_dlp", "--hidden-import=webview",
        "--hidden-import=cv2", "--collect-data=cv2",          # face model (haarcascade xml) must be bundled
        "--hidden-import=win32com.client",
        "--hidden-import=PIL", "--hidden-import=PIL.ImageFont",           # diagram cards
        "--hidden-import=numpy", "--hidden-import=gtts", "--hidden-import=edge_tts", "--hidden-import=gradio_client",
        "--collect-all=docx",                                          # python-docx XML templates
        "--collect-all=faster_whisper", "--collect-all=ctranslate2",     # local transcription (adds ~150-250 MB to the build)
        *[f"--hidden-import={m}" for m in YTDLP_NEEDS],
    ]
    if assets_dir.exists():
        cmd.append(f"--add-data={assets_dir}{sep}app/assets")
    if data_dir.exists():
        cmd.append(f"--add-data={data_dir}{sep}app/data")
    if bin_dir.exists():
        cmd.append(f"--add-binary={bin_dir}{sep}bin")
    else:
        print("NOTE: no ./bin folder - the exe will need FFmpeg installed on the user's PATH.")
    cmd.append(str(ROOT_DIR / "run.py"))

    print(" ".join(cmd))
    if subprocess.run(cmd).returncode == 0:
        print("\nBUILD OK ->", ROOT_DIR / "dist" / "ReelCraft-Studio" / "ReelCraft-Studio.exe")
    else:
        print("\nBuild failed.")


if __name__ == "__main__":
    build_executable()
