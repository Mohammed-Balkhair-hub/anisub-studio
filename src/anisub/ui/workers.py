"""Run blocking work on a thread pool and deliver the outcome on the GUI thread."""

from __future__ import annotations

import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot


class _Signals(QObject):
    progress = Signal(object)
    result = Signal(object)
    error = Signal(object)       # the exception
    finished = Signal()


class Task(QRunnable):
    """Wraps ``fn(emit)``; ``emit(value)`` reports progress from the worker thread."""

    def __init__(self, fn: Callable[[Callable[[Any], None]], Any]):
        super().__init__()
        self.fn = fn
        self.signals = _Signals()
        self.setAutoDelete(False)   # lifetime is managed by the _live set below

    @Slot()
    def run(self) -> None:
        try:
            value = self.fn(self.signals.progress.emit)
        except BaseException as exc:   # noqa: BLE001 - reported to the UI, never swallowed
            exc.traceback_text = traceback.format_exc()   # type: ignore[attr-defined]
            self.signals.error.emit(exc)
        else:
            self.signals.result.emit(value)
        finally:
            self.signals.finished.emit()


_live: set[Task] = set()


def run_task(
    pool: QThreadPool,
    fn: Callable[[Callable[[Any], None]], Any],
    *,
    on_result: Callable[[Any], None] | None = None,
    on_error: Callable[[BaseException], None] | None = None,
    on_progress: Callable[[Any], None] | None = None,
    on_finished: Callable[[], None] | None = None,
) -> Task:
    task = Task(fn)
    if on_progress:
        task.signals.progress.connect(on_progress)
    if on_result:
        task.signals.result.connect(on_result)
    if on_error:
        task.signals.error.connect(on_error)
    if on_finished:
        task.signals.finished.connect(on_finished)
    # Keep the Python object (and its signal emitter) alive until its last signal is delivered.
    _live.add(task)
    task.signals.finished.connect(lambda: _live.discard(task))
    pool.start(task)
    return task
