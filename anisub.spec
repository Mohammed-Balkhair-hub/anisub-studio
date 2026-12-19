# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe shared by scripts/build_mac.sh and scripts/build_windows.ps1.

macOS   -> dist/AniSub Studio.app            (wrapped into a .dmg by build_mac.sh)
Windows -> dist/AniSub-Studio-Windows.exe    (single self-contained executable)
"""

import re
import sys
from pathlib import Path

import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH)
APP_NAME = "AniSub Studio"


def read_version() -> str:
    for name in ("_build_info.py", "__init__.py"):
        path = ROOT / "src" / "anisub" / name
        if path.exists():
            match = re.search(r'^(?:VERSION|__version__)\s*=\s*"([^"]+)"', path.read_text("utf-8"), re.M)
            if match:
                return match.group(1)
    return "0.0.0"


VERSION = read_version()

# Optional: drop ffmpeg / ffprobe into vendor/bin/ to ship them inside the app
# (core/binaries.py looks there first). Without it the app offers a one-click download.
bundled = []
vendor = ROOT / "vendor" / "bin"
if vendor.is_dir():
    bundled = [(str(f), "bin") for f in vendor.iterdir() if f.is_file() and not f.name.startswith(".")]

# keyring picks its backend (Keychain / Credential Manager) at runtime through entry points.
hidden = collect_submodules("keyring.backends")
datas = copy_metadata("keyring")
excludes = ["tkinter", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf", "pytest"]

# Local OCR for image-based subtitles.
#   macOS   -> Apple Vision through pyobjc (a few MB).
#   Windows -> RapidOCR: its ONNX models and config files must travel inside the app.
# Set ANISUB_BUNDLE_RAPIDOCR=1 to ship RapidOCR in a macOS build as well.
bundle_rapidocr = sys.platform != "darwin" or os.environ.get("ANISUB_BUNDLE_RAPIDOCR") == "1"
if bundle_rapidocr:
    _unused_backends = ("torch", "paddle", "openvino", "mnn", "tensorrt")
    datas += collect_data_files("rapidocr")
    hidden += collect_submodules(
        "rapidocr", filter=lambda name: not any(word in name for word in _unused_backends))
else:
    excludes += ["rapidocr", "onnxruntime", "cv2", "numpy"]
if sys.platform == "darwin":
    hidden += ["Vision", "Quartz", "Foundation"]
hidden += ["PIL._imagingft"]      # FreeType support for the self-test's rendered sample

a = Analysis(
    [str(ROOT / "src" / "anisub" / "__main__.py")],
    pathex=[str(ROOT / "src")],
    binaries=bundled,
    datas=datas,
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

if sys.platform == "darwin":
    exe = EXE(
        pyz, a.scripts, [],
        exclude_binaries=True,
        name=APP_NAME,
        console=False,
        icon=str(ROOT / "assets" / "icon.icns"),
    )
    coll = COLLECT(exe, a.binaries, a.datas, name=APP_NAME)
    app = BUNDLE(
        coll,
        name=f"{APP_NAME}.app",
        icon=str(ROOT / "assets" / "icon.icns"),
        bundle_identifier="io.github.anisub-studio",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            "LSApplicationCategoryType": "public.app-category.video",
            "CFBundleDocumentTypes": [{
                "CFBundleTypeName": "Video",
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "Alternate",
                "CFBundleTypeExtensions": ["mkv", "mp4", "m4v"],
            }],
        },
    )
else:
    exe = EXE(
        pyz, a.scripts, a.binaries, a.datas, [],
        name="AniSub-Studio-Windows" if sys.platform == "win32" else "anisub-studio",
        console=False,
        icon=str(ROOT / "assets" / "icon.ico"),
        upx=False,
    )
