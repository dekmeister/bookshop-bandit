"""The ingest service and staging queue.

Every channel (CLI, scanner, photos, feeds) ends in ``ingest(item)``, which
returns ``accepted`` or ``staged``. Validation, lookup, de-duplication and
event logging happen once here, whatever the input.
"""

from __future__ import annotations

import functools
import json
import re
from typing import Any

from pydantic import BaseModel, Field

from . import areas
from . import catalogue as cat
from . import locations, providers, reconcile, tags, timeutil
from .app import App
from .errors import NotFound, ProviderError, UsageError
from .ids import uuid7
from .isbn import clean_code, looks_like_isbn, normalise_isbn
from .matching import (
    candidate_summary,
    exact_read,
    is_single_match,
    rank,
    reading_decides,
    score,
    work_keys,
    work_keys_of,
)
from .normalise import normalise_title, surname
from .providers.base import AuthorRef, Candidate

REASON_CODES = (
    "NO_MATCH",
    "MULTIPLE_CANDIDATES",
    "LOW_CONFIDENCE",
    "NO_ISBN",
    "NO_LOCATION",
    "POSSIBLE_DUPLICATE",
    "PARTIAL_SPINE",
    "UNREADABLE_REGION",
    "AUTHOR_AMBIGUOUS",
    "CORRECTION_CONFLICT",
)


class IngestInput(BaseModel):
    """One thing that might be a book. Everything optional except the source."""

    source: str = "cli"
    source_ref: str | None = None
    isbn: str | None = None
    barcode: str | None = None
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    series: str | None = None
    publisher_mark: str | None = None
    year: int | None = None
    format: str | None = None
    location: str | None = None
    location_by_hand: bool = False  # a person gave it: it outranks the photo's areas
    confidence: float | None = None  # reader's confidence (LLM), 0..1
    unreadable: str | None = None
    partial: bool = False
    notes: str | None = None
    tags: list[str] = Field(default_factory=list)
    photo_id: str | None = None
    region: int | None = None
    after: int | None = None  # a book outside every region: the region it follows
    confirm_duplicate: bool = False
    not_same: list[str] = Field(default_factory=list)  # copies/items a person said it is not


class Assessment(BaseModel):
    flags: list[str] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    chosen: Candidate | None = None
    location_id: str | None = None
    isbn13: str | None = None
    confidence: float | None = None
    duplicate: dict[str, Any] | None = None
    link: dict[str, Any] | None = None  # another sighting of a held copy or open item
    near_authors: list[dict[str, Any]] = Field(default_factory=list)
    pending_reason: str | None = None  # network down: retry later, not a human question

    @property
    def auto_ok(self) -> bool:
        return not self.flags and not self.pending_reason and self.chosen is not None


def _location(app: App, item: IngestInput) -> str | None:
    text = (
        item.location
        or app.config.profile.get("default_location")
        or app.config.get("ingest.default_location")
    )
    if not text:
        return None
    return locations.resolve(app, text, required=False)


def _area(app: App, photo_id: str | None, region: int | None, by_hand: bool) -> str | None:
    if by_hand or not photo_id or region is None:
        return None
    return areas.location_at(app, photo_id, region)


def item_location(app: App, raw: dict[str, Any]) -> str | None:
    """Where a staged item is: the photo area it is in, else the location it came with."""
    by_hand = raw.get("location_by_hand", False)
    return _area(app, raw.get("photo_id"), raw.get("region"), by_hand) or raw.get("location_id")


def _author_flags(app: App, cand: Candidate) -> tuple[list[str], list[dict[str, Any]]]:
    if cat.find_work(app, cand):
        return [], []  # existing work: its authors are already resolved
    flags, near = [], []
    for ref in cand.authors:
        _aid, f, n = cat.match_author(app, ref)
        flags += f
        near += n
    return sorted(set(flags)), near


@functools.lru_cache(maxsize=4096)
def _open_item_book(raw_json: str, cands_json: str, floor: float) -> tuple[Any, ...]:
    """(isbn13, work keys or None, title, photo_id, region) of a staged item, from its stored
    JSON. Cached: the duplicate check reads every open item for each input."""
    raw = json.loads(raw_json)
    cands = json.loads(cands_json)
    keys = None
    if cands and (cands[0].get("score") or 0) >= floor:  # a weak first guess names no book
        top = cands[0]
        first = top["authors"][0]["name"] if top.get("authors") else None
        keys = frozenset(work_keys_of(top["title"], first, top.get("ol_work_key")))
    title = cands[0]["title"] if cands else None
    return raw.get("isbn13"), keys, title, raw.get("photo_id"), raw.get("region")


def _staged_same_book(
    app: App, isbn13: str | None, cand: Candidate, exclude: str | None
) -> dict[str, Any] | None:
    """Another open staged item for the same ISBN, or whose top candidate is the same work.

    A reshoot of a shelf, or a second copy, stages the same book twice before either is
    accepted; neither may then be accepted silently.
    """
    keys = work_keys(cand)
    floor = _plausible_score(app)
    for r in app.db.all(
        "SELECT id, raw, candidates FROM ingest_items WHERE status IN ('pending', 'needs_input')"
        " ORDER BY created, id"
    ):
        if r["id"] == exclude:
            continue
        other_isbn, other_keys, title, photo_id, region = _open_item_book(
            r["raw"], r["candidates"], floor
        )
        if isbn13 and other_isbn == isbn13:
            return {
                "reason": "staged_same_isbn",
                "message": "the same ISBN is already waiting in staging",
                "item_id": r["id"],
            }
        if other_keys and keys & other_keys:
            return {
                "reason": "staged_same_work",
                "message": f"'{title}' is already waiting in staging",
                "item_id": r["id"],
                "photo_id": photo_id,
                "region": region,
            }
    return None


class Lookup(BaseModel):
    """What the book providers say about an input: the network part of an assessment."""

    flags: list[str] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    chosen: Candidate | None = None
    confidence: float | None = None
    pending_reason: str | None = None


def _isbn13(item: IngestInput) -> str | None:
    code = item.isbn or item.barcode
    return normalise_isbn(code) if code else None


def look_up(app: App, item: IngestInput, *, found: list[Candidate] | None = None) -> Lookup:
    """Ask the providers about an input. Reads no catalogue data, so it can run before
    the write lock is taken; the provider cache commits on its own.

    ``found`` holds title search results already fetched in a batch.
    """
    cfg = app.config
    out = Lookup()
    isbn13 = _isbn13(item)
    try:
        if isbn13:
            cand = providers.lookup_isbn(app, isbn13)
            if cand:
                cand.score = 1.0
                out.candidates = [cand]
                out.chosen = cand
                out.confidence = 1.0
            else:
                out.flags.append("NO_MATCH")
        if not out.chosen and item.title and not item.unreadable:

            def ranking(results: list[Candidate]) -> list[Candidate]:
                top_n = cfg.get("match.top_n", 5)
                return rank(results, item.title, item.authors, item.series, top_n)

            def plausible(results: list[Candidate]) -> bool:
                ranked = ranking(results)
                return bool(ranked) and ranked[0].score >= _plausible_score(app)

            if found is None:
                author = item.authors[0] if item.authors else None
                found = providers.search(app, item.title, author, enough=plausible)
            ranked = ranking(found)
            out.candidates = ranked
            out.confidence = ranked[0].score if ranked else 0.0
            if not ranked:
                if "NO_MATCH" not in out.flags:
                    out.flags.append("NO_MATCH")
            elif is_single_match(
                ranked, cfg.threshold("match.auto_threshold"), cfg.threshold("match.margin")
            ) or reading_decides(ranked, item.title, item.authors):
                out.chosen = ranked[0]
            else:
                out.flags.append("MULTIPLE_CANDIDATES" if len(ranked) > 1 else "LOW_CONFIDENCE")
    except ProviderError as e:
        out.pending_reason = str(e)
    return out


def assess(
    app: App,
    item: IngestInput,
    *,
    item_id: str | None = None,
    found: list[Candidate] | None = None,
    looked: Lookup | None = None,
) -> Assessment:
    """Decide what an input is without writing anything.

    ``looked`` is a ``look_up`` already done (outside the write lock); without it the
    providers are asked here. Location, duplicate and author checks always run here,
    because they depend on the catalogue as it is now.
    """
    cfg = app.config
    a = Assessment()
    a.location_id = _area(app, item.photo_id, item.region, item.location_by_hand) or _location(
        app, item
    )
    if not a.location_id:
        a.flags.append("NO_LOCATION")
    if item.unreadable:
        a.flags.append("UNREADABLE_REGION")
    if item.partial:
        a.flags.append("PARTIAL_SPINE")
    read_conf = cfg.threshold("match.read_confidence", 0.6)
    if item.confidence is not None and item.confidence < read_conf:
        a.flags.append("LOW_CONFIDENCE")

    a.isbn13 = _isbn13(item)
    if (item.isbn or item.barcode) and not a.isbn13:
        a.flags.append("NO_ISBN")  # non-ISBN barcode or bad checksum; raw code kept
    elif not a.isbn13 and not item.unreadable:
        a.flags.append("NO_ISBN")

    lk = looked if looked is not None else look_up(app, item, found=found)
    a.flags += lk.flags
    a.candidates = lk.candidates
    a.chosen = lk.chosen
    a.confidence = lk.confidence
    a.pending_reason = lk.pending_reason

    if _sighting(item) and not item.confirm_duplicate and not a.pending_reason:
        _reconcile(app, item, a, item_id)
    elif a.chosen:
        dup = cat.duplicate_info(app, a.chosen)
        if not dup:
            dup = _staged_same_book(app, a.isbn13, a.chosen, item_id)
        if dup and not item.confirm_duplicate:
            a.duplicate = dup
            a.flags.append("POSSIBLE_DUPLICATE")
    if a.chosen:
        f, near = _author_flags(app, a.chosen)
        a.flags += f
        a.near_authors = near
    a.flags = [f for f in REASON_CODES if f in set(a.flags)]
    return a


def _sighting(item: IngestInput) -> bool:
    """A book outlined on a photo: it can be another sighting of a copy or item."""
    return bool(item.photo_id) and item.region is not None


def _reconcile(app: App, item: IngestInput, a: Assessment, item_id: str | None) -> None:
    """Is this sighting a book already held or staged, seen again? (see reconcile.py)"""
    if not (a.chosen or (item.title and not item.unreadable)):
        return
    held = (cat.duplicate_info(app, a.chosen) or {}).get("copies", []) if a.chosen else []
    link, conflict = reconcile.match(
        app,
        item_id=item_id,
        photo_id=item.photo_id,
        location_id=a.location_id,
        isbn13=a.isbn13,
        chosen=a.chosen,
        title=item.title,
        authors=item.authors,
        publisher_mark=item.publisher_mark,
        held=held,
        not_same=item.not_same,
    )
    if link:
        a.link = link
        if reconcile.policy(app, link["kind"]) == "ask":
            where = f" at {link['from']}" if link["from"] else ""
            a.duplicate = {
                "reason": link["kind"],
                "message": (
                    f"looks moved: seen before{where}"
                    if link["kind"] == "moved"
                    else f"seen before here{where}"
                ),
                "link": link,
            }
            a.flags.append("POSSIBLE_DUPLICATE")
    elif conflict:
        a.duplicate = conflict
        a.flags.append("POSSIBLE_DUPLICATE")


def _plausible_score(app: App) -> float:
    return app.config.threshold("match.plausible_threshold", 0.7)


def _prefetch(app: App, inputs: list[IngestInput]) -> dict[int, list[Candidate]]:
    """Search for a batch's title reads together, to spare the provider one request each.

    Returns results by input position, only for reads the pool clearly answers:
    the same title and the author's surname. The rest are searched on their own.
    """
    wanted = {
        n: item
        for n, item in enumerate(inputs)
        if item.title
        and item.authors
        and not item.unreadable
        and not normalise_isbn(item.isbn or item.barcode or "")
    }
    pool = providers.search_batch(app, [(i.title, i.authors[0]) for i in wanted.values()])
    out = {}
    for n, item in wanted.items():
        title = normalise_title(item.title)
        names = {surname(a) for a in item.authors}
        hits = [
            c
            for c in pool
            if score(c, item.title, item.authors, item.series) >= _plausible_score(app)
        ]
        if any(
            title in (normalise_title(c.title), normalise_title(f"{c.title} {c.subtitle or ''}"))
            and names & {surname(a.name) for a in c.authors}
            for c in hits
        ):
            out[n] = hits
    return out


def auto_accept_hold(app: App, item: IngestInput, a: Assessment) -> str | None:
    """Why an assessed input may not be accepted without a person, or None if it may.

    The ISBN path needs one provider match, a known location and nothing already held or
    staged for the same book. A title-only reading may also be accepted when nothing about
    it is ambiguous: the reader is sure of it, an author was read, and exactly one work's
    title and author equal the reading (editions of that work are one match).
    """
    cfg = app.config
    if not cfg.threshold("ingest.auto_accept", True):
        return "auto_accept_off"
    if a.pending_reason:
        return "pending"
    if a.chosen is None:
        return "no_single_match"
    if not a.location_id:
        return "no_location"
    title_only = not a.isbn13
    blocking = [f for f in a.flags if not (title_only and f == "NO_ISBN")]
    if blocking:
        return blocking[0].lower()
    if not title_only:
        return None
    if not cfg.threshold("ingest.auto_accept_titles", True):
        return "title_only"
    floor = cfg.threshold("match.title_accept_confidence", 0.9)
    if item.confidence is None or item.confidence < floor:
        return "read_confidence"
    if not item.authors:
        return "no_author_read"
    c = a.chosen
    if not exact_read(item.title, item.authors, c.title, c.subtitle, [x.name for x in c.authors]):
        return "not_exact"
    if not reading_decides(a.candidates, item.title, item.authors):
        return "another_work_matches"
    return None


def _auto_accept_allowed(app: App, item: IngestInput, a: Assessment) -> bool:
    return auto_accept_hold(app, item, a) is None


def _route_tags(app: App, item: IngestInput) -> list[str]:
    return list(item.tags)


def _accept(
    app: App,
    item_id: str,
    cand: Candidate,
    item: IngestInput,
    resolution: dict[str, Any] | None = None,
) -> str:
    res = cat.upsert_candidate(app, cand)
    raw = json.loads(app.db.scalar("SELECT raw FROM ingest_items WHERE id = ?", (item_id,)))
    base = raw.get("location_id")
    cid = cat.add_copy(app, res["edition_id"], base, notes=item.notes)
    if raw.get("location_by_hand") or (base and not item.photo_id):
        app.log("copy.locate_by_hand", "copy", cid, {"location": locations.path_of(app, base)})
    tags.apply_specs(app, cid, _route_tags(app, item))
    app.db.update(
        "ingest_items",
        {"id": item_id},
        {
            "status": "accepted",
            "copy_id": cid,
            "resolved": timeutil.now(),
            "resolution": resolution or {"auto": True},
        },
    )
    if item.photo_id and item.region is not None:
        app.db.conn.execute(
            "UPDATE photo_regions SET copy_id = ? WHERE photo_id = ? AND idx = ?",
            (cid, item.photo_id, item.region),
        )
    # an area of the photo may put it somewhere finer than the location it came with
    if item.photo_id and (moved := areas.place(app, cid)):
        tags.apply_location_defaults(app, cid, moved)
    app.log("ingest.accept", "ingest_item", item_id, {"copy_id": cid, "work_id": res["work_id"]})
    _settle_followers(app, item_id, cid)
    return cid


def ingest(
    app: App,
    item: IngestInput,
    *,
    found: list[Candidate] | None = None,
    looked: Lookup | None = None,
) -> dict[str, Any]:
    """Assess, then accept or stage. Returns the item's public view."""
    item_id = uuid7()
    if looked is None:
        looked = look_up(app, item, found=found)  # before the write lock, not inside it
    a = assess(app, item, looked=looked)
    base = _location(app, item)  # without the areas, which may be redrawn later
    raw = item.model_dump(exclude_defaults=True)
    raw["source"] = item.source
    if a.isbn13:
        raw["isbn13"] = a.isbn13
    if item.barcode and not a.isbn13:
        raw["raw_code"] = clean_code(item.barcode)
    if base:
        raw["location_id"] = base
    auto_link = bool(a.link) and reconcile.policy(app, a.link["kind"]) == "auto"
    if a.link and not auto_link:
        raw["proposed_link"] = a.link
    with app.write() as db:
        db.insert(
            "ingest_items",
            {
                "id": item_id,
                "source": item.source,
                "source_ref": item.source_ref,
                "raw": raw,
                "candidates": [c.model_dump() for c in a.candidates],
                "confidence": a.confidence,
                "flags": a.flags,
                "status": "pending" if a.pending_reason else "needs_input",
                "created": timeutil.now(),
            },
        )
        if item.photo_id and item.region is not None:
            db.conn.execute(
                "UPDATE photo_regions SET ingest_item_id = ? WHERE photo_id = ? AND idx = ?",
                (item_id, item.photo_id, item.region),
            )
        app.log("ingest.stage", "ingest_item", item_id, {"source": item.source, "flags": a.flags})
        if auto_link:
            _apply_link(app, item_id, item, a.link, auto=True)
        elif _auto_accept_allowed(app, item, a):
            _accept(app, item_id, a.chosen, item)
    return view(app, item_id, assessment=a)


def view(
    app: App, item_id: str, *, number: int | None = None, assessment: Assessment | None = None
) -> dict[str, Any]:
    r = app.db.one("SELECT * FROM ingest_items WHERE id = ?", (item_id,))
    if not r:
        raise NotFound(f"no staged item {item_id}")
    raw = json.loads(r["raw"])
    cands = [Candidate(**c) for c in json.loads(r["candidates"])]
    out: dict[str, Any] = {
        "id": r["id"],
        "status": (r["status"] if r["status"] in ("accepted", "rejected", "linked") else "staged"),
        "state": r["status"],
        "flags": json.loads(r["flags"]),
        "source": r["source"],
        "source_ref": r["source_ref"],
        "confidence": r["confidence"],
        "input": {
            k: raw[k]
            for k in (
                "title",
                "authors",
                "isbn13",
                "raw_code",
                "series",
                "region",
                "after",
                "unreadable",
                "notes",
            )
            if k in raw
        },
        "location": locations.path_of(app, item_location(app, raw)),
        "candidates": [{"number": i, **candidate_summary(c)} for i, c in enumerate(cands, 1)],
        "copy_id": r["copy_id"],
        "photo": _photo_of(app, r, raw),
    }
    if number is not None:
        out["number"] = number
    if assessment and assessment.duplicate:
        out["duplicate"] = assessment.duplicate
    if assessment and assessment.near_authors:
        out["near_authors"] = assessment.near_authors
    if r["resolution"]:
        out["resolution"] = json.loads(r["resolution"])
    link = (
        raw.get("proposed_link")
        if r["status"] in ("pending", "needs_input")
        else (out.get("resolution") or {}).get("link")
    )
    if link:
        out["link"] = link
    out["group"] = group_of(out)
    return out


def _photo_of(app: App, row: Any, raw: dict[str, Any]) -> dict[str, Any] | None:
    """Where the item was seen: photo, region number, crop and overview paths."""
    if not raw.get("photo_id"):
        return None
    photo = app.db.one("SELECT id, prep_dir FROM photos WHERE id = ?", (raw["photo_id"],))
    if not photo:
        return None
    region = app.db.one(
        "SELECT idx, crop_path FROM photo_regions WHERE photo_id = ? AND (id = ? OR ingest_item_id = ?)",
        (photo["id"], row["source_ref"], row["id"]),
    )
    return {
        "photo_id": photo["id"],
        "region": region["idx"] if region else None,
        "crop": str(app.root / region["crop_path"]) if region and region["crop_path"] else None,
        "overview": (
            str(app.root / photo["prep_dir"] / "overview.jpg") if photo["prep_dir"] else None
        ),
    }


def list_items(app: App, status: str | None = "open") -> list[dict[str, Any]]:
    if status in (None, "open"):
        where, params = "status IN ('pending', 'needs_input')", ()
    elif status == "all":
        where, params = "1", ()
    elif status in ("pending", "needs_input", "accepted", "rejected", "linked"):
        where, params = "status = ?", (status,)
    else:
        raise UsageError(
            "status must be open, all, pending, needs_input, accepted, rejected or linked"
        )
    rows = app.db.all(f"SELECT id FROM ingest_items WHERE {where} ORDER BY created, id", params)
    return [view(app, r["id"], number=n) for n, r in enumerate(rows, 1)]


def _load(app: App, item_id: str) -> tuple[dict[str, Any], IngestInput, list[Candidate]]:
    r = app.db.one("SELECT * FROM ingest_items WHERE id = ?", (item_id,))
    if not r:
        raise NotFound(f"no staged item {item_id}")
    raw = json.loads(r["raw"])
    item = IngestInput(**{k: v for k, v in raw.items() if k in IngestInput.model_fields})
    return dict(r), item, [Candidate(**c) for c in json.loads(r["candidates"])]


_FORMAT_WORDS = {
    "hardback": "hard",
    "hardcover": "hard",
    "hb": "hard",
    "paperback": "paper",
    "softcover": "paper",
    "pb": "paper",
    "trade paperback": "paper",
}


def interpret_answer(answer: str, cands: list[Candidate]) -> dict[str, Any]:
    """Map short answers ("2", "skip", "yes", "1994", "hardback", an ISBN) to options.

    Returns {} when the answer needs an LLM (parse_correction) to interpret.
    """
    a = answer.strip().lower()
    if a in ("skip", "no", "reject", "not a book", "ignore", "n"):
        return {"reject": True}
    if a in (
        "yes",
        "y",
        "second copy",
        "another copy",
        "dup",
        "duplicate",
        "keep both",
        "ok",
        "accept",
    ):
        return {"confirm_duplicate": True, "pick": 1 if len(cands) == 1 else None}
    if re.fullmatch(r"\d{1,2}", a) and 1 <= int(a) <= len(cands):
        return {"pick": int(a)}
    if looks_like_isbn(a):
        return {"isbn": a}
    if re.fullmatch(r"(1[5-9]|20)\d\d", a):
        hits = [i for i, c in enumerate(cands, 1) if c.year == int(a)]
        return {"pick": hits[0]} if len(hits) == 1 else {"set": {"year": a}}
    for word, kind in _FORMAT_WORDS.items():
        if word in a:
            hits = [i for i, c in enumerate(cands, 1) if kind in (c.format or "").lower()]
            if len(hits) == 1:
                return {"pick": hits[0]}
    return {}


def resolve(
    app: App,
    item_id: str,
    *,
    pick: int | None = None,
    isbn: str | None = None,
    location: str | None = None,
    confirm_duplicate: bool = False,
    manual: bool = False,
    set_fields: dict[str, str] | None = None,
    answer: str | None = None,
    reject: bool = False,
    same_copy: bool = False,
    copy_id: str | None = None,
) -> dict[str, Any]:
    """Resolve a staged item. Accepts when a candidate and a location are settled.

    ``same_copy`` (or ``copy_id``) says it is a copy already held, seen again in this photo:
    nothing is added, and that copy goes where its latest photo shows it.
    """
    row, item, cands = _load(app, item_id)
    if row["status"] in ("accepted", "rejected", "linked"):
        raise UsageError(f"item is already {row['status']}")
    if same_copy or copy_id:
        if isbn or location or manual or set_fields or answer or reject or confirm_duplicate:
            raise UsageError("'same copy' goes only with a candidate number or a copy ID")
        return _same_copy(app, item_id, item, pick, copy_id)
    if answer:
        parsed = interpret_answer(answer, cands)
        if not parsed:
            from .errors import NeedsInput

            raise NeedsInput(
                "answer needs interpretation; queue a parse_correction task",
                data={"answer": answer, "item": view(app, item_id)},
            )
        pick = pick or parsed.get("pick")
        isbn = isbn or parsed.get("isbn")
        confirm_duplicate = confirm_duplicate or parsed.get("confirm_duplicate", False)
        reject = reject or parsed.get("reject", False)
        set_fields = {**(parsed.get("set") or {}), **(set_fields or {})}
    if reject:
        return reject_item(app, item_id)

    raw = json.loads(row["raw"])
    if raw.get("location_id"):
        item.location = raw["location_id"]
    if location:
        loc_id = locations.resolve(app, location)
        # the location it already shows, sent back by a form, is not a person's choice
        if loc_id != item_location(app, raw):
            item.location = raw["location_id"] = loc_id
            item.location_by_hand = raw["location_by_hand"] = True
    item.confirm_duplicate = confirm_duplicate or item.confirm_duplicate
    set_fields = set_fields or {}

    chosen: Candidate | None = None
    lookup_failed: str | None = None
    if isbn:
        item.isbn = isbn
        item.barcode = None
        a = assess(app, item, item_id=item_id)
        chosen = a.chosen
        if a.pending_reason:
            lookup_failed = a.pending_reason  # keep the candidates already found
        else:
            cands = a.candidates
    elif manual:
        title = set_fields.get("title") or item.title
        if not title:
            raise UsageError("a manual record needs title=...")
        if set_fields.get("authors") or set_fields.get("author"):
            given = set_fields.get("authors") or set_fields.get("author")
            authors = [x.strip() for x in given.split(";") if x.strip()]
        else:
            authors = list(item.authors)
        isbn13 = raw.get("isbn13")  # a scanned ISBN no provider knows still identifies the book
        if set_fields.get("isbn13"):
            isbn13 = normalise_isbn(set_fields["isbn13"])
            if not isbn13:
                raise UsageError(f"'{set_fields['isbn13']}' is not a valid ISBN")
        chosen = Candidate(
            provider="manual",
            title=title,
            authors=[AuthorRef(name=n) for n in authors],
            isbn13=isbn13,
        )
    elif pick:
        if not 1 <= pick <= len(cands):
            raise UsageError(f"pick must be between 1 and {len(cands)}")
        chosen = cands[pick - 1]
    elif len(cands) == 1:
        chosen = cands[0]

    if chosen is not None:
        chosen = chosen.model_copy(deep=True)
        for field in ("year", "pages"):
            if set_fields.get(field) is not None:  # an empty value clears the field
                try:
                    setattr(chosen, field, int(set_fields[field]) if set_fields[field] else None)
                except ValueError as e:
                    raise UsageError(f"{field} must be a whole number") from e
        for field in ("format", "subtitle", "series", "series_index", "language"):
            if set_fields.get(field) is not None:
                setattr(chosen, field, set_fields[field] or None)
        if set_fields.get("title") and not manual:
            chosen.title = set_fields["title"]

    loc_id = item_location(app, raw)
    problems, codes = [], []  # people read the text; presenters and agents branch on the codes
    if lookup_failed:
        problems.append(f"the ISBN lookup failed, try again later: {lookup_failed}")
        codes.append("lookup_failed")
    elif chosen is None:
        problems.append("choose a candidate (--pick N), give an ISBN, or enter it manually")
        codes.append("candidate")
    if not loc_id:
        problems.append("give a location (--location)")
        codes.append("location")
    dup = cat.duplicate_info(app, chosen) if chosen else None
    if dup and not item.confirm_duplicate:
        problems.append("already held: confirm a second copy (--confirm-duplicate) or reject")
        codes.append("confirm_duplicate")

    with app.write() as db:
        db.update(
            "ingest_items",
            {"id": item_id},
            {"raw": raw, "candidates": [c.model_dump() for c in cands]},
        )
        if problems:
            app.log("ingest.resolve_partial", "ingest_item", item_id, {"problems": problems})
        else:
            _accept(
                app,
                item_id,
                chosen,
                item,
                {
                    "pick": pick,
                    "isbn": isbn,
                    "manual": manual,
                    "confirm_duplicate": item.confirm_duplicate,
                    "set": set_fields,
                    "answer": answer,
                    "by": app.actor,
                },
            )
    out = view(app, item_id)
    if problems:
        out["needs"] = problems
        out["needs_codes"] = codes
        if "confirm_duplicate" in codes:
            out["duplicate"] = dup
    return out


def seen_again_choices(app: App, item_id: str, pick: int | None = None) -> list[dict[str, Any]]:
    """The held copies a staged photo item could be another sighting of: those of its book
    (candidate ``pick``, else the first) that are not already in the same photo."""
    _row, item, cands = _load(app, item_id)
    if not 1 <= (pick or 1) <= len(cands):
        raise UsageError("choose which book it is (--pick N), or give the copy (--copy)")
    dup = cat.duplicate_info(app, cands[(pick or 1) - 1])
    if not dup:
        raise UsageError("no held copy of that book")
    free = [c for c in dup["copies"] if _not_in(app, c["id"], item.photo_id)]
    if not free:
        raise UsageError("that copy is already in this photo")
    return [
        {"copy_id": c["id"], "location": locations.path_of(app, c["location_id"])} for c in free
    ]


def _not_in(app: App, copy_id: str, photo_id: str | None) -> bool:
    """One photo cannot show the same copy twice."""
    return all(s["photo_id"] != photo_id for s in areas.sightings(app, copy_id))


def _same_copy(
    app: App,
    item_id: str,
    item: IngestInput,
    pick: int | None,
    copy_id: str | None,
) -> dict[str, Any]:
    """Settle a staged photo item as another sighting of a held copy."""
    if not item.photo_id or item.region is None:
        raise UsageError("only a book outlined on a photo can be a copy seen again")
    proposed = json.loads(
        app.db.scalar("SELECT raw FROM ingest_items WHERE id = ?", (item_id,))
    ).get("proposed_link")
    if not copy_id and pick is None and proposed and proposed["target"] == "item":
        with app.write():
            if not _apply_link(app, item_id, item, proposed, auto=False):
                raise UsageError("the staged item it was seen with is no longer open")
        return view(app, item_id)
    with app.write() as db:
        if copy_id:
            if not db.one(
                f"SELECT 1 FROM copies WHERE id = ? AND status IN {cat.ACTIVE_COPY}", (copy_id,)
            ):
                raise NotFound(f"no held copy {copy_id}")
            if not _not_in(app, copy_id, item.photo_id):
                raise UsageError("that copy is already in this photo")
            cid = copy_id
        else:
            free = seen_again_choices(app, item_id, pick)
            if len(free) > 1:
                raise UsageError(
                    "several copies are held; say which with --copy", data={"copies": free}
                )
            cid = free[0]["copy_id"]
        _link_to_copy(app, item_id, item, cid, {"same_copy": True, "by": app.actor})
    return view(app, item_id)


def _link_to_copy(
    app: App, item_id: str, item: IngestInput, cid: str, resolution: dict[str, Any]
) -> None:
    """Settle an item as another sighting of a held copy: nothing is added."""
    with app.write() as db:
        db.update(
            "ingest_items",
            {"id": item_id},
            {
                "status": "accepted",
                "copy_id": cid,
                "resolved": timeutil.now(),
                "resolution": resolution,
            },
        )
        if item.photo_id and item.region is not None:
            db.conn.execute(
                "UPDATE photo_regions SET copy_id = ? WHERE photo_id = ? AND idx = ?",
                (cid, item.photo_id, item.region),
            )
            photo = db.one("SELECT taken_at, created FROM photos WHERE id = ?", (item.photo_id,))
            seen = photo["taken_at"] or photo["created"]
            db.conn.execute(
                "UPDATE copies SET last_seen = ? WHERE id = ? AND coalesce(last_seen, '') < ?",
                (seen, cid, seen),
            )
        action = "ingest.linked" if "link" in resolution else "ingest.same_copy"
        app.log(action, "ingest_item", item_id, {"copy_id": cid, **_link_log(resolution)})
        areas.place(app, cid, seen_again=True)
        _settle_followers(app, item_id, cid)


def _link_log(resolution: dict[str, Any]) -> dict[str, Any]:
    link = resolution.get("link")
    if not link:
        return {}
    return {k: link.get(k) for k in ("kind", "evidence", "policy", "auto", "via") if k in link}


def _followers(app: App, item_id: str) -> list[str]:
    """Items linked to an open item, as other sightings of the same book."""
    return [
        r["id"]
        for r in app.db.all(
            "SELECT id FROM ingest_items WHERE status = 'linked'"
            " AND json_extract(resolution, '$.link.item_id') = ? ORDER BY created, id",
            (item_id,),
        )
    ]


def _settle_followers(app: App, item_id: str, cid: str) -> None:
    """An item was accepted (or seen to be a held copy): its linked sightings follow it."""
    for fid in _followers(app, item_id):
        row, fitem, _ = _load(app, fid)
        res = json.loads(row["resolution"])
        res["link"] = {**res["link"], "copy_id": cid, "via": item_id}
        _link_to_copy(app, fid, fitem, cid, res)


def _root(app: App, item_id: str) -> tuple[str, str] | None:
    """What a link to a staged item ends at: ("item", id) while that item is open, ("copy",
    id) once it was accepted, or None if it was rejected."""
    seen = set()
    while item_id not in seen:
        seen.add(item_id)
        r = app.db.one(
            "SELECT status, copy_id, resolution FROM ingest_items WHERE id = ?", (item_id,)
        )
        if not r:
            return None
        if r["status"] in ("pending", "needs_input"):
            return ("item", item_id)
        if r["status"] == "accepted" and r["copy_id"]:
            return ("copy", r["copy_id"])
        if r["status"] != "linked":
            return None
        item_id = json.loads(r["resolution"])["link"]["item_id"]
    return None


def _apply_link(
    app: App, item_id: str, item: IngestInput, link: dict[str, Any], *, auto: bool
) -> bool:
    """Link an item to the copy or open item it was matched with. False if that is gone."""
    policy = reconcile.policy(app, link["kind"])
    target = ("copy", link["id"]) if link["target"] == "copy" else _root(app, link["id"])
    if target is None or target[1] == item_id:
        return False
    res_link = {
        k: link.get(k) for k in ("kind", "evidence", "from", "from_id") if link.get(k) is not None
    }
    res_link.update(policy=policy, auto=auto)
    with app.write() as db:
        raw = json.loads(db.scalar("SELECT raw FROM ingest_items WHERE id = ?", (item_id,)))
        if raw.pop("proposed_link", None) is not None:
            db.update("ingest_items", {"id": item_id}, {"raw": raw})
        if target[0] == "copy":
            res_link["copy_id"] = target[1]
            _link_to_copy(app, item_id, item, target[1], {"link": res_link, "by": app.actor})
            return True
        res_link["item_id"] = target[1]
        db.update(
            "ingest_items",
            {"id": item_id},
            {
                "status": "linked",
                "resolved": timeutil.now(),
                "resolution": {"link": res_link, "by": app.actor},
            },
        )
        app.log(
            "ingest.linked",
            "ingest_item",
            item_id,
            {"item_id": target[1], **_link_log({"link": res_link})},
        )
        for fid in _followers(app, item_id):  # its own sightings follow it to the new one
            frow = db.one("SELECT resolution FROM ingest_items WHERE id = ?", (fid,))
            fres = json.loads(frow["resolution"])
            fres["link"]["item_id"] = target[1]
            db.update("ingest_items", {"id": fid}, {"resolution": fres})
    return True


def unlink(app: App, item_id: str) -> dict[str, Any]:
    """Undo a link: the item is not that copy or item after all. It is staged again as a
    book of its own, and will not be linked to the same one again."""
    row, item, cands = _load(app, item_id)
    res = json.loads(row["resolution"]) if row["resolution"] else {}
    if row["status"] == "linked":
        other = res["link"]["item_id"]
        cid = None
    elif (
        row["status"] == "accepted" and row["copy_id"] and (res.get("link") or res.get("same_copy"))
    ):
        other = cid = row["copy_id"]
    else:
        raise UsageError("the item is not linked to another copy or staged item")
    raw = json.loads(row["raw"])
    raw["not_same"] = list(dict.fromkeys([*raw.get("not_same", []), other]))
    raw.pop("proposed_link", None)
    item.not_same = raw["not_same"]
    if raw.get("location_id"):
        item.location = raw["location_id"]
    with app.write() as db:
        db.update(
            "ingest_items",
            {"id": item_id},
            {
                "status": "needs_input",
                "copy_id": None,
                "resolved": None,
                "resolution": None,
                "raw": raw,
            },
        )
        if cid:
            if item.photo_id and item.region is not None:
                db.conn.execute(
                    "UPDATE photo_regions SET copy_id = NULL WHERE photo_id = ? AND idx = ?"
                    " AND copy_id = ?",
                    (item.photo_id, item.region, cid),
                )
            seen = areas.sightings(app, cid)  # oldest first
            if seen:  # back to the latest photo it is still linked to
                db.update(
                    "copies",
                    {"id": cid},
                    {"last_seen": seen[-1]["taken_at"] or seen[-1]["created"]},
                )
            areas.place(app, cid)
        a = assess(app, item, item_id=item_id, looked=_relook(app, item, cands))
        if a.link and reconcile.policy(app, a.link["kind"]) == "ask":
            raw["proposed_link"] = a.link
        db.update("ingest_items", {"id": item_id}, {"flags": a.flags, "raw": raw})
        app.log("ingest.unlink", "ingest_item", item_id, {"from": other})
        if a.link and reconcile.policy(app, a.link["kind"]) == "auto":
            _apply_link(app, item_id, item, a.link, auto=True)
    return view(app, item_id)


def reject_item(app: App, item_id: str, reason: str | None = None) -> dict[str, Any]:
    row, _item, _ = _load(app, item_id)
    if row["status"] in ("accepted", "rejected", "linked"):
        raise UsageError(f"item is already {row['status']}")
    with app.write() as db:
        db.update(
            "ingest_items",
            {"id": item_id},
            {
                "status": "rejected",
                "resolved": timeutil.now(),
                "resolution": {"rejected": True, "reason": reason, "by": app.actor},
            },
        )
        app.log("ingest.reject", "ingest_item", item_id, {"reason": reason})
        for fid in _followers(app, item_id):  # other sightings of what was rejected
            db.update(
                "ingest_items",
                {"id": fid},
                {
                    "status": "rejected",
                    "resolved": timeutil.now(),
                    "resolution": {
                        "rejected": True,
                        "reason": reason,
                        "with": item_id,
                        "by": app.actor,
                    },
                },
            )
            app.log("ingest.reject", "ingest_item", fid, {"reason": reason, "with": item_id})
    return view(app, item_id)


def _relook(app: App, item: IngestInput, cands: list[Candidate]) -> Lookup:
    """A lookup rebuilt from an item's stored candidates, without asking the providers."""
    cfg = app.config
    out = Lookup(candidates=cands, confidence=cands[0].score if cands else None)
    if _isbn13(item):
        out.chosen = cands[0] if cands and cands[0].isbn13 == _isbn13(item) else None
        if out.chosen is None:
            out.flags.append("NO_MATCH")
        return out
    if item.unreadable or not item.title:
        return out
    if not cands:
        out.flags.append("NO_MATCH")
    elif is_single_match(
        cands, cfg.threshold("match.auto_threshold"), cfg.threshold("match.margin")
    ) or reading_decides(cands, item.title, item.authors):
        out.chosen = cands[0]
    else:
        out.flags.append("MULTIPLE_CANDIDATES" if len(cands) > 1 else "LOW_CONFIDENCE")
    return out


def recheck(app: App, *, dry_run: bool = False, photo_id: str | None = None) -> dict[str, Any]:
    """Apply the current matching and auto-accept rules to open items again, from their
    stored candidates (no lookups). Flags are brought up to date; items that now pass the
    auto-accept rule are accepted, unless ``dry_run``.

    An item whose book is also open elsewhere in staging is held as a possible duplicate,
    whichever was staged first: deciding between a reshoot and a second copy needs a person.
    """
    accepted, held, lines, linked = [], {}, [], 0
    with app.write() as db:
        rows = db.all(
            "SELECT id FROM ingest_items WHERE status = 'needs_input' ORDER BY created, id"
        )
        for r in rows:
            row, item, cands = _load(app, r["id"])
            raw = json.loads(row["raw"])
            if photo_id and raw.get("photo_id") != photo_id:
                continue
            if raw.get("location_id"):
                item.location = raw["location_id"]
            a = assess(app, item, item_id=r["id"], looked=_relook(app, item, cands))
            if a.link and reconcile.policy(app, a.link["kind"]) == "auto":
                linked += 1
                if not dry_run:
                    _apply_link(app, r["id"], item, a.link, auto=True)
                continue
            why = auto_accept_hold(app, item, a)
            if why:
                held[why] = held.get(why, 0) + 1
            else:
                accepted.append(r["id"])
                lines.append({"id": r["id"], "line": question_line(view(app, r["id"]))})
            if dry_run:
                continue
            proposed = a.link if a.link else None
            if a.flags != json.loads(row["flags"]) or proposed != raw.get("proposed_link"):
                if proposed:
                    raw["proposed_link"] = proposed
                else:
                    raw.pop("proposed_link", None)
                db.update("ingest_items", {"id": r["id"]}, {"flags": a.flags, "raw": raw})
                app.log("ingest.recheck", "ingest_item", r["id"], {"flags": a.flags})
        if not dry_run:
            for item_id in accepted:
                _row, item, cands = _load(app, item_id)
                _accept(app, item_id, cands[0], item, {"recheck": True})
    return {
        "dry_run": dry_run,
        "checked": sum(held.values()) + len(accepted) + linked,
        "accepted": len(accepted),
        "linked": linked,
        "held": dict(sorted(held.items(), key=lambda kv: -kv[1])),
        "items": lines,
    }


def locate_photo(app: App, photo_id: str, location: str) -> dict[str, Any]:
    """Set a photo's location, and that of its open staged items that still have the photo's
    old location (or none). Items given a location of their own are left alone, and accepted
    copies are not moved (use ``move``)."""
    photo = app.db.one("SELECT id, location_id FROM photos WHERE id = ?", (photo_id,))
    if not photo:
        raise NotFound(f"no photo {photo_id}")
    loc_id = locations.resolve(app, location)
    old = photo["location_id"]
    updated, kept = 0, 0
    with app.write() as db:
        db.update("photos", {"id": photo_id}, {"location_id": loc_id})
        app.log("photo.locate", "photo", photo_id, {"location_id": loc_id, "was": old})
        for r in db.all(
            "SELECT id, raw, flags FROM ingest_items WHERE status IN ('pending', 'needs_input')"
            " AND json_extract(raw, '$.photo_id') = ?",
            (photo_id,),
        ):
            raw = json.loads(r["raw"])
            if raw.get("location_id") not in (None, old):
                kept += 1
                continue
            raw["location_id"] = loc_id
            flags = [f for f in json.loads(r["flags"]) if f != "NO_LOCATION"]
            db.update("ingest_items", {"id": r["id"]}, {"raw": raw, "flags": flags})
            app.log("ingest.locate", "ingest_item", r["id"], {"location_id": loc_id})
            updated += 1
        accepted = db.scalar(
            "SELECT count(*) FROM ingest_items WHERE status = 'accepted'"
            " AND json_extract(raw, '$.photo_id') = ?",
            (photo_id,),
        )
    return {
        "photo_id": photo_id,
        "location": locations.path_of(app, loc_id),
        "updated": updated,
        "kept": kept,
        "accepted_not_moved": accepted,
    }


def add_area(app: App, photo_id: str, location: str, polygon: list[list[float]]) -> dict[str, Any]:
    """Draw a location area on a photo. Copies and open items inside it take its location."""
    with app.write():
        number = areas.insert(app, photo_id, location, polygon)
        moved = apply_areas(app, photo_id)
    area = next(a for a in areas.of_photo(app, photo_id) if a["number"] == number)
    return {"area": area, "moved": moved}


def remove_area(app: App, photo_id: str, number: int) -> dict[str, Any]:
    """Delete a location area, undoing what it alone had placed."""
    with app.write():
        areas.delete(app, photo_id, number)
        moved = apply_areas(app, photo_id)
    return {"number": number, "moved": moved}


def apply_areas(app: App, photo_id: str) -> int:
    """Bring the photo's copies and open items up to date with its areas. Returns how
    many copies moved."""
    copies = app.db.all(
        "SELECT copy_id AS id FROM ingest_items WHERE copy_id IS NOT NULL"
        " AND json_extract(raw, '$.photo_id') = ?"
        " UNION SELECT copy_id FROM photo_regions WHERE photo_id = ? AND copy_id IS NOT NULL",
        (photo_id, photo_id),
    )
    moved = sum(areas.place(app, c["id"]) is not None for c in copies)
    for r in app.db.all(
        "SELECT id, raw, flags FROM ingest_items WHERE status IN ('pending', 'needs_input')"
        " AND json_extract(raw, '$.photo_id') = ?",
        (photo_id,),
    ):
        flags = json.loads(r["flags"])
        wanted = set(flags) - {"NO_LOCATION"}
        if not item_location(app, json.loads(r["raw"])):
            wanted.add("NO_LOCATION")
        if wanted != set(flags):
            flags = [f for f in REASON_CODES if f in wanted]
            app.db.update("ingest_items", {"id": r["id"]}, {"flags": flags})
            app.log("ingest.locate", "ingest_item", r["id"], {"flags": flags})
    return moved


def retry_pending(app: App) -> list[dict[str, Any]]:
    """Re-run lookups for items left pending (e.g. network down on the last run)."""
    out = []
    for r in app.db.all("SELECT id FROM ingest_items WHERE status = 'pending' ORDER BY created"):
        row, item, _ = _load(app, r["id"])
        raw = json.loads(row["raw"])
        if raw.get("location_id"):
            item.location = raw["location_id"]
        a = assess(app, item, item_id=r["id"])
        if a.pending_reason:
            continue
        with app.write() as db:
            db.update(
                "ingest_items",
                {"id": r["id"]},
                {
                    "candidates": [c.model_dump() for c in a.candidates],
                    "confidence": a.confidence,
                    "flags": a.flags,
                    "status": "needs_input",
                },
            )
            app.log("ingest.retry", "ingest_item", r["id"], {"flags": a.flags})
            if _auto_accept_allowed(app, item, a):
                _accept(app, r["id"], a.chosen, item)
        out.append(view(app, r["id"]))
    return out


def add_batch(
    app: App, batch: dict[str, Any] | list[Any], *, source: str = "agent"
) -> dict[str, Any]:
    """Stage a batch: {"photo_id", "location", "regions": [...]} or {"items": [...]} or a list.

    Region entries follow schema/llm/read_regions.json: index plus title/authors/...,
    or ``unreadable``; ``split`` entries carry ``books``; ``missed`` entries are
    books seen between regions.
    """
    return stage_prepared(app, prepare_batch(app, batch, source=source))


def prepare_batch(
    app: App, batch: dict[str, Any] | list[Any], *, source: str = "agent"
) -> list[tuple[IngestInput, Lookup]]:
    """Read a batch and do all its provider lookups, without taking the write lock.

    ``stage_prepared`` then stages the result in one short transaction, so other
    writers (the task queue, the GUI, feeds) are not locked out during the lookups.
    """
    inputs = _batch_inputs(app, batch, source=source)
    found = _prefetch(app, inputs)
    return [(item, look_up(app, item, found=found.get(n))) for n, item in enumerate(inputs)]


def stage_prepared(app: App, prepared: list[tuple[IngestInput, Lookup]]) -> dict[str, Any]:
    """Stage a prepared batch as one transaction. Duplicate and author checks run here,
    against the catalogue as it is now, so earlier items in the batch count for later ones."""
    with app.write():
        results = [ingest(app, item, looked=lk) for item, lk in prepared]
    for n, r in enumerate(results, 1):
        r["number"] = n
    return summarise(results)


def _batch_inputs(app: App, batch: dict[str, Any] | list[Any], *, source: str) -> list[IngestInput]:
    if isinstance(batch, list):
        batch = {"items": batch}
    photo_id = batch.get("photo_id")
    location = batch.get("location")
    if photo_id and not location:
        loc_id = app.db.scalar("SELECT location_id FROM photos WHERE id = ?", (photo_id,))
        location = loc_id
    shared = {
        "location": location,
        "source": batch.get("source", source),
        "tags": batch.get("tags", []),
    }
    inputs: list[IngestInput] = []
    for entry in batch.get("regions", []):
        if entry.get("not_a_book") or entry.get("same_book_as"):
            continue
        idx = entry.get("index")
        ref = _region_ref(app, photo_id, idx)
        base = {
            **shared,
            "photo_id": photo_id,
            "region": idx,
            "source_ref": ref,
            "barcode": entry.get("barcode") or _region_barcode(app, photo_id, idx),
        }
        if entry.get("split"):
            for book in entry.get("books") or [{}]:
                partial = _unsure(app, book, shared_code=bool(base["barcode"]))
                inputs.append(_to_input({**base, **book, "partial": partial}))
        else:
            inputs.append(_to_input({**base, **entry}))
    for entry in batch.get("missed", []):
        partial = _unsure(app, entry, shared_code=False)
        inputs.append(
            _to_input({**shared, "photo_id": photo_id, **entry, "partial": partial, "region": None})
        )
    for entry in batch.get("items", []):
        inputs.append(_to_input({**shared, **entry}))
    return inputs


def _unsure(app: App, book: dict[str, Any], *, shared_code: bool) -> bool:
    """Should a book from a ``split`` or ``missed`` entry be flagged PARTIAL_SPINE?

    Only when the reading may be of part of a spine: no title, or a confidence that
    is missing or below ``match.partial_confidence``. A split region's barcode is
    copied to every book in it and belongs to at most one of them, so a book that
    has no ISBN of its own is always flagged there: the flag is what stops the
    barcode's book being auto-accepted under the wrong title.
    """
    if shared_code and not book.get("isbn"):
        return True
    conf = book.get("confidence")
    floor = app.config.threshold("match.partial_confidence", 0.9)
    return not book.get("title") or conf is None or conf < floor


def _region_ref(app: App, photo_id: str | None, idx: int | None) -> str | None:
    if not photo_id or idx is None:
        return None
    return app.db.scalar(
        "SELECT id FROM photo_regions WHERE photo_id = ? AND idx = ?", (photo_id, idx)
    )


def _region_barcode(app: App, photo_id: str | None, idx: int | None) -> str | None:
    if not photo_id or idx is None:
        return None
    return app.db.scalar(
        "SELECT barcode FROM photo_regions WHERE photo_id = ? AND idx = ?", (photo_id, idx)
    )


def _to_input(d: dict[str, Any]) -> IngestInput:
    fields = {k: v for k, v in d.items() if k in IngestInput.model_fields and v is not None}
    if isinstance(fields.get("authors"), str):
        fields["authors"] = [fields["authors"]]
    if "author" in d and not fields.get("authors"):
        fields["authors"] = [d["author"]]
    if isinstance(fields.get("unreadable"), bool):
        fields["unreadable"] = "unreadable" if fields["unreadable"] else None
    return IngestInput(**fields)


GROUPS = {
    "exact": "one clear match whose title and author equal the reading",
    "choose": "several candidates to choose from",
    "check": "one candidate, but something needs a look",
    "no_match": "no candidate found",
    "unreadable": "the region could not be read",
    "pending": "lookup failed, will be retried",
    "reshoot": "seen before at the same place: the same copy?",
    "moved": "seen before somewhere else: moved here?",
}
LINK_GROUPS = ("reshoot", "moved")


def _exact(inp: dict[str, Any], cand: dict[str, Any]) -> bool:
    """The reading's title and an author's surname equal the candidate's."""
    return exact_read(
        inp.get("title"), inp.get("authors"), cand["title"], cand.get("subtitle"), cand["authors"]
    )


def group_of(item: dict[str, Any]) -> str | None:
    """Which kind of decision an open item needs (see GROUPS); None once it is settled."""
    if item["state"] not in ("pending", "needs_input"):
        return None
    flags = set(item["flags"])
    if item["state"] == "pending":
        return "pending"
    if "POSSIBLE_DUPLICATE" in flags and item.get("link"):
        return item["link"]["kind"]
    if "UNREADABLE_REGION" in flags:
        return "unreadable"
    if not item["candidates"]:
        return "no_match"
    if "MULTIPLE_CANDIDATES" in flags:
        return "choose"
    if flags <= {"NO_ISBN"} and _exact(item["input"], item["candidates"][0]):
        return "exact"
    return "check"


def confirm(app: App, item_ids: list[str]) -> dict[str, Any]:
    """Accept ``exact`` items that a person confirmed together, after seeing their titles,
    and link ``reshoot`` and ``moved`` items to the copy or item they were seen as.

    Every item must be open and in one of those groups, or nothing is done. One that turns
    out to duplicate a copy accepted earlier in the same call is left staged, flagged, so
    that the person is asked about the second copy; so is a sighting whose link no longer
    holds.
    """
    if not item_ids:
        raise UsageError("give the IDs of the items to confirm")
    item_ids = list(dict.fromkeys(item_ids))
    with app.write() as db:
        views = [view(app, i) for i in item_ids]
        wrong = [v["id"] for v in views if v["group"] not in ("exact", *LINK_GROUPS)]
        if wrong:
            raise UsageError(
                f"{len(wrong)} item(s) are not open single exact matches or sightings of a"
                " book already seen; confirm them one by one",
                data={"item_ids": wrong},
            )
        accepted, left, linked = [], [], []
        for v in views:
            item_id = v["id"]
            row, item, cands = _load(app, item_id)
            if v["group"] in LINK_GROUPS:
                raw = json.loads(row["raw"])
                if raw.get("location_id"):
                    item.location = raw["location_id"]
                a = assess(app, item, item_id=item_id, looked=_relook(app, item, cands))
                same = a.link and a.link["id"] == v["link"]["id"]
                if same and _apply_link(app, item_id, item, a.link, auto=False):
                    linked.append(item_id)
                else:
                    left.append(item_id)
                continue
            dup = cat.duplicate_info(app, cands[0])
            if dup:
                flags = [
                    f
                    for f in REASON_CODES
                    if f in {*json.loads(row["flags"]), "POSSIBLE_DUPLICATE"}
                ]
                db.update("ingest_items", {"id": item_id}, {"flags": flags})
                app.log(
                    "ingest.resolve_partial", "ingest_item", item_id, {"problems": ["duplicate"]}
                )
                left.append(item_id)
                continue
            _accept(
                app,
                item_id,
                cands[0],
                item,
                {"pick": 1, "confirm": "group", "group": "exact", "by": app.actor},
            )
            accepted.append(item_id)
    return {
        "accepted": len(accepted),
        "linked": len(linked),
        "left": [view(app, i) for i in left],
    }


def question_line(r: dict[str, Any]) -> str:
    """One short line about a staged item: what was read, and the top candidate."""
    inp = r["input"]
    read = inp.get("title") or inp.get("isbn13") or inp.get("raw_code")
    if inp.get("unreadable"):
        read = f"unreadable ({inp['unreadable']})"
    if inp.get("region") is None and inp.get("after") is not None:
        read = f"{read or '?'} [after region {inp['after']}]"
    line = (read or "?") + (f" / {', '.join(inp['authors'])}" if inp.get("authors") else "")
    if r["candidates"]:
        c = r["candidates"][0]
        line += f" -> {c['title']}"
        if c["authors"]:
            line += f" / {', '.join(c['authors'][:2])}"
        if c.get("year"):
            line += f" {c['year']}"
        if len(r["candidates"]) > 1:
            line += f" (+{len(r['candidates']) - 1} more)"
    link = r.get("link")
    if link and r.get("state") in ("pending", "needs_input"):
        where = link.get("from") or "?"
        line += f" [moved from {where}?]" if link["kind"] == "moved" else f" [seen at {where}]"
    return line


def summarise(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts, groups and one short line per question. Full items are under ``items``;
    the CLI leaves them out unless asked (``--full``), as they run to hundreds of KB."""
    linked = [r for r in results if r.get("link") and r["status"] in ("accepted", "linked")]
    accepted = [r for r in results if r["status"] == "accepted" and not r.get("link")]
    staged = [r for r in results if r["status"] == "staged"]
    groups: dict[str, int] = {}
    for r in staged:
        groups[r["group"]] = groups.get(r["group"], 0) + 1
    return {
        "accepted": len(accepted),
        "linked": len(linked),
        "staged": len(staged),
        "groups": groups,
        "questions": [
            {
                "number": r.get("number"),
                "id": r["id"],
                "group": r["group"],
                "flags": r["flags"],
                "line": question_line(r),
            }
            for r in staged
        ],
        "items": results,
    }
