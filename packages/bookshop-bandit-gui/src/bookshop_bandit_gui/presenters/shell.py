"""The window around the screens: which one is showing, polling, and jumps between them."""

from __future__ import annotations

import sqlite3
from typing import Protocol

from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import BookshopBanditError

from .base import Presenter, error_text


class ShellView(Protocol):
    def show_screen(self, name: str) -> None: ...

    def show_message(self, text: str, *, error: bool = False) -> None: ...


class ShellPresenter:
    def __init__(self, app: App, view: ShellView):
        self.app = app
        self.view = view
        self.screens: dict[str, Presenter] = {}
        self.current: str | None = None

    @property
    def title(self) -> str:
        return f"{self.app.instance['display_name']} — bookshop-bandit"

    def activate(self, name: str) -> None:
        """A screen came to the front; it catches up with anything it missed."""
        self.current = name
        self._sync()

    def tick(self) -> None:
        """Every few seconds: pick up changes made by an agent or the timer."""
        self._sync()

    def reload(self) -> None:
        """Redraw the screen in front, whether or not anything changed."""
        screen = self.screens.get(self.current)
        if screen and not screen.busy:
            try:
                screen.reload()
            except (BookshopBanditError, sqlite3.Error) as e:
                self.view.show_message(error_text(e), error=True)

    def _sync(self) -> None:
        if self.current is None:
            return
        try:
            self.screens[self.current].sync()
        except (BookshopBanditError, sqlite3.Error) as e:
            self.view.show_message(error_text(e), error=True)

    # -- jumps between screens ---------------------------------------------------------
    def _go(self, name: str) -> Presenter:
        self.view.show_screen(name)
        if self.current != name:  # a view that does not call back on change
            self.activate(name)
        return self.screens[name]

    def open_item(self, item_id: str) -> None:
        self._go("review").on_select(item_id)

    def open_record(self, entity_id: str) -> None:
        self._go("catalogue").on_open(entity_id)

    def open_photo(self, photo_id: str) -> None:
        self._go("photo").on_select(photo_id)
