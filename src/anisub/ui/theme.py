"""Colours and the application stylesheet: a dark and a light theme, switchable at runtime.

The colour names below (``theme.TEXT``, ``theme.ACCENT``…) always hold the *current* theme's
values; :func:`set_mode` swaps them, rebuilds the stylesheet and emits ``notifier.changed``
so widgets that tint icons themselves can redraw. Text colours that depend on state
(success / warning / error) are applied through the ``tone`` property rather than inline
styles, so they follow the theme automatically.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

from anisub.core import paths

from . import icons

DARK, LIGHT = "dark", "light"

PALETTES: dict[str, dict[str, str]] = {
    DARK: {
        "BG": "#0E1016", "SURFACE": "#161923", "SURFACE_ALT": "#1D2130", "SURFACE_HI": "#252A3B",
        "BORDER": "#2A2F42", "BORDER_HI": "#3A4059",
        "TEXT": "#E9EBF2", "MUTED": "#8F95AB", "FAINT": "#5E647A",
        "ACCENT": "#8B7BFF", "ACCENT_2": "#FF6FA3", "ACCENT_HOVER": "#9D8FFF", "ACCENT_2_HOVER": "#FF86B2",
        "SUCCESS": "#3DD68C", "SOFT_SUCCESS": "#7CC7A4", "WARN": "#F5B74E", "DANGER": "#FF6B6B",
        "EDITED": "#7FD4FF", "DISABLED_ICON": "#4E546A",
        "HOVER": "#2D3349", "HOVER_BORDER": "#4A5170", "LINK_HOVER": "#B0A5FF",
        "ACCENT_SOFT": "#221F3D", "ACCENT_SOFT_BORDER": "#4A3FA0", "ACCENT_SOFT_TEXT": "#C9C2FF",
        "INFO_BG": "#1B2233", "INFO_BORDER": "#2F3B5C", "WARN_BG": "#2B2416", "WARN_BORDER": "#5A4718",
        "SUCCESS_BG": "#14281F", "SUCCESS_BORDER": "#1F5C40", "ERROR_BG": "#2C181B", "ERROR_BORDER": "#6B2A30",
        "LOG_TEXT": "#B9BED0", "SCROLL": "#3A4059", "SCROLL_HOVER": "#4D5472",
        "SLIDER_HANDLE": "#FFFFFF", "SCRIM": "rgba(5, 6, 10, 150)",
    },
    LIGHT: {
        "BG": "#F3F4F8", "SURFACE": "#FFFFFF", "SURFACE_ALT": "#F4F5F9", "SURFACE_HI": "#E9EBF2",
        "BORDER": "#E1E4EC", "BORDER_HI": "#CBD0DC",
        "TEXT": "#1B1E2B", "MUTED": "#5C6378", "FAINT": "#8A90A3",
        "ACCENT": "#6B58F5", "ACCENT_2": "#F0558A", "ACCENT_HOVER": "#5B48E8", "ACCENT_2_HOVER": "#E2457B",
        "SUCCESS": "#12925A", "SOFT_SUCCESS": "#2E8B63", "WARN": "#B26A00", "DANGER": "#D43D4B",
        "EDITED": "#0B76B8", "DISABLED_ICON": "#B4B9C8",
        "HOVER": "#DCDFE9", "HOVER_BORDER": "#B3B9CA", "LINK_HOVER": "#4A3AC9",
        "ACCENT_SOFT": "#ECE9FF", "ACCENT_SOFT_BORDER": "#B9AEFF", "ACCENT_SOFT_TEXT": "#4A3AC9",
        "INFO_BG": "#EEF1FF", "INFO_BORDER": "#C7CEF5", "WARN_BG": "#FFF6E0", "WARN_BORDER": "#EBCB7A",
        "SUCCESS_BG": "#E5F7EE", "SUCCESS_BORDER": "#9FD8BC", "ERROR_BG": "#FDECEE", "ERROR_BORDER": "#F0B3B9",
        "LOG_TEXT": "#3A4052", "SCROLL": "#C5CAD7", "SCROLL_HOVER": "#A4AABC",
        "SLIDER_HANDLE": "#6B58F5", "SCRIM": "rgba(30, 34, 50, 110)",
    },
}

mode = DARK

# Filled in by _export(); declared here so the names are visible to readers and linters.
BG = SURFACE = SURFACE_ALT = SURFACE_HI = BORDER = BORDER_HI = TEXT = MUTED = FAINT = ""
ACCENT = ACCENT_2 = ACCENT_HOVER = ACCENT_2_HOVER = SUCCESS = SOFT_SUCCESS = WARN = DANGER = ""
EDITED = DISABLED_ICON = HOVER = HOVER_BORDER = LINK_HOVER = ""
ACCENT_SOFT = ACCENT_SOFT_BORDER = ACCENT_SOFT_TEXT = ""
INFO_BG = INFO_BORDER = WARN_BG = WARN_BORDER = SUCCESS_BG = SUCCESS_BORDER = ERROR_BG = ERROR_BORDER = ""
LOG_TEXT = SCROLL = SCROLL_HOVER = SLIDER_HANDLE = SCRIM = ""


def _export() -> None:
    globals().update(PALETTES[mode])


_export()


class _Notifier(QObject):
    changed = Signal()


notifier = _Notifier()

# Tones a label can take through ``widgets.set_tone`` -> the palette entry it maps to.
TONES = {"muted": "MUTED", "faint": "FAINT", "accent": "ACCENT", "success": "SUCCESS",
         "soft": "SOFT_SUCCESS", "warn": "WARN", "danger": "DANGER"}
ROLES = {**TONES, "text": "TEXT"}


def color(role: str) -> str:
    """Current colour for a role name ("text", "muted", "accent", "warn"…)."""
    return globals()[ROLES.get(role, "TEXT")]


def is_dark() -> bool:
    return mode == DARK


def _asset(name: str, svg_name: str, tint: str, size: int = 12) -> str:
    """Render an icon to the cache folder so the stylesheet can reference it by URL."""
    folder = paths.cache_dir() / "ui"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{mode}.png"
    icons.pixmap(svg_name, tint, size, device_ratio=2.0).save(str(path), "PNG")
    return path.as_posix()


def _tone_rules() -> str:
    # Labels are also styled by object name (#muted, #faint…), which outranks a plain
    # attribute selector, so each tone is spelled out for those names as well.
    names = ("", "#muted", "#faint", "#statusText")
    rules = []
    for tone, key in TONES.items():
        selectors = ", ".join(f'QLabel{name}[tone="{tone}"]' for name in names)
        rules.append(f"{selectors} {{ color: {globals()[key]}; }}")
    rules.append(f'QLineEdit[tone="warn"] {{ border-color: {WARN}; }}')
    return "\n".join(rules)


def stylesheet() -> str:
    chevron = _asset("chevron-down", "chevron-down", MUTED)
    check = _asset("check", "check", "#FFFFFF", 12)
    return f"""
* {{ outline: 0; }}
QWidget {{ color: {TEXT}; font-size: 13px; }}
QMainWindow, QDialog, #root {{ background: {BG}; }}
QToolTip {{ background: {SURFACE_HI}; color: {TEXT}; border: 1px solid {BORDER_HI};
            padding: 5px 8px; border-radius: 6px; }}

#header {{ background: {BG}; border-bottom: 1px solid {BORDER}; }}
#appTitle {{ font-size: 16px; font-weight: 700; }}
#appTagline {{ color: {MUTED}; font-size: 12px; }}

#card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 14px; }}
#stepBadge {{ background: {SURFACE_HI}; color: {TEXT}; border-radius: 11px; font-weight: 700;
              font-size: 12px; min-width: 22px; max-width: 22px; min-height: 22px;
              max-height: 22px; }}
#stepTitle {{ font-size: 14px; font-weight: 600; }}
#muted {{ color: {MUTED}; }}
#faint {{ color: {FAINT}; font-size: 12px; }}
#sectionTitle {{ color: {MUTED}; font-size: 11px; font-weight: 700; letter-spacing: 1px; }}
#fieldLabel {{ color: {MUTED}; font-size: 12px; }}

#dropZone {{ background: {SURFACE_ALT}; border: 1.5px dashed {BORDER_HI}; border-radius: 12px; }}
#dropZone[active="true"] {{ border-color: {ACCENT}; background: {ACCENT_SOFT}; }}
#dropTitle {{ font-size: 15px; font-weight: 600; }}

QPushButton {{ background: {SURFACE_HI}; border: 1px solid {BORDER_HI}; border-radius: 8px;
               padding: 7px 14px; font-weight: 500; }}
QPushButton:hover {{ background: {HOVER}; border-color: {HOVER_BORDER}; }}
QPushButton:pressed {{ background: {SURFACE_ALT}; }}
QPushButton:disabled {{ color: {FAINT}; background: {SURFACE_ALT}; border-color: {BORDER}; }}
QPushButton#primary {{ color: white; font-size: 14px; font-weight: 700; border: none;
    padding: 11px 26px; border-radius: 10px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT}, stop:1 {ACCENT_2}); }}
QPushButton#primary:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT_HOVER}, stop:1 {ACCENT_2_HOVER}); }}
QPushButton#primary:disabled {{ background: {SURFACE_HI}; color: {FAINT}; }}
QPushButton#accent {{ color: white; background: {ACCENT}; border: none; font-weight: 600; }}
QPushButton#accent:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#accent:disabled {{ background: {SURFACE_HI}; color: {FAINT}; }}
QPushButton#ghost {{ background: transparent; border: 1px solid transparent; color: {MUTED}; }}
QPushButton#ghost:hover {{ background: {SURFACE_HI}; color: {TEXT}; }}
QPushButton#danger {{ color: {DANGER}; }}
QPushButton#link {{ background: transparent; border: none; color: {ACCENT}; padding: 2px 4px;
                    font-weight: 600; }}
QPushButton#link:hover {{ color: {LINK_HOVER}; }}

QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 7px;
               padding: 5px; }}
QToolButton:hover {{ background: {SURFACE_HI}; border-color: {BORDER_HI}; }}
QToolButton:disabled {{ background: transparent; }}

#langToggle {{ background: {SURFACE_ALT}; border: 1px solid {BORDER}; border-radius: 9px; }}
#langToggle QPushButton {{ background: transparent; border: none; border-radius: 6px;
    padding: 4px 12px; color: {MUTED}; font-weight: 600; }}
#langToggle QPushButton:checked {{ background: {SURFACE_HI}; color: {TEXT}; }}

#drawerHeader {{ background: transparent; border: none; text-align: left; padding: 12px 14px;
                 font-size: 13px; font-weight: 600; border-radius: 14px; }}
#drawerHeader:hover {{ background: {SURFACE_ALT}; }}

QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {{ background: {SURFACE_ALT};
    border: 1px solid {BORDER_HI}; border-radius: 8px; padding: 6px 10px;
    selection-background-color: {ACCENT}; selection-color: white; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {{ border-color: {ACCENT}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {FAINT}; border-color: {BORDER}; }}
QComboBox {{ padding-right: 26px; min-height: 20px; }}
QComboBox::drop-down {{ border: none; width: 24px; subcontrol-origin: padding;
                        subcontrol-position: center right; }}
QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {SURFACE_HI}; border: 1px solid {BORDER_HI};
    border-radius: 8px; padding: 4px; selection-background-color: {ACCENT};
    selection-color: white; outline: 0; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0; border: none; }}
QPlainTextEdit#log {{ font-size: 12px; color: {LOG_TEXT}; }}

QCheckBox, QRadioButton {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 5px;
                        border: 1px solid {BORDER_HI}; background: {SURFACE_ALT}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT};
                                image: url("{check}"); }}
QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 8px;
                           border: 1px solid {BORDER_HI}; background: {SURFACE_ALT}; }}
QRadioButton::indicator:checked {{ border: 5px solid {ACCENT}; background: white;
                                   width: 6px; height: 6px; }}

QSlider::groove:horizontal {{ height: 4px; background: {SURFACE_HI}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::add-page:horizontal {{ background: {BORDER_HI}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px;
                              background: {SLIDER_HANDLE}; }}

QProgressBar {{ background: {SURFACE_HI}; border: none; border-radius: 2px; max-height: 4px;
                min-height: 4px; }}
QProgressBar::chunk {{ border-radius: 2px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT}, stop:1 {ACCENT_2}); }}

QTableWidget, QTableView {{ background: transparent; border: none; gridline-color: transparent;
    selection-background-color: transparent; selection-color: {TEXT}; }}
QTableWidget::item {{ padding: 4px 10px; border-bottom: 1px solid {BORDER}; }}
QTableWidget#editor::item {{ padding: 6px 10px; }}
QTableWidget#editor::item:selected {{ background: {SURFACE_HI}; }}
QTableWidget QLineEdit {{ border-radius: 4px; padding: 2px 6px; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: transparent; color: {MUTED}; border: none;
    border-bottom: 1px solid {BORDER}; padding: 8px 10px; font-size: 11px; font-weight: 700; }}
QTableCornerButton::section {{ background: transparent; border: none; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {SCROLL}; border-radius: 3px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {SCROLL_HOVER}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {SCROLL}; border-radius: 3px; min-width: 28px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

#banner {{ background: {INFO_BG}; border: 1px solid {INFO_BORDER}; border-radius: 10px; }}
#banner[kind="warn"] {{ background: {WARN_BG}; border-color: {WARN_BORDER}; }}
#banner[kind="success"] {{ background: {SUCCESS_BG}; border-color: {SUCCESS_BORDER}; }}
#banner[kind="error"] {{ background: {ERROR_BG}; border-color: {ERROR_BORDER}; }}

#pill {{ background: {SURFACE_HI}; border: 1px solid {BORDER_HI}; border-radius: 13px;
         padding: 5px 12px; font-weight: 600; }}
#pill[tone="accent"] {{ background: {ACCENT_SOFT}; border-color: {ACCENT_SOFT_BORDER};
                        color: {ACCENT_SOFT_TEXT}; }}

#actionBar {{ background: {SURFACE}; border-top: 1px solid {BORDER}; }}
#slideOver {{ background: {SURFACE}; border-left: 1px solid {BORDER_HI}; }}
#slideOver[rtl="true"] {{ border-left: none; border-right: 1px solid {BORDER_HI}; }}
#scrim {{ background: {SCRIM}; }}
#slideTitle {{ font-size: 15px; font-weight: 700; }}
#statusText {{ font-size: 12px; font-weight: 600; }}
#divider {{ background: {BORDER}; max-height: 1px; min-height: 1px; }}

{_tone_rules()}
"""


def _paint(app: QApplication) -> None:
    palette = QPalette()
    for role, value in (
        (QPalette.Window, BG), (QPalette.Base, SURFACE_ALT), (QPalette.AlternateBase, SURFACE),
        (QPalette.Text, TEXT), (QPalette.WindowText, TEXT), (QPalette.ButtonText, TEXT),
        (QPalette.Button, SURFACE_HI), (QPalette.Highlight, ACCENT),
        (QPalette.HighlightedText, "#FFFFFF"), (QPalette.ToolTipBase, SURFACE_HI),
        (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, FAINT),
        (QPalette.Link, ACCENT),
    ):
        palette.setColor(role, QColor(value))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(FAINT))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(FAINT))
    app.setPalette(palette)
    try:   # make the native title bar and dialogs match (Qt 6.8+)
        scheme = Qt.ColorScheme.Dark if is_dark() else Qt.ColorScheme.Light
        app.styleHints().setColorScheme(scheme)
    except (AttributeError, TypeError):
        pass
    app.setStyleSheet(stylesheet())


def apply(app: QApplication, new_mode: str = DARK) -> None:
    """Install the theme at start-up."""
    global mode
    mode = new_mode if new_mode in PALETTES else DARK
    _export()
    app.setStyle(QStyleFactory.create("Fusion"))
    _paint(app)


def set_mode(new_mode: str) -> None:
    """Switch theme while the app is running."""
    global mode
    if new_mode not in PALETTES or new_mode == mode:
        return
    mode = new_mode
    _export()
    app = QApplication.instance()
    if app is not None:
        _paint(app)
    notifier.changed.emit()
