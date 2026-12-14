"""Reconciling photo sightings with what is already known (reshoots, moves, second copies).

Every book read from a photo is a sighting. Before it becomes a new copy, it is compared
with the held copies and the open staged items of the same book, wherever and whenever they
were seen:

- the same book at the same place is a **reshoot**: another sighting of that copy or item
- the same book somewhere else is a **move**
- the same book in the same photo, or with evidence of another edition (another ISBN,
  publisher mark or issue number), is a possible **second copy**, asked about.

Whether a reshoot or a move is linked without a person is policy (``[reconcile] reshoot``
and ``moved``: ``auto`` or ``ask``). A wrong link merges two real copies, which nothing
would flag later; a wrong split leaves a duplicate that is asked about. So only positive
evidence links, and anything contradictory is a question.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from . import areas, locations
from .app import App
from .matching import work_keys_of
from .normalise import fold, normalise_title, surname
from .providers.base import Candidate

KINDS = ("reshoot", "moved")
POLICIES = ("auto", "ask")
DEFAULT_POLICY = {"reshoot": "auto", "moved": "ask"}
OPEN = ("pending", "needs_input")


def policy(app: App, kind: str) -> str:
    """``auto`` or ``ask`` for a kind of link. Anything unrecognised asks."""
    value = app.config.get(f"reconcile.{kind}", DEFAULT_POLICY[kind])
    return value if value in POLICIES else "ask"


@dataclass
class Other:
    """A held copy or an open staged item that may be the same book as a sighting."""

    target: str  # "copy" or "item"
    id: str
    location_id: str | None
    photo_ids: set[str] = field(default_factory=set)
    isbns: set[str] = field(default_factory=set)
    marks: set[str] = field(default_factory=set)
    titles: list[str] = field(default_factory=list)
    title: str | None = None


def _reading_numbers(title: str | None) -> frozenset[str]:
    """Issue or volume numbers in a title: Granta 161 and Granta 191 are not one book,
    though a provider may give them one work record."""
    return frozenset(re.findall(r"\d+", fold(title or "")))


def _mark(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(text or ""))


def _marks_differ(a: set[str], b: set[str]) -> bool:
    """Both spines show a publisher mark, and no mark of one is part of one of the other."""
    if not a or not b:
        return False
    return not any(x in y or y in x for x in a for y in b)


def _numbers_differ(a: list[str], b: list[str]) -> bool:
    na = {n for t in a if (n := _reading_numbers(t))}
    nb = {n for t in b if (n := _reading_numbers(t))}
    return bool(na and nb and not na & nb)


def same_place(app: App, a: str | None, b: str | None) -> bool:
    """One location is the other, or inside it: "the attic" and "a shelf in the attic"."""
    if not a or not b:
        return False
    return a == b or a in locations.descendants(app, b) or b in locations.descendants(app, a)


def _raw_location(app: App, raw: dict[str, Any]) -> str | None:
    if not raw.get("location_by_hand") and raw.get("photo_id") and raw.get("region") is not None:
        found = areas.location_at(app, raw["photo_id"], raw["region"])
        if found:
            return found
    return raw.get("location_id")


def _top_keys(cands_json: str, floor: float) -> frozenset[str] | None:
    cands = json.loads(cands_json)
    if not cands or (cands[0].get("score") or 0) < floor:
        return None
    top = cands[0]
    first = top["authors"][0]["name"] if top.get("authors") else None
    return frozenset(work_keys_of(top["title"], first, top.get("ol_work_key")))


def _same_reading(raw: dict[str, Any], title: str | None, authors: list[str]) -> bool:
    """The same title and an author's surname were read from both spines."""
    if not title or not authors or not raw.get("title") or not raw.get("authors"):
        return False
    return normalise_title(raw["title"]) == normalise_title(title) and bool(
        {surname(a) for a in authors} & {surname(a) for a in raw["authors"]}
    )


def _copy(app: App, c: dict[str, Any]) -> Other:
    """A held copy, with what its sightings read."""
    o = Other("copy", c["id"], c["location_id"])
    isbn = app.db.scalar(
        "SELECT e.isbn13 FROM copies c JOIN editions e ON e.id = c.edition_id WHERE c.id = ?",
        (c["id"],),
    )
    if isbn:
        o.isbns.add(isbn)
    o.title = app.db.scalar(
        "SELECT w.title FROM copies c JOIN editions e ON e.id = c.edition_id"
        " JOIN works w ON w.id = e.work_id WHERE c.id = ?",
        (c["id"],),
    )
    for s in areas.sightings(app, c["id"]):
        o.photo_ids.add(s["photo_id"])
    for r in app.db.all("SELECT raw FROM ingest_items WHERE copy_id = ?", (c["id"],)):
        _add_reading(o, json.loads(r["raw"]))
    return o


def _add_reading(o: Other, raw: dict[str, Any]) -> None:
    if raw.get("photo_id"):
        o.photo_ids.add(raw["photo_id"])
    if raw.get("isbn13"):
        o.isbns.add(raw["isbn13"])
    if raw.get("publisher_mark") and _mark(raw["publisher_mark"]):
        o.marks.add(_mark(raw["publisher_mark"]))
    if raw.get("title"):
        o.titles.append(raw["title"])


def _item(app: App, r: Any, raw: dict[str, Any]) -> Other:
    """An open staged item, with the items already linked to it."""
    o = Other("item", r["id"], _raw_location(app, raw))
    _add_reading(o, raw)
    o.title = raw.get("title")
    for f in app.db.all(
        "SELECT raw FROM ingest_items WHERE status = 'linked'"
        " AND json_extract(resolution, '$.link.item_id') = ?",
        (r["id"],),
    ):
        _add_reading(o, json.loads(f["raw"]))
    return o


def _others(
    app: App,
    *,
    held: list[dict[str, Any]],
    item_id: str | None,
    isbn13: str | None,
    chosen: Candidate | None,
    title: str | None,
    authors: list[str],
) -> list[Other]:
    """Held copies of the book, and older open items of it (older, so that an item is only
    ever linked to one staged before it, and the earliest stays the one asked about)."""
    out = [_copy(app, c) for c in held]
    floor = app.config.threshold("match.plausible_threshold", 0.7)
    keys = (
        frozenset(
            work_keys_of(
                chosen.title, chosen.authors[0].name if chosen.authors else None, chosen.ol_work_key
            )
        )
        if chosen
        else None
    )
    own = (
        app.db.one("SELECT created FROM ingest_items WHERE id = ?", (item_id,)) if item_id else None
    )
    rows = app.db.all(
        "SELECT id, raw, candidates, created FROM ingest_items WHERE status IN ('pending', 'needs_input')"
        " ORDER BY created, id"
    )
    for r in rows:
        if item_id and (
            r["id"] == item_id or (own and (r["created"], r["id"]) > (own["created"], item_id))
        ):
            continue
        raw = json.loads(r["raw"])
        other_keys = _top_keys(r["candidates"], floor) if chosen else None
        same = (
            (isbn13 and raw.get("isbn13") == isbn13)
            or (keys and other_keys and keys & other_keys)
            or _same_reading(raw, title, authors)
        )
        if same:
            out.append(_item(app, r, raw))
    return out


def match(
    app: App,
    *,
    item_id: str | None,
    photo_id: str,
    location_id: str | None,
    isbn13: str | None,
    chosen: Candidate | None,
    title: str | None,
    authors: list[str],
    publisher_mark: str | None,
    held: list[dict[str, Any]],
    not_same: list[str],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Compare a photo sighting with the copies and items of the same book.

    Returns ``(link, conflict)``: a proposed link (``kind`` reshoot or moved, ``target``
    copy or item, its ``id``, ``evidence``), or why it may be a second copy (``reason``,
    ``message``, the ``copies`` or ``item_id`` concerned). Both are None for a new book.
    """
    others = [
        o
        for o in _others(
            app,
            held=held,
            item_id=item_id,
            isbn13=isbn13,
            chosen=chosen,
            title=title,
            authors=authors,
        )
        if o.id not in not_same  # a person said it is not that one
    ]
    if not others:
        return None, None
    marks = {_mark(publisher_mark)} if _mark(publisher_mark) else set()
    ok: list[Other] = []
    conflicts: list[tuple[Other, str, str]] = []
    for o in others:
        if photo_id in o.photo_ids:
            conflicts.append((o, "same_photo", "seen twice in this photo"))
        elif isbn13 and o.isbns and isbn13 not in o.isbns:
            conflicts.append((o, "other_isbn", "another ISBN"))
        elif _marks_differ(marks, o.marks):
            conflicts.append((o, "other_publisher", "another publisher on the spine"))
        elif _numbers_differ([title] if title else [], o.titles):
            conflicts.append((o, "other_number", "another issue or volume number"))
        else:
            ok.append(o)
    here = [o for o in ok if same_place(app, location_id, o.location_id)]
    pick: tuple[str, Other] | None = None
    if len(here) == 1:
        pick = ("reshoot", here[0])
    elif not here and len(ok) == 1:
        pick = ("moved", ok[0])
    if pick:
        kind, o = pick
        evidence = ["same_isbn" if isbn13 and isbn13 in o.isbns else "same_book"]
        evidence.append("same_place" if kind == "reshoot" else "other_place")
        link = {
            "kind": kind,
            "target": o.target,
            "id": o.id,
            "from_id": o.location_id,
            "from": locations.path_of(app, o.location_id),
            "title": o.title,
            "evidence": evidence,
        }
        return link, None
    if ok:
        reason, message = "several", "several copies or staged items of this book"
    else:
        _o, reason, message = conflicts[0]
    conflict = {
        "reason": f"second_copy_{reason}",
        "message": message,
        "copies": [
            {"id": o.id, "location": locations.path_of(app, o.location_id)}
            for o in others
            if o.target == "copy"
        ],
        "items": [o.id for o in others if o.target == "item"],
    }
    if conflict["items"]:
        conflict["item_id"] = conflict["items"][0]
    return None, conflict
