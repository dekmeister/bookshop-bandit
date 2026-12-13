"""Runs commands on one worker thread, so lookups and lock waits never freeze the window."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal, Slot

from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import BookshopBanditError

log = logging.getLogger(__name__)


class QtRunner(QObject):
    """One thread with its own ``App``: SQLite connections stay on the thread that made them."""

    _finished = Signal(object, object)

    def __init__(self, root: Path):
        super().__init__()
        self._root = root
        self._app: App | None = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bookshop-bandit-gui")
        self._finished.connect(self._deliver)  # queued: emitted from the worker thread

    def submit(
        self,
        command: Callable[[App], Any],
        done: Callable[[Any], None],
        failed: Callable[[Exception], None],
    ) -> None:
        self._pool.submit(self._work, command, done, failed)

    def _work(self, command, done, failed) -> None:
        try:
            if self._app is None:
                self._app = App.open(self._root, source="gui")
            result = command(self._app)
        except Exception as e:  # noqa: BLE001 - every failure has to reach the user
            if not isinstance(e, BookshopBanditError):
                log.exception("command failed")
            self._finished.emit(failed, e)
        else:
            self._finished.emit(done, result)

    @Slot(object, object)
    def _deliver(self, callback: Callable[[Any], None], value: Any) -> None:
        callback(value)

    def close(self) -> None:
        """Let a command in progress finish (it may be mid-write), then close."""
        self._finished.disconnect(self._deliver)

        def finish() -> None:
            if self._app is not None:
                self._app.close()

        self._pool.submit(finish)
        self._pool.shutdown(wait=True)
