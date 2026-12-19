"""Local OCR for image-based subtitles. Nothing leaves the machine.

Engines, best first:

* **Apple Vision** (macOS): the system text recogniser, accurate mode with language
  correction. No download, no extra weight in the app.
* **RapidOCR** (Windows / Linux, or macOS when Vision is missing): PaddleOCR models running
  on ONNX Runtime, bundled with the app.

Subtitle pictures are cleaned up first (dark text on white, padded, upscaled for DVD sizes)
and several are stacked on one sheet per recognition call, which is both faster and at
least as accurate as reading them one by one.
"""

from __future__ import annotations

import io
import os
import re
import sys
import threading
from dataclasses import dataclass
from typing import Callable

from PIL import Image, ImageOps

from . import languages
from .bitmap_subs import SubImage
from .llm import Cancelled

PADDING = 28            # white border around every subtitle picture
GAP = 56                # white space between pictures on a sheet


class OcrUnavailable(RuntimeError):
    """No OCR engine can run on this machine."""


@dataclass
class OcrLine:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: float = 1.0

    @property
    def center_y(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def height(self) -> float:
        return max(1.0, self.y1 - self.y0)


# ============================================================================ preparation


def reading_image(image: Image.Image, canvas_height: int = 1080,
                  target_height: int = 1080) -> Image.Image:
    """Turn a subtitle picture (coloured text, outline, transparency) into clean dark-on-white.

    ``target_height`` is the frame height the engine reads best at: the picture is enlarged
    as if the video had that many lines, so DVD-sized text is not left tiny.
    """
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    gray = rgba.convert("L")
    opaque = alpha.point(lambda a: 255 if a >= 128 else 0)
    histogram = gray.histogram(opaque)
    total = sum(histogram)
    bright = sum(histogram[128:])

    if total and bright >= total * 0.2:
        # Usual case: light text with a dark outline. On black the outline disappears into
        # the background; inverting leaves dark glyphs on white.
        flat = Image.new("L", rgba.size, 0)
        flat.paste(gray, mask=alpha)
        flat = ImageOps.invert(flat)
    else:
        # Dark text (rare): place it on white as it is.
        flat = Image.new("L", rgba.size, 255)
        flat.paste(gray, mask=alpha)
    flat = ImageOps.autocontrast(flat, cutoff=1)

    scale = min(4.5, max(1.0, target_height / max(1, canvas_height)))
    if scale > 1.05:
        flat = flat.resize((round(flat.width * scale), round(flat.height * scale)), Image.LANCZOS)
    return ImageOps.expand(flat, border=PADDING, fill=255)


@dataclass
class _Slot:
    index: int
    top: int
    bottom: int


def build_sheets(images: list[Image.Image], max_height: int = 2400,
                 max_count: int = 10) -> list[tuple[Image.Image, list[_Slot]]]:
    """Stack prepared pictures vertically onto as few sheets as the size limits allow."""
    sheets: list[tuple[Image.Image, list[_Slot]]] = []
    batch: list[tuple[int, Image.Image]] = []
    height = 0

    def flush() -> None:
        nonlocal batch, height
        if not batch:
            return
        width = max(img.width for _, img in batch)
        sheet = Image.new("L", (width, height + GAP), 255)
        slots, y = [], GAP // 2
        for index, img in batch:
            sheet.paste(img, ((width - img.width) // 2, y))
            slots.append(_Slot(index, y, y + img.height))
            y += img.height + GAP
        sheets.append((sheet, slots))
        batch, height = [], 0

    for index, img in enumerate(images):
        needed = img.height + GAP
        if batch and (height + needed > max_height or len(batch) >= max_count):
            flush()
        batch.append((index, img))
        height += needed
    flush()
    return sheets


def _assemble(lines: list[OcrLine]) -> str:
    """Order recognised fragments into rows (top to bottom) and join them into text."""
    lines = [line for line in lines if line.text.strip()]
    if not lines:
        return ""
    lines.sort(key=lambda line: line.center_y)
    rows: list[list[OcrLine]] = [[lines[0]]]
    for line in lines[1:]:
        last = rows[-1][-1]
        if abs(line.center_y - last.center_y) < 0.5 * min(line.height, last.height):
            rows[-1].append(line)
        else:
            rows.append([line])
    return "\n".join(" ".join(part.text.strip() for part in sorted(row, key=lambda l: l.x0))
                     for row in rows)


# ============================================================================ clean-up

_LATIN_LANGS = {"en", "es", "fr", "de", "pt", "it", "tr", "id"}


def clean_text(text: str, lang_key: str) -> str:
    """Repair the handful of mistakes OCR typically makes on subtitle fonts."""
    text = text.replace(chr(0xA0), " ")   # non-breaking space
    lines = []
    for line in text.splitlines():
        line = re.sub(r"[ \t]+", " ", line).strip()
        if lang_key in _LATIN_LANGS:
            line = line.replace("|", "I")
            line = re.sub(r"\s+([,.!?;:])", r"\1", line) if lang_key != "fr" else line
            line = re.sub(r"\.\s\.\s\.", "...", line)
            line = re.sub(r"(?<![.])\.\.(?![.])", "...", line)      # a dropped dot of an ellipsis
            line = line.replace("‘‘", "“").replace("’’", "”").replace("''", '"')
        if lang_key == "en":
            # Capital I and lowercase l are near-identical in subtitle fonts.
            line = re.sub(r"(?<![A-Za-z'’])l(?=['’](?:m|ll|ve|d)\b)", "I", line)     # l'm -> I'm
            line = re.sub(r"(?<![A-Za-z'’])l(?![A-Za-z'’])", "I", line)              # lone l -> I
            line = re.sub(r"(?<=[A-Za-z]['’])(?:II|Il|lI|I)\b(?<!['’]I)", "ll", line)  # I'II -> I'll
            line = re.sub(r"(?<=[A-Za-z]['’])I(?=\s)", "ll", line) if re.search(r"\bI['’]I\s", line) else line
            line = re.sub(r"(?<=[A-Za-z]['’])l\b", "ll", line)                        # I'l -> I'll
            line = re.sub(r"\bIll(?= [a-z])", "I'll", line)                          # Ill go -> I'll go
            line = re.sub(r"\bII(?=[a-z])", "Il", line)                              # IIlusion -> Illusion
            line = re.sub(r"\b(l)(t|f|n|s)\b(?=['’ ])", lambda m: "I" + m.group(2), line)   # lt's -> It's
            line = re.sub(r"^-(?=[A-Za-z])", "- ", line)
        if line:
            lines.append(line)
    return "\n".join(lines)


# ============================================================================ the engines


class OcrEngine:
    name = "ocr"
    target_height = 1080        # frame height the pictures are scaled to before reading
    sheet_height = 2000         # tallest sheet handed to the engine in one call
    sheet_count = 10

    def recognize(self, sheet: Image.Image, lang_key: str) -> list[OcrLine]:
        raise NotImplementedError


class VisionEngine(OcrEngine):
    """Apple's on-device text recogniser."""

    name = "vision"
    target_height = 2160        # Vision separates I / l / ' reliably only on large glyphs
    sheet_height = 3600
    sheet_count = 8
    _LOCALES = {
        "en": ["en-US"], "ja": ["ja-JP", "en-US"], "es": ["es-ES", "en-US"],
        "fr": ["fr-FR", "en-US"], "de": ["de-DE", "en-US"], "pt": ["pt-BR", "en-US"],
        "ru": ["ru-RU", "en-US"], "zh": ["zh-Hans", "zh-Hant", "en-US"],
        "ko": ["ko-KR", "en-US"], "it": ["it-IT", "en-US"], "ar": ["ar-SA", "en-US"],
        "tr": ["tr-TR", "en-US"], "id": ["id-ID", "en-US"],
    }

    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise OcrUnavailable("Apple Vision only exists on macOS.")
        try:
            import objc
            import Vision
            from Foundation import NSData
        except ImportError as exc:
            raise OcrUnavailable("The macOS Vision bridge (pyobjc) is not installed.") from exc
        self._objc, self._vision, self._nsdata = objc, Vision, NSData
        probe = Vision.VNRecognizeTextRequest.alloc().init()
        probe.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        try:
            supported, _error = probe.supportedRecognitionLanguagesAndReturnError_(None)
            self._supported = {str(code) for code in supported or []}
        except Exception:
            self._supported = {"en-US"}

    def supports(self, lang_key: str) -> bool:
        wanted = self._LOCALES.get(lang_key, ["en-US"])
        return wanted[0] in self._supported

    def recognize(self, sheet: Image.Image, lang_key: str) -> list[OcrLine]:
        vision = self._vision
        buffer = io.BytesIO()
        sheet.save(buffer, "PNG")
        raw = buffer.getvalue()
        with self._objc.autorelease_pool():
            request = vision.VNRecognizeTextRequest.alloc().init()
            request.setRecognitionLevel_(vision.VNRequestTextRecognitionLevelAccurate)
            request.setUsesLanguageCorrection_(True)
            locales = [code for code in self._LOCALES.get(lang_key, ["en-US"])
                       if code in self._supported] or ["en-US"]
            request.setRecognitionLanguages_(locales)
            data = self._nsdata.dataWithBytes_length_(raw, len(raw))
            handler = vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
            ok, error = handler.performRequests_error_([request], None)
            if not ok:
                raise RuntimeError(f"Vision could not read the image: {error}")
            width, height = sheet.size
            lines = []
            for observation in request.results() or []:
                candidates = observation.topCandidates_(1)
                if not candidates:
                    continue
                box = observation.boundingBox()        # normalised, origin at the bottom left
                x0 = box.origin.x * width
                y1 = (1.0 - box.origin.y) * height
                lines.append(OcrLine(
                    str(candidates[0].string()), x0, y1 - box.size.height * height,
                    x0 + box.size.width * width, y1, float(candidates[0].confidence()),
                ))
        return lines


class RapidEngine(OcrEngine):
    """PaddleOCR models on ONNX Runtime — the cross-platform engine."""

    name = "rapidocr"
    # The bundled PP-OCRv6 model reads Chinese, Japanese, English and Latin-script languages.
    # Scripts outside it use a dedicated model that RapidOCR fetches once on first use.
    _EXTRA = {"ko": "KOREAN", "ru": "ESLAV", "ar": "ARABIC"}

    def __init__(self) -> None:
        try:
            import numpy  # noqa: F401
            import rapidocr  # noqa: F401
        except ImportError as exc:
            raise OcrUnavailable("RapidOCR is not installed.") from exc
        self._engines: dict[str, object] = {}
        self._lock = threading.Lock()

    def supports(self, lang_key: str) -> bool:
        return True

    def _engine(self, lang_key: str):
        family = self._EXTRA.get(lang_key, "default")
        with self._lock:
            if family not in self._engines:
                import rapidocr

                from . import paths

                params: dict = {"Global.log_level": "error"}
                if family != "default":
                    models = paths.data_dir() / "ocr-models"
                    models.mkdir(parents=True, exist_ok=True)
                    params.update({
                        "Global.model_root_dir": str(models),
                        "Rec.lang_type": getattr(rapidocr.LangRec, family),
                        "Rec.ocr_version": rapidocr.OCRVersion.PPOCRV5,
                        "Rec.model_type": rapidocr.ModelType.MOBILE,
                    })
                self._engines[family] = rapidocr.RapidOCR(params=params)
            return self._engines[family]

    def recognize(self, sheet: Image.Image, lang_key: str) -> list[OcrLine]:
        import numpy

        engine = self._engine(lang_key)
        with self._lock:                               # one inference at a time per engine
            result = engine(numpy.asarray(sheet.convert("RGB")))
        boxes = getattr(result, "boxes", None)
        texts = getattr(result, "txts", None)
        scores = getattr(result, "scores", None)
        if boxes is None or texts is None:
            return []
        lines = []
        for box, text, score in zip(boxes, texts, scores if scores is not None else [1.0] * len(texts)):
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
            lines.append(OcrLine(str(text), min(xs), min(ys), max(xs), max(ys), float(score)))
        return lines


_ENGINE_CLASSES = {"vision": VisionEngine, "rapidocr": RapidEngine}
_cached: dict[str, OcrEngine] = {}
_cache_lock = threading.Lock()


def get_engine(preferred: str = "auto") -> OcrEngine:
    """The best OCR engine available here. Raises :class:`OcrUnavailable` if there is none."""
    preferred = os.environ.get("ANISUB_OCR", preferred) or "auto"
    order = [preferred] if preferred in _ENGINE_CLASSES else ["vision", "rapidocr"]
    errors = []
    with _cache_lock:
        for name in order:
            if name in _cached:
                return _cached[name]
            try:
                _cached[name] = _ENGINE_CLASSES[name]()
                return _cached[name]
            except OcrUnavailable as exc:
                errors.append(str(exc))
    raise OcrUnavailable("No local OCR engine is available. " + " ".join(errors))


_availability: bool | None = None


def available() -> bool:
    """Whether any OCR engine can run here (probed once, then remembered)."""
    global _availability
    if _availability is None:
        try:
            get_engine()
            _availability = True
        except OcrUnavailable:
            _availability = False
    return _availability


def engine_for(lang_key: str, preferred: str = "auto") -> OcrEngine:
    """Engine for one language: Vision when it knows the language, otherwise RapidOCR."""
    engine = get_engine(preferred)
    if preferred == "auto" and isinstance(engine, VisionEngine) and not engine.supports(lang_key):
        try:
            return get_engine("rapidocr")
        except OcrUnavailable:
            pass
    return engine


# ============================================================================ entry point


def resolve_language(track_language: str, source_lang: str) -> str:
    """Language to read an image track in: its own tag, else the chosen source, else English."""
    tagged = languages.identify(track_language)
    if tagged is not None:
        return tagged.key
    if source_lang and source_lang != languages.AUTO:
        return source_lang
    return "en"


def read_images(
    images: list[SubImage],
    lang_key: str,
    *,
    engine: OcrEngine | None = None,
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
) -> list[str]:
    """OCR every subtitle picture. Returns one text (lines joined by ``\\n``) per picture."""
    engine = engine or engine_for(lang_key)
    prepared = [reading_image(sub.image, sub.canvas_height, engine.target_height) for sub in images]
    texts = [""] * len(images)
    done = 0
    for sheet, slots in build_sheets(prepared, engine.sheet_height, engine.sheet_count):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        lines = engine.recognize(sheet, lang_key)
        for slot in slots:
            inside = [line for line in lines if slot.top - 4 <= line.center_y <= slot.bottom + 4]
            texts[slot.index] = clean_text(_assemble(inside), lang_key)
        done += len(slots)
        if progress:
            progress(done, len(images))
    return texts
