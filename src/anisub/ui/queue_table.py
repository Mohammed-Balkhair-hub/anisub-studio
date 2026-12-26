"""The episode queue: name, detected track (overridable), live status and row actions."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QTextOption
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QProgressBar, QStyle,
    QStyleOptionComboBox, QStylePainter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from anisub.core import languages, pipeline
from anisub.core.pipeline import Episode, Stage

from . import theme
from .i18n import i18n, tr
from .widgets import DirectionDelegate, icon_button, label, set_tone, themed_icon

ROW_HEIGHT = 54
HEADER_HEIGHT = 34
MAX_VISIBLE_ROWS = 6

_STAGE_TONES = {
    Stage.DONE: "success",
    Stage.TRANSLATED: "soft",          # softer green: finished before, not in this session
    Stage.ERROR: "danger",
    Stage.NO_SUBS: "warn",
    Stage.CANCELLED: "warn",
    Stage.PENDING: "muted",
    Stage.QUEUED: "muted",
    Stage.ANALYZING: "muted",
}


def status_text(ep: Episode, sidecar: bool = False) -> str:
    if ep.stage == Stage.TRANSLATING:
        return tr("status.translating", pct=int(ep.progress * 100))
    if ep.stage == Stage.OCR:
        return tr("status.ocr", pct=int(ep.progress * 100))
    if ep.stage == Stage.MUXING and sidecar:
        return tr("status.saving")
    if ep.stage == Stage.NO_SUBS and ep.no_subs_reason == "image":
        return tr("status.image_subs")
    if ep.stage == Stage.TRANSLATED and ep.existing and ep.existing.date:
        return tr("status.translated_on", date=ep.existing.date)
    if ep.stage == Stage.PENDING and pipeline.needs_repair(ep):
        return tr("status.needs_repair")
    return tr(f"status.{ep.stage}")


def status_tooltip(ep: Episode) -> str:
    """Explains a status that stops an episode from being translated."""
    if ep.stage == Stage.NO_SUBS:
        return tr("tip.image_subs") if ep.no_subs_reason == "image" else tr("tip.no_subs")
    if ep.stage == Stage.PENDING and pipeline.needs_repair(ep):
        return tr("tip.needs_repair")
    if ep.stage == Stage.TRANSLATED and ep.existing:
        found = ep.existing
        language = languages.get(found.target_lang).label
        where = tr(f"tip.where_{found.where}")
        details = tr("tip.translated_details", date=found.when.replace("T", " "),
                     model=found.model or "?") if found.when else ""
        return " ".join(part for part in (tr("tip.translated", lang=language, where=where),
                                          details, tr("tip.translated_actions")) if part)
    return ep.error if ep.stage == Stage.ERROR else ""


class TrackCombo(QComboBox):
    """Track picker that always shows its label left-to-right, shortened with "…".

    Qt lays the label out in the interface direction, which in the Arabic interface
    reorders "#2 English · 277 lines · Title" and clips its beginning.
    """

    def paintEvent(self, event) -> None:   # noqa: N802 (Qt naming)
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        text, option.currentText = option.currentText, ""
        painter.drawComplexControl(QStyle.CC_ComboBox, option)
        rect = self.style().subControlRect(
            QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, self).adjusted(2, 0, -2, 0)
        painter.setPen(QColor(theme.TEXT if self.isEnabled() else theme.FAINT))
        shown = painter.fontMetrics().elidedText(text, Qt.ElideRight, rect.width())
        layout = QTextOption(Qt.AlignLeft | Qt.AlignAbsolute | Qt.AlignVCenter)
        layout.setTextDirection(Qt.LeftToRight)
        layout.setWrapMode(QTextOption.NoWrap)
        painter.drawText(QRectF(rect), shown, layout)


class _StatusCell(QWidget):
    def __init__(self) -> None:
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 0, 10, 0)
        box.setSpacing(5)
        box.addStretch(1)
        self.text = label("", "statusText")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        box.addWidget(self.text)
        box.addWidget(self.bar)
        box.addStretch(1)

    def update_from(self, ep: Episode, sidecar: bool) -> None:
        self.text.setText(status_text(ep, sidecar))
        set_tone(self.text, _STAGE_TONES.get(ep.stage, "accent"))
        self.setToolTip(status_tooltip(ep))
        running = ep.stage in (Stage.EXTRACTING, Stage.TRANSLATING, Stage.MUXING,
                               Stage.ANALYZING, Stage.OCR)
        self.bar.setVisible(running)
        if ep.stage in (Stage.TRANSLATING, Stage.OCR):
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(ep.progress * 1000))
        else:
            self.bar.setRange(0, 0)   # indeterminate while extracting / muxing / analyzing


class _ActionsCell(QWidget):
    def __init__(self) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 0, 10, 0)
        row.setSpacing(2)
        self.preview = icon_button("edit")
        self.again = icon_button("refresh")
        self.remove_ai = icon_button("subtitle-off")
        self.remove = icon_button("x")
        row.addStretch(1)
        for button in (self.preview, self.again, self.remove_ai, self.remove):
            row.addWidget(button)

    def retranslate(self) -> None:
        self.preview.setToolTip(tr("action.preview"))
        self.again.setToolTip(tr("action.retranslate"))
        self.remove_ai.setToolTip(tr("action.remove_ai"))
        self.remove.setToolTip(tr("action.remove"))


class QueueTable(QTableWidget):
    track_changed = Signal(object, int)      # episode, stream index
    preview_requested = Signal(object)
    retranslate_requested = Signal(object)
    remove_ai_requested = Signal(object)
    remove_requested = Signal(object)

    COL_NAME, COL_TRACK, COL_STATUS, COL_ACTIONS = range(4)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(0, 4, parent)
        self._episodes: list[Episode] = []
        self.sidecar_mode = False
        self.setShowGrid(False)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setFocusPolicy(Qt.NoFocus)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        header = self.horizontalHeader()
        header.setFixedHeight(HEADER_HEIGHT)
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        header.setDefaultAlignment(Qt.AlignLeading | Qt.AlignVCenter)
        header.setSectionResizeMode(self.COL_NAME, QHeaderView.Stretch)
        header.setSectionResizeMode(self.COL_TRACK, QHeaderView.Stretch)
        header.setSectionResizeMode(self.COL_STATUS, QHeaderView.Fixed)
        header.setSectionResizeMode(self.COL_ACTIONS, QHeaderView.Fixed)
        self.setColumnWidth(self.COL_STATUS, 200)
        self.setColumnWidth(self.COL_ACTIONS, 152)
        self.setItemDelegateForColumn(self.COL_NAME, DirectionDelegate(self))
        self.cellClicked.connect(self._on_cell_clicked)
        i18n.changed.connect(self.retranslate)
        theme.notifier.changed.connect(self._retheme)
        self.retranslate()
        self._fit_height()

    def _retheme(self) -> None:
        for row in range(self.rowCount()):
            item = self.item(row, self.COL_NAME)
            if item is not None:
                item.setIcon(themed_icon("file", "muted"))
        self.viewport().update()

    # ------------------------------------------------------------------ rows

    def episodes(self) -> list[Episode]:
        return list(self._episodes)

    def _row(self, ep: Episode) -> int:
        try:
            return self._episodes.index(ep)
        except ValueError:
            return -1

    def add_episode(self, ep: Episode) -> None:
        row = self.rowCount()
        self._episodes.append(ep)
        self.insertRow(row)

        name = QTableWidgetItem(themed_icon("file", "muted"), ep.name)
        name.setToolTip(str(ep.path))
        self.setItem(row, self.COL_NAME, name)

        holder = QWidget()
        box = QHBoxLayout(holder)
        box.setContentsMargins(6, 0, 6, 0)
        combo = TrackCombo()
        combo.setCursor(Qt.PointingHandCursor)
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(12)
        combo.setLayoutDirection(Qt.LeftToRight)   # track names are Latin text
        combo.view().setLayoutDirection(Qt.LeftToRight)
        combo.view().setItemDelegate(DirectionDelegate(combo))
        combo.activated.connect(lambda _i, e=ep, c=combo: self._on_track_picked(e, c))
        box.addWidget(combo)
        self.setCellWidget(row, self.COL_TRACK, holder)

        self.setCellWidget(row, self.COL_STATUS, _StatusCell())
        actions = _ActionsCell()
        actions.preview.clicked.connect(lambda _=False, e=ep: self.preview_requested.emit(e))
        actions.again.clicked.connect(lambda _=False, e=ep: self.retranslate_requested.emit(e))
        actions.remove_ai.clicked.connect(lambda _=False, e=ep: self.remove_ai_requested.emit(e))
        actions.remove.clicked.connect(lambda _=False, e=ep: self.remove_requested.emit(e))
        actions.retranslate()
        self.setCellWidget(row, self.COL_ACTIONS, actions)
        self.update_episode(ep)
        self._fit_height()

    def remove_episode(self, ep: Episode) -> None:
        row = self._row(ep)
        if row >= 0:
            self.removeRow(row)
            self._episodes.pop(row)
            self._fit_height()

    def clear_episodes(self) -> None:
        self.setRowCount(0)
        self._episodes.clear()
        self._fit_height()

    def _combo(self, row: int) -> QComboBox:
        return self.cellWidget(row, self.COL_TRACK).findChild(QComboBox)

    def update_episode(self, ep: Episode) -> None:
        row = self._row(ep)
        if row < 0:
            return
        combo = self._combo(row)
        tracks = ep.info.tracks if ep.info else []
        labels = [track.label() for track in tracks]
        if [combo.itemText(i) for i in range(combo.count())] != labels:
            combo.blockSignals(True)
            combo.clear()
            for track, text in zip(tracks, labels):
                combo.addItem(text, track.index)
                if not track.usable:
                    item = combo.model().item(combo.count() - 1)
                    item.setEnabled(False)
            combo.blockSignals(False)
        if not tracks:
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(tr("status.analyzing") if ep.stage == Stage.ANALYZING else tr("table.no_track"))
            combo.blockSignals(False)
        elif ep.track_index is not None:
            index = combo.findData(ep.track_index)
            if index >= 0 and index != combo.currentIndex():
                combo.blockSignals(True)
                combo.setCurrentIndex(index)
                combo.blockSignals(False)
        combo.setToolTip(combo.currentText())
        combo.setEnabled(bool(tracks) and ep.track_index is not None and not ep.busy)

        self.cellWidget(row, self.COL_STATUS).update_from(ep, self.sidecar_mode)
        actions: _ActionsCell = self.cellWidget(row, self.COL_ACTIONS)
        ready = ep.info is not None and ep.track_index is not None
        actions.preview.setEnabled(ready and ep.stage not in (Stage.ANALYZING, Stage.OCR))
        actions.again.setEnabled(ep.stage in (Stage.TRANSLATED, Stage.DONE))
        actions.remove_ai.setEnabled(ep.has_ai and not ep.busy)
        actions.remove.setEnabled(not ep.busy or ep.stage in (Stage.ANALYZING, Stage.OCR))

    def refresh_all(self) -> None:
        for ep in self._episodes:
            self.update_episode(ep)

    # ---------------------------------------------------------------- events

    def _on_track_picked(self, ep: Episode, combo: QComboBox) -> None:
        data = combo.currentData()
        if data is not None and data != ep.track_index:
            self.track_changed.emit(ep, int(data))

    def _on_cell_clicked(self, row: int, column: int) -> None:
        if column == self.COL_NAME and 0 <= row < len(self._episodes):
            ep = self._episodes[row]
            if ep.info is not None and ep.track_index is not None:
                self.preview_requested.emit(ep)

    def _fit_height(self) -> None:
        rows = min(self.rowCount(), MAX_VISIBLE_ROWS)
        self.setFixedHeight(HEADER_HEIGHT + rows * ROW_HEIGHT + 4)

    def retranslate(self) -> None:
        self.setHorizontalHeaderLabels(
            [tr("table.episode"), tr("table.track"), tr("table.status"), ""])
        for row in range(self.rowCount()):
            self.cellWidget(row, self.COL_ACTIONS).retranslate()
        self.refresh_all()
