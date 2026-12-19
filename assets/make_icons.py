#!/usr/bin/env python3
"""Regenerate the app icons from the logo drawn in src/anisub/ui/logo.py.

    python assets/make_icons.py

Writes icon.png (1024 px), icon.ico (Windows) and icon.icns (macOS) next to this script.
Needs the dev dependencies (PySide6 for drawing, Pillow for the .ico / .icns containers).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from anisub.ui.logo import logo_pixmap  # noqa: E402


def main() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    png = HERE / "icon.png"
    if not logo_pixmap(1024).save(str(png), "PNG"):
        raise SystemExit("could not write icon.png")

    image = Image.open(png).convert("RGBA")
    image.save(HERE / "icon.ico",
               sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    image.save(HERE / "icon.icns")   # Pillow writes every required size from the 1024 px master
    for name in ("icon.png", "icon.ico", "icon.icns"):
        print(f"{name}: {(HERE / name).stat().st_size:,} bytes")
    del app


if __name__ == "__main__":
    main()
