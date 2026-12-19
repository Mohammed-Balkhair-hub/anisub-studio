"""Reusable building blocks: drop zone, drawers, banners, pills, the language toggle."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QFontMetrics, QIcon, QTextOption
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QToolButton, QVBoxLayout, QWidget,
)

from anisub.core.arabic_rtl import has_arabic

from . import icons, theme
from .i18n import i18n, tr


def restyle(widget: QWidget) -> None:
    """Re-evaluate the stylesheet after a dynamic property changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def label(text: str = "", name: str = "", wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("divider")
    line.setFixedHeight(1)
    return line


def set_tone(widget: QWidget, tone: str = "") -> None:
    """Colour a label by meaning ("success", "warn", "danger", "muted"…) instead of by hex
    value, so it stays right when the theme changes. An empty tone restores the default."""
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        restyle(widget)


def themed_icon(name: str, role: str = "text") -> "QIcon":
    return icons.icon(name, theme.color(role), theme.DISABLED_ICON)


class IconButton(QToolButton):
    """A small icon-only button whose glyph is re-tinted when the theme changes."""

    def __init__(self, icon_name: str, tooltip: str = "", role: str = "muted"):
        super().__init__()
        self._icon_name, self._role = icon_name, role
        self.setIconSize(icons.ICON_SIZE)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(tooltip)
        self._retint()
        theme.notifier.changed.connect(self._retint)

    def set_icon_name(self, icon_name: str) -> None:
        self._icon_name = icon_name
        self._retint()

    def _retint(self) -> None:
        self.setIcon(themed_icon(self._icon_name, self._role))


def icon_button(icon_name: str, tooltip: str = "", role: str = "muted") -> IconButton:
    return IconButton(icon_name, tooltip, role)


def bind_icon(button, icon_name: str, role: str = "text") -> None:
    """Give a (long-lived) text button an icon that follows the theme."""

    def apply() -> None:
        try:
            button.setIcon(themed_icon(icon_name, role))
        except RuntimeError:      # the button is gone
            pass

    apply()
    theme.notifier.changed.connect(apply)


class DirectionDelegate(QStyledItemDelegate):
    """Lay each cell out by its own script, so Latin file names and English lines keep their
    punctuation on the correct side inside the right-to-left Arabic interface."""

    def initStyleOption(self, option, index) -> None:   # noqa: N802 (Qt naming)
        super().initStyleOption(option, index)
        # The cell keeps the interface's layout (icon side, alignment); only the text run is
        # isolated with an embedding matching its script. 0x202A/0x202B open a left-to-right /
        # right-to-left embedding and 0x202C closes it.
        arabic = has_arabic(option.text)
        if arabic and option.direction == Qt.LeftToRight:
            option.text = chr(0x202B) + option.text + chr(0x202C)
        elif not arabic and option.direction == Qt.RightToLeft:
            option.text = chr(0x202A) + option.text + chr(0x202C)


class WrapTextDelegate(QStyledItemDelegate):
    """Paints wrapped, multi-line cell text itself.

    Qt's stock item painter mis-measures some bidirectional multi-line strings and replaces
    them with an ellipsis; drawing through QTextOption avoids that and lets every cell pick
    its direction and alignment from its content.
    """

    PAD_X, PAD_Y, MIN_HEIGHT = 10, 7, 36

    @staticmethod
    def _text_option(text: str) -> QTextOption:
        rtl = has_arabic(text)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        option.setTextDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)
        option.setAlignment((Qt.AlignRight if rtl else Qt.AlignLeft) | Qt.AlignAbsolute | Qt.AlignVCenter)
        return option

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        style = opt.widget.style() if opt.widget else None
        if style is not None:   # background, selection and focus come from the stylesheet
            style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        brush = index.data(Qt.ForegroundRole)
        color = brush.color() if brush is not None and hasattr(brush, "color") else QColor(theme.TEXT)
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(color)
        rect = QRectF(opt.rect.adjusted(self.PAD_X, self.PAD_Y, -self.PAD_X, -self.PAD_Y))
        painter.drawText(rect, text, self._text_option(text))
        painter.restore()

    def sizeHint(self, option, index) -> QSize:   # noqa: N802
        text = str(index.data(Qt.DisplayRole) or "")
        width = option.rect.width()
        view = option.widget
        if width <= 0 and view is not None and hasattr(view, "columnWidth"):
            width = view.columnWidth(index.column())
        inner = max(40, width - 2 * self.PAD_X)
        bounds = QFontMetrics(option.font).boundingRect(
            QRect(0, 0, inner, 100000), int(Qt.TextWordWrap | Qt.TextWrapAnywhere), text)
        return QSize(width, max(self.MIN_HEIGHT, bounds.height() + 2 * self.PAD_Y + 2))


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(18, 16, 18, 18)
        self.body.setSpacing(12)


class StepHeader(QWidget):
    """A numbered step title: ①  Drop a folder or episode."""

    def __init__(self, number: int, title_key: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._title_key = title_key
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        badge = label(str(number), "stepBadge")
        badge.setAlignment(Qt.AlignCenter)
        self.title = label("", "stepTitle")
        self.extra = QHBoxLayout()
        self.extra.setSpacing(8)
        row.addWidget(badge)
        row.addWidget(self.title)
        row.addStretch(1)
        row.addLayout(self.extra)
        self.retranslate()

    def retranslate(self) -> None:
        self.title.setText(tr(self._title_key))


class Pill(QLabel):
    def __init__(self, text: str = "", tone: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("pill")
        self.setProperty("tone", tone)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)


class LangToggle(QFrame):
    """The EN | عربي switch in the header."""

    changed = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("langToggle")
        self.setLayoutDirection(Qt.LeftToRight)   # EN always sits on the left
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self._group = QButtonGroup(self)
        self._buttons: dict[str, QPushButton] = {}
        for code, text in (("en", "EN"), ("ar", "عربي")):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _=False, c=code: self.changed.emit(c))
            self._group.addButton(button)
            self._buttons[code] = button
            row.addWidget(button)
        self.set_language(i18n.lang)

    def set_language(self, code: str) -> None:
        self._buttons.get(code, self._buttons["en"]).setChecked(True)


class Banner(QFrame):
    """A dismissible strip under the header (update available, FFmpeg missing…)."""

    action = Signal()
    dismissed = Signal()

    def __init__(self, kind: str = "info", closable: bool = True, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("banner")
        self.setProperty("kind", kind)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 9, 10, 9)
        row.setSpacing(10)
        self.icon = QLabel()
        self.set_kind(kind)
        theme.notifier.changed.connect(lambda: self.set_kind(self._kind))
        self.text = label("", wrap=True)
        self.text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.button = QPushButton()
        self.button.setObjectName("accent")
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.clicked.connect(self.action.emit)
        self.close_button = icon_button("x")
        self.close_button.clicked.connect(self._dismiss)
        self.close_button.setVisible(closable)
        row.addWidget(self.icon, 0, Qt.AlignVCenter)
        row.addWidget(self.text, 1)
        row.addWidget(self.button, 0, Qt.AlignVCenter)
        row.addWidget(self.close_button, 0, Qt.AlignVCenter)
        self.hide()

    def set_kind(self, kind: str) -> None:
        """info / warn / success / error: sets the background (via QSS) and the icon."""
        self._kind = kind
        if self.property("kind") != kind:
            self.setProperty("kind", kind)
            restyle(self)
        role = {"warn": "warn", "success": "success", "error": "danger"}.get(kind, "accent")
        glyph = "alert" if kind in ("warn", "error") else "check" if kind == "success" else "info"
        self.icon.setPixmap(icons.pixmap(glyph, theme.color(role), 18))

    def show_message(self, text: str, button_text: str = "") -> None:
        self.text.setText(text)
        self.button.setText(button_text)
        self.button.setVisible(bool(button_text))
        self.show()

    def _dismiss(self) -> None:
        self.hide()
        self.dismissed.emit()


class Drawer(QFrame):
    """A collapsible card: closed by default so the main screen stays calm."""

    toggled = Signal(bool)

    def __init__(self, title_key: str, hint_key: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        self._title_key, self._hint_key = title_key, hint_key
        self._expanded = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.header = QPushButton()
        self.header.setObjectName("drawerHeader")
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.clicked.connect(lambda: self.set_expanded(not self._expanded))
        head = QHBoxLayout(self.header)
        head.setContentsMargins(14, 0, 14, 0)
        head.setSpacing(10)
        self._chevron = QLabel()
        self._title = label("", "stepTitle")
        self._hint = label("", "faint")
        head.addWidget(self._chevron)
        head.addWidget(self._title)
        head.addStretch(1)
        head.addWidget(self._hint)
        self.header.setMinimumHeight(48)
        outer.addWidget(self.header)

        self.content = QWidget()
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(18, 4, 18, 18)
        self.body.setSpacing(12)
        self.content.hide()
        outer.addWidget(self.content)
        i18n.changed.connect(self.retranslate)
        theme.notifier.changed.connect(self._update_chevron)
        self.retranslate()

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        if expanded == self._expanded:
            return
        self._expanded = expanded
        self.content.setVisible(expanded)
        self._update_chevron()
        self.toggled.emit(expanded)

    def set_hint(self, text: str) -> None:
        self._hint_key = ""
        self._hint.setText(text)

    def _update_chevron(self) -> None:
        closed = "chevron-left" if i18n.rtl else "chevron-right"
        self._chevron.setPixmap(icons.pixmap("chevron-down" if self._expanded else closed, theme.MUTED, 16))

    def retranslate(self) -> None:
        self._title.setText(tr(self._title_key))
        if self._hint_key:
            self._hint.setText(tr(self._hint_key))
        self._update_chevron()


class DropZone(QFrame):
    """Step 1: drop a folder or episode, or use the Browse buttons."""

    paths_dropped = Signal(list)
    browse_files = Signal()
    browse_folder = Signal()
    subfolders_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self._compact = False

        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignCenter)
        self.title = label("", "dropTitle")
        self.subtitle = label("", "muted")
        self.files_button = QPushButton()
        bind_icon(self.files_button, "file")
        self.folder_button = QPushButton()
        bind_icon(self.folder_button, "folder")
        for button in (self.files_button, self.folder_button):
            button.setCursor(Qt.PointingHandCursor)
        self.files_button.clicked.connect(self.browse_files.emit)
        self.folder_button.clicked.connect(self.browse_folder.emit)
        self.subfolders = QCheckBox()
        self.subfolders.setCursor(Qt.PointingHandCursor)
        self.subfolders.toggled.connect(self.subfolders_toggled.emit)

        self._buttons = QHBoxLayout()
        self._buttons.setSpacing(10)
        self._buttons.addWidget(self.files_button)
        self._buttons.addWidget(self.folder_button)
        self._buttons.addSpacing(6)
        self._buttons.addWidget(self.subfolders)

        self._texts = QVBoxLayout()
        self._texts.setSpacing(3)
        self._texts.addWidget(self.title)
        self._texts.addWidget(self.subtitle)

        self._layout = QVBoxLayout(self)
        self._apply_layout()
        theme.notifier.changed.connect(self._paint_icon)
        i18n.changed.connect(self.retranslate)
        self.retranslate()

    # The zone is tall and centred while the queue is empty, then shrinks to one row.
    def set_compact(self, compact: bool) -> None:
        if compact != self._compact:
            self._compact = compact
            self._apply_layout()
            self.retranslate()

    def _apply_layout(self) -> None:
        # Detach everything first (taking an item also un-parents nested layouts), so the
        # shared text and button groups can be placed into the new arrangement.
        previous = getattr(self, "_row", None)
        if previous is not None:
            while previous.count():
                previous.takeAt(0)
        while self._layout.count():
            self._layout.takeAt(0)
        if self._compact:
            self._layout.setContentsMargins(16, 10, 16, 10)
            self._paint_icon()
            self.title.setAlignment(Qt.AlignLeading | Qt.AlignVCenter)
            self.subtitle.hide()
            row = QHBoxLayout()
            row.setSpacing(12)
            row.addWidget(self.icon)
            row.addLayout(self._texts)
            row.addStretch(1)
            row.addLayout(self._buttons)
            self._row = row
            self._layout.addLayout(row)
            self.setMinimumHeight(0)
        else:
            self._layout.setContentsMargins(24, 30, 24, 28)
            self._layout.setSpacing(8)
            self._paint_icon()
            self.title.setAlignment(Qt.AlignCenter)
            self.subtitle.setAlignment(Qt.AlignCenter)
            self.subtitle.show()
            self._layout.addWidget(self.icon)
            self._layout.addLayout(self._texts)
            self._layout.addSpacing(10)
            centred = QHBoxLayout()
            centred.addStretch(1)
            centred.addLayout(self._buttons)
            centred.addStretch(1)
            self._row = centred
            self._layout.addLayout(centred)
            self.setMinimumHeight(210)

    def _paint_icon(self) -> None:
        if self._compact:
            self.icon.setPixmap(icons.pixmap("upload", theme.MUTED, 20))
        else:
            self.icon.setPixmap(icons.pixmap("upload", theme.ACCENT, 34, stroke=1.7))

    def retranslate(self) -> None:
        self.title.setText(tr("drop.more") if self._compact else tr("drop.title"))
        self.subtitle.setText(tr("drop.subtitle"))
        self.files_button.setText(tr("drop.browse_files"))
        self.folder_button.setText(tr("drop.browse_folder"))
        self.subfolders.setText(tr("drop.subfolders"))

    # ------------------------------------------------------------- drag and drop

    def _set_active(self, active: bool) -> None:
        self.setProperty("active", "true" if active else "false")
        restyle(self)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:   # noqa: N802 (Qt naming)
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._set_active(True)

    def dragLeaveEvent(self, event) -> None:   # noqa: N802
        self._set_active(False)

    def dropEvent(self, event: QDropEvent) -> None:   # noqa: N802
        self._set_active(False)
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.paths_dropped.emit([str(Path(p)) for p in paths])
