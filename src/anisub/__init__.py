"""AniSub Studio — extract, translate and re-embed anime subtitles."""

APP_NAME = "AniSub Studio"
APP_ID = "anisub-studio"

__version__ = "0.1.0"

# "owner/repo" on GitHub. Used for the in-app update check and "Download" links.
# Release builds overwrite this (and the version) through _build_info.py, which the
# GitHub Actions workflow generates from the repository it runs in.
REPO_SLUG = "Mohammed-Balkhair-hub/anisub-studio"

try:  # pragma: no cover - only present in packaged builds
    from ._build_info import REPO_SLUG as _SLUG, VERSION as _VERSION

    REPO_SLUG = _SLUG or REPO_SLUG
    __version__ = _VERSION or __version__
except ImportError:
    pass


def repo_configured() -> bool:
    return "/" in REPO_SLUG and not REPO_SLUG.startswith("OWNER/")
