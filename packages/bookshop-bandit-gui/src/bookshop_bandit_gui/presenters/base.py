"""What every presenter shares: running commands, refreshing, and the CLI parity record.

User events arrive as ``on_*`` methods. Each is either an ``@action`` (it changes
the catalogue, and names the CLI command that does the same) or ``@navigation``
(it only changes what is on screen). tests/test_m6_parity.py holds them to that.
"""

from __future__ import annotations

import functools
import sqlite3
from typing import Any, Callable, Protocol

from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import BookshopBanditError


class Runner(Protocol):
    """Runs a command against its own ``App`` and reports back on the caller's thread."""

    def submit(
        self,
        command: Callable[[App], Any],
        done: Callable[[Any], None],
        failed: Callable[[Exception], None],
    ) -> None: ...


class ScreenView(Protocol):
    """The part of a view every screen has."""

    def show_message(self, text: str, *, error: bool = False) -> None: ...

    def set_busy(self, busy: bool) -> None: ...

    def confirm(self, question: str) -> bool: ...


def _event(fn: Callable) -> Callable:
    """Errors raised while handling a user event become a message, never a crash."""

    @functools.wraps(fn)
    def handler(self, *args: Any, **kw: Any) -> None:
        try:
            fn(self, *args, **kw)
        except (BookshopBanditError, sqlite3.Error) as e:
            self.view.show_message(error_text(e), error=True)

    return handler


def action(command: str, *options: str) -> Callable[[Callable], Callable]:
    """A user event that changes the catalogue; ``command`` is its CLI equivalent."""

    def wrap(fn: Callable) -> Callable:
        handler = _event(fn)
        handler.cli = (command, options)
        return handler

    return wrap


def navigation(fn: Callable) -> Callable:
    """A user event that changes only what is shown."""
    handler = _event(fn)
    handler.cli = None
    return handler


def error_text(e: Exception) -> str:
    return e.message if isinstance(e, BookshopBanditError) else f"{type(e).__name__}: {e}"


LABELS = {
    "isbn": "ISBN",
    "isbn13": "ISBN-13",
    "isbn10": "ISBN-10",
    "ol_work_key": "Open Library work",
    "ol_author_key": "Open Library author",
    "ol_series_key": "Open Library series",
    "wikidata_qid": "Wikidata ID",
    "cover_url": "Cover URL",
    "series_index": "Number in series",
}


def field_label(name: str) -> str:
    return LABELS.get(name) or name.replace("_", " ").capitalize()


class Presenter:
    reads: tuple[str, ...] = ()  # CLI commands that return what this screen shows

    def __init__(self, app: App, view: Any, runner: Runner, shell: Any):
        self.app = app  # this thread's connection: reads only
        self.view = view
        self.runner = runner
        self.shell = shell
        self.busy = False
        self._seen = -1  # event-log position the screen was last drawn from

    def refresh(self) -> None:
        """Re-read and redraw, keeping the user's place."""
        raise NotImplementedError

    def reload(self) -> None:
        self._seen = self.app.events_position()  # before reading, so nothing is missed
        self.refresh()

    def sync(self) -> None:
        """Reload only if the catalogue changed since this screen was drawn."""
        if not self.busy and self.app.events_position() != self._seen:
            self.reload()

    def _run(
        self, command: Callable[[App], Any], done: Callable[[Any], None] | None = None
    ) -> None:
        """Run a write (or anything slow) off this thread; one at a time per screen."""
        if self.busy:
            self.view.show_message("Still working on the last change.")
            return
        self._set_busy(True)

        def finished(result: Any) -> None:
            self._set_busy(False)
            self._redraw()
            if done:
                done(result)

        def failed(e: Exception) -> None:
            self._set_busy(False)
            self._redraw()
            self.view.show_message(error_text(e), error=True)

        self.runner.submit(command, finished, failed)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.view.set_busy(busy)

    def _redraw(self) -> None:
        try:
            self.reload()
        except (BookshopBanditError, sqlite3.Error) as e:
            self.view.show_message(error_text(e), error=True)
