"""Decode image-based subtitle tracks into timed pictures, ready for OCR.

Two formats cover practically every disc rip:

* **PGS** (``hdmv_pgs_subtitle``, Blu-ray): parsed from the ``.sup`` stream ffmpeg extracts.
* **VobSub** (``dvd_subtitle``, DVD): parsed from the raw SPU packets of a subtitle-only
  Matroska copy.

Both end up as :class:`SubImage` objects: an RGBA picture, where it sat on the video frame,
and when it was shown.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from . import binaries

PGS_CODECS = {"hdmv_pgs_subtitle", "pgssub"}
VOBSUB_CODECS = {"dvd_subtitle", "dvdsub"}
IMAGE_CODECS = PGS_CODECS | VOBSUB_CODECS

_DEFAULT_DURATION_MS = 4000
_MAX_DURATION_MS = 12000


class BitmapSubError(RuntimeError):
    pass


@dataclass
class SubImage:
    start: int                 # ms
    end: int                   # ms
    image: Image.Image         # RGBA, cropped to the subtitle itself
    x: int = 0                 # top-left corner on the video frame
    y: int = 0
    canvas_width: int = 1920
    canvas_height: int = 1080

    @property
    def is_top(self) -> bool:
        """True when the picture sits in the upper half of the frame (signs, top captions)."""
        return self.y + self.image.height / 2 < self.canvas_height * 0.45


def _indexed_to_rgba(indices: bytes, width: int, height: int, palette_rgb: bytes,
                     alpha: list[int]) -> Image.Image:
    """Palette indices + a colour table + a per-index alpha table -> an RGBA picture."""
    image = Image.frombytes("P", (width, height), indices)
    image.putpalette(palette_rgb)
    rgba = image.convert("RGB")
    lookup = (alpha + [0] * 256)[:256]
    rgba.putalpha(Image.frombytes("L", (width, height), indices).point(lookup))
    return rgba


def _opacity(image: Image.Image) -> int:
    histogram = image.getchannel("A").histogram()
    return sum(count * level for level, count in enumerate(histogram))


def _close_events(events: list[SubImage]) -> list[SubImage]:
    """Give every event a sane end time and drop pictures with nothing visible in them."""
    result = []
    for i, event in enumerate(events):
        if event.image.getchannel("A").getbbox() is None:
            continue
        following = events[i + 1].start if i + 1 < len(events) else None
        if event.end <= event.start:
            event.end = event.start + _DEFAULT_DURATION_MS
        if following is not None and following > event.start:
            event.end = min(event.end, following)        # never run into the next subtitle
        event.end = min(event.end, event.start + _MAX_DURATION_MS)
        result.append(event)
    return result


# ===================================================================================== PGS

_PDS, _ODS, _PCS, _WDS, _END = 0x14, 0x15, 0x16, 0x17, 0x80


def _ycbcr_to_rgb(y: int, cr: int, cb: int) -> tuple[int, int, int]:
    # BT.709, limited range — what Blu-ray subtitle palettes use.
    yy = 1.164 * (y - 16)
    r = yy + 1.793 * (cr - 128)
    g = yy - 0.213 * (cb - 128) - 0.533 * (cr - 128)
    b = yy + 2.112 * (cb - 128)
    return tuple(max(0, min(255, int(round(v)))) for v in (r, g, b))   # type: ignore[return-value]


# One token of PGS run-length data: a stretch of literal pixels, an end-of-line marker, or
# one of the four run encodings.
_PGS_TOKEN = re.compile(
    rb"[^\x00]+|\x00(?:\x00|[\x01-\x3f]|[\x40-\x7f].|[\x80-\xbf].|[\xc0-\xff]..)", re.DOTALL)


def _decode_pgs_rle(data: bytes, width: int, height: int) -> bytes:
    """Run-length decode one PGS object into ``width * height`` palette indices."""
    out = bytearray()
    line = bytearray()
    for match in _PGS_TOKEN.finditer(data):
        token = match.group()
        if token[0]:                                 # literal pixels, one byte each
            line += token
            continue
        flags = token[1]
        if flags == 0:                               # end of line
            if len(line) != width:
                line = (line + bytes(width))[:width]
            out += line
            line = bytearray()
            continue
        length = flags & 0x3F
        if flags & 0x40:                             # 14-bit run length
            length = (length << 8) | token[2]
        color = token[-1] if flags & 0x80 else 0     # run of a colour, else of colour 0
        line += bytes([color]) * length
    if line:
        out += (line + bytes(width))[:width]
    size = width * height
    if len(out) < size:
        out += bytes(size - len(out))
    return bytes(out[:size])


@dataclass
class _PgsObject:
    width: int = 0
    height: int = 0
    data: bytearray = field(default_factory=bytearray)
    _indices: bytes | None = None

    def indices(self) -> bytes:
        """Decoded pixels, computed once (fades re-render the same object several times)."""
        if self._indices is None:
            self._indices = _decode_pgs_rle(bytes(self.data), self.width, self.height)
        return self._indices


@dataclass
class _Composition:
    object_id: int
    x: int
    y: int
    crop: tuple[int, int, int, int] | None = None


def _render_pgs(compositions: list[_Composition], objects: dict[int, _PgsObject],
                palette: list[tuple[int, int, int, int]]) -> tuple[Image.Image, int, int] | None:
    flat_rgb = bytearray()
    alpha = bytearray()
    for r, g, b, a in palette:
        flat_rgb += bytes((r, g, b))
        alpha.append(a)
    parts = []
    for comp in compositions:
        obj = objects.get(comp.object_id)
        if obj is None or not obj.width or not obj.height:
            continue
        rgba = _indexed_to_rgba(obj.indices(), obj.width, obj.height, bytes(flat_rgb), list(alpha))
        if comp.crop:
            cx, cy, cw, ch = comp.crop
            rgba = rgba.crop((cx, cy, cx + cw, cy + ch))
        parts.append((rgba, comp.x, comp.y))
    if not parts:
        return None
    x0 = min(x for _, x, _ in parts)
    y0 = min(y for _, _, y in parts)
    x1 = max(x + img.width for img, x, _ in parts)
    y1 = max(y + img.height for img, _, y in parts)
    canvas = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    for img, x, y in parts:
        canvas.paste(img, (x - x0, y - y0), img)
    return canvas, x0, y0


def parse_sup(path: Path) -> list[SubImage]:
    """Read a Blu-ray ``.sup`` (PGS) stream into subtitle pictures."""
    data = Path(path).read_bytes()
    events: list[SubImage] = []
    palettes: dict[int, list[tuple[int, int, int, int]]] = {}
    objects: dict[int, _PgsObject] = {}
    open_event: SubImage | None = None

    canvas = (1920, 1080)
    compositions: list[_Composition] = []
    palette_id = 0
    palette_only = False
    pts_ms = 0
    pos, size = 0, len(data)

    while pos + 13 <= size:
        if data[pos:pos + 2] != b"PG":
            nxt = data.find(b"PG", pos + 1)          # resynchronise after damage
            if nxt < 0:
                break
            pos = nxt
            continue
        pts, _dts, kind, length = struct.unpack_from(">IIBH", data, pos + 2)
        body = data[pos + 13: pos + 13 + length]
        pos += 13 + length

        if kind == _PCS and len(body) >= 11:
            width, height = struct.unpack_from(">HH", body, 0)
            canvas = (width or 1920, height or 1080)
            state = body[7]
            palette_only = bool(body[8] & 0x80)
            palette_id = body[9]
            count = body[10]
            pts_ms = pts // 90
            if state & 0xC0:                         # epoch start / acquisition point
                objects.clear()
                if state & 0x80:
                    palettes.clear()
            compositions = []
            offset = 11
            for _ in range(count):
                if offset + 8 > len(body):
                    break
                object_id, _window, flags, x, y = struct.unpack_from(">HBBHH", body, offset)
                offset += 8
                crop = None
                if flags & 0x80 and offset + 8 <= len(body):
                    crop = struct.unpack_from(">HHHH", body, offset)
                    offset += 8
                compositions.append(_Composition(object_id, x, y, crop))

        elif kind == _PDS and len(body) >= 2:
            table = [(0, 0, 0, 0)] * 256
            if body[0] in palettes:
                table = list(palettes[body[0]])
            for off in range(2, len(body) - 4, 5):
                index, y, cr, cb, a = body[off:off + 5]
                table[index] = (*_ycbcr_to_rgb(y, cr, cb), a)
            palettes[body[0]] = table

        elif kind == _ODS and len(body) >= 4:
            object_id = struct.unpack_from(">H", body, 0)[0]
            sequence = body[3]
            if sequence & 0x80:                      # first (or only) fragment
                if len(body) < 11:
                    continue
                width, height = struct.unpack_from(">HH", body, 7)
                objects[object_id] = _PgsObject(width, height, bytearray(body[11:]))
            elif object_id in objects:
                objects[object_id].data += body[4:]
                objects[object_id]._indices = None

        elif kind == _END:
            palette = palettes.get(palette_id)
            if not compositions:                     # "clear the screen"
                if open_event is not None:
                    open_event.end = pts_ms
                    open_event = None
                continue
            if palette is None:
                continue
            rendered = _render_pgs(compositions, objects, palette)
            if rendered is None:
                continue
            image, x, y = rendered
            if palette_only and open_event is not None:
                # A fade: same picture, new opacity. Keep the most opaque version to read.
                if _opacity(image) > _opacity(open_event.image):
                    open_event.image = image
                continue
            if open_event is not None:
                open_event.end = pts_ms
            open_event = SubImage(pts_ms, 0, image, x, y, canvas[0], canvas[1])
            events.append(open_event)

    return _close_events(events)


def count_sup_events(path: Path) -> int:
    """Number of subtitle pictures in a ``.sup`` file, without decoding any of them."""
    data = Path(path).read_bytes()
    count, pos, size = 0, 0, len(data)
    while pos + 13 <= size:
        if data[pos:pos + 2] != b"PG":
            break
        kind, length = struct.unpack_from(">BH", data, pos + 10)
        if kind == _PCS and length >= 11:
            body = data[pos + 13: pos + 13 + 11]
            if body[10] > 0 and not body[8] & 0x80:
                count += 1
        pos += 13 + length
    return count


# ================================================================================== VobSub

_DEFAULT_DVD_PALETTE = [
    (0, 0, 0), (240, 240, 240), (16, 16, 16), (128, 128, 128), (200, 200, 200), (255, 255, 0),
    (0, 0, 255), (255, 0, 0), (0, 255, 0), (255, 0, 255), (0, 255, 255), (255, 128, 0),
    (128, 0, 128), (0, 128, 128), (128, 128, 0), (64, 64, 64),
]


def _hexdump_bytes(dump: str) -> bytes:
    """Turn ffprobe's ``-show_data`` hex dump back into bytes."""
    out = bytearray()
    for line in dump.splitlines():
        match = re.match(r"\s*[0-9a-fA-F]{8}:\s((?:[0-9a-fA-F]{2,4}\s)+)", line + " ")
        if match:
            out += bytes.fromhex(match.group(1).replace(" ", ""))
    return bytes(out)


def _parse_idx_header(text: str) -> tuple[list[tuple[int, int, int]], tuple[int, int]]:
    palette = list(_DEFAULT_DVD_PALETTE)
    size = (720, 480)
    match = re.search(r"palette:\s*([0-9a-fA-F,\s]+)", text)
    if match:
        colors = re.findall(r"[0-9a-fA-F]{6}", match.group(1))
        if len(colors) >= 16:
            palette = [(int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)) for c in colors[:16]]
    match = re.search(r"size:\s*(\d+)x(\d+)", text)
    if match:
        size = (int(match.group(1)), int(match.group(2)))
    return palette, size


class _Nibbles:
    def __init__(self, data: bytes, offset: int):
        self.data, self.pos = data, offset * 2

    def read(self) -> int:
        index = self.pos >> 1
        if index >= len(self.data):
            return 0
        byte = self.data[index]
        value = byte >> 4 if self.pos % 2 == 0 else byte & 0x0F
        self.pos += 1
        return value

    def align(self) -> None:
        self.pos += self.pos % 2


def _decode_spu_field(data: bytes, offset: int, width: int, rows: int) -> list[bytes]:
    reader = _Nibbles(data, offset)
    lines = []
    for _ in range(rows):
        line = bytearray()
        while len(line) < width:
            value = reader.read()
            if value < 0x4:
                value = (value << 4) | reader.read()
                if value < 0x10:
                    value = (value << 4) | reader.read()
                    if value < 0x40:
                        value = (value << 4) | reader.read()
            length, color = value >> 2, value & 0x3
            if length == 0:                          # fill the rest of the line
                length = width - len(line)
            line.extend(bytes([color]) * min(length, width - len(line)))
        reader.align()
        lines.append(bytes(line))
    return lines


def _decode_spu(packet: bytes, palette: list[tuple[int, int, int]]
                ) -> tuple[Image.Image, int, int, int, int] | None:
    """Decode one DVD sub-picture unit.

    Returns (image, x, y, delay_ms, duration_ms): the picture appears ``delay_ms`` after the
    packet's timestamp and stays for ``duration_ms`` (0 when the unit does not say).
    """
    if len(packet) < 6:
        return None
    control = struct.unpack_from(">H", packet, 2)[0]
    colors, alphas = [0, 1, 2, 3], [0, 15, 15, 15]
    x1 = y1 = x2 = y2 = 0
    top = bottom = 4
    start_date, stop_date = 0, None
    pos = control
    visited = set()
    while pos + 4 <= len(packet) and pos not in visited:
        visited.add(pos)
        date, nxt = struct.unpack_from(">HH", packet, pos)
        i = pos + 4
        while i < len(packet):
            cmd = packet[i]
            i += 1
            if cmd in (0x00, 0x01):
                start_date = date
            elif cmd == 0x02:
                stop_date = date
            elif cmd == 0x03 and i + 2 <= len(packet):
                colors = [packet[i + 1] & 0x0F, packet[i + 1] >> 4, packet[i] & 0x0F, packet[i] >> 4]
                i += 2
            elif cmd == 0x04 and i + 2 <= len(packet):
                alphas = [packet[i + 1] & 0x0F, packet[i + 1] >> 4, packet[i] & 0x0F, packet[i] >> 4]
                i += 2
            elif cmd == 0x05 and i + 6 <= len(packet):
                x1 = (packet[i] << 4) | (packet[i + 1] >> 4)
                x2 = ((packet[i + 1] & 0x0F) << 8) | packet[i + 2]
                y1 = (packet[i + 3] << 4) | (packet[i + 4] >> 4)
                y2 = ((packet[i + 4] & 0x0F) << 8) | packet[i + 5]
                i += 6
            elif cmd == 0x06 and i + 4 <= len(packet):
                top, bottom = struct.unpack_from(">HH", packet, i)
                i += 4
            elif cmd == 0x07 and i + 2 <= len(packet):
                i += struct.unpack_from(">H", packet, i)[0]
            else:                                    # 0xFF or unknown: end of this sequence
                break
        if nxt == pos:
            break
        pos = nxt

    width, height = x2 - x1 + 1, y2 - y1 + 1
    if width <= 0 or height <= 0 or width > 4096 or height > 4096:
        return None
    even = _decode_spu_field(packet, top, width, (height + 1) // 2)
    odd = _decode_spu_field(packet, bottom, width, height // 2)
    rows = bytearray()
    for row in range(height):
        rows += even[row // 2] if row % 2 == 0 else odd[row // 2]

    palette_rgb = b"".join(bytes(palette[colors[k] % 16]) for k in range(4))
    image = _indexed_to_rgba(bytes(rows), width, height, palette_rgb, [a * 17 for a in alphas])
    # Control dates count in units of 1024 / 90000 s from the packet's timestamp.
    delay = start_date * 1024 * 1000 // 90000
    duration = 0
    if stop_date is not None and stop_date > start_date:
        duration = (stop_date - start_date) * 1024 * 1000 // 90000
    return image, x1, y1, delay, duration


def parse_vobsub_mks(path: Path) -> list[SubImage]:
    """Read DVD subtitle packets from a subtitle-only Matroska file (made by extraction)."""
    import json

    proc = binaries.check([
        binaries.tool_path("ffprobe"), "-v", "error", "-select_streams", "s:0",
        "-show_entries", "packet=pts_time,duration_time,data:stream=extradata,width,height",
        "-show_data", "-print_format", "json", str(path),
    ], timeout=1800)
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise BitmapSubError("Could not read the DVD subtitle packets.") from exc

    stream = (info.get("streams") or [{}])[0]
    header = _hexdump_bytes(stream.get("extradata", "")).decode("latin-1", "replace")
    palette, size = _parse_idx_header(header)
    if stream.get("width") and stream.get("height"):
        size = (int(stream["width"]), int(stream["height"]))

    events: list[SubImage] = []
    for packet in info.get("packets") or []:
        try:
            start = int(round(float(packet.get("pts_time", "")) * 1000))
        except (TypeError, ValueError):
            continue
        decoded = _decode_spu(_hexdump_bytes(packet.get("data", "")), palette)
        if decoded is None:
            continue
        image, x, y, delay, duration = decoded
        start += delay
        box = image.getchannel("A").getbbox()
        if box is None:
            continue
        image = image.crop(box)
        x, y = x + box[0], y + box[1]
        if not duration:
            try:
                duration = int(round(float(packet.get("duration_time", "0")) * 1000))
            except (TypeError, ValueError):
                duration = 0
            if duration > 60_000:                          # "unknown" shows up as a huge value
                duration = 0
        events.append(SubImage(start, start + duration if duration else 0, image, x, y, *size))
    return _close_events(events)


# ============================================================================== extraction


def raw_suffix(codec: str) -> str:
    return ".sup" if codec in PGS_CODECS else ".mks"


def extraction_args(stream_index: int, codec: str, target: Path) -> list[str]:
    """ffmpeg output arguments that copy one image subtitle stream out, untouched."""
    container = "sup" if codec in PGS_CODECS else "matroska"
    return ["-map", f"0:{stream_index}", "-c:s", "copy", "-f", container, str(target)]


def load_images(raw_path: Path, codec: str) -> list[SubImage]:
    if codec in PGS_CODECS:
        return parse_sup(raw_path)
    if codec in VOBSUB_CODECS:
        return parse_vobsub_mks(raw_path)
    raise BitmapSubError(f"Unsupported image subtitle format: {codec}")


def count_events(raw_path: Path, codec: str) -> int:
    """Cheap estimate of how many subtitle pictures a track holds (for track selection)."""
    try:
        if codec in PGS_CODECS:
            return count_sup_events(raw_path)
        proc = binaries.check([
            binaries.tool_path("ffprobe"), "-v", "error", "-select_streams", "s:0",
            "-count_packets", "-show_entries", "stream=nb_read_packets",
            "-print_format", "csv=p=0", str(raw_path),
        ], timeout=600)
        return int(proc.stdout.strip().split(",")[0] or 0)
    except (OSError, ValueError, binaries.BinaryError):
        return 0
