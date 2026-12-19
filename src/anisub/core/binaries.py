"""Locate (or fetch) ffmpeg and ffprobe so users never need a terminal.

Lookup order:
  1. binaries bundled inside the app package (``<bundle>/bin`` or ``vendor/bin``)
  2. the system PATH (plus the usual Homebrew / MacPorts folders, which GUI apps
     launched from Finder do not inherit)
  3. a copy previously downloaded by the in-app setup into the app's data folder

If nothing is found, :func:`download_ffmpeg` fetches static builds for the current
platform into the data folder.
"""

from __future__ import annotations

import io
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from . import paths

TOOLS = ("ffmpeg", "ffprobe")

_EXTRA_PATH_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin", "/usr/bin")


class BinaryError(RuntimeError):
    pass


def exe_name(tool: str) -> str:
    return f"{tool}.exe" if sys.platform == "win32" else tool


def _bundled_dirs() -> list[Path]:
    base = paths.bundle_dir()
    dirs = [base / "bin", base / "vendor" / "bin"]
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).parent
        dirs += [exe_dir / "bin", exe_dir.parent / "Resources" / "bin"]
    return dirs


def _is_runnable(path: Path) -> bool:
    return path.is_file() and (sys.platform == "win32" or os.access(path, os.X_OK))


def find_tool(tool: str) -> Path | None:
    name = exe_name(tool)
    for folder in _bundled_dirs():
        candidate = folder / name
        if _is_runnable(candidate):
            return candidate
    found = shutil.which(name)
    if found:
        return Path(found)
    if sys.platform != "win32":
        for folder in _EXTRA_PATH_DIRS:
            candidate = Path(folder) / name
            if _is_runnable(candidate):
                return candidate
    candidate = paths.bin_dir() / name
    if _is_runnable(candidate):
        return candidate
    return None


def missing_tools() -> list[str]:
    return [tool for tool in TOOLS if find_tool(tool) is None]


def have_ffmpeg() -> bool:
    return not missing_tools()


def tool_path(tool: str) -> str:
    path = find_tool(tool)
    if path is None:
        raise BinaryError(f"{tool} was not found. Use the in-app FFmpeg setup first.")
    return str(path)


def _popen_flags() -> dict:
    if sys.platform == "win32":
        # Never flash a console window from the GUI.
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def run(cmd: list[str], *, timeout: float | None = None) -> subprocess.CompletedProcess:
    """Run a tool quietly and return the completed process (stdout/stderr as text)."""
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        **_popen_flags(),
    )


def check(cmd: list[str], *, timeout: float | None = None) -> subprocess.CompletedProcess:
    proc = run(cmd, timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
        raise BinaryError(f"{Path(cmd[0]).stem} failed: " + " | ".join(tail))
    return proc


def version(tool: str = "ffmpeg") -> str | None:
    path = find_tool(tool)
    if path is None:
        return None
    try:
        proc = run([str(path), "-version"], timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    first = (proc.stdout or "").splitlines()[:1]
    return first[0].strip() if first and proc.returncode == 0 else None


# --------------------------------------------------------------------------- download


@dataclass(frozen=True)
class Source:
    """One place to get both tools from. ``urls`` are archives; each may hold one or both."""

    label: str
    urls: tuple[str, ...]


_RIEDL = "https://ffmpeg.martin-riedl.de/redirect/latest/{os}/{arch}/{channel}/{tool}.zip"


def _riedl(os_name: str, arch: str, channel: str) -> Source:
    return Source(
        f"martin-riedl.de ({os_name} {arch}, {channel})",
        tuple(_RIEDL.format(os=os_name, arch=arch, channel=channel, tool=t) for t in TOOLS),
    )


def download_sources() -> list[Source]:
    """Static builds for this platform, most preferred first."""
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    if sys.platform == "darwin":
        sources = []
        if arm:
            sources += [_riedl("macos", "arm64", "release"), _riedl("macos", "arm64", "snapshot")]
        # Intel builds also run on Apple Silicon through Rosetta, so keep them as a fallback.
        sources += [_riedl("macos", "amd64", "release"), _riedl("macos", "amd64", "snapshot")]
        return sources
    if sys.platform == "win32":
        return [
            Source("gyan.dev (win64 release essentials)",
                   ("https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",)),
            Source("BtbN (win64 gpl)",
                   ("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
                    "ffmpeg-master-latest-win64-gpl.zip",)),
        ]
    arch = "arm64" if arm else "amd64"
    btbn = "linuxarm64" if arm else "linux64"
    return [
        _riedl("linux", arch, "release"),
        Source(f"BtbN ({btbn} gpl)",
               ("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
                f"ffmpeg-master-latest-{btbn}-gpl.tar.xz",)),
    ]


ProgressFn = Callable[[int, int], None]  # (bytes done, bytes total or 0)


def _fetch(client: httpx.Client, url: str, on_bytes: Callable[[int, int], None],
           cancelled: Callable[[], bool]) -> bytes:
    buf = io.BytesIO()
    with client.stream("GET", url) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length") or 0)
        for chunk in resp.iter_bytes(chunk_size=1 << 16):
            if cancelled():
                raise BinaryError("Download cancelled.")
            buf.write(chunk)
            on_bytes(buf.tell(), total)
    return buf.getvalue()


def _extract_tools(archive: bytes, url: str, dest: Path) -> set[str]:
    """Pull ffmpeg / ffprobe out of a zip or tar archive, wherever they sit inside it."""
    wanted = {exe_name(t): t for t in TOOLS}
    found: set[str] = set()

    def _write(name: str, data: bytes) -> None:
        target = dest / name
        tmp = target.with_suffix(target.suffix + ".part")
        tmp.write_bytes(data)
        if sys.platform != "win32":
            tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        os.replace(tmp, target)
        found.add(wanted[name])

    if url.endswith((".tar.xz", ".tar.gz", ".tgz")):
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for member in tar:
                base = Path(member.name).name
                if member.isfile() and base in wanted:
                    handle = tar.extractfile(member)
                    if handle is not None:
                        _write(base, handle.read())
    else:
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            for info in zf.infolist():
                base = Path(info.filename).name
                if not info.is_dir() and base in wanted:
                    _write(base, zf.read(info))
    return found


def download_ffmpeg(
    progress: ProgressFn | None = None,
    log: Callable[[str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, Path]:
    """Download ffmpeg + ffprobe into the app data folder. Returns the installed paths."""
    progress = progress or (lambda done, total: None)
    log = log or (lambda msg: None)
    cancelled = cancelled or (lambda: False)
    dest = paths.bin_dir()
    errors: list[str] = []

    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60.0, connect=20.0)) as client:
        for source in download_sources():
            log(f"Downloading FFmpeg from {source.label}…")
            got: set[str] = set()
            try:
                for i, url in enumerate(source.urls):
                    def on_bytes(done: int, total: int, i: int = i) -> None:
                        # Spread several archives across one 0..total progress range.
                        n = len(source.urls)
                        if total:
                            progress(int((i + done / total) / n * 1000), 1000)
                        else:
                            progress(done, 0)

                    got |= _extract_tools(_fetch(client, url, on_bytes, cancelled), url, dest)
                if got != set(TOOLS):
                    raise BinaryError(f"archive did not contain {sorted(set(TOOLS) - got)}")
                installed = {tool: dest / exe_name(tool) for tool in TOOLS}
                for tool, path in installed.items():
                    proc = run([str(path), "-version"], timeout=30)
                    if proc.returncode != 0:
                        raise BinaryError(f"downloaded {tool} does not run on this machine")
                log("FFmpeg is ready.")
                return installed
            except BinaryError as exc:
                if "cancelled" in str(exc):
                    raise
                errors.append(f"{source.label}: {exc}")
            except (httpx.HTTPError, OSError, zipfile.BadZipFile, tarfile.TarError,
                    subprocess.SubprocessError) as exc:
                errors.append(f"{source.label}: {exc}")
            log(f"  failed ({errors[-1]}), trying the next source…")

    raise BinaryError("Could not download FFmpeg. " + " ; ".join(errors))
