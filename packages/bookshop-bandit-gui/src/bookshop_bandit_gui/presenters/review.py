"""Review queue: a spine crop beside its ranked candidates, driven from the keyboard."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Protocol

from bookshop_bandit_core import locations, photos, staging
from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import NotFound, UsageError
from bookshop_bandit_core.isbn import book_url, google_books_url, openlibrary_url

from .base import Presenter, ScreenView, action, navigation
from .catalogue import Shot

# Fields that may be adjusted on a candidate, and those asked for when entering by hand
CANDIDATE_FIELDS = ("title", "subtitle", "year", "format", "series", "series_index")
MANUAL_FIELDS = ("title", "authors", "isbn13", "year", "format", "series", "series_index")


NEEDS = {
    "candidate": "No book found. Pick a candidate, try another ISBN, or enter it by hand.",
    "lookup_failed": "The lookup failed (network?). Nothing was changed; try again later.",
    "location": "Choose a location first.",
}

# Why a book was left in the queue when several were added at once
HELD = {
    "candidate": "with no candidate",
    "lookup_failed": "not looked up (network?)",
    "location": "without a location",
    "confirm_duplicate": "possibly already held",
    "changed": "with new candidates to check",
}


# How far to trust a match score: click yes, look twice, probably not
SURE = 0.95
UNSURE = 0.75


@dataclass
class QueueRow:
    id: str
    title: str
    detail: str
    match: float | None = None  # the best candidate's score; None: no candidates yet
    confidence: str = "none"  # sure | unsure | unlikely | none
    has_isbn: bool = False


@dataclass
class Context:
    path: str  # the whole photo
    quad: tuple[tuple[float, float], ...]  # the item's edges, in photo pixels
    photo_id: str = ""
    region: int = 0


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
    context: Context | None = None
    count: int = 1  # more than one: several are selected and only the number is shown
    can_be_held: bool = False  # it may be a copy already held, seen again on its photo


@dataclass
class IsbnLink:
    isbn: str
    url: str
    google_url: str
    openlibrary_url: str


@dataclass
class CandidateRow:
    number: int
    text: str
    detail: str = ""
    match: float | None = None
    confidence: str = "none"
    isbns: list[IsbnLink] = field(default_factory=list)
    any_edition: bool = False  # the ISBNs are of the work's editions, not of one book


@dataclass
class Comparison:
    """A book beside the held copies it may be, each where it stands on its shelf photo, so
    that a person can tell whether it is one of them seen again or another copy."""

    question: str
    this: Shot | None  # the book under review; None: it was not seen on a photo
    others: list[Shot]  # each copy as last photographed; an empty path: never photographed
    same: list[bool]  # whether the book may be each of the others, seen again
    another: str | None = None  # the answer that it is none of them, when that is offered


class ReviewView(ScreenView, Protocol):
    def show_queue(
        self, rows: list[QueueRow], current: str | None, *, selected: list[str] = ()
    ) -> None: ...

    def show_order(self, column: str | None, descending: bool) -> None: ...

    def show_item(self, item: ItemView | None) -> None: ...

    def show_candidates(self, rows: list[CandidateRow]) -> None: ...

    def show_locations(self, rows: list[tuple[str, str]], selected: str | None) -> None: ...

    def focus_location(self) -> None: ...

    def choose(self, question: str, options: list[str]) -> int | None: ...

    def edit_form(self, title: str, values: dict[str, str]) -> dict[str, str] | None: ...

    def compare(self, ask: Comparison) -> int | None:
        """The number of the other copy it is, -1 for ``another``, None to decide later."""


def _read_title(item: dict[str, Any]) -> str:
    given = item["input"]
    return (
        given.get("title")
        or given.get("isbn13")
        or given.get("raw_code")
        or (f"unreadable: {given['unreadable']}" if given.get("unreadable") else "untitled")
    )


def confidence(score: float | None) -> str:
    if score is None:
        return "none"
    return "sure" if score >= SURE else "unsure" if score >= UNSURE else "unlikely"


def _best(item: dict[str, Any]) -> float | None:
    return max((c["score"] or 0.0 for c in item["candidates"]), default=None)


def _isbns(c: dict[str, Any]) -> list[str]:
    return [c["isbn13"]] if c["isbn13"] else c.get("work_isbns", [])


def _queue_row(item: dict[str, Any]) -> QueueRow:
    top = item["candidates"][0] if item["candidates"] else None
    best = _best(item)
    return QueueRow(
        item["id"],
        _read_title(item),
        ", ".join(item["flags"]),
        best,
        confidence(best),
        bool(item["input"].get("isbn13") or (top and _isbns(top))),
    )


def _candidate_row(c: dict[str, Any]) -> CandidateRow:
    authors = ", ".join(c["authors"]) or "unknown author"
    provider = c.get("provider")
    return CandidateRow(
        c["number"],
        f"{c['title']} — {authors}",
        ", ".join(str(x) for x in (c["year"], c["format"]) if x),
        c.get("score"),
        confidence(c.get("score")),
        [
            IsbnLink(i, book_url(i, provider), google_books_url(i), openlibrary_url(i))
            for i in _isbns(c)[:3]
        ],
        not c["isbn13"],
    )


class ReviewPresenter(Presenter):
    reads = ("stage list", "locations list", "photos show", "show")

    def __init__(self, *args: Any):
        super().__init__(*args)
        self.items: list[dict[str, Any]] = []
        self.index = 0
        self.selected: set[str] = set()
        self.chosen: dict[str, str] = {}  # item id -> location chosen for it
        self.order: tuple[str, bool] | None = None  # (column, descending); None: oldest first

    @property
    def current(self) -> dict[str, Any] | None:
        return self.items[self.index] if self.items else None

    @property
    def selection(self) -> list[dict[str, Any]]:
        """What the next decision applies to, in queue order."""
        if len(self.selected) > 1:
            return [i for i in self.items if i["id"] in self.selected]
        return [self.current] if self.current else []

    @property
    def location_id(self) -> str | None:
        return self._location_of(self.current) if self.current else None

    def _location_of(self, item: dict[str, Any]) -> str | None:
        if item["id"] in self.chosen:
            return self.chosen[item["id"]]
        return next(
            (x["id"] for x in locations.flat(self.app) if x["path"] == item["location"]), None
        )

    # -- drawing -------------------------------------------------------------------------
    def refresh(self) -> None:
        keep = self.current["id"] if self.current else None
        self.items = self._ordered(staging.list_items(self.app, "open"))
        ids = [i["id"] for i in self.items]
        if keep in ids:
            self.index = ids.index(keep)
        else:  # it was resolved: the next item has moved up into its place
            self.index = min(self.index, max(len(ids) - 1, 0))
        live = self.selected & set(ids)
        if len(live) == 1 and len(self.selected) > 1:  # the one left over from several
            self.index = ids.index(next(iter(live)))
        self.selected = live
        self._show()

    def _ordered(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        items = sorted(items, key=lambda i: i["number"])
        if self.order:
            column, descending = self.order
            keys = {
                "match": lambda i: -1.0 if _best(i) is None else _best(i),
                "book": lambda i: _read_title(i).casefold(),
            }
            items.sort(key=keys[column], reverse=descending)
        return items

    def _show(self) -> None:
        item = self.current
        if len(self.selected) <= 1:
            self.selected = {item["id"]} if item else set()
        self.view.show_queue(
            [_queue_row(i) for i in self.items],
            item["id"] if item else None,
            selected=[i["id"] for i in self.selection],
        )
        places = [(x["id"], x["path"]) for x in locations.flat(self.app)]
        if item is None:
            self.view.show_item(None)
            self.view.show_candidates([])
            self.view.show_locations(places, None)
            return
        chosen = {self._location_of(i) for i in self.selection}
        where = chosen.pop() if len(chosen) == 1 else None
        if len(self.selected) > 1:
            count = len(self.selected)
            self.view.show_item(
                ItemView(item["id"], "", f"{count} books selected", [], count=count)
            )
            self.view.show_candidates([])
            self.view.show_locations(places, where)
            return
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
                context=self._context(photo),
                can_be_held="POSSIBLE_DUPLICATE" in item["flags"]
                and photo.get("region") is not None,
            )
        )
        self.view.show_candidates([_candidate_row(c) for c in item["candidates"]])
        self.view.show_locations(places, where)

    def _context(self, photo: dict[str, Any]) -> Context | None:
        """Where on its shelf photo the item is."""
        if photo.get("region") is None:
            return None
        try:
            shown = photos.show_photo(self.app, photo["photo_id"])
        except NotFound:
            return None
        for r in shown["regions"]:
            if r["index"] == photo["region"]:
                return Context(
                    shown["path"],
                    tuple((x, y) for x, y in r["quad"]),
                    photo["photo_id"],
                    photo["region"],
                )
        return None

    def _comparison(
        self,
        item: dict[str, Any],
        copies: list[tuple[str, str | None]],
        question: str,
        another: str | None = None,
    ) -> Comparison | None:
        """``copies``: (id, location path) of each held copy the item may be. None when there
        is no photo to compare."""
        photo = item["photo"] or {}
        here = self._context(photo)
        this = None
        if here:
            this = Shot(f"This book, at {item['location'] or 'no location'}", here.path, here.quad)
        others, same = [], []
        for n, (copy_id, where) in enumerate(copies, 1):
            seen = photos.of_copy(self.app, copy_id)
            label = f"{n}. Held at {where or 'no location'}"
            if not seen:
                others.append(Shot(f"{label}: never photographed", "", ()))
                same.append(this is not None)
                continue
            last = seen[0]
            in_this = any(s["photo_id"] == photo.get("photo_id") for s in seen)
            label += ": in this photo too" if in_this else f": photographed {last['taken_at'][:10]}"
            others.append(Shot(label, last["path"], tuple((x, y) for x, y in last["quad"])))
            same.append(this is not None and not in_this)
        if this is None and not any(o.path for o in others):
            return None
        return Comparison(question, this, others, same, another)

    # -- navigation ------------------------------------------------------------------------
    @navigation
    def on_select(self, item_id: str, selected: list[str] | None = None) -> None:
        """``item_id`` has the focus; ``selected`` is everything highlighted."""
        for n, item in enumerate(self.items):
            if item["id"] == item_id:
                self.index = n
                self.selected = set(selected or [item_id])
                self._show()
                return
        self.view.show_message("That item is no longer waiting for review.")

    @navigation
    def on_sort(self, column: str) -> None:
        """A header was clicked: one way, the other way, then oldest first again."""
        first = column == "match"  # the likeliest first; titles from A
        if not self.order or self.order[0] != column:
            self.order = (column, first)
        elif self.order[1] == first:
            self.order = (column, not first)
        else:
            self.order = None
        keep = self.current["id"] if self.current else None
        self.items = self._ordered(self.items)
        if keep:
            self.index = [i["id"] for i in self.items].index(keep)
        self.view.show_order(*(self.order or (None, False)))
        self._show()

    @action("photos outline", "--quad")
    def on_outline(self, quad: list[tuple[float, float]]) -> None:
        """A corner of the item's outline on its shelf photo was dragged."""
        item = self.current
        where = self._context(item["photo"] or {}) if item and self._one() else None
        if where is None:
            return
        self._run(
            lambda app: photos.set_outline(app, where.photo_id, where.region, quad),
            lambda _res: self.view.show_message("Outline saved"),
        )

    @navigation
    def on_skip(self) -> None:
        """Leave the item staged and move on."""
        if self.items and self._one():
            self.index = (self.index + 1) % len(self.items)
            self.selected = set()
            self._show()

    @navigation
    def on_location(self, location_id: str | None) -> None:
        """Where the selected books will go when they are resolved."""
        for item in self.selection:
            if location_id:
                self.chosen[item["id"]] = location_id
            else:
                self.chosen.pop(item["id"], None)

    @navigation
    def on_open_photo(self) -> None:
        if not self._one():
            return
        if self.current and self.current["photo"]:
            self.shell.open_photo(self.current["photo"]["photo_id"])
        else:
            self.view.show_message("This item did not come from a photo.")

    # -- decisions ---------------------------------------------------------------------------
    @action("stage resolve", "--pick", "--location", "--confirm-duplicate", "--same-copy", "--copy")
    def on_pick(self, number: int) -> None:
        if self._one() and self._candidate(number):
            self._resolve(pick=number)

    @action("stage resolve", "--same-copy", "--pick", "--copy")
    def on_same_copy(self, number: int = 1) -> None:
        """Not another copy: the one already held, seen again on this photo."""
        item = self.current
        if not item or not self._one():
            return
        link = item.get("link") or {}
        if link.get("target") == "item":  # seen before as a book still waiting in staging

            def linked(app: App) -> dict[str, Any]:
                return staging.resolve(app, item["id"], same_copy=True)

            where = link.get("from") or "no location"
            self._run(
                linked,
                lambda res: self.view.show_message(
                    f"Seen again: {_read_title(item)}, as the book staged at {where}"
                ),
            )
            return
        if not self._candidate(number):
            return
        copies = staging.seen_again_choices(self.app, item["id"], number)
        n = 0
        if len(copies) > 1:
            pairs = [(c["copy_id"], c["location"]) for c in copies]
            ask = self._comparison(item, pairs, "Which copy is it?")
            if ask:
                n = self.view.compare(ask)
            else:
                n = self.view.choose(
                    "Which copy is it?", [c["location"] or "no location" for c in copies]
                )
        if n is None or n < 0:
            return
        self._seen_again(item, copies[n]["copy_id"])

    def _seen_again(self, item: dict[str, Any], copy_id: str) -> None:
        """Settle the item as held copy ``copy_id``, photographed again."""

        def command(app: App) -> dict[str, Any]:
            return staging.resolve(app, item["id"], same_copy=True, copy_id=copy_id)

        def done(res: dict[str, Any]) -> None:
            where = locations.path_of(
                self.app,
                self.app.db.scalar(
                    "SELECT location_id FROM copies WHERE id = ?", (res["copy_id"],)
                ),
            )
            self.view.show_message(f"Seen again: {_read_title(item)}, at {where or 'no location'}")

        self._run(command, done)

    @action("stage resolve", "--pick", "--set")
    def on_edit(self, number: int = 1) -> None:
        """Accept a candidate with corrections; with no candidates, enter the book by hand."""
        if not self._one():
            return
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
        if not item or not self._one():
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
        if not item or not self._one():
            return
        given = self.view.edit_form("Look up an ISBN", {"isbn": item["input"].get("isbn13", "")})
        if given and given["isbn"]:
            self._resolve(item, isbn=given["isbn"])

    @action("stage reject")
    def on_reject(self) -> None:
        if len(self.selected) > 1:
            self._reject_all([i["id"] for i in self.selection])
            return
        item = self.current
        if item and self.view.confirm(f"Reject “{_read_title(item)}”? It will not be catalogued."):
            self._run(
                lambda app: staging.reject_item(app, item["id"]),
                lambda _res: self.view.show_message(f"Rejected {_read_title(item)}"),
            )

    def _reject_all(self, ids: list[str]) -> None:
        if not self.view.confirm(f"Reject {len(ids)} books? They will not be catalogued."):
            return

        def command(app: App) -> int:
            with app.write():
                waiting = [i for i in ids if staging.view(app, i)["status"] == "staged"]
                for item_id in waiting:
                    staging.reject_item(app, item_id)
            return len(waiting)

        self._run(command, lambda count: self.view.show_message(f"Rejected {count} books"))

    @action("stage resolve", "--pick", "--location")
    def on_accept_all(self) -> None:
        """Add every selected book as its first candidate; any that needs an answer stays."""
        batch = [(i, self._location_of(i)) for i in self.selection]
        if len(batch) < 2:
            return
        if not self.view.confirm(f"Add {len(batch)} books, each as its first candidate?"):
            return

        def command(app: App) -> tuple[int, Counter]:
            added, held = 0, Counter()
            for item, place in batch:
                try:
                    now = staging.view(app, item["id"])
                    if now["status"] != "staged":
                        continue  # settled elsewhere
                    if now["candidates"] != item["candidates"]:
                        held["changed"] += 1
                    elif not item["candidates"]:
                        held["candidate"] += 1
                    else:
                        res = staging.resolve(app, item["id"], pick=1, location=place)
                        if res["status"] == "accepted":
                            added += 1
                        else:
                            held[res["needs_codes"][0]] += 1
                except (NotFound, UsageError) as e:
                    held[e.message] += 1
            return added, held

        def done(result: tuple[int, Counter]) -> None:
            added, held = result
            text = f"Added {added} books"
            if held:
                why = ", ".join(f"{n} {HELD.get(code, f'({code})')}" for code, n in held.items())
                text += f"; left {sum(held.values())}: {why}"
            self.view.show_message(text, error=bool(held))

        self._run(command, done)

    @action("stage retry")
    def on_retry(self) -> None:
        self._run(
            staging.retry_pending,
            lambda res: self.view.show_message(f"Looked up {len(res)} waiting items"),
        )

    def _one(self) -> bool:
        """Most decisions are about one book."""
        if len(self.selected) <= 1:
            return True
        self.view.show_message(f"{len(self.selected)} books are selected; select one to do that.")
        return False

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
        answer.setdefault("location", self._location_of(item))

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
            ask = self._comparison(
                item,
                [(c["id"], p) for c, p in zip(held.get("copies", []), places)],
                f"{held['message']}. Is this book one of these, photographed again,"
                " or another copy?",
                "Another copy",
            )
            if ask is None:  # no photo of either: nothing to compare
                where = f" ({', '.join(places)})" if places else ""
                if self.view.confirm(f"{held['message']}{where}. Add another copy?"):
                    self._resolve(item, **{**answer, "confirm_duplicate": True})
                return
            n = self.view.compare(ask)
            if n == -1:
                self._resolve(item, **{**answer, "confirm_duplicate": True})
            elif n is not None:
                self._seen_again(item, held["copies"][n]["id"])
            return
        self.view.show_message(NEEDS[needs[0]], error=True)
        if needs[0] == "location":
            self.view.focus_location()
