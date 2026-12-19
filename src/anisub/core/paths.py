"""Per-user locations (config, data, cache) resolved through platformdirs.

macOS:   ~/Library/Application Support/AniSub Studio
Windows: %APPDATA%\\AniSub Studio
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from platformdirs import PlatformDirs

from anisub import APP_NAME

# roaming=True puts settings under %APPDATA% (not %LOCALAPPDATA%) on Windows.
_dirs = PlatformDirs(APP_NAME, appauthor=False, roaming=True)
_local = PlatformDirs(APP_NAME, appauthor=False)


def _ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _override() -> Path | None:
    # Lets tests (and portable setups) redirect every folder to one place.
    root = os.environ.get("ANISUB_HOME")
    return Path(root) if root else None


def config_dir() -> Path:
    root = _override()
    return _ensure(root / "config" if root else Path(_dirs.user_config_dir))


def data_dir() -> Path:
    root = _override()
    return _ensure(root / "data" if root else Path(_local.user_data_dir))


def cache_dir() -> Path:
    root = _override()
    return _ensure(root / "cache" if root else Path(_local.user_cache_dir))


def bin_dir() -> Path:
    """Where the in-app setup stores downloaded ffmpeg / ffprobe."""
    return _ensure(data_dir() / "bin")


def tracks_dir() -> Path:
    return _ensure(cache_dir() / "tracks")


def glossaries_dir() -> Path:
    return _ensure(config_dir() / "glossaries")


def bundle_dir() -> Path:
    """Folder holding bundled resources (PyInstaller) or the repository root (source run)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[3]
