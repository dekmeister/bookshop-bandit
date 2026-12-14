"""Locations: the tree of sites, rooms, cases and shelves, and the copies held there."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from bookshop_bandit_core import catalogue, locations
from bookshop_bandit_core.app import App

from .base import Presenter, ScreenView, action, navigation


@dataclass
class CopyRow:
    id: str
    title: str
    author: str
    edition: str
    location: str
    status: str
    has_isbn: bool = False


class LocationsView(ScreenView, Protocol):
    def show_tree(self, nodes: list[dict[str, Any]], selected: str | None) -> None: ...

    def show_copies(self, heading: str, rows: list[CopyRow]) -> None: ...

    def ask_text(self, question: str, initial: str = "") -> str | None: ...


class LocationsPresenter(Presenter):
    reads = ("locations list", "locations show")

    def __init__(self, *args: Any):
        super().__init__(*args)
        self.location_id: str | None = None  # None: copies with no location
        self._unplaced = False  # the user chose "no location", rather than nothing yet

    def refresh(self) -> None:
        tree = locations.tree(self.app)
        known = {x["id"] for x in locations.flat(self.app)}
        if self.location_id not in known and not self._unplaced:
            self.location_id = tree[0]["id"] if tree else None
        self.view.show_tree(tree, self.location_id)
        self._show_copies()

    def _show_copies(self) -> None:
        res = locations.contents(self.app, self.location_id)
        rows = [
            CopyRow(
                id=c["id"],
                title=c["title"],
                author=c["author"] or "",
                edition=", ".join(str(x) for x in (c["year"], c["format"]) if x),
                location=c["location"] or "",
                status=c["status"],
                has_isbn=c["managed"],
            )
            for c in res["copies"]
        ]
        count = "1 copy" if len(rows) == 1 else f"{len(rows)} copies"
        self.view.show_copies(f"{res['path'] or 'No location'} · {count}", rows)

    @navigation
    def on_select(self, location_id: str | None) -> None:
        self.location_id = location_id
        self._unplaced = location_id is None
        self._show_copies()

    @navigation
    def on_open_copy(self, copy_id: str) -> None:
        self.shell.open_record(copy_id)

    @action("move", "--location")
    def on_move(self, copy_ids: list[str], location_id: str) -> None:
        if not copy_ids:
            return

        def command(app: App) -> str:
            with app.write():  # all of the selection moves, or none of it
                for cid in copy_ids:
                    res = catalogue.move(app, cid, location_id)
            return res["location"]

        self._run(command, lambda path: self.view.show_message(f"Moved {len(copy_ids)} to {path}"))

    @action("locations add")
    def on_add(self, parent_id: str | None) -> None:
        parent = locations.path_of(self.app, parent_id)
        name = self.view.ask_text(f"New location in {parent}:" if parent else "New site:")
        if name:
            path = f"{parent}/{name}" if parent else name
            self._run(
                lambda app: locations.add(app, path),
                lambda res: self.view.show_message(f"Added {res['path']}"),
            )

    @action("locations rename")
    def on_rename(self, location_id: str) -> None:
        old = (locations.path_of(self.app, location_id) or "").rpartition("/")[2]
        name = self.view.ask_text("Rename to:", old)
        if name and name != old:
            self._run(
                lambda app: locations.rename(app, location_id, name),
                lambda res: self.view.show_message(f"Renamed to {res['path']}"),
            )

    @action("locations alias")
    def on_alias(self, location_id: str) -> None:
        name = self.view.ask_text("Also known as:")
        if name:
            self._run(
                lambda app: locations.alias(app, location_id, name),
                lambda res: self.view.show_message(
                    f"{res['path']} is also: {', '.join(res['aliases'])}"
                ),
            )
