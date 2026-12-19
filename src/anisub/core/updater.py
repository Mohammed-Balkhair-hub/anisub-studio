"""Quiet check for a newer GitHub release."""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

import anisub


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    url: str


def releases_url() -> str:
    return f"https://github.com/{anisub.REPO_SLUG}/releases/latest"


def parse_version(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text.split("+")[0])[:4])


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def check_for_update(timeout: float = 8.0) -> UpdateInfo | None:
    """Return the latest release if it is newer than this build; None otherwise or on error."""
    if not anisub.repo_configured():
        return None
    try:
        resp = httpx.get(
            f"https://api.github.com/repos/{anisub.REPO_SLUG}/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "AniSub-Studio"},
            timeout=timeout, follow_redirects=True,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        tag = str(data.get("tag_name") or "")
    except (httpx.HTTPError, ValueError):
        return None
    if tag and is_newer(tag, anisub.__version__):
        return UpdateInfo(tag.lstrip("vV"), str(data.get("html_url") or releases_url()))
    return None
