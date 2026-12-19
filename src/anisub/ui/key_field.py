"""One API-key input: shows that a key is saved without fetching it from the keychain."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton, QWidget

from anisub import config
from anisub.core import llm

from .i18n import i18n, tr
from .widgets import set_tone


class KeyField(QWidget):
    """Password field bound to one provider's stored key.

    The real key is only read from the keychain when the user clicks into the field or
    presses Show; reading it can make the operating system ask for permission, which must
    not happen just because a window opened.
    """

    changed = Signal(str)     # provider whose key was saved or cleared
    checked = Signal()        # the "wrong key in this field" verdict (self.problem) changed

    def __init__(self, provider: str, settings: config.Settings, optional: bool = False,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.provider, self.settings, self.optional = provider, settings, optional
        self._loaded = False
        self._fetching = False
        self.problem = ""         # why the key in this field cannot be right ("" when fine)

        self.edit = QLineEdit()
        self.edit.setEchoMode(QLineEdit.Password)
        self.edit.setLayoutDirection(Qt.LeftToRight)
        self.edit.setClearButtonEnabled(True)
        self.show_button = QPushButton()
        self.show_button.setObjectName("ghost")
        self.show_button.setCheckable(True)
        self.show_button.setCursor(Qt.PointingHandCursor)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(self.edit, 1)
        row.addWidget(self.show_button)

        self.edit.installEventFilter(self)
        self.edit.editingFinished.connect(self.save)
        self.show_button.toggled.connect(self._toggle)
        i18n.changed.connect(self.retranslate)
        self.reload()

    def reload(self) -> None:
        known = config.peek_api_key(self.provider, self.settings)
        self._loaded = known is not None
        self.edit.setText(known or "")
        self.retranslate()

    def load(self) -> None:
        """Bring the real key into the field (the one moment the keychain is read)."""
        if self._loaded or self._fetching:
            return
        self._fetching = True
        try:
            key = config.get_api_key(self.provider, self.settings)
        finally:
            self._fetching = False
        self._loaded = True
        self.edit.setText(key)
        self.retranslate()
        self._check(key)

    def save(self) -> None:
        if not self._loaded:
            return      # the field never held the key, so an empty field does not mean "delete"
        typed = llm.clean_key(self.edit.text())
        if typed != self.edit.text():
            self.edit.setText(typed)       # show what is really stored (no quotes, no "Bearer")
        self._check(typed)
        if typed == (config.peek_api_key(self.provider, self.settings) or ""):
            return
        config.set_api_key(self.provider, typed, self.settings)
        self.changed.emit(self.provider)

    def _check(self, key: str) -> None:
        """Warn right away when a key was pasted into the wrong field."""
        owner = llm.key_owner(key) if key else None
        text = ""
        if owner and owner != self.provider and self.provider != llm.CUSTOM:
            text = tr("key.wrong_field", owner=llm.PROVIDER_LABELS[owner])
        elif key and self.provider == llm.OPENROUTER and owner != llm.OPENROUTER:
            text = tr("key.openrouter_format")
        if text == self.problem:
            return
        self.problem = text
        # An amber outline marks the field; the owner of the form shows the sentence.
        set_tone(self.edit, "warn" if text else "")
        self.edit.setToolTip(text)
        self.checked.emit()

    def eventFilter(self, watched, event) -> bool:   # noqa: N802 (Qt naming)
        # Only a deliberate click or Tab into the field counts. A window that merely opens
        # also hands focus to its first field, and that must never trigger a keychain prompt.
        if (watched is self.edit and event.type() == QEvent.FocusIn and not self._loaded
                and event.reason() in (Qt.MouseFocusReason, Qt.TabFocusReason, Qt.BacktabFocusReason)):
            QTimer.singleShot(0, self.load)
        return super().eventFilter(watched, event)

    def _toggle(self, shown: bool) -> None:
        if shown:
            self.load()
        self.edit.setEchoMode(QLineEdit.Normal if shown else QLineEdit.Password)
        self.retranslate()

    def retranslate(self) -> None:
        waiting = not self._loaded and config.has_saved_key(self.provider, self.settings)
        self.edit.setPlaceholderText(
            tr("ai.key_saved") if waiting else
            tr("ai.key_optional") if self.optional else tr("ai.key_placeholder"))
        self.show_button.setText(tr("ai.hide") if self.show_button.isChecked() else tr("ai.show"))
