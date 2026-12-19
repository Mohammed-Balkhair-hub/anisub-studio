"""Test helper: render text into a Blu-ray PGS (.sup) stream, like a disc authoring tool."""

from __future__ import annotations

import struct
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf",
    "C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
)


def find_font(size: int, path: str | None = None) -> ImageFont.FreeTypeFont | None:
    for candidate in ((path,) if path else _FONT_CANDIDATES):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return None


def render_text(text: str, size: int = 54, color=(255, 255, 255), font_path: str | None = None,
                italic_shear: float = 0.0) -> Image.Image:
    """White text with a black outline on a transparent background (typical disc subtitle)."""
    font = find_font(size, font_path)
    if font is None:
        raise RuntimeError("no usable TrueType font found")
    stroke = max(2, size // 14)
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    box = probe.multiline_textbbox((0, 0), text, font=font, stroke_width=stroke, align="center", spacing=10)
    box = [int(box[0]) - 1, int(box[1]) - 1, int(box[2]) + 2, int(box[3]) + 2]
    image = Image.new("RGBA", (box[2] - box[0] + 8, box[3] - box[1] + 8), (0, 0, 0, 0))
    ImageDraw.Draw(image).multiline_text((4 - box[0], 4 - box[1]), text, font=font, fill=(*color, 255),
                                         stroke_width=stroke, stroke_fill=(0, 0, 0, 255),
                                         align="center", spacing=10)
    if italic_shear:
        image = image.transform(image.size, Image.AFFINE, (1, italic_shear, -italic_shear * image.height, 0, 1, 0),
                                Image.BICUBIC)
    return image


def _rgb_to_ycbcr(r: int, g: int, b: int) -> tuple[int, int, int]:
    y = 16 + 0.1826 * r + 0.6142 * g + 0.0620 * b
    cb = 128 - 0.1006 * r - 0.3386 * g + 0.4392 * b
    cr = 128 + 0.4392 * r - 0.3989 * g - 0.0403 * b
    return tuple(max(0, min(255, int(round(v)))) for v in (y, cr, cb))


def _rle(indices: bytes, width: int, height: int) -> bytes:
    out = bytearray()
    for row in range(height):
        line = indices[row * width:(row + 1) * width]
        i = 0
        while i < width:
            color = line[i]
            run = 1
            while i + run < width and line[i + run] == color and run < 16383:
                run += 1
            if color == 0:
                out += bytes((0, run)) if run < 64 else bytes((0, 0x40 | (run >> 8), run & 0xFF))
            elif run < 3:
                out += bytes((color,)) * run
            elif run < 64:
                out += bytes((0, 0x80 | run, color))
            else:
                out += bytes((0, 0xC0 | (run >> 8), run & 0xFF, color))
            i += run
        out += b"\x00\x00"
    return bytes(out)


def _segment(kind: int, pts_ms: int, body: bytes) -> bytes:
    pts = pts_ms * 90
    return b"PG" + struct.pack(">IIBH", pts, pts, kind, len(body)) + body


def _pcs(width, height, number, state, objects, palette_only=False) -> bytes:
    body = struct.pack(">HHBHBBBB", width, height, 0x10, number, state, 0x80 if palette_only else 0, 0, len(objects))
    for x, y in objects:
        body += struct.pack(">HBBHH", 0, 0, 0, x, y)
    return body


def write_sup(path: Path, events: list[tuple[int, int, Image.Image, int, int]],
              canvas: tuple[int, int] = (1920, 1080), fade_in: bool = False) -> None:
    """Write ``(start_ms, end_ms, RGBA image, x, y)`` events as a PGS stream."""
    data = bytearray()
    number = 0
    for start, end, image, x, y in events:
        quantized = image.quantize(colors=60, method=Image.Quantize.FASTOCTREE)
        palette = quantized.getpalette("RGBA")
        indices = bytes(v + 1 for v in quantized.tobytes())          # keep index 0 free
        entries = [(i + 1, *palette[i * 4:i * 4 + 4]) for i in range(len(palette) // 4)]

        def pds(alpha_scale: float) -> bytes:
            body = bytearray((0, 0))
            for index, r, g, b, a in entries:
                body += bytes((index, *_rgb_to_ycbcr(r, g, b), int(a * alpha_scale)))
            return bytes(body)

        rle = _rle(indices, image.width, image.height)
        ods = bytearray()
        header = struct.pack(">HB", 0, 0)
        payload = struct.pack(">I", len(rle) + 4)[1:] + struct.pack(">HH", image.width, image.height) + rle
        chunks = [payload[i:i + 65000] for i in range(0, len(payload), 65000)]
        for n, chunk in enumerate(chunks):
            flag = (0x80 if n == 0 else 0) | (0x40 if n == len(chunks) - 1 else 0)
            ods += _segment(0x15, start, header + bytes((flag,)) + chunk)

        wds = bytes((1, 0)) + struct.pack(">HHHH", x, y, image.width, image.height)
        data += _segment(0x16, start, _pcs(*canvas, number, 0x80, [(x, y)]))
        data += _segment(0x17, start, wds)
        data += _segment(0x14, start, pds(0.15 if fade_in else 1.0))
        data += ods
        data += _segment(0x80, start, b"")
        number += 1
        if fade_in:                                   # palette-only update: the real opacity
            data += _segment(0x16, start + 80, _pcs(*canvas, number, 0x00, [(x, y)], palette_only=True))
            data += _segment(0x14, start + 80, pds(1.0))
            data += _segment(0x80, start + 80, b"")
            number += 1
        data += _segment(0x16, end, _pcs(*canvas, number, 0x00, []))
        data += _segment(0x17, end, wds)
        data += _segment(0x80, end, b"")
        number += 1
    Path(path).write_bytes(bytes(data))
