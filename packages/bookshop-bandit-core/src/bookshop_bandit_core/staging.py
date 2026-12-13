"""The ingest service and staging queue.

Every channel (CLI, scanner, photos, feeds) ends in ``ingest(item)``, which
returns ``accepted`` or ``staged``. Validation, lookup, de-duplication and
event logging happen once here, whatever the input.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field

from . import catalogue as cat
from . import locations, providers, tags, timeutil
from .app import App
from .errors import NotFound, ProviderError, UsageError
from .ids import uuid7
from .isbn import clean_code, looks_like_isbn, normalise_isbn
from .matching import candidate_summary, is_single_match, rank, score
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
    confidence: float | None = None  # reader's confidence (LLM), 0..1
    unreadable: str | None = None
    partial: bool = False
    notes: str | None = None
    tags: list[str] = Field(default_factory=list)
    photo_id: str | None = None
    region: int | None = None
    confirm_duplicate: bool = False


class Assessment(BaseModel):
    flags: list[str] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    chosen: Candidate | None = None
    location_id: str | None = None
    isbn13: str | None = None
    confidence: float | None = None
    duplicate: dict[str, Any] | None = None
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


def _author_flags(app: App, cand: Candidate) -> tuple[list[str], list[dict[str, Any]]]:
    if cat.find_work(app, cand):
        return [], []  # existing work: its authors are already resolved
    flags, near = [], []
    for ref in cand.authors:
        _aid, f, n = cat.match_author(app, ref)
        flags += f
        near += n
    return sorted(set(flags)), near


def _staged_same_isbn(app: App, isbn13: str, exclude: str | None) -> bool:
    for r in app.db.all(
        "SELECT id, raw FROM ingest_items WHERE status IN ('pending', 'needs_input')"
    ):
        if r["id"] != exclude and json.loads(r["raw"]).get("isbn13") == isbn13:
            return True
    return False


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
            ):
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
    a.location_id = _location(app, item)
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

    if a.chosen:
        dup = cat.duplicate_info(app, a.chosen)
        if not dup and a.isbn13 and _staged_same_isbn(app, a.isbn13, item_id):
            dup = {
                "reason": "staged_same_isbn",
                "message": "the same ISBN is already waiting in staging",
            }
        if dup and not item.confirm_duplicate:
            a.duplicate = dup
            a.flags.append("POSSIBLE_DUPLICATE")
        f, near = _author_flags(app, a.chosen)
        a.flags += f
        a.near_authors = near
    a.flags = [f for f in REASON_CODES if f in set(a.flags)]
    return a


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


def _auto_accept_allowed(app: App, item: IngestInput, a: Assessment) -> bool:
    """Valid ISBN, exactly one provider match, known location, not already held."""
    return bool(
        app.config.threshold("ingest.auto_accept", True)
        and a.auto_ok
        and a.isbn13
        and a.location_id
    )


def _route_tags(app: App, item: IngestInput) -> list[str]:
    return list(item.tags)


def _accept(
    app: App,
    item_id: str,
    cand: Candidate,
    location_id: str | None,
    item: IngestInput,
    resolution: dict[str, Any] | None = None,
) -> str:
    res = cat.upsert_candidate(app, cand)
    cid = cat.add_copy(app, res["edition_id"], location_id, notes=item.notes)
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
    app.log("ingest.accept", "ingest_item", item_id, {"copy_id": cid, "work_id": res["work_id"]})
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
    raw = item.model_dump(exclude_defaults=True)
    raw["source"] = item.source
    if a.isbn13:
        raw["isbn13"] = a.isbn13
    if item.barcode and not a.isbn13:
        raw["raw_code"] = clean_code(item.barcode)
    if a.location_id:
        raw["location_id"] = a.location_id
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
        if _auto_accept_allowed(app, item, a):
            _accept(app, item_id, a.chosen, a.location_id, item)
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
        "status": (
            "accepted"
            if r["status"] == "accepted"
            else ("rejected" if r["status"] == "rejected" else "staged")
        ),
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
                "unreadable",
                "notes",
            )
            if k in raw
        },
        "location": locations.path_of(app, raw.get("location_id")),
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
    elif status in ("pending", "needs_input", "accepted", "rejected"):
        where, params = "status = ?", (status,)
    else:
        raise UsageError("status must be open, all, pending, needs_input, accepted or rejected")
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
) -> dict[str, Any]:
    """Resolve a staged item. Accepts when a candidate and a location are settled."""
    row, item, cands = _load(app, item_id)
    if row["status"] in ("accepted", "rejected"):
        raise UsageError(f"item is already {row['status']}")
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
    if location:
        loc_id = locations.resolve(app, location)
        item.location = loc_id
        raw["location_id"] = loc_id
    elif raw.get("location_id"):
        item.location = raw["location_id"]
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

    loc_id = raw.get("location_id")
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
                loc_id,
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


def reject_item(app: App, item_id: str, reason: str | None = None) -> dict[str, Any]:
    row, _item, _ = _load(app, item_id)
    if row["status"] in ("accepted", "rejected"):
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
    return view(app, item_id)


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
                _accept(app, r["id"], a.chosen, a.location_id, item)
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
}


def _exact(inp: dict[str, Any], cand: dict[str, Any]) -> bool:
    """The reading's title and an author's surname equal the candidate's."""
    title, authors = inp.get("title"), inp.get("authors") or []
    if not title or not authors:
        return False
    t = normalise_title(title)
    cand_titles = {
        normalise_title(cand["title"]),
        normalise_title(cand["title"].split(":")[0]),
        normalise_title(f"{cand['title']} {cand.get('subtitle') or ''}"),
    }
    return t in cand_titles and bool(
        {surname(a) for a in authors} & {surname(a) for a in cand["authors"]}
    )


def group_of(item: dict[str, Any]) -> str | None:
    """Which kind of decision an open item needs (see GROUPS); None once it is settled."""
    if item["state"] not in ("pending", "needs_input"):
        return None
    flags = set(item["flags"])
    if item["state"] == "pending":
        return "pending"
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
    """Accept ``exact`` items that a person confirmed together, after seeing their titles.

    Every item must be open and in the ``exact`` group, or nothing is accepted. One that
    turns out to duplicate a copy accepted earlier in the same call is left staged, flagged,
    so that the person is asked about the second copy.
    """
    if not item_ids:
        raise UsageError("give the IDs of the items to confirm")
    item_ids = list(dict.fromkeys(item_ids))
    with app.write() as db:
        views = [view(app, i) for i in item_ids]
        wrong = [v["id"] for v in views if v["group"] != "exact"]
        if wrong:
            raise UsageError(
                f"{len(wrong)} item(s) are not open single exact matches; confirm them one by one",
                data={"item_ids": wrong},
            )
        accepted, left = [], []
        for item_id in item_ids:
            row, item, cands = _load(app, item_id)
            raw = json.loads(row["raw"])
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
                raw.get("location_id"),
                item,
                {"pick": 1, "confirm": "group", "group": "exact", "by": app.actor},
            )
            accepted.append(item_id)
    return {
        "accepted": len(accepted),
        "left": [view(app, i) for i in left],
    }


def question_line(r: dict[str, Any]) -> str:
    """One short line about a staged item: what was read, and the top candidate."""
    inp = r["input"]
    read = inp.get("title") or inp.get("isbn13") or inp.get("raw_code")
    if inp.get("unreadable"):
        read = f"unreadable ({inp['unreadable']})"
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
    return line


def summarise(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts, groups and one short line per question. Full items are under ``items``;
    the CLI leaves them out unless asked (``--full``), as they run to hundreds of KB."""
    accepted = [r for r in results if r["status"] == "accepted"]
    staged = [r for r in results if r["status"] == "staged"]
    groups: dict[str, int] = {}
    for r in staged:
        groups[r["group"]] = groups.get(r["group"], 0) + 1
    return {
        "accepted": len(accepted),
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
