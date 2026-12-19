"""Application entry point: ``python -m anisub`` or the packaged executable."""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if sys.stdout is None or sys.stderr is None:
        # A windowed build on Windows has no console; libraries that print (or log) would
        # otherwise fail on a missing stream.
        import os

        sink = open(os.devnull, "w", encoding="utf-8")   # noqa: SIM115 - lives as long as the app
        sys.stdout = sys.stdout or sink
        sys.stderr = sys.stderr or sink
    if "--version" in argv:
        import anisub

        print(f"{anisub.APP_NAME} {anisub.__version__}")
        return 0

    if "--self-test" in argv:
        return self_test()

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    import anisub
    from anisub import config
    from anisub.ui import theme
    from anisub.ui.i18n import i18n
    from anisub.ui.logo import logo_pixmap
    from anisub.ui.main_window import MainWindow

    if sys.platform == "win32":
        # Give the taskbar our own icon instead of the generic Python one.
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("anisub.studio")
        except Exception:
            pass

    app = QApplication(argv)
    app.setApplicationName(anisub.APP_NAME)
    app.setApplicationDisplayName(anisub.APP_NAME)
    app.setApplicationVersion(anisub.__version__)

    icon = QIcon()
    for size in (16, 32, 64, 128, 256, 512):
        icon.addPixmap(logo_pixmap(size))
    app.setWindowIcon(icon)

    settings = config.Settings()
    i18n.lang = settings.get("ui_lang") if settings.get("ui_lang") in ("en", "ar") else "en"
    app.setLayoutDirection(Qt.RightToLeft if i18n.rtl else Qt.LeftToRight)
    theme.apply(app, settings.get("theme"))

    window = MainWindow(settings)
    window.lang_toggle.set_language(i18n.lang)
    window.show()

    # Files or folders passed on the command line ("Open with…") go straight into the queue.
    startup_paths = [arg for arg in argv[1:] if not arg.startswith("-")]
    if startup_paths:
        QTimer.singleShot(200, lambda: window.add_paths(startup_paths))

    return app.exec()


def self_test() -> int:
    """Smoke test for packaged builds: import everything and build the window off-screen."""
    import importlib
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    for module in ("PySide6.QtSvg", "pysubs2", "httpx", "anthropic", "keyring", "platformdirs"):
        importlib.import_module(module)

    from PySide6.QtWidgets import QApplication

    from anisub import config
    from anisub.core import binaries, llm
    from anisub.ui import theme
    from anisub.ui.i18n import i18n
    from anisub.ui.main_window import MainWindow

    for provider in (llm.OPENAI, llm.ANTHROPIC, llm.GEMINI, llm.CUSTOM):
        model = (llm.MODELS[provider] or ["local-model"])[0]
        llm.make_provider(llm.LLMConfig(provider, model, "self-test")).close()

    app = QApplication([])
    theme.apply(app)
    window = MainWindow(config.Settings())
    for lang in ("ar", "en"):
        i18n.set_language(lang)
    for look in (theme.LIGHT, theme.DARK):
        theme.set_mode(look)
    app.processEvents()
    window.close()
    ffmpeg = binaries.find_tool("ffmpeg")
    engine_name = _self_test_ocr()
    print(f"self-test ok (ffmpeg: {ffmpeg or 'not installed'}, ocr: {engine_name})")
    return 0


def _self_test_ocr() -> str:
    """Draw a line of text and read it back with the local OCR engine."""
    from PIL import Image, ImageDraw, ImageFont

    from anisub.core import ocr

    try:
        engine = ocr.get_engine()
    except ocr.OcrUnavailable as exc:
        if getattr(sys, "frozen", False) and sys.platform in ("darwin", "win32"):
            raise SystemExit(f"self-test FAILED: no OCR engine in the packaged app ({exc})")
        return "not available"

    # Drawn with Pillow and a real font file: Qt's headless mode has no fonts on Windows and
    # would hand the recogniser an empty picture.
    font = None
    for path in (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf",
                 "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            font = ImageFont.truetype(path, 64)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default(64)          # the scalable font shipped inside Pillow
    picture = Image.new("RGBA", (900, 150), (0, 0, 0, 0))
    ImageDraw.Draw(picture).text((60, 32), "Subtitle test 123", font=font, fill=(255, 255, 255, 255),
                                 stroke_width=4, stroke_fill=(0, 0, 0, 255))
    ink = sum(picture.getchannel("A").histogram()[128:])
    if ink < 2000:
        raise SystemExit(f"self-test FAILED: the test picture is blank ({ink} px of text)")

    try:
        lines = engine.recognize(ocr.reading_image(picture, 1080, engine.target_height), "en")
        text = " ".join(line.text for line in lines)
        problem = "" if "test" in text.lower() else f"read {text!r} from {len(lines)} text boxes"
    except Exception as exc:   # noqa: BLE001 - reported below
        problem = f"raised {exc!r}"
    if problem:
        import os

        # Build machines without a GPU session can lack a working text recogniser even
        # though the engine is bundled correctly; they opt into a warning instead.
        if os.environ.get("ANISUB_SELFTEST_OCR") == "lenient":
            return f"{engine.name} (bundled; recognition {problem} on this machine)"
        raise SystemExit(f"self-test FAILED: OCR ({engine.name}) {problem}")
    return engine.name


if __name__ == "__main__":
    raise SystemExit(main())
