import io
import sys
import tarfile
import zipfile

import pytest

from anisub.core import binaries, paths


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_tools_are_found_inside_nested_archives(tmp_path):
    ffmpeg, ffprobe = binaries.exe_name("ffmpeg"), binaries.exe_name("ffprobe")
    archive = _zip({f"ffmpeg-9.1-essentials_build/bin/{ffmpeg}": b"A",
                    f"ffmpeg-9.1-essentials_build/bin/{ffprobe}": b"B",
                    "ffmpeg-9.1-essentials_build/README.txt": b"x"})
    assert binaries._extract_tools(archive, "https://example.test/build.zip", tmp_path) == {"ffmpeg", "ffprobe"}
    assert (tmp_path / ffmpeg).read_bytes() == b"A" and not (tmp_path / "README.txt").exists()

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        info = tarfile.TarInfo(f"ffmpeg-master/bin/{ffprobe}")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"C"))
    out = tmp_path / "tar"
    out.mkdir()
    assert binaries._extract_tools(buf.getvalue(), "https://example.test/b.tar.xz", out) == {"ffprobe"}


def test_every_platform_has_download_sources(monkeypatch):
    for platform, machine in (("darwin", "arm64"), ("darwin", "x86_64"), ("win32", "AMD64"), ("linux", "x86_64")):
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setattr(binaries.platform, "machine", lambda m=machine: m)
        sources = binaries.download_sources()
        assert len(sources) >= 2                                   # always a fallback
        assert all(url.startswith("https://") for s in sources for url in s.urls)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(binaries.platform, "machine", lambda: "arm64")
    assert "arm64" in binaries.download_sources()[0].urls[0]


@pytest.mark.skipif(sys.platform == "win32" or not binaries.have_ffmpeg(), reason="needs a local ffmpeg")
def test_download_installs_verifies_and_falls_back(monkeypatch):
    """Full setup flow with the network replaced by archives of the locally installed tools."""
    real = {tool: binaries.find_tool(tool).read_bytes() for tool in binaries.TOOLS}
    calls = []

    def fake_fetch(client, url, on_bytes, cancelled):
        calls.append(url)
        if len(calls) == 1:
            raise OSError("simulated network failure")          # first source is down
        tool = "ffprobe" if "ffprobe" in url else "ffmpeg"
        on_bytes(50, 100)
        return _zip({f"build/{tool}": real[tool]})

    monkeypatch.setattr(binaries, "_fetch", fake_fetch)
    progress, logs = [], []
    installed = binaries.download_ffmpeg(progress=lambda d, t: progress.append((d, t)), log=logs.append)
    assert set(installed) == {"ffmpeg", "ffprobe"}
    assert all(path.parent == paths.bin_dir() and path.exists() for path in installed.values())
    assert progress and any("trying the next source" in line for line in logs)
    assert binaries.run([str(installed["ffmpeg"]), "-version"]).returncode == 0
    for path in installed.values():
        path.unlink()
