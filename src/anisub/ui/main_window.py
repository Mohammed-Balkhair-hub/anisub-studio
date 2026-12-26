"""The main window: three visible steps, everything else tucked into drawers."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QScrollArea,
    QSlider, QVBoxLayout, QWidget,
)

import anisub
from anisub import config
from anisub.core import (
    binaries, cost, extractor, glossary as glossary_mod, languages, llm, pipeline, tags,
    updater,
)
from anisub.core.cache import TranslationCache
from anisub.core.pipeline import Episode, JobSettings, Stage
from anisub.core.tokens import estimate_tokens
from anisub.core.translator import display_text

from . import icons, theme
from .glossary_panel import GlossaryPanel
from .i18n import i18n, tr, trb
from .logo import logo_pixmap
from .preview_panel import PreviewPanel
from .provider_panel import ProviderPanel
from .queue_table import QueueTable
from .settings_dialog import SettingsDialog, resolve_arabic_font
from .widgets import (
    Banner, Card, Drawer, DropZone, LangToggle, Pill, StepHeader, divider, icon_button, label,
    restyle,
)
from .workers import run_task

_RUNNABLE = (Stage.PENDING, Stage.ERROR, Stage.CANCELLED)


class MainWindow(QMainWindow):
    log_line = Signal(str)

    def __init__(self, settings: config.Settings):
        super().__init__()
        self.settings = settings
        self.cache = TranslationCache()
        self.cancel_event = threading.Event()
        self.running = False
        self._active_jobs = 0
        self._batch: list[Episode] = []
        self._update: updater.UpdateInfo | None = None
        self._ffmpeg_busy = False
        self._settings_dialog: SettingsDialog | None = None

        self.analyze_pool = QThreadPool(self)
        self.analyze_pool.setMaxThreadCount(2)
        self.job_pool = QThreadPool(self)
        self.job_pool.setMaxThreadCount(int(settings.get("parallel")))
        self.misc_pool = QThreadPool(self)
        self.misc_pool.setMaxThreadCount(2)

        self.setWindowTitle(anisub.APP_NAME)
        self.setMinimumSize(880, 620)
        self.resize(1060, 780)
        self.setAcceptDrops(True)

        self._cost_timer = QTimer(self)
        self._cost_timer.setSingleShot(True)
        self._cost_timer.setInterval(120)
        self._cost_timer.timeout.connect(self._update_cost)
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(lambda: self.notice.hide())

        self._build_ui()
        self.log_line.connect(self._append_log)
        i18n.changed.connect(self.retranslate)
        theme.notifier.changed.connect(self._retheme)
        self.retranslate()
        self._refresh_queue_visibility()
        self._check_ffmpeg()
        if settings.get("check_updates"):
            QTimer.singleShot(1500, self._check_updates)

    # ================================================================== build

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_header())

        self.banner_box = QWidget()
        banners = QVBoxLayout(self.banner_box)
        banners.setContentsMargins(20, 12, 20, 0)
        banners.setSpacing(8)
        self.ffmpeg_banner = Banner("warn", closable=False)
        self.ffmpeg_banner.action.connect(self.setup_ffmpeg)
        self.update_banner = Banner("info")
        self.update_banner.action.connect(self._open_update)
        self.update_banner.dismissed.connect(self._dismiss_update)
        self.notice = Banner("info")
        for banner in (self.ffmpeg_banner, self.update_banner, self.notice):
            banners.addWidget(banner)
        outer.addWidget(self.banner_box)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("root")
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(20, 14, 20, 18)
        self.content_layout.setSpacing(14)
        self.content_layout.addWidget(self._build_step_drop())
        self.content_layout.addWidget(self._build_step_languages())
        self.content_layout.addWidget(self._build_ai_drawer())
        self.content_layout.addWidget(self._build_logs_drawer())
        self.content_layout.addStretch(1)
        scroll.setWidget(content)
        self.scroll = scroll
        outer.addWidget(scroll, 1)

        outer.addWidget(self._build_action_bar())

        self.preview = PreviewPanel(root)
        self.preview.save_requested.connect(self._save_edits)

    def _build_header(self) -> QWidget:
        header = QFrame()
        header.setObjectName("header")
        row = QHBoxLayout(header)
        row.setContentsMargins(20, 12, 16, 12)
        row.setSpacing(12)
        logo = QLabel()
        logo.setPixmap(logo_pixmap(34, self.devicePixelRatioF() or 2.0))
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.app_title = label(anisub.APP_NAME, "appTitle")
        self.app_tagline = label("", "appTagline")
        titles.addWidget(self.app_title)
        titles.addWidget(self.app_tagline)
        self.update_badge = QPushButton()
        self.update_badge.setObjectName("link")
        self.update_badge.setCursor(Qt.PointingHandCursor)
        self.update_badge.clicked.connect(self._open_update)
        self.update_badge.hide()
        self.lang_toggle = LangToggle()
        self.lang_toggle.changed.connect(self.set_ui_language)
        self.gear = icon_button("gear", role="text")
        self.gear.clicked.connect(self.open_settings)
        self.theme_button = icon_button("sun" if theme.is_dark() else "moon", role="text")
        self.theme_button.clicked.connect(self.toggle_theme)
        row.addWidget(logo)
        row.addLayout(titles)
        row.addStretch(1)
        row.addWidget(self.update_badge)
        row.addWidget(self.lang_toggle)
        row.addWidget(self.theme_button)
        row.addWidget(self.gear)
        return header

    def _build_step_drop(self) -> QWidget:
        card = Card()
        self.step_drop = StepHeader(1, "step.drop")
        self.clear_button = QPushButton()
        self.clear_button.setObjectName("ghost")
        self.clear_button.setCursor(Qt.PointingHandCursor)
        self.clear_button.clicked.connect(self.clear_queue)
        self.clear_translated_button = QPushButton()
        self.clear_translated_button.setObjectName("ghost")
        self.clear_translated_button.setCursor(Qt.PointingHandCursor)
        self.clear_translated_button.clicked.connect(self.remove_translated_from_queue)
        self.step_drop.extra.addWidget(self.clear_translated_button)
        self.step_drop.extra.addWidget(self.clear_button)

        self.drop_zone = DropZone()
        self.drop_zone.subfolders.setChecked(bool(self.settings.get("scan_subfolders")))
        self.drop_zone.paths_dropped.connect(self.add_paths)
        self.drop_zone.browse_files.connect(self.browse_files)
        self.drop_zone.browse_folder.connect(self.browse_folder)
        self.drop_zone.subfolders_toggled.connect(
            lambda on: self.settings.set("scan_subfolders", bool(on)))

        self.table = QueueTable()
        self.table.sidecar_mode = self.settings.get("output_mode") == pipeline.SIDECAR
        self.table.track_changed.connect(self._on_track_changed)
        self.table.preview_requested.connect(self.open_preview)
        self.table.retranslate_requested.connect(self.translate_again)
        self.table.remove_ai_requested.connect(self.remove_ai_track)
        self.table.remove_requested.connect(self.remove_episode)

        card.body.addWidget(self.step_drop)
        card.body.addWidget(self.drop_zone)
        card.body.addWidget(self.table)
        return card

    def _build_step_languages(self) -> QWidget:
        card = Card()
        self.step_languages = StepHeader(2, "step.languages")
        self.source_label = label("", "fieldLabel")
        self.target_label = label("", "fieldLabel")
        self.source_combo = QComboBox()
        self.target_combo = QComboBox()
        for combo in (self.source_combo, self.target_combo):
            combo.setMinimumWidth(220)
            combo.setCursor(Qt.PointingHandCursor)
        for key in languages.SOURCE_LANGS:
            self.source_combo.addItem("", key)
        for key in languages.TARGET_LANGS:
            self.target_combo.addItem(languages.get(key).label, key)
        self.source_combo.setCurrentIndex(
            max(0, self.source_combo.findData(self.settings.get("source_lang"))))
        self.target_combo.setCurrentIndex(
            max(0, self.target_combo.findData(self.settings.get("target_lang"))))
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self.target_combo.currentIndexChanged.connect(self._on_target_changed)
        self.lang_arrow = QLabel()

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.source_label)
        row.addWidget(self.source_combo)
        row.addSpacing(4)
        row.addWidget(self.lang_arrow)
        row.addSpacing(4)
        row.addWidget(self.target_label)
        row.addWidget(self.target_combo)
        row.addStretch(1)
        card.body.addWidget(self.step_languages)
        card.body.addLayout(row)
        return card

    def _build_ai_drawer(self) -> QWidget:
        self.ai_drawer = Drawer("drawer.ai", "drawer.ai_hint")
        self.provider_panel = ProviderPanel(self.settings)
        self.provider_panel.changed.connect(self._job_settings_changed)
        self.provider_panel.keys_requested.connect(self.open_settings)

        self.output_section = label("", "sectionTitle")
        self.embed_radio = QRadioButton()
        self.sidecar_radio = QRadioButton()
        sidecar = self.settings.get("output_mode") == pipeline.SIDECAR
        self.embed_radio.setChecked(not sidecar)
        self.sidecar_radio.setChecked(sidecar)
        self.embed_radio.toggled.connect(self._on_output_mode)
        self.parallel_label = label("", "fieldLabel")
        self.parallel_slider = QSlider(Qt.Horizontal)
        self.parallel_slider.setRange(1, 4)
        self.parallel_slider.setPageStep(1)
        self.parallel_slider.setValue(int(self.settings.get("parallel")))
        self.parallel_slider.setFixedWidth(150)
        self.parallel_value = label(str(self.parallel_slider.value()), "stepTitle")
        self.parallel_slider.valueChanged.connect(self._on_parallel)
        self.parallel_hint = label("", "faint", wrap=True)

        parallel_row = QHBoxLayout()
        parallel_row.setSpacing(10)
        parallel_row.addWidget(self.parallel_label)
        parallel_row.addWidget(self.parallel_slider)
        parallel_row.addWidget(self.parallel_value)
        parallel_row.addStretch(1)

        left = QVBoxLayout()
        left.setSpacing(10)
        left.addWidget(self.provider_panel)
        left.addSpacing(4)
        left.addWidget(divider())
        left.addSpacing(4)
        left.addWidget(self.output_section)
        left.addWidget(self.embed_radio)
        left.addWidget(self.sidecar_radio)
        left.addLayout(parallel_row)
        left.addWidget(self.parallel_hint)
        left.addStretch(1)

        self.glossary_panel = GlossaryPanel(self.settings.get("target_lang"),
                                            self.settings.get("glossary_title"))
        self.glossary_panel.changed.connect(self._on_glossary_changed)
        self.glossary_panel.scan_requested.connect(self.scan_glossary)

        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.addLayout(left, 0, 0)
        grid.addWidget(self.glossary_panel, 0, 1)
        self.ai_drawer.body.addLayout(grid)
        return self.ai_drawer

    def _build_logs_drawer(self) -> QWidget:
        self.logs_drawer = Drawer("drawer.logs", "drawer.logs_hint")
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(4000)
        self.log_view.setFixedHeight(210)
        self.log_view.setLayoutDirection(Qt.LeftToRight)
        self.log_copy = QPushButton()
        self.log_clear = QPushButton()
        for button in (self.log_copy, self.log_clear):
            button.setObjectName("ghost")
            button.setCursor(Qt.PointingHandCursor)
        self.log_copy.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(self.log_view.toPlainText()))
        self.log_clear.clicked.connect(self.log_view.clear)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.log_copy)
        row.addWidget(self.log_clear)
        self.logs_drawer.body.addWidget(self.log_view)
        self.logs_drawer.body.addLayout(row)
        return self.logs_drawer

    def _build_action_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("actionBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(20, 12, 20, 12)
        row.setSpacing(12)
        badge = label("3", "stepBadge")
        badge.setAlignment(Qt.AlignCenter)
        self.progress_label = label("", "muted")
        self.cost_pill = Pill("", "accent")
        self.cancel_button = QPushButton()
        self.cancel_button.setObjectName("danger")
        self.cancel_button.setCursor(Qt.PointingHandCursor)
        self.cancel_button.clicked.connect(self.cancel_run)
        self.cancel_button.hide()
        self.run_button = QPushButton()
        self.run_button.setObjectName("primary")
        self.run_button.setCursor(Qt.PointingHandCursor)
        self.run_button.setIcon(icons.icon("sparkles", "#FFFFFF", "#5E647A"))
        self.run_button.clicked.connect(self.start_run)
        row.addWidget(badge)
        row.addWidget(self.progress_label, 1)
        row.addWidget(self.cost_pill)
        row.addWidget(self.cancel_button)
        row.addWidget(self.run_button)
        return bar

    # ============================================================ translation

    def retranslate(self) -> None:
        self.app_tagline.setText(tr("app.tagline"))
        self.gear.setToolTip(tr("header.settings"))
        self.theme_button.setToolTip(tr("header.light") if theme.is_dark() else tr("header.dark"))
        self.update_badge.setText(tr("header.update_badge"))
        self.step_drop.retranslate()
        self.step_languages.retranslate()
        self.clear_button.setText(tr("queue.clear"))
        self.clear_translated_button.setText(tr("queue.clear_translated"))
        self.source_label.setText(tr("lang.source"))
        self.target_label.setText(tr("lang.target"))
        for index in range(self.source_combo.count()):
            key = self.source_combo.itemData(index)
            self.source_combo.setItemText(
                index, tr("lang.auto") if key == languages.AUTO else languages.get(key).label)
        self.lang_arrow.setPixmap(
            icons.pixmap("arrow-left" if i18n.rtl else "arrow-right", theme.MUTED, 18))
        self.output_section.setText(tr("output.section"))
        self.embed_radio.setText(tr("output.embed"))
        self.parallel_label.setText(tr("output.parallel"))
        self.parallel_hint.setText(tr("output.parallel_hint"))
        self.log_copy.setText(tr("logs.copy"))
        self.log_clear.setText(tr("logs.clear"))
        self.cancel_button.setText(tr("run.cancelling") if self.cancel_event.is_set() and self.running
                                   else tr("run.cancel"))
        self._update_output_labels()
        self._update_run_state()
        self._update_cost()
        if not binaries.have_ffmpeg() and not self._ffmpeg_busy:
            self.ffmpeg_banner.show_message(tr("ffmpeg.missing"), tr("ffmpeg.setup"))
        if self._update and self.update_banner.isVisible():
            self.update_banner.show_message(
                tr("update.available", version=self._update.version), tr("update.download"))

    def toggle_theme(self) -> None:
        """Sun / moon button: flip between the dark and the light look, live."""
        new_mode = theme.LIGHT if theme.is_dark() else theme.DARK
        self.settings.set("theme", new_mode)
        theme.set_mode(new_mode)

    def _retheme(self) -> None:
        self.theme_button.set_icon_name("sun" if theme.is_dark() else "moon")
        self.retranslate()               # also re-tints the arrow between the language boxes
        self.table.refresh_all()

    def set_ui_language(self, code: str) -> None:
        self.settings.set("ui_lang", code)
        app = QApplication.instance()
        app.setLayoutDirection(Qt.RightToLeft if code == "ar" else Qt.LeftToRight)
        i18n.set_language(code)
        self.lang_toggle.set_language(code)

    def _update_output_labels(self) -> None:
        suffix = f".{self.target_lang()}.ass"
        self.sidecar_radio.setText(tr("output.sidecar", suffix=suffix))
        sidecar = self.settings.get("output_mode") == pipeline.SIDECAR
        self.run_button.setText(trb("run.sidecar") if sidecar else trb("run.embed"))

    # ============================================================== utilities

    def log(self, message: str) -> None:
        """Thread-safe: may be called from worker threads."""
        self.log_line.emit(message)

    def _append_log(self, message: str) -> None:
        self.log_view.appendPlainText(message)

    def notify(self, text: str, kind: str = "info", seconds: int = 8) -> None:
        self.notice.set_kind(kind)
        self.notice.show_message(text)
        self._notice_timer.start(seconds * 1000)
        self.log(text)

    def source_lang(self) -> str:
        return self.source_combo.currentData()

    def target_lang(self) -> str:
        return self.target_combo.currentData()

    def job_settings(self, with_key: bool = False) -> JobSettings:
        """Current settings. Only pass ``with_key=True`` right before calling the AI provider:
        reading the key may make the operating system ask for keychain access."""
        return JobSettings(
            source_lang=self.source_lang(),
            target_lang=self.target_lang(),
            llm=self.settings.llm_config(with_key=with_key),
            glossary=self.glossary_panel.glossary(),
            output_mode=self.settings.get("output_mode"),
            batch_size=int(self.settings.get("batch_size")),
            context_lines=int(self.settings.get("context_lines")),
            arabic_font=resolve_arabic_font(self.settings.get("arabic_font")),
            make_default=bool(self.settings.get("make_default")),
        )

    # ================================================================== queue

    def _refresh_queue_visibility(self) -> None:
        has_rows = bool(self.table.episodes())
        self.table.setVisible(has_rows)
        self.drop_zone.set_compact(has_rows)
        self.clear_button.setVisible(has_rows and not self.running)
        if not has_rows:
            self.clear_translated_button.hide()

    def browse_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, tr("drop.dialog_files"), self.settings.get("last_dir"), tr("drop.filter"))
        if files:
            self.settings.set("last_dir", str(Path(files[0]).parent))
            self.add_paths(files)

    def browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, tr("drop.dialog_folder"), self.settings.get("last_dir"))
        if folder:
            self.settings.set("last_dir", folder)
            self.add_paths([folder])

    def add_paths(self, paths: list[str]) -> None:
        if not binaries.have_ffmpeg():
            self.notify(tr("run.need_ffmpeg"), "warn")
            return
        recursive = self.drop_zone.subfolders.isChecked()
        known = {ep.path for ep in self.table.episodes()}
        added = 0
        for raw in paths:
            for video in extractor.find_videos(Path(raw), recursive):
                if video in known:
                    continue
                known.add(video)
                episode = Episode(video)
                self.table.add_episode(episode)
                self._analyze(episode)
                added += 1
        if not added and not self.table.episodes():
            self.notify(tr("drop.none_found"), "warn")
        self._refresh_queue_visibility()
        self._update_run_state()

    def _analyze(self, ep: Episode) -> None:
        ep.stage, ep.error = Stage.ANALYZING, ""
        self.table.update_episode(ep)
        source, target = self.source_lang(), self.target_lang()

        def work(emit):
            pipeline.analyze_episode(ep, source, target, log=self.log,
                                     progress=lambda done, total: emit((done, total)))
            return ep.stage

        def failed(exc: BaseException) -> None:
            ep.stage, ep.error = Stage.ERROR, str(exc)
            self.log(f"[{ep.name}] analysis failed: {exc}")

        def finished() -> None:
            if ep.stage == Stage.NO_SUBS:
                self.log(f"[{ep.name}] skipped: " + (
                    "its image-based subtitles could not be read."
                    if ep.no_subs_reason == "image" else "no subtitle tracks."))
            self.table.update_episode(ep)
            self._update_run_state()
            self._schedule_cost()

        run_task(self.analyze_pool, work, on_progress=lambda update: self._show_ocr(ep, update),
                 on_result=lambda stage: setattr(ep, "stage", stage),
                 on_error=failed, on_finished=finished)

    def _show_ocr(self, ep: Episode, update) -> None:
        """An image-based track is being read: show how far the local OCR has got."""
        done, total = update
        ep.stage, ep.progress = Stage.OCR, done / max(1, total)
        self.table.update_episode(ep)

    def remove_episode(self, ep: Episode) -> None:
        if ep.stage in Stage.BUSY:
            return
        self.table.remove_episode(ep)
        self._refresh_queue_visibility()
        self._update_run_state()
        self._schedule_cost()

    def clear_queue(self) -> None:
        if self.running:
            return
        self.table.clear_episodes()
        self._refresh_queue_visibility()
        self._update_run_state()
        self._schedule_cost()

    def _on_track_changed(self, ep: Episode, index: int) -> None:
        ep.track_index = index
        ep.manual_track = True
        if ep.stage in (Stage.DONE, Stage.ERROR, Stage.CANCELLED, Stage.NO_SUBS):
            ep.stage, ep.error = Stage.PENDING, ""
        track = ep.track
        if track is not None and track.is_image and not track.ready:
            self._read_image_track(ep)       # picked an image-based track: OCR it first
            return
        self.table.update_episode(ep)
        self._update_run_state()
        self._schedule_cost()

    def _read_image_track(self, ep: Episode) -> None:
        ep.stage, ep.progress, ep.error = Stage.OCR, 0.0, ""
        self.table.update_episode(ep)
        self._update_run_state()

        def work(emit):
            pipeline.prepare_track(ep, log=self.log,
                                   progress=lambda done, total: emit((done, total)))

        def failed(exc: BaseException) -> None:
            ep.stage, ep.error = Stage.ERROR, str(exc)
            self.log(f"[{ep.name}] OCR failed: {exc}")

        def finished() -> None:
            self.table.update_episode(ep)
            self._update_run_state()
            self._schedule_cost()

        run_task(self.analyze_pool, work, on_progress=lambda update: self._show_ocr(ep, update),
                 on_result=lambda _none: setattr(ep, "stage", Stage.PENDING),
                 on_error=failed, on_finished=finished)

    # ======================================================= settings changes

    def _job_settings_changed(self) -> None:
        """Anything that changes the result makes finished episodes runnable again."""
        for ep in self.table.episodes():
            if ep.stage == Stage.DONE:
                ep.stage = Stage.PENDING
                self.table.update_episode(ep)
        self._update_run_state()
        self._schedule_cost()

    def _on_source_changed(self) -> None:
        source = self.source_lang()
        self.settings.set("source_lang", source)
        for ep in self.table.episodes():
            if ep.info is not None and not ep.manual_track and not ep.busy:
                ep.info.source_lang = source
                extractor.score_tracks(ep.info, source)
                best = extractor.best_track(ep.info)
                # Switch automatically only to a track whose text is already available;
                # an image track that still needs OCR is left for the user to pick.
                if best is not None and best.ready:
                    ep.track_index = best.index
                self.table.update_episode(ep)
        self._job_settings_changed()

    def _on_target_changed(self) -> None:
        target = self.target_lang()
        self.settings.set("target_lang", target)
        self.glossary_panel.set_target_lang(target)
        self._update_output_labels()
        self._job_settings_changed()
        # "Already translated" is per language: an episode done in Arabic is still to do in Spanish.
        for ep in self.table.episodes():
            if ep.info is not None and not ep.busy:
                ep.force = False
                pipeline.refresh_existing(ep, target)
                self.table.update_episode(ep)
        self._update_run_state()
        self._schedule_cost()

    def translate_again(self, ep: Episode) -> None:
        """Queue an episode that already has a translation (replaces the old AniSub track)."""
        if ep.busy or self.running or ep.track is None:
            return
        ep.force, ep.stage, ep.error = True, Stage.PENDING, ""
        self.table.update_episode(ep)
        self._update_run_state()
        self._schedule_cost()

    def remove_translated_from_queue(self) -> None:
        """Take the already-translated episodes off the list (the files are not touched)."""
        if self.running:
            return
        for ep in self.table.episodes():
            if ep.stage == Stage.TRANSLATED:
                self.table.remove_episode(ep)
        self._refresh_queue_visibility()
        self._update_run_state()
        self._schedule_cost()

    def _on_glossary_changed(self) -> None:
        self.settings.set("glossary_title", self.glossary_panel.title.text().strip())
        self._job_settings_changed()

    def _on_output_mode(self) -> None:
        mode = pipeline.SIDECAR if self.sidecar_radio.isChecked() else pipeline.EMBED
        self.settings.set("output_mode", mode)
        self.table.sidecar_mode = mode == pipeline.SIDECAR
        self._update_output_labels()
        self._job_settings_changed()

    def _on_parallel(self, value: int) -> None:
        self.parallel_value.setText(str(value))
        self.settings.set("parallel", int(value))
        self.job_pool.setMaxThreadCount(int(value))

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.settings, self)
        dialog.ffmpeg_setup_requested.connect(lambda: (dialog.accept(), self.setup_ffmpeg(force=True)))
        self._settings_dialog = dialog
        dialog.exec()
        self._settings_dialog = None
        self.provider_panel.reload()
        self._job_settings_changed()

    # =================================================================== cost

    def _schedule_cost(self) -> None:
        self._cost_timer.start()

    def _update_cost(self) -> None:
        settings = self.job_settings()
        system_tokens = estimate_tokens(settings.system_prompt())
        total = cost.Estimate()
        for ep in self.table.episodes():
            if ep.stage in _RUNNABLE or ep.stage in Stage.BUSY:
                total = total + pipeline.estimate(ep, settings, system_tokens)
        if total.episodes == 0 or total.input_tokens == 0:
            self.cost_pill.setText(tr("cost.empty"))
            self.cost_pill.setToolTip("")
            return
        if total.cost is None:
            shown = tr("cost.free") if settings.llm.provider == llm.CUSTOM else tr("cost.unknown")
        else:
            shown = cost.format_cost(total, settings.llm.provider)
        self.cost_pill.setText(tr("cost.label", cost=shown))
        self.cost_pill.setToolTip(tr(
            "cost.tooltip", inp=f"{total.input_tokens:,}", out=f"{total.output_tokens:,}",
            n=total.episodes, model=settings.llm.model))

    # ==================================================================== run

    def _runnable(self) -> list[Episode]:
        return [ep for ep in self.table.episodes()
                if ep.stage in _RUNNABLE and ep.track is not None and ep.track.usable]

    def _update_run_state(self) -> None:
        episodes = self.table.episodes()
        analyzing = any(ep.stage in (Stage.ANALYZING, Stage.OCR) for ep in episodes)
        self.run_button.setEnabled(not self.running and bool(self._runnable()) and not analyzing)
        self.run_button.setVisible(True)
        self.cancel_button.setVisible(self.running)
        self.clear_button.setVisible(bool(episodes) and not self.running)
        for widget in (self.source_combo, self.target_combo, self.provider_panel,
                       self.glossary_panel, self.embed_radio, self.sidecar_radio, self.gear):
            widget.setEnabled(not self.running)
        if self.running:
            done = sum(ep.stage in (Stage.DONE, Stage.ERROR, Stage.CANCELLED) for ep in self._batch)
            self.progress_label.setText(tr("run.progress", done=done, total=len(self._batch)))
        elif not episodes:
            self.progress_label.setText("")
        translated = sum(ep.stage == Stage.TRANSLATED for ep in episodes)
        self.clear_translated_button.setVisible(bool(translated) and not self.running)
        if translated and not self.running:
            self.progress_label.setText(tr(
                "queue.summary_translated", n=translated, total=len(episodes),
                lang=languages.get(self.target_lang()).label))
        elif self.progress_label.property("summary"):
            self.progress_label.setText("")
        self.progress_label.setProperty("summary", bool(translated) and not self.running)

    def start_run(self) -> None:
        if self.running:
            return
        if not binaries.have_ffmpeg():
            self.notify(tr("run.need_ffmpeg"), "warn")
            return
        batch = self._runnable()
        if not batch:
            self.notify(tr("run.nothing"), "warn")
            return
        settings = self.job_settings(with_key=True)
        # Episodes that only need their existing translation put back in place use no AI.
        needs_key = (settings.llm.provider in (llm.OPENAI, llm.GEMINI, llm.OPENROUTER)
                     and not all(pipeline.needs_repair(ep, settings) for ep in batch))
        if needs_key and not settings.llm.api_key:
            self.ai_drawer.set_expanded(True)
            self.notify(tr("run.need_key", provider=llm.PROVIDER_LABELS[settings.llm.provider]), "warn")
            return

        self.cancel_event = threading.Event()
        self.running = True
        self._batch = batch
        self._active_jobs = len(batch)
        self.notice.hide()
        self.log(f"Starting {len(batch)} episode(s) → {languages.get(settings.target_lang).english} "
                 f"with {settings.llm.cache_id} (via {llm.PROVIDER_LABELS.get(settings.llm.provider)}), "
                 f"{self.job_pool.maxThreadCount()} in parallel.")
        for ep in batch:
            ep.stage, ep.progress, ep.error = Stage.QUEUED, 0.0, ""
            self.table.update_episode(ep)
            self._start_job(ep, settings)
        self.cancel_button.setText(tr("run.cancel"))
        self.cancel_button.setEnabled(True)
        self._update_run_state()

    def _start_job(self, ep: Episode, settings: JobSettings) -> None:
        cancel = self.cancel_event

        def work(emit):
            if cancel.is_set():
                raise llm.Cancelled()
            return pipeline.run_episode(
                ep, settings, self.cache, cancel=cancel,
                on_stage=lambda stage, progress: emit((stage, progress)), log=self.log,
            )

        def progress(update) -> None:
            ep.stage, ep.progress = update
            self.table.update_episode(ep)
            if ep.stage == Stage.DONE:
                self._update_run_state()

        def failed(exc: BaseException) -> None:
            if isinstance(exc, llm.Cancelled):
                ep.stage = Stage.CANCELLED
            else:
                ep.stage, ep.error = Stage.ERROR, str(exc)
                self.log(f"[{ep.name}] FAILED: {exc}")
                if not isinstance(exc, (llm.LLMError, pipeline.PipelineError, RuntimeError)):
                    self.log(getattr(exc, "traceback_text", ""))

        def finished() -> None:
            if ep.stage in Stage.BUSY:     # safety net: never leave a row spinning
                ep.stage = Stage.DONE if ep.output else Stage.ERROR
            self.table.update_episode(ep)
            self._active_jobs -= 1
            self._update_run_state()
            if self._active_jobs <= 0:
                self._run_finished()

        run_task(self.job_pool, work, on_progress=progress, on_error=failed, on_finished=finished)

    def cancel_run(self) -> None:
        if self.running:
            self.cancel_event.set()
            self.cancel_button.setText(tr("run.cancelling"))
            self.cancel_button.setEnabled(False)

    def _run_finished(self) -> None:
        batch = self._batch
        self.running = False
        done = sum(ep.stage == Stage.DONE for ep in batch)
        failed = sum(ep.stage == Stage.ERROR for ep in batch)
        if failed:
            first = next(ep for ep in batch if ep.stage == Stage.ERROR)
            self.notify(tr("run.finished", done=done, failed=failed) + f"  {first.name}: {first.error}",
                        "error", seconds=20)
        elif done == len(batch):
            self.notify(tr("run.all_done", done=done), "success")
        else:
            self.notify(tr("run.finished", done=done, failed=failed), "warn")
        self.progress_label.setText(tr("run.finished", done=done, failed=failed))
        self._update_run_state()
        self._schedule_cost()

    # ================================================================ preview

    def open_preview(self, ep: Episode) -> None:
        if ep.info is None or ep.track_index is None:
            return
        self.preview.open_for(ep)
        settings = self.job_settings()

        def work(_emit):
            return pipeline.preview_rows(ep, settings, self.cache)

        run_task(
            self.misc_pool, work,
            on_result=lambda rows: self.preview.set_rows(
                ep, rows, can_apply=ep.has_ai and ep.stage not in Stage.BUSY and not self.running),
            on_error=lambda exc: self.preview.show_error(ep, str(exc)),
        )

    def _save_edits(self, ep: Episode, edits: dict, apply: bool) -> None:
        settings = self.job_settings()
        try:
            pipeline.save_edits(ep, settings, self.cache, edits)
        except Exception as exc:   # noqa: BLE001
            self.notify(tr("preview.failed", error=str(exc)), "error")
            return
        self.log(f"[{ep.name}] {len(edits)} manual edit(s) saved.")
        if not apply or ep.stage in Stage.BUSY or self.running:
            return
        ep.stage = Stage.MUXING
        self.table.update_episode(ep)

        def work(_emit):
            return pipeline.rebuild_output(ep, settings, self.cache)

        def ok(path) -> None:
            ep.stage = Stage.DONE
            self.log(f"[{ep.name}] Re-embedded with edits → {path}")

        def failed(exc: BaseException) -> None:
            ep.stage, ep.error = Stage.ERROR, str(exc)
            self.notify(f"{ep.name}: {exc}", "error")

        run_task(self.misc_pool, work, on_result=ok, on_error=failed,
                 on_finished=lambda: (self.table.update_episode(ep), self._update_run_state()))

    # ========================================================= remove AI track

    def remove_ai_track(self, ep: Episode) -> None:
        if ep.busy or self.running:
            return
        box = QMessageBox(self)
        box.setWindowTitle(tr("remove_ai.confirm_title"))
        box.setText(tr("remove_ai.confirm", name=ep.name))
        yes = box.addButton(tr("common.yes"), QMessageBox.DestructiveRole)
        box.addButton(tr("common.cancel"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        target = self.target_lang()
        previous = ep.stage
        ep.stage = Stage.MUXING
        self.table.update_episode(ep)

        def work(_emit):
            return pipeline.remove_ai_output(ep, target)

        def ok(removed: int) -> None:
            ep.stage = Stage.PENDING if previous in (Stage.DONE, Stage.TRANSLATED) else previous
            self.notify(tr("remove_ai.done" if removed else "remove_ai.none", name=ep.name),
                        "success" if removed else "info")

        def failed(exc: BaseException) -> None:
            ep.stage = previous
            self.notify(tr("remove_ai.failed", error=str(exc)), "error")

        run_task(self.misc_pool, work, on_result=ok, on_error=failed,
                 on_finished=lambda: (self.table.update_episode(ep), self._update_run_state(),
                                      self._schedule_cost()))

    # =============================================================== glossary

    def scan_glossary(self) -> None:
        episodes = [ep for ep in self.table.episodes() if ep.track is not None and ep.track.ready]
        if not episodes:
            self.glossary_panel.set_status(tr("glossary.need_episode"), "warn")
            return
        ep = min(episodes, key=lambda e: extractor.natural_key(e.path))   # "episode 1"
        settings = self.job_settings(with_key=True)
        if settings.llm.provider in (llm.OPENAI, llm.GEMINI, llm.OPENROUTER) and not settings.llm.api_key:
            self.glossary_panel.set_status(
                tr("run.need_key", provider=llm.PROVIDER_LABELS[settings.llm.provider]), "warn")
            return
        self.glossary_panel.set_scanning(True)
        self.glossary_panel.set_status(f"{tr('glossary.scanning')} {ep.name}", "muted")

        def work(_emit):
            _, units = pipeline.load_units(ep)
            lines = [tags.plain_text(display_text(unit)) for unit in units]
            provider = llm.make_provider(settings.llm)
            try:
                return glossary_mod.scan_episode(
                    provider, lines, settings.source_lang, settings.target_lang,
                    settings.glossary.title, log=self.log)
            finally:
                provider.close()

        def ok(entries) -> None:
            added = self.glossary_panel.merge(entries)
            self.glossary_panel.set_status(
                tr("glossary.added", n=added, name=ep.name) if added else tr("glossary.none"),
                "success" if added else "muted")

        run_task(
            self.misc_pool, work, on_result=ok,
            on_error=lambda exc: self.glossary_panel.set_status(
                tr("glossary.failed", error=str(exc)), "danger"),
            on_finished=lambda: self.glossary_panel.set_scanning(False),
        )

    # ================================================================= ffmpeg

    def _check_ffmpeg(self) -> None:
        if binaries.have_ffmpeg():
            self.ffmpeg_banner.hide()
            self.log(f"FFmpeg: {binaries.find_tool('ffmpeg')}")
        else:
            self.ffmpeg_banner.show_message(tr("ffmpeg.missing"), tr("ffmpeg.setup"))

    def setup_ffmpeg(self, force: bool = False) -> None:
        if self._ffmpeg_busy:
            return
        self._ffmpeg_busy = True
        self.ffmpeg_banner.show_message(tr("ffmpeg.downloading_unknown"))

        def work(emit):
            return binaries.download_ffmpeg(progress=lambda done, total: emit((done, total)),
                                            log=self.log)

        def progress(update) -> None:
            done, total = update
            self.ffmpeg_banner.show_message(
                tr("ffmpeg.downloading", pct=int(done * 100 / total)) if total
                else tr("ffmpeg.downloading_unknown"))

        def ok(_paths) -> None:
            self.ffmpeg_banner.hide()
            self.notify(tr("ffmpeg.ready"), "success")
            for ep in self.table.episodes():
                if ep.stage == Stage.ERROR and ep.info is None:
                    self._analyze(ep)

        def failed(exc: BaseException) -> None:
            self.ffmpeg_banner.show_message(tr("ffmpeg.failed", error=str(exc)), tr("ffmpeg.retry"))

        def finished() -> None:
            self._ffmpeg_busy = False

        run_task(self.misc_pool, work, on_progress=progress, on_result=ok, on_error=failed,
                 on_finished=finished)

    # ================================================================ updates

    def _check_updates(self) -> None:
        def ok(info) -> None:
            if info is None or info.version == self.settings.get("dismissed_update"):
                return
            self._update = info
            self.update_badge.show()
            self.update_banner.show_message(
                tr("update.available", version=info.version), tr("update.download"))

        run_task(self.misc_pool, lambda _emit: updater.check_for_update(), on_result=ok)

    def _open_update(self) -> None:
        QDesktopServices.openUrl(QUrl(self._update.url if self._update else updater.releases_url()))

    def _dismiss_update(self) -> None:
        if self._update:
            self.settings.set("dismissed_update", self._update.version)
        self.update_badge.hide()

    # ============================================================ window events

    def dragEnterEvent(self, event) -> None:   # noqa: N802 (Qt naming)
        if event.mimeData().hasUrls() and not self.running:
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:   # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.add_paths(paths)

    def closeEvent(self, event) -> None:   # noqa: N802
        self.cancel_event.set()
        self.job_pool.clear()
        idle = all(pool.waitForDone(4000) for pool in (self.job_pool, self.misc_pool, self.analyze_pool))
        if idle:
            self.cache.close()
        super().closeEvent(event)
