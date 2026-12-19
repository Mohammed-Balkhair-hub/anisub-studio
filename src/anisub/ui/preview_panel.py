"""Slide-over panel: side-by-side original / translated lines with inline editing."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLineEdit, QPlainTextEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from anisub.core.pipeline import Episode, PreviewRow

from . import theme
from .i18n import i18n, tr, trb
from .widgets import WrapTextDelegate, icon_button, label, set_tone

MAX_WIDTH = 780


def format_time(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{millis // 10:02d}"


class _MultilineDelegate(WrapTextDelegate):
    """Edits a cell in a small text box so Enter can insert a subtitle line break."""

    def createEditor(self, parent, option, index):   # noqa: N802 (Qt naming)
        editor = QPlainTextEdit(parent)
        editor.setTabChangesFocus(True)
        editor.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        return editor

    def setEditorData(self, editor, index) -> None:   # noqa: N802
        editor.setPlainText(index.data(Qt.EditRole) or "")
        editor.selectAll()

    def setModelData(self, editor, model, index) -> None:   # noqa: N802
        model.setData(index, editor.toPlainText().strip(), Qt.EditRole)

    def updateEditorGeometry(self, editor, option, index) -> None:   # noqa: N802
        rect = option.rect
        rect.setHeight(max(rect.height(), 66))
        editor.setGeometry(rect)


class PreviewPanel(QWidget):
    """Covers its parent with a scrim and slides an editor in from the trailing edge."""

    save_requested = Signal(object, object, bool)   # episode, {unit_id: text | None}, re-embed?
    closed = Signal()

    COL_TIME, COL_ORIGINAL, COL_TRANSLATED = range(3)

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.episode: Episode | None = None
        self._rows: list[PreviewRow] = []
        self._initial: dict[int, str] = {}
        self._filling = False
        self._can_apply = False

        self.scrim = QWidget(self)
        self.scrim.setObjectName("scrim")
        self.scrim.setAttribute(Qt.WA_StyledBackground, True)
        self.scrim.installEventFilter(self)

        self.panel = QFrame(self)
        self.panel.setObjectName("slideOver")
        self.panel.setAttribute(Qt.WA_StyledBackground, True)

        self.title = label("", "slideTitle")
        self.subtitle = label("", "muted")
        self.close_button = icon_button("x")
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.count = label("", "faint")

        self.table = QTableWidget(0, 3)
        self.table.setObjectName("editor")
        self.table.verticalHeader().hide()
        self.table.setWordWrap(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                   | QAbstractItemView.AnyKeyPressed)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignLeading | Qt.AlignVCenter)
        header.setSectionResizeMode(self.COL_TIME, QHeaderView.Fixed)
        header.setSectionResizeMode(self.COL_ORIGINAL, QHeaderView.Stretch)
        header.setSectionResizeMode(self.COL_TRANSLATED, QHeaderView.Stretch)
        self.table.setColumnWidth(self.COL_TIME, 104)
        self.table.setItemDelegateForColumn(self.COL_ORIGINAL, WrapTextDelegate(self.table))
        self.table.setItemDelegateForColumn(self.COL_TRANSLATED, _MultilineDelegate(self.table))

        self.hint = label("", "faint", wrap=True)
        self.save = QPushButton()
        self.save_apply = QPushButton()
        self.save_apply.setObjectName("accent")
        for button in (self.save, self.save_apply, self.close_button):
            button.setCursor(Qt.PointingHandCursor)

        head = QHBoxLayout()
        head.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        head.addLayout(titles, 1)
        head.addWidget(self.close_button, 0, Qt.AlignTop)
        tools = QHBoxLayout()
        tools.setSpacing(10)
        tools.addWidget(self.search, 1)
        tools.addWidget(self.count)
        foot = QHBoxLayout()
        foot.setSpacing(10)
        foot.addWidget(self.hint, 1)
        foot.addWidget(self.save)
        foot.addWidget(self.save_apply)

        box = QVBoxLayout(self.panel)
        box.setContentsMargins(20, 18, 20, 16)
        box.setSpacing(12)
        box.addLayout(head)
        box.addLayout(tools)
        box.addWidget(self.table, 1)
        box.addLayout(foot)

        self._animation = QPropertyAnimation(self.panel, b"pos", self)
        self._animation.setDuration(220)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self._animation.finished.connect(self._after_animation)
        self._closing = False

        self.close_button.clicked.connect(self.close_panel)
        self.search.textChanged.connect(self._apply_filter)
        self.table.itemChanged.connect(self._on_item_changed)
        self.save.clicked.connect(lambda: self._emit_save(False))
        self.save_apply.clicked.connect(lambda: self._emit_save(True))
        parent.installEventFilter(self)
        i18n.changed.connect(self.retranslate)
        self.retranslate()
        self.hide()

    # ------------------------------------------------------------- geometry

    def _panel_width(self) -> int:
        return min(MAX_WIDTH, max(420, int(self.width() * 0.66)))

    def _open_pos(self) -> QPoint:
        return QPoint(0 if i18n.rtl else self.width() - self._panel_width(), 0)

    def _closed_pos(self) -> QPoint:
        return QPoint(-self._panel_width() if i18n.rtl else self.width(), 0)

    def _layout_children(self) -> None:
        self.setGeometry(self.parentWidget().rect())
        self.scrim.setGeometry(self.rect())
        self.panel.resize(self._panel_width(), self.height())
        if self._animation.state() != QPropertyAnimation.Running:
            self.panel.move(self._open_pos())
        self.panel.setProperty("rtl", "true" if i18n.rtl else "false")

    def eventFilter(self, watched, event) -> bool:   # noqa: N802 (Qt naming)
        if watched is self.parentWidget() and event.type() == QEvent.Resize and self.isVisible():
            self._layout_children()
        elif watched is self.scrim and event.type() == QEvent.MouseButtonPress:
            self.close_panel()
            return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event) -> None:   # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.close_panel()
        else:
            super().keyPressEvent(event)

    # ----------------------------------------------------------- open / close

    def open_for(self, episode: Episode) -> None:
        self.episode = episode
        self._rows, self._initial = [], {}
        self._filling = True
        self.table.setRowCount(0)
        self._filling = False
        self.search.clear()
        self.title.setText(episode.name)
        track = episode.track
        self.subtitle.setText(track.label() if track else "")
        set_tone(self.hint, "")
        self.hint.setText(tr("preview.loading"))
        self.count.setText("")
        self.save.setEnabled(False)
        self.save_apply.setVisible(False)

        self._closing = False
        self.show()
        self.raise_()
        self._layout_children()
        self._animation.stop()
        self._animation.setStartValue(self._closed_pos())
        self._animation.setEndValue(self._open_pos())
        self._animation.start()
        self.setFocus()

    def close_panel(self) -> None:
        if not self.isVisible() or self._closing:
            return
        self._closing = True
        self._animation.stop()
        self._animation.setStartValue(self.panel.pos())
        self._animation.setEndValue(self._closed_pos())
        self._animation.start()

    def _after_animation(self) -> None:
        if self._closing:
            self._closing = False
            self.hide()
            self.closed.emit()

    # ------------------------------------------------------------------ rows

    def set_rows(self, episode: Episode, rows: list[PreviewRow], can_apply: bool) -> None:
        if episode is not self.episode:
            return   # the user already opened another episode
        self._rows = rows
        self._initial = {row.unit_id: row.translated for row in rows}
        self._can_apply = can_apply
        self._filling = True
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            time_item = QTableWidgetItem(format_time(row.start))
            time_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            time_item.setForeground(Qt.gray)
            original = QTableWidgetItem(row.original)
            original.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            translated = QTableWidgetItem(row.translated)
            translated.setData(Qt.UserRole, row.unit_id)
            if row.edited:
                translated.setForeground(QColor(theme.EDITED))   # marks hand-edited lines
            self.table.setItem(index, self.COL_TIME, time_item)
            self.table.setItem(index, self.COL_ORIGINAL, original)
            self.table.setItem(index, self.COL_TRANSLATED, translated)
        self.table.resizeRowsToContents()
        self._filling = False

        translated_any = any(row.translated for row in rows)
        set_tone(self.hint, "")
        self.hint.setText(tr("preview.hint_edit") if translated_any else tr("preview.hint_pending"))
        self.count.setText(tr("preview.lines", n=len(rows)))
        self.save.setEnabled(False)
        self.save_apply.setVisible(can_apply)
        self.save_apply.setEnabled(False)

    def show_error(self, episode: Episode, message: str) -> None:
        if episode is self.episode:
            set_tone(self.hint, "danger")
            self.hint.setText(tr("preview.failed", error=message))

    def show_saved(self, count: int) -> None:
        set_tone(self.hint, "success")
        self.hint.setText(tr("preview.saved", n=count))

    def pending_edits(self) -> dict[int, str | None]:
        edits: dict[int, str | None] = {}
        for index in range(self.table.rowCount()):
            item = self.table.item(index, self.COL_TRANSLATED)
            if item is None:
                continue
            unit_id = item.data(Qt.UserRole)
            text = item.text().strip()
            if text != self._initial.get(unit_id, ""):
                edits[unit_id] = text or None   # clearing a line restores the model's version
        return edits

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != self.COL_TRANSLATED:
            return
        self.table.resizeRowToContents(item.row())
        dirty = bool(self.pending_edits())
        self.save.setEnabled(dirty)
        self.save_apply.setEnabled(dirty)

    def _emit_save(self, apply: bool) -> None:
        edits = self.pending_edits()
        if self.episode is None or not edits:
            self.hint.setText(tr("preview.no_changes"))
            return
        for unit_id, text in edits.items():
            self._initial[unit_id] = text or ""
        self.save.setEnabled(False)
        self.save_apply.setEnabled(False)
        self.save_requested.emit(self.episode, edits, apply)
        self.show_saved(len(edits))

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for index in range(self.table.rowCount()):
            original = self.table.item(index, self.COL_ORIGINAL)
            translated = self.table.item(index, self.COL_TRANSLATED)
            haystack = f"{original.text() if original else ''}\n{translated.text() if translated else ''}"
            self.table.setRowHidden(index, bool(needle) and needle not in haystack.lower())

    def retranslate(self) -> None:
        self.table.setHorizontalHeaderLabels(
            [tr("preview.time"), tr("preview.original"), tr("preview.translated")])
        self.search.setPlaceholderText(tr("preview.search"))
        self.save.setText(tr("preview.save"))
        self.save_apply.setText(trb("preview.save_apply"))
        self.close_button.setToolTip(tr("preview.close"))
        if self.isVisible():
            self._layout_children()
