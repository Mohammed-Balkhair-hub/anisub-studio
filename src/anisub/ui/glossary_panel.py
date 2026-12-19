"""Series glossary editor with the "Scan Ep 1 for Names & Terms" generator."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLineEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from anisub.core import glossary as glossary_mod
from anisub.core.glossary import Glossary

from .i18n import i18n, tr, trb
from .widgets import DirectionDelegate, bind_icon, icon_button, label, set_tone


class GlossaryPanel(QWidget):
    changed = Signal()            # the glossary content changed (affects cache key and prompt)
    scan_requested = Signal()

    def __init__(self, target_lang: str, title: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self._target_lang = target_lang
        self._loading = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._persist)

        self.section = label("", "sectionTitle")
        self.title = QLineEdit(title)
        self.scan = QPushButton()
        bind_icon(self.scan, "sparkles")
        self.scan.setCursor(Qt.PointingHandCursor)
        self.table = QTableWidget(0, 2)
        self.table.setObjectName("editor")
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeading | Qt.AlignVCenter)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setMinimumHeight(170)
        self.table.setItemDelegate(DirectionDelegate(self.table))
        self.add = icon_button("plus")
        self.remove = icon_button("minus")
        self.status = label("", "faint", wrap=True)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.title, 1)
        top.addWidget(self.scan)
        bottom = QHBoxLayout()
        bottom.setSpacing(4)
        bottom.addWidget(self.add)
        bottom.addWidget(self.remove)
        bottom.addSpacing(6)
        bottom.addWidget(self.status, 1)

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        box.addWidget(self.section)
        box.addLayout(top)
        box.addWidget(self.table, 1)
        box.addLayout(bottom)

        self.scan.clicked.connect(self.scan_requested.emit)
        self.add.clicked.connect(lambda: self._add_row("", "", edit=True))
        self.remove.clicked.connect(self._remove_row)
        self.table.itemChanged.connect(self._on_edited)
        self.title.editingFinished.connect(self._on_title)
        i18n.changed.connect(self.retranslate)
        self._load_saved()
        self.retranslate()

    # ------------------------------------------------------------------ data

    def glossary(self) -> Glossary:
        entries = []
        for row in range(self.table.rowCount()):
            original = self.table.item(row, 0)
            target = self.table.item(row, 1)
            entries.append((original.text() if original else "", target.text() if target else ""))
        return Glossary(self.title.text().strip(), entries)

    def set_target_lang(self, target_lang: str) -> None:
        if target_lang != self._target_lang:
            self._persist()
            self._target_lang = target_lang
            self._load_saved()
            self.changed.emit()

    def merge(self, entries: list[tuple[str, str]]) -> int:
        current = self.glossary()
        added = current.merge(entries)
        if added:
            self._fill(current.entries)
            self._touch()
        return added

    def set_scanning(self, scanning: bool) -> None:
        self.scan.setEnabled(not scanning)
        self.scan.setText(trb("glossary.scanning") if scanning else trb("glossary.scan"))

    def set_status(self, text: str, tone: str = "faint") -> None:
        set_tone(self.status, tone)
        self.status.setText(text)

    # -------------------------------------------------------------- internals

    def _fill(self, entries: list[tuple[str, str]]) -> None:
        self._loading = True
        self.table.setRowCount(0)
        for original, target in entries:
            self._add_row(original, target)
        self._loading = False
        self._update_status()

    def _add_row(self, original: str, target: str, edit: bool = False) -> None:
        row = self.table.rowCount()
        was_loading, self._loading = self._loading, True
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(original))
        self.table.setItem(row, 1, QTableWidgetItem(target))
        self._loading = was_loading
        if edit:
            self.table.setCurrentCell(row, 0)
            self.table.editItem(self.table.item(row, 0))

    def _remove_row(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            row = self.table.rowCount() - 1
        if row >= 0:
            self.table.removeRow(row)
            self._touch()

    def _on_edited(self, _item) -> None:
        if not self._loading:
            self._touch()

    def _on_title(self) -> None:
        # A known title brings its saved glossary back; a new title keeps the current rows.
        saved = glossary_mod.load(self.title.text().strip(), self._target_lang)
        if saved is not None and saved.entries and not self.glossary().cleaned():
            self._fill(saved.entries)
        self._touch()

    def _touch(self) -> None:
        self._update_status()
        self._save_timer.start()
        self.changed.emit()

    def _persist(self) -> None:
        try:
            glossary_mod.save(self.glossary(), self._target_lang)
        except OSError:
            pass

    def _load_saved(self) -> None:
        saved = glossary_mod.load(self.title.text().strip(), self._target_lang)
        self._fill(saved.entries if saved else [])

    def _update_status(self) -> None:
        count = len(self.glossary().cleaned())
        self.set_status(tr("glossary.count", n=count) if count else tr("glossary.empty"))

    def retranslate(self) -> None:
        self.section.setText(tr("glossary.section"))
        self.title.setPlaceholderText(tr("glossary.title_placeholder"))
        self.scan.setText(trb("glossary.scan"))
        self.add.setToolTip(tr("glossary.add"))
        self.remove.setToolTip(tr("glossary.remove"))
        self.table.setHorizontalHeaderLabels([tr("glossary.original"), tr("glossary.target")])
        self._update_status()
