"""The gear dialog: API keys & model, plus the rarely-needed advanced options."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFontDatabase
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLineEdit, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)

import anisub
from anisub import config
from anisub.core import arabic_rtl, binaries, llm, ocr, paths, translator

from .i18n import i18n, tr
from .key_field import KeyField
from .widgets import divider, label, set_tone

_EXTRA_ARABIC_FONTS = ("Noto Naskh Arabic", "Noto Kufi Arabic", "Geeza Pro", "SF Arabic",
                       "Tahoma", "Dubai", "Cairo", "Tajawal", "Amiri", "Sakkal Majalla")


def resolve_arabic_font(setting: str) -> str:
    """Turn the "auto" setting into the first installed font of the fallback chain."""
    if setting and setting != "auto":
        return setting
    installed = set(QFontDatabase.families())
    for name in arabic_rtl.FONT_FALLBACKS:
        if name in installed:
            return name
    return arabic_rtl.DEFAULT_FONT


class SettingsDialog(QDialog):
    ffmpeg_setup_requested = Signal()

    def __init__(self, settings: config.Settings, parent: QWidget | None = None):
        super().__init__(parent)
        self.settings = settings
        self.setModal(True)
        self.setMinimumWidth(560)
        self.setLayoutDirection(Qt.RightToLeft if i18n.rtl else Qt.LeftToRight)

        # One key per company, plus OpenRouter as the key that can reach all of them.
        self.keys_title = label("", "sectionTitle")
        self.keys_hint = label("", "faint", wrap=True)
        self.keys_warning = label("", wrap=True)          # "this key is in the wrong field"
        set_tone(self.keys_warning, "warn")
        self.keys_warning.hide()
        self.key_labels: dict[str, object] = {}
        self.key_fields: dict[str, KeyField] = {}
        for provider in (llm.OPENROUTER, llm.OPENAI, llm.ANTHROPIC, llm.GEMINI, llm.CUSTOM):
            self.key_labels[provider] = label("", "fieldLabel")
            self.key_fields[provider] = KeyField(provider, settings, optional=provider == llm.CUSTOM)
            self.key_fields[provider].checked.connect(self._show_key_problems)
        self.url_label = label("", "fieldLabel")
        self.url = QLineEdit(settings.get("custom_base_url"))
        self.url.setLayoutDirection(Qt.LeftToRight)
        self.url.setPlaceholderText(llm.DEFAULT_BASE_URLS[llm.CUSTOM])
        self.url.editingFinished.connect(
            lambda: settings.set("custom_base_url", self.url.text().strip()))

        self.advanced = label("", "sectionTitle")
        self.batch_label = label("", "fieldLabel")
        self.batch = QSpinBox()
        self.batch.setRange(translator.MIN_BATCH_SIZE, translator.MAX_BATCH_SIZE)
        self.batch.setSingleStep(10)
        self.batch.setValue(settings.get("batch_size"))
        self.context_label = label("", "fieldLabel")
        self.context = QSpinBox()
        self.context.setRange(5, 10)
        self.context.setValue(min(10, max(5, settings.get("context_lines"))))
        self.font_label = label("", "fieldLabel")
        self.font = QComboBox()
        self.storage_label = label("", "fieldLabel")
        self.storage = QComboBox()
        self.make_default = QCheckBox()
        self.make_default.setChecked(settings.get("make_default"))
        self.updates = QCheckBox()
        self.updates.setChecked(settings.get("check_updates"))
        self.ffmpeg_label = label("", "fieldLabel")
        self.ffmpeg_status = label("", "muted", wrap=True)
        self.ffmpeg_button = QPushButton()
        self.ocr_label = label("", "fieldLabel")
        self.ocr_status = label("", "muted", wrap=True)
        self.version = label("", "faint")
        self.data_button = QPushButton()
        self.data_button.setObjectName("ghost")
        self.close_button = QPushButton()
        self.close_button.setObjectName("accent")
        self.close_button.setDefault(True)
        for button in (self.ffmpeg_button, self.data_button, self.close_button):
            button.setCursor(Qt.PointingHandCursor)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        grid.addWidget(self.advanced, 0, 0, 1, 3)
        grid.addWidget(self.batch_label, 1, 0)
        grid.addWidget(self.batch, 1, 1, 1, 2)
        grid.addWidget(self.context_label, 2, 0)
        grid.addWidget(self.context, 2, 1, 1, 2)
        grid.addWidget(self.font_label, 3, 0)
        grid.addWidget(self.font, 3, 1, 1, 2)
        grid.addWidget(self.storage_label, 4, 0)
        grid.addWidget(self.storage, 4, 1, 1, 2)
        grid.addWidget(self.ffmpeg_label, 5, 0)
        grid.addWidget(self.ffmpeg_status, 5, 1)
        grid.addWidget(self.ffmpeg_button, 5, 2)
        grid.addWidget(self.ocr_label, 6, 0)
        grid.addWidget(self.ocr_status, 6, 1, 1, 2)
        grid.addWidget(self.make_default, 7, 1, 1, 2)
        grid.addWidget(self.updates, 8, 1, 1, 2)

        foot = QHBoxLayout()
        foot.addWidget(self.version)
        foot.addWidget(self.data_button)
        foot.addStretch(1)
        foot.addWidget(self.close_button)

        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 20)
        box.setSpacing(16)
        keys = QGridLayout()
        keys.setHorizontalSpacing(12)
        keys.setVerticalSpacing(8)
        keys.setColumnStretch(1, 1)
        keys.addWidget(self.keys_title, 0, 0, 1, 2)
        keys.addWidget(self.keys_hint, 1, 0, 1, 2)
        keys.addWidget(self.keys_warning, 2, 0, 1, 2)
        row = 3
        for provider in (llm.OPENROUTER, llm.OPENAI, llm.ANTHROPIC, llm.GEMINI):
            keys.addWidget(self.key_labels[provider], row, 0)
            keys.addWidget(self.key_fields[provider], row, 1)
            row += 1
        keys.addWidget(self.url_label, row, 0)
        keys.addWidget(self.url, row, 1)
        keys.addWidget(self.key_labels[llm.CUSTOM], row + 1, 0)
        keys.addWidget(self.key_fields[llm.CUSTOM], row + 1, 1)
        box.addLayout(keys)
        box.addWidget(divider())
        box.addLayout(grid)
        box.addWidget(divider())
        box.addLayout(foot)

        self.batch.valueChanged.connect(lambda v: settings.set("batch_size", int(v)))
        self.context.valueChanged.connect(lambda v: settings.set("context_lines", int(v)))
        self.make_default.toggled.connect(lambda v: settings.set("make_default", bool(v)))
        self.updates.toggled.connect(lambda v: settings.set("check_updates", bool(v)))
        self.font.activated.connect(self._on_font)
        self.storage.activated.connect(self._on_storage)
        self.ffmpeg_button.clicked.connect(self.ffmpeg_setup_requested.emit)
        self.data_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.config_dir()))))
        self.close_button.clicked.connect(self.accept)
        self.close_button.setFocus()       # not a key field: opening Settings reads no key
        self.retranslate()

    def _show_key_problems(self) -> None:
        lines = [f"{llm.PROVIDER_LABELS[provider]}: {field.problem}"
                 for provider, field in self.key_fields.items() if field.problem]
        self.keys_warning.setText("\n".join(lines))
        self.keys_warning.setVisible(bool(lines))
        # A wrapped label under-reports its height to the layout; reserve what it really needs
        # so the fields below are not squeezed, then let the window grow to fit.
        width = max(200, self.width() - 48)
        self.keys_warning.setMinimumHeight(self.keys_warning.heightForWidth(width) if lines else 0)
        QTimer.singleShot(0, self.adjustSize)

    def _fill_fonts(self) -> None:
        installed = set(QFontDatabase.families())
        current = self.settings.get("arabic_font")
        self.font.clear()
        self.font.addItem(tr("settings.font_auto", font=resolve_arabic_font("auto")), "auto")
        names = [n for n in (*arabic_rtl.FONT_FALLBACKS, *_EXTRA_ARABIC_FONTS) if n in installed]
        if current != "auto" and current not in names:
            names.append(current)
        for name in names:
            self.font.addItem(name, name)
        self.font.setCurrentIndex(max(0, self.font.findData(current)))

    def _on_font(self) -> None:
        self.settings.set("arabic_font", self.font.currentData())

    def _on_storage(self) -> None:
        new = self.storage.currentData()
        old = self.settings.get("key_storage")
        if new == old:
            return
        # Move the keys that are already saved to the newly chosen place.
        keys = {p: config.get_api_key(p, self.settings)
                for p in ("openrouter", "openai", "anthropic", "gemini", "custom")
                if config.has_saved_key(p, self.settings)}
        for provider, key in keys.items():
            if key:
                config.set_api_key(provider, "", self.settings)
        self.settings.set("key_storage", new)
        for provider, key in keys.items():
            if key:
                config.set_api_key(provider, key, self.settings)

    def refresh_ffmpeg(self) -> None:
        version = binaries.version("ffmpeg")
        if version:
            self.ffmpeg_status.setText(version.split(" Copyright")[0])
            self.ffmpeg_status.setToolTip(str(binaries.find_tool("ffmpeg")))
            self.ffmpeg_button.setText(tr("settings.ffmpeg_redownload"))
        else:
            self.ffmpeg_status.setText(tr("settings.ffmpeg_missing"))
            self.ffmpeg_button.setText(tr("settings.ffmpeg_download"))

    def retranslate(self) -> None:
        self.setWindowTitle(tr("settings.title"))
        self.keys_title.setText(tr("settings.keys"))
        self.keys_hint.setText(tr("settings.keys_hint"))
        for provider, widget in self.key_labels.items():
            widget.setText(tr("settings.custom_key") if provider == llm.CUSTOM
                           else llm.PROVIDER_LABELS[provider])
        self.url_label.setText(tr("settings.custom_url"))
        self.advanced.setText(tr("settings.advanced"))
        self.batch_label.setText(tr("settings.batch"))
        self.context_label.setText(tr("settings.context"))
        self.font_label.setText(tr("settings.font"))
        self.storage_label.setText(tr("settings.storage"))
        self.make_default.setText(tr("settings.make_default"))
        self.updates.setText(tr("settings.updates"))
        self.ffmpeg_label.setText(tr("settings.ffmpeg"))
        self.ocr_label.setText(tr("settings.ocr"))
        try:
            engine = ocr.get_engine().name
        except ocr.OcrUnavailable:
            engine = "none"
        self.ocr_status.setText(tr({"vision": "settings.ocr_vision", "rapidocr": "settings.ocr_rapid"}
                                   .get(engine, "settings.ocr_none")))
        self.version.setText(tr("settings.version", version=anisub.__version__))
        self.data_button.setText(tr("settings.open_data"))
        self.close_button.setText(tr("settings.close"))
        self.storage.clear()
        self.storage.addItem(tr("settings.storage_keyring"), "keyring")
        self.storage.addItem(tr("settings.storage_file"), "file")
        self.storage.setCurrentIndex(max(0, self.storage.findData(self.settings.get("key_storage"))))
        self._fill_fonts()
        self.refresh_ffmpeg()
