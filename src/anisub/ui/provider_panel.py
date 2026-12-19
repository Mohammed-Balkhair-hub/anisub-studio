"""The model picker on the main page. Keys live in Settings; this only chooses the model
and shows which key it will travel on."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox, QCompleter, QGridLayout, QHBoxLayout, QPushButton, QWidget,
)

from anisub import config
from anisub.core import llm

from .i18n import i18n, tr
from .widgets import bind_icon, icon_button, label, set_tone
from .workers import run_task

GROUPS = [llm.OPENAI, llm.ANTHROPIC, llm.GEMINI, llm.OPENROUTER, llm.CUSTOM]
_VENDOR_ROLE = Qt.UserRole + 1


def guess_vendor(model: str) -> str:
    """Which company a typed model name belongs to."""
    name = model.strip().lower()
    if "/" in name:
        return llm.OPENROUTER                       # "vendor/model" is OpenRouter's naming
    if name.startswith(("gpt-", "chatgpt-", "o1", "o3", "o4")):
        return llm.OPENAI
    if name.startswith("claude-"):
        return llm.ANTHROPIC
    if name.startswith("gemini-"):
        return llm.GEMINI
    return llm.CUSTOM


class ProviderPanel(QWidget):
    changed = Signal()
    keys_requested = Signal()       # "API keys…" was pressed: open Settings

    def __init__(self, settings: config.Settings, parent: QWidget | None = None):
        super().__init__(parent)
        self.settings = settings
        self._loading = False
        self._refreshing = False
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)

        self.section = label("", "sectionTitle")
        self.model_label = label("", "fieldLabel")
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.NoInsert)
        self.model.setLayoutDirection(Qt.LeftToRight)
        self.model.setMaxVisibleItems(18)
        self._items = QStandardItemModel(self.model)
        self.model.setModel(self._items)
        completer = QCompleter(self._items, self.model)       # type part of a name to find it
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setFilterMode(Qt.MatchContains)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        self.model.setCompleter(completer)
        self.refresh = icon_button("refresh")
        self.route = label("", "faint", wrap=True)
        self.keys = QPushButton()
        self.keys.setObjectName("link")
        self.keys.setCursor(Qt.PointingHandCursor)
        self.test = QPushButton()
        bind_icon(self.test, "plug")
        self.test.setCursor(Qt.PointingHandCursor)
        self.result = label("", "faint", wrap=True)

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        grid.addWidget(self.section, 0, 0, 1, 2)
        grid.addWidget(self.model_label, 1, 0)
        model_row = QHBoxLayout()
        model_row.setSpacing(6)
        model_row.addWidget(self.model, 1)
        model_row.addWidget(self.refresh)
        grid.addLayout(model_row, 1, 1)
        route_row = QHBoxLayout()
        route_row.setSpacing(8)
        route_row.addWidget(self.route, 1)
        route_row.addWidget(self.keys, 0, Qt.AlignTop)
        grid.addLayout(route_row, 2, 1)
        test_row = QHBoxLayout()
        test_row.setSpacing(10)
        test_row.addWidget(self.test, 0, Qt.AlignTop)
        test_row.addWidget(self.result, 1)
        grid.addLayout(test_row, 3, 1)

        self.model.activated.connect(self._on_picked)
        self.model.lineEdit().editingFinished.connect(self._on_typed)
        self.refresh.clicked.connect(lambda: self.refresh_models(silent=False))
        self.keys.clicked.connect(self.keys_requested.emit)
        self.test.clicked.connect(self._run_test)
        i18n.changed.connect(self.retranslate)
        self.reload()
        self.retranslate()
        # Check the saved model against what is served today — quietly, without the keychain.
        QTimer.singleShot(900, lambda: self.refresh_models(silent=True))

    # ---------------------------------------------------------------- state

    def current_provider(self) -> str:
        """The company (or "openrouter" / "custom") of the selected model."""
        return self.settings.get("provider")

    def reload(self) -> None:
        """Rebuild the list from settings (also called after Settings closes)."""
        self._loading = True
        vendor = self.settings.get("provider")
        current = self.settings.model(vendor)
        self._items.clear()
        for group in GROUPS:
            names = self.settings.model_list(group)
            if group == vendor and current and current not in names:
                names.insert(0, current)
            if group == llm.OPENROUTER and not config.has_saved_key(llm.OPENROUTER, self.settings) \
                    and vendor != llm.OPENROUTER:
                continue          # without an OpenRouter key its catalogue would only be noise
            if not names:
                continue
            header = QStandardItem(llm.PROVIDER_LABELS[group].upper())
            header.setFlags(Qt.NoItemFlags)
            font = header.font()
            font.setBold(True)
            font.setPointSizeF(max(8.0, font.pointSizeF() - 1.5))
            header.setFont(font)
            self._items.appendRow(header)
            for name in names:
                item = QStandardItem(name)
                item.setData(group, _VENDOR_ROLE)
                self._items.appendRow(item)
        index = self._find(vendor, current)
        self.model.setCurrentIndex(index)
        if index < 0:
            self.model.setEditText(current)
        self._loading = False
        self._show_route()

    def _find(self, vendor: str, model: str) -> int:
        for row in range(self._items.rowCount()):
            item = self._items.item(row)
            if item.data(_VENDOR_ROLE) == vendor and item.text() == model:
                return row
        return -1

    def _select(self, vendor: str, model: str) -> None:
        model = model.strip()
        if not model or (vendor == self.settings.get("provider") and model == self.settings.model(vendor)):
            return
        self.settings.set("provider", vendor)
        self.settings.set_model(vendor, model)
        self.result.setText("")
        self._show_route()
        self.changed.emit()
        self.refresh_models(silent=True)

    def _on_picked(self, row: int) -> None:
        if self._loading:
            return
        item = self._items.item(row)
        if item is not None and item.data(_VENDOR_ROLE):
            self._select(item.data(_VENDOR_ROLE), item.text())

    def _on_typed(self) -> None:
        if self._loading:
            return
        text = self.model.currentText().strip()
        if not text:
            return
        for row in range(self._items.rowCount()):           # a name from the list keeps its group
            item = self._items.item(row)
            if item.data(_VENDOR_ROLE) and item.text() == text:
                self._select(item.data(_VENDOR_ROLE), text)
                return
        self._select(guess_vendor(text), text)

    # ------------------------------------------------------------------ route

    def _show_route(self) -> None:
        """Say which key the selected model will use."""
        vendor = self.settings.get("provider")
        route = self.settings.route()
        company = llm.PROVIDER_LABELS.get(vendor, vendor)
        color = "faint"
        if vendor == llm.CUSTOM:
            text = tr("route.custom", url=self.settings.get("custom_base_url") or "—")
        elif route == llm.OPENROUTER and vendor != llm.OPENROUTER:
            text = tr("route.fallback", company=company)
        elif config.has_saved_key(route, self.settings):
            text = tr("route.direct", company=llm.PROVIDER_LABELS.get(route, route))
        elif vendor == llm.OPENROUTER:
            text, color = tr("route.need_openrouter"), "warn"
        elif vendor == llm.ANTHROPIC:
            text = tr("route.anthropic_env")
        else:
            text, color = tr("route.missing", company=company), "warn"
        set_tone(self.route, color)
        self.route.setText(text)

    def _show_result(self, text: str, color: str) -> None:
        set_tone(self.result, color)
        self.result.setText(text)

    # --------------------------------------------------------- live model lists

    def refresh_models(self, silent: bool = True) -> None:
        """Ask the providers which models can be used right now and refill the picker.

        A quiet refresh never reaches into the keychain: it only uses keys this session
        already holds, plus OpenRouter's public catalogue when an OpenRouter key is saved.
        Pressing the button is an explicit request, so it may read the key it needs.
        """
        if self._refreshing:
            return
        vendor = self.settings.get("provider")
        route = self.settings.route()
        use_openrouter = config.has_saved_key(llm.OPENROUTER, self.settings) or vendor == llm.OPENROUTER
        direct = None
        if vendor not in (llm.OPENROUTER,) and route == vendor:
            if vendor == llm.CUSTOM:
                direct = llm.LLMConfig(llm.CUSTOM, "", config.peek_api_key(llm.CUSTOM, self.settings) or "",
                                       self.settings.get("custom_base_url").strip())
            else:
                key = (config.get_api_key(vendor, self.settings) if not silent
                       else config.peek_api_key(vendor, self.settings) or "")
                if key or (vendor == llm.ANTHROPIC and not silent):
                    direct = llm.LLMConfig(vendor, "", key)
        if direct is None and not use_openrouter:
            if not silent:
                self._show_result(tr("ai.models_need_key"), "warn")
            return
        self._refreshing = True
        self.refresh.setEnabled(False)
        if not silent:
            self._show_result(tr("ai.models_loading"), "muted")
        openrouter_key = config.peek_api_key(llm.OPENROUTER, self.settings) or ""

        def work(_emit):
            found: dict = {}
            errors = []
            if direct is not None:
                try:
                    found["direct"] = llm.list_models(direct)
                except llm.LLMError as exc:
                    errors.append(str(exc))
            if use_openrouter:
                try:
                    found["catalog"] = llm.openrouter_catalog(openrouter_key)
                except llm.LLMError as exc:
                    errors.append(str(exc))
            if not found and errors:
                raise llm.LLMError(errors[0])
            return found

        def done(found: dict) -> None:
            if found.get("catalog"):
                self.settings.set_openrouter_catalog(found["catalog"])
            if found.get("direct"):
                self.settings.set_model_list(vendor, found["direct"])
            chosen = self.settings.model(vendor)
            if vendor == llm.CUSTOM and not chosen and found.get("direct"):
                self.settings.set_model(vendor, found["direct"][0])
                self.changed.emit()
            self.reload()
            self._report(vendor, route, found, silent)

        def failed(exc: BaseException) -> None:
            if not silent:
                self._show_result(tr("ai.models_failed", error=str(exc)), "danger")

        def finished() -> None:
            self._refreshing = False
            self.refresh.setEnabled(True)
            if vendor != self.settings.get("provider"):       # switched model group meanwhile
                QTimer.singleShot(0, lambda: self.refresh_models(silent=True))

        run_task(self._pool, work, on_result=done, on_error=failed, on_finished=finished)

    def _report(self, vendor: str, route: str, found: dict, silent: bool) -> None:
        chosen = self.settings.model(vendor)
        if not chosen:
            return
        available: list[str] | None = None
        if route == vendor and vendor != llm.OPENROUTER:
            available = found.get("direct")
            missing = available is not None and chosen not in available
        else:
            catalog = found.get("catalog")
            available = list(catalog) if catalog else None
            name = chosen if vendor == llm.OPENROUTER else llm.openrouter_id(vendor, chosen, catalog)
            missing = catalog is not None and (name is None or name not in catalog)
        if missing:
            self._show_result(tr("ai.model_missing", model=chosen), "warn")
        elif not silent and available is not None:
            self._show_result(tr("ai.models_loaded", n=len(available)), "success")

    # ----------------------------------------------------------------- test

    def _run_test(self) -> None:
        self._on_typed()
        cfg = self.settings.llm_config()             # an explicit action: may read the key
        self.test.setEnabled(False)
        self._show_result(tr("ai.testing"), "muted")

        def work(_emit):
            provider = llm.make_provider(cfg)
            try:
                return provider.test()
            finally:
                provider.close()

        def failed(exc: BaseException) -> None:
            self._show_result(tr("ai.test_fail", error=str(exc)), "danger")
            QTimer.singleShot(0, lambda: self.refresh_models(silent=True))

        via = llm.PROVIDER_LABELS.get(cfg.provider, cfg.provider)
        run_task(
            self._pool, work,
            on_result=lambda _reply: self._show_result(
                tr("ai.test_ok_via", model=cfg.model, via=via), "success"),
            on_error=failed,
            on_finished=lambda: (self.test.setEnabled(True), self._show_route()),
        )

    def retranslate(self) -> None:
        self.section.setText(tr("ai.section"))
        self.model_label.setText(tr("ai.model"))
        self.keys.setText(tr("ai.keys_link"))
        self.test.setText(tr("ai.test"))
        self.refresh.setToolTip(tr("ai.refresh"))
        self.model.lineEdit().setPlaceholderText(tr("ai.model_search"))
        self._show_route()
