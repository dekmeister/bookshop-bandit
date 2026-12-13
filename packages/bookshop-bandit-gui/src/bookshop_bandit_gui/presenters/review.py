"""Review queue: a spine crop beside its ranked candidates, driven from the keyboard."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from bookshop_bandit_core import locations, staging
from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import UsageError

from .base import Presenter, ScreenView, action, navigation

# Fields that may be adjusted on a candidate, and those asked for when entering by hand
CANDIDATE_FIELDS = ("title", "subtitle", "year", "format", "series", "series_index")
MANUAL_FIELDS = ("title", "authors", "isbn13", "year", "format", "series", "series_index")


NEEDS = {
    "candidate": "No book found. Pick a candidate, try another ISBN, or enter it by hand.",
    "lookup_failed": "The lookup failed (network?). Nothing was changed; try again later.",
    "location": "Choose a location first.",
}


@dataclass
class QueueRow:
    id: str
    title: str
    detail: str


@dataclass
class ItemView:
    id: str
    position: str  # "3 of 12"
    heading: str
    reasons: list[str]
    notes: list[str] = field(default_factory=list)
    crop: str | None = None
    overview: str | None = None
    can_retry: bool = False


@dataclass
class CandidateRow:
    number: int
    text: str


class ReviewView(ScreenView, Protocol):
    def show_queue(self, rows: list[QueueRow], selected: str | None) -> None: ...

    def show_item(self, item: ItemView | None) -> None: ...

    def show_candidates(self, rows: list[CandidateRow]) -> None: ...

    def show_locations(self, rows: list[tuple[str, str]], selected: str | None) -> None: ...

    def focus_location(self) -> None: ...

    def edit_form(self, title: str, values: dict[str, str]) -> dict[str, str] | None: ...


def _read_title(item: dict[str, Any]) -> str:
    given = item["input"]
    return (
        given.get("title")
        or given.get("isbn13")
        or given.get("raw_code")
        or (f"unreadable: {given['unreadable']}" if given.get("unreadable") else "untitled")
    )


def _candidate_text(c: dict[str, Any]) -> str:
    extra = ", ".join(str(x) for x in (c["year"], c["format"], c["isbn13"]) if x)
    authors = ", ".join(c["authors"]) or "unknown author"
    score = f"  {c['score']:.0%}" if c.get("score") is not None else ""
    return f"{c['title']} — {authors}" + (f" ({extra})" if extra else "") + score


class ReviewPresenter(Presenter):
    reads = ("stage list", "locations list")

    def __init__(self, *args: Any):
        super().__init__(*args)
        self.items: list[dict[str, Any]] = []
        self.index = 0
        self.location_id: str | None = None
        self._location_for: str | None = None  # the item location_id was set for

    @property
    def current(self) -> dict[str, Any] | None:
        return self.items[self.index] if self.items else None

    # -- drawing -------------------------------------------------------------------------
    def refresh(self) -> None:
        keep = self.current["id"] if self.current else None
        self.items = staging.list_items(self.app, "open")
        ids = [i["id"] for i in self.items]
        if keep in ids:
            self.index = ids.index(keep)
        else:  # it was resolved: the next item has moved up into its place
            self.index = min(self.index, max(len(ids) - 1, 0))
        self._show()

    def _show(self) -> None:
        item = self.current
        self.view.show_queue(
            [QueueRow(i["id"], _read_title(i), ", ".join(i["flags"])) for i in self.items],
            item["id"] if item else None,
        )
        places = [(x["id"], x["path"]) for x in locations.flat(self.app)]
        if item is None:
            self.location_id = self._location_for = None
            self.view.show_item(None)
            self.view.show_candidates([])
            self.view.show_locations(places, None)
            return
        if self._location_for != item["id"]:
            self._location_for = item["id"]
            self.location_id = next((i for i, p in places if p == item["location"]), None)
        given, photo = item["input"], item["photo"] or {}
        read = [", ".join(given.get("authors", [])), given.get("series"), given.get("notes")]
        notes = [x for x in read if x]
        if item["state"] == "pending":
            notes.append("The book lookup has not succeeded yet (network); retry when online.")
        self.view.show_item(
            ItemView(
                id=item["id"],
                position=f"{self.index + 1} of {len(self.items)}",
                heading=_read_title(item),
                reasons=item["flags"],
                notes=notes,
                crop=photo.get("crop"),
                overview=photo.get("overview"),
                can_retry=item["state"] == "pending",
            )
        )
        self.view.show_candidates(
            [CandidateRow(c["number"], _candidate_text(c)) for c in item["candidates"]]
        )
        self.view.show_locations(places, self.location_id)

    # -- navigation ------------------------------------------------------------------------
    @navigation
    def on_select(self, item_id: str) -> None:
        for n, item in enumerate(self.items):
            if item["id"] == item_id:
                self.index = n
                self._show()
                return
        self.view.show_message("That item is no longer waiting for review.")

    @navigation
    def on_skip(self) -> None:
        """Leave the item staged and move on."""
        if self.items:
            self.index = (self.index + 1) % len(self.items)
            self._show()

    @navigation
    def on_location(self, location_id: str | None) -> None:
        """Where the book will go when the item is resolved."""
        self.location_id = location_id

    @navigation
    def on_open_photo(self) -> None:
        if self.current and self.current["photo"]:
            self.shell.open_photo(self.current["photo"]["photo_id"])
        else:
            self.view.show_message("This item did not come from a photo.")

    # -- decisions ---------------------------------------------------------------------------
    @action("stage resolve", "--pick", "--location", "--confirm-duplicate")
    def on_pick(self, number: int) -> None:
        if self._candidate(number):
            self._resolve(pick=number)

    @action("stage resolve", "--pick", "--set")
    def on_edit(self, number: int = 1) -> None:
        """Accept a candidate with corrections; with no candidates, enter the book by hand."""
        item = self.current
        if item and not item["candidates"]:
            self.on_manual()
            return
        cand = self._candidate(number)
        if not cand:
            return
        before = {f: str(cand.get(f) or "") for f in CANDIDATE_FIELDS}
        after = self.view.edit_form(f"Correct candidate {number}", before)
        if after is not None:
            changed = {k: v for k, v in after.items() if v != before[k]}
            self._resolve(item, pick=number, set_fields=changed)

    @action("stage resolve", "--manual", "--set")
    def on_manual(self) -> None:
        item = self.current
        if not item:
            return
        given = item["input"]
        before = {f: str(given.get(f) or "") for f in MANUAL_FIELDS}
        before["authors"] = "; ".join(given.get("authors", []))
        after = self.view.edit_form("Enter the book by hand (authors separated by ;)", before)
        if after is not None:
            filled = {k: v for k, v in after.items() if v}
            self._resolve(item, manual=True, set_fields=filled)

    @action("stage resolve", "--isbn")
    def on_isbn(self) -> None:
        item = self.current
        if not item:
            return
        given = self.view.edit_form("Look up an ISBN", {"isbn": item["input"].get("isbn13", "")})
        if given and given["isbn"]:
            self._resolve(item, isbn=given["isbn"])

    @action("stage reject")
    def on_reject(self) -> None:
        item = self.current
        if item and self.view.confirm(f"Reject “{_read_title(item)}”? It will not be catalogued."):
            self._run(
                lambda app: staging.reject_item(app, item["id"]),
                lambda _res: self.view.show_message(f"Rejected {_read_title(item)}"),
            )

    @action("stage retry")
    def on_retry(self) -> None:
        self._run(
            staging.retry_pending,
            lambda res: self.view.show_message(f"Looked up {len(res)} waiting items"),
        )

    def _candidate(self, number: int) -> dict[str, Any] | None:
        if not self.current:
            return None
        for c in self.current["candidates"]:
            if c["number"] == number:
                return c
        self.view.show_message(f"There is no candidate {number}.")
        return None

    def _resolve(self, item: dict[str, Any] | None = None, **answer: Any) -> None:
        item = item or self.current
        if item["id"] == self._location_for:
            answer.setdefault("location", self.location_id)

        def command(app: App) -> dict[str, Any]:
            # A number means the candidate that was on screen, not whatever holds that place now
            if staging.view(app, item["id"])["candidates"] != item["candidates"]:
                raise UsageError("The candidates changed while you were looking; check them again.")
            return staging.resolve(app, item["id"], **answer)

        self._run(command, lambda res: self._resolved(item, answer, res))

    def _resolved(self, item: dict[str, Any], answer: dict[str, Any], res: dict[str, Any]) -> None:
        if res["status"] == "accepted":
            self.view.show_message(f"Added {_read_title(item)} to {res['location']}")
            return
        needs = res["needs_codes"]
        if needs == ["confirm_duplicate"]:
            held = res["duplicate"]
            places = [
                locations.path_of(self.app, c["location_id"]) or "no location"
                for c in held.get("copies", [])
            ]
            where = f" ({', '.join(places)})" if places else ""
            if self.view.confirm(f"{held['message']}{where}. Add another copy?"):
                self._resolve(item, **{**answer, "confirm_duplicate": True})
            return
        self.view.show_message(NEEDS[needs[0]], error=True)
        if needs[0] == "location":
            self.view.focus_location()
