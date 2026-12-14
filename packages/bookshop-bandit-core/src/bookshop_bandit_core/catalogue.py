"""Catalogue services: works, editions, copies, authors, publishers, series."""

from __future__ import annotations

import difflib
import json
import sqlite3
from typing import Any

from . import locations, timeutil
from .app import App
from .errors import NotFound, UsageError
from .ids import uuid7
from .isbn import isbn13_to_10, normalise_isbn, work_isbns
from .normalise import (
    fold,
    normalise_person,
    normalise_publisher,
    normalise_title,
    sort_name,
    surname,
    work_match_key,
)
from .providers.base import AuthorRef, Candidate

ENTITY_TABLES = {
    "work": "works",
    "edition": "editions",
    "copy": "copies",
    "author": "authors",
    "publisher": "publishers",
    "series": "series",
    "location": "locations",
    "tag_group": "tag_groups",
}
VISIBILITIES = ("public", "private")
COPY_STATUSES = ("present", "missing", "removed", "transferred")
ACTIVE_COPY = ("present", "missing")  # copies that count as "held"

EDITABLE: dict[str, dict[str, type]] = {
    "work": {
        "title": str,
        "subtitle": str,
        "first_published_year": int,
        "language": str,
        "ol_work_key": str,
        "wikidata_qid": str,
        "series_index": str,
        "match_key": str,
    },
    "edition": {
        "isbn13": str,
        "isbn10": str,
        "year": int,
        "format": str,
        "pages": int,
        "language": str,
        "cover_url": str,
    },
    "copy": {
        "shelf_position": str,
        "condition": str,
        "acquired": str,
        "notes": str,
        "status": str,
        "last_seen": str,
    },
    "author": {"name": str, "sort_name": str, "ol_author_key": str, "wikidata_qid": str},
    "publisher": {"name": str, "wikidata_qid": str, "parent_id": str},
    "series": {"name": str, "ol_series_key": str},
}
REQUIRED = {  # columns an edit may change but never clear
    "work": ("title",),
    "copy": ("status",),
    "author": ("name", "sort_name"),
    "publisher": ("name",),
    "series": ("name",),
}


# -- managed by ISBN ---------------------------------------------------------------------
def edition_managed(row: Any) -> bool:
    """An edition with an ISBN (its own or its work's) keeps the providers' details until
    someone edits it by hand."""
    return not row["manual"] and bool(row["isbn13"] or work_isbns(row["provider_ids"]))


def work_managed(app: App, work_id: str) -> bool:
    """A work is managed while any of its editions has an ISBN and nobody has edited it."""
    if app.db.scalar("SELECT manual FROM works WHERE id = ?", (work_id,)):
        return False
    return any(
        e["isbn13"] or work_isbns(e["provider_ids"])
        for e in app.db.all(
            "SELECT isbn13, provider_ids FROM editions WHERE work_id = ?", (work_id,)
        )
    )


def managed(app: App, entity: str, row: dict[str, Any]) -> bool:
    if entity == "edition":
        return edition_managed(row)
    return entity == "work" and work_managed(app, row["id"])


# -- lookup --------------------------------------------------------------------------
def find_entity(app: App, entity_id: str) -> tuple[str, dict[str, Any]]:
    for entity, table in ENTITY_TABLES.items():
        row = app.db.one(f"SELECT * FROM {table} WHERE id = ?", (entity_id,))
        if row:
            return entity, dict(row)
    raise NotFound(f"no entity with id {entity_id}", data={"id": entity_id})


def _set_provenance(app: App, entity: str, entity_id: str, fields: dict[str, str]) -> None:
    now = timeutil.now()
    for field, source in fields.items():
        app.db.conn.execute(
            "INSERT OR REPLACE INTO field_provenance (entity, entity_id, field, source, recorded)"
            " VALUES (?, ?, ?, ?, ?)",
            (entity, entity_id, field, source, now),
        )


# -- authors -------------------------------------------------------------------------
def _initials_compatible(a: list[str], b: list[str]) -> bool:
    """'j r r tolkien' vs 'john ronald reuel tolkien': same surname, initials agree."""
    if not a or not b or a[-1] != b[-1]:
        return False
    fa, fb = a[:-1], b[:-1]
    if not fa or not fb:
        return True
    return all(x[0] == y[0] for x, y in zip(fa, fb))


def match_author(app: App, ref: AuthorRef) -> tuple[str | None, list[str], list[dict[str, Any]]]:
    """Resolve without writing: (author_id or None, flags, near-matches)."""
    db = app.db
    if ref.ol_author_key:
        row = db.one("SELECT id FROM authors WHERE ol_author_key = ?", (ref.ol_author_key,))
        if row:
            return row["id"], [], []
    if ref.wikidata_qid:
        row = db.one("SELECT id FROM authors WHERE wikidata_qid = ?", (ref.wikidata_qid,))
        if row:
            return row["id"], [], []
    norm = normalise_person(ref.name)
    exact = []
    near = []
    toks = norm.split()
    for row in db.all(
        "SELECT id, name, normalised_name, aliases, ol_author_key, wikidata_qid FROM authors"
    ):
        names = [row["normalised_name"]] + [normalise_person(a) for a in json.loads(row["aliases"])]
        if norm in names:
            exact.append(dict(row))
            continue
        for n in names:
            ratio = difflib.SequenceMatcher(None, norm, n).ratio()
            if ratio >= 0.88 or _initials_compatible(toks, n.split()):
                near.append(dict(row))
                break
    # An exact name whose external key disagrees with ours is a different person
    exact_ok = [
        r
        for r in exact
        if not (
            ref.ol_author_key and r["ol_author_key"] and r["ol_author_key"] != ref.ol_author_key
        )
    ]
    if len(exact_ok) == 1:
        return exact_ok[0]["id"], [], []
    if len(exact_ok) > 1 or exact or near:
        cands = exact_ok or exact or near
        return None, ["AUTHOR_AMBIGUOUS"], [{"id": r["id"], "name": r["name"]} for r in cands]
    return None, [], []


def resolve_author(app: App, ref: AuthorRef) -> tuple[str, list[str]]:
    """Find or create an author. Near-matches create a new row and are flagged, never merged."""
    aid, flags, _near = match_author(app, ref)
    now = timeutil.now()
    if aid:
        row = app.db.one("SELECT ol_author_key, wikidata_qid FROM authors WHERE id = ?", (aid,))
        fill = {}
        if ref.ol_author_key and not row["ol_author_key"]:
            fill["ol_author_key"] = ref.ol_author_key
        if ref.wikidata_qid and not row["wikidata_qid"]:
            fill["wikidata_qid"] = ref.wikidata_qid
        if fill:
            app.db.update("authors", {"id": aid}, {**fill, "updated": now})
            app.log("author.update", "author", aid, fill)
        return aid, flags
    aid = uuid7()
    app.db.insert(
        "authors",
        {
            "id": aid,
            "name": ref.name,
            "sort_name": sort_name(ref.name),
            "normalised_name": normalise_person(ref.name),
            "ol_author_key": ref.ol_author_key,
            "wikidata_qid": ref.wikidata_qid,
            "aliases": [],
            "created": now,
            "updated": now,
        },
    )
    app.log("author.add", "author", aid, {"name": ref.name, "flags": flags})
    return aid, flags


# -- publishers and series -----------------------------------------------------------------
def resolve_publisher(app: App, name: str) -> str:
    norm = normalise_publisher(name)
    for row in app.db.all("SELECT id, normalised_name, aliases FROM publishers"):
        if norm == row["normalised_name"] or norm in [
            normalise_publisher(a) for a in json.loads(row["aliases"])
        ]:
            return row["id"]
    pid = uuid7()
    now = timeutil.now()
    app.db.insert(
        "publishers",
        {
            "id": pid,
            "name": name.strip(),
            "normalised_name": norm,
            "aliases": [],
            "created": now,
            "updated": now,
        },
    )
    app.log("publisher.add", "publisher", pid, {"name": name})
    return pid


def publisher_root(app: App, pid: str) -> str:
    seen = set()
    while pid not in seen:
        seen.add(pid)
        parent = app.db.scalar("SELECT parent_id FROM publishers WHERE id = ?", (pid,))
        if not parent:
            return pid
        pid = parent
    return pid


def resolve_series(app: App, name: str) -> str:
    norm = normalise_title(name)
    row = app.db.one("SELECT id FROM series WHERE normalised_name = ?", (norm,))
    if row:
        return row["id"]
    sid = uuid7()
    now = timeutil.now()
    app.db.insert(
        "series",
        {"id": sid, "name": name.strip(), "normalised_name": norm, "created": now, "updated": now},
    )
    app.log("series.add", "series", sid, {"name": name})
    return sid


# -- works and editions -------------------------------------------------------------------
def find_work(app: App, cand: Candidate) -> str | None:
    db = app.db
    if cand.ol_work_key:
        row = db.one("SELECT id FROM works WHERE ol_work_key = ?", (cand.ol_work_key,))
        if row:
            return row["id"]
    if cand.isbn13:
        row = db.one("SELECT work_id FROM editions WHERE isbn13 = ?", (cand.isbn13,))
        if row:
            return row["work_id"]
    first = cand.authors[0].name if cand.authors else None
    key = work_match_key(cand.title, first)
    row = db.one(
        "SELECT id, ol_work_key FROM works WHERE match_key = ? ORDER BY id LIMIT 1", (key,)
    )
    if row and not (
        row["ol_work_key"] and cand.ol_work_key and row["ol_work_key"] != cand.ol_work_key
    ):
        return row["id"]
    return None


def first_author_name(app: App, work_id: str) -> str | None:
    return app.db.scalar(
        "SELECT a.name FROM work_authors wa JOIN authors a ON a.id = wa.author_id"
        " WHERE wa.work_id = ? ORDER BY wa.position, a.sort_name LIMIT 1",
        (work_id,),
    )


def refresh_match_key(app: App, work_id: str) -> None:
    w = app.db.one("SELECT title, match_key FROM works WHERE id = ?", (work_id,))
    key = work_match_key(w["title"], first_author_name(app, work_id))
    if key != w["match_key"]:
        app.db.update("works", {"id": work_id}, {"match_key": key})


def upsert_candidate(app: App, cand: Candidate) -> dict[str, Any]:
    """Create or reuse the work and edition for a provider candidate. Call inside write()."""
    now = timeutil.now()
    flags: list[str] = []
    prov = cand.provenance or {}
    src = lambda f: prov.get(f, cand.provider)  # noqa: E731

    work_id = find_work(app, cand)
    created_work = False
    if not work_id:
        work_id = uuid7()
        series_id = resolve_series(app, cand.series) if cand.series else None
        app.db.insert(
            "works",
            {
                "id": work_id,
                "title": cand.title,
                "subtitle": cand.subtitle,
                "first_published_year": cand.first_published_year or cand.year,
                "language": cand.language,
                "ol_work_key": cand.ol_work_key,
                "series_id": series_id,
                "series_index": cand.series_index,
                "created": now,
                "updated": now,
            },
        )
        created_work = True
        for pos, ref in enumerate(cand.authors):
            aid, aflags = resolve_author(app, ref)
            flags += aflags
            app.db.conn.execute(
                "INSERT OR IGNORE INTO work_authors (work_id, author_id, role, position) VALUES (?, ?, ?, ?)",
                (
                    work_id,
                    aid,
                    (
                        ref.role
                        if ref.role in ("author", "editor", "translator", "illustrator")
                        else "author"
                    ),
                    pos,
                ),
            )
        refresh_match_key(app, work_id)
        _set_provenance(
            app,
            "work",
            work_id,
            {
                f: src(f)
                for f in ("title", "subtitle", "first_published_year", "ol_work_key")
                if getattr(cand, f, None)
            },
        )
        app.log("work.add", "work", work_id, {"title": cand.title, "ol_work_key": cand.ol_work_key})
    else:
        w = app.db.one(
            "SELECT ol_work_key, first_published_year, manual FROM works WHERE id = ?", (work_id,)
        )
        fill = {}
        if cand.ol_work_key and not w["ol_work_key"]:
            fill["ol_work_key"] = cand.ol_work_key
        if cand.first_published_year and not w["first_published_year"]:
            fill["first_published_year"] = cand.first_published_year
        if fill and not w["manual"]:  # what someone typed is not overwritten
            app.db.update("works", {"id": work_id}, {**fill, "updated": now})
            app.log("work.update", "work", work_id, fill)

    edition_id = None
    created_edition = False
    if cand.isbn13:
        row = app.db.one("SELECT id FROM editions WHERE isbn13 = ?", (cand.isbn13,))
        edition_id = row["id"] if row else None
    if not edition_id:
        edition_id = uuid7()
        app.db.insert(
            "editions",
            {
                "id": edition_id,
                "work_id": work_id,
                "isbn13": cand.isbn13,
                "isbn10": cand.isbn10 or (isbn13_to_10(cand.isbn13) if cand.isbn13 else None),
                "year": cand.year,
                "format": cand.format,
                "pages": cand.pages,
                "language": cand.language,
                "cover_url": cand.cover_url,
                "provider_ids": cand.provider_ids,
                "created": now,
                "updated": now,
            },
        )
        created_edition = True
        for name in cand.publishers[:3]:
            pid = resolve_publisher(app, name)
            app.db.conn.execute(
                "INSERT OR IGNORE INTO edition_publishers (edition_id, publisher_id, role) VALUES (?, ?, 'publisher')",
                (edition_id, pid),
            )
        _set_provenance(
            app,
            "edition",
            edition_id,
            {
                f: src(f)
                for f in ("year", "format", "pages", "language", "cover_url")
                if getattr(cand, f, None)
            },
        )
        app.log("edition.add", "edition", edition_id, {"work_id": work_id, "isbn13": cand.isbn13})
    return {
        "work_id": work_id,
        "edition_id": edition_id,
        "created_work": created_work,
        "created_edition": created_edition,
        "flags": sorted(set(flags)),
    }


# -- copies --------------------------------------------------------------------------------
def add_copy(
    app: App,
    edition_id: str,
    location_id: str | None,
    *,
    notes: str | None = None,
    copy_id: str | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    cid = copy_id or uuid7()
    now = timeutil.now()
    app.db.insert(
        "copies",
        {
            "id": cid,
            "edition_id": edition_id,
            "location_id": location_id,
            "notes": notes,
            "status": "present",
            "acquired": None,
            "created": now,
            "updated": now,
            **(extra or {}),
        },
    )
    app.log(
        "copy.add",
        "copy",
        cid,
        {"edition_id": edition_id, "location": locations.path_of(app, location_id)},
    )
    from . import tags

    tags.apply_location_defaults(app, cid, location_id)
    return cid


def held_copies_of_isbn(app: App, isbn13: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in app.db.all(
            "SELECT c.id, c.location_id, c.status FROM copies c JOIN editions e ON e.id = c.edition_id"
            f" WHERE e.isbn13 = ? AND c.status IN {ACTIVE_COPY}",
            (isbn13,),
        )
    ]


def held_copies_of_work(app: App, work_id: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in app.db.all(
            "SELECT c.id, c.location_id, c.status, e.isbn13 FROM copies c JOIN editions e ON e.id = c.edition_id"
            f" WHERE e.work_id = ? AND c.status IN {ACTIVE_COPY}",
            (work_id,),
        )
    ]


def duplicate_info(app: App, cand: Candidate) -> dict[str, Any] | None:
    """Already held? Same ISBN, or another edition of the same work (a double-up)."""
    if cand.isbn13:
        held = held_copies_of_isbn(app, cand.isbn13)
        if held:
            return {
                "message": f"ISBN {cand.isbn13} is already held",
                "reason": "same_isbn",
                "copies": held,
            }
    work_id = find_work(app, cand)
    if work_id:
        held = held_copies_of_work(app, work_id)
        if held:
            return {
                "message": f"another edition of '{cand.title}' is already held",
                "reason": "same_work",
                "work_id": work_id,
                "copies": held,
            }
    return None


def add_isbn(
    app: App,
    raw_isbn: str,
    location: str | None,
    *,
    allow_duplicate: bool = False,
    notes: str | None = None,
) -> dict[str, Any]:
    """Direct add by ISBN (the ingest service wraps this with staging rules)."""
    isbn = normalise_isbn(raw_isbn)
    if not isbn:
        raise UsageError(f"'{raw_isbn}' is not a valid ISBN")
    loc_id = locations.resolve(app, location) if location else None
    from .providers import lookup_isbn

    cand = lookup_isbn(app, isbn)
    if not cand:
        raise NotFound(f"no provider knows ISBN {isbn}", data={"isbn13": isbn})
    dup = duplicate_info(app, cand)
    if dup and not allow_duplicate:
        from .errors import NeedsInput

        raise NeedsInput(dup["message"], data={"flags": ["POSSIBLE_DUPLICATE"], **dup})
    with app.write():
        res = upsert_candidate(app, cand)
        cid = add_copy(app, res["edition_id"], loc_id, notes=notes)
    return {
        **res,
        "copy_id": cid,
        "title": cand.title,
        "isbn13": isbn,
        "location": locations.path_of(app, loc_id),
    }


# -- reads ---------------------------------------------------------------------------------
def work_authors(app: App, work_id: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in app.db.all(
            "SELECT a.id, a.name, a.sort_name, wa.role FROM work_authors wa JOIN authors a ON a.id = wa.author_id"
            " WHERE wa.work_id = ? ORDER BY wa.position, a.sort_name",
            (work_id,),
        )
    ]


def edition_publishers(app: App, edition_id: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in app.db.all(
            "SELECT p.id, p.name, ep.role FROM edition_publishers ep JOIN publishers p ON p.id = ep.publisher_id"
            " WHERE ep.edition_id = ? ORDER BY p.name",
            (edition_id,),
        )
    ]


def work_summary(app: App, work_id: str, *, with_copies: bool = True) -> dict[str, Any]:
    w = dict(app.db.one("SELECT * FROM works WHERE id = ?", (work_id,)))
    eds = []
    for e in app.db.all("SELECT * FROM editions WHERE work_id = ? ORDER BY year, id", (work_id,)):
        ed = {k: e[k] for k in ("id", "isbn13", "year", "format", "pages")}
        ed["publishers"] = [p["name"] for p in edition_publishers(app, e["id"])]
        ed["work_isbns"] = work_isbns(e["provider_ids"])
        ed["managed"] = edition_managed(e)
        if with_copies:
            ed["copies"] = [
                {
                    "id": c["id"],
                    "status": c["status"],
                    "location": locations.path_of(app, c["location_id"]),
                }
                for c in app.db.all(
                    "SELECT * FROM copies WHERE edition_id = ? ORDER BY id", (e["id"],)
                )
            ]
        eds.append(ed)
    series = (
        app.db.scalar("SELECT name FROM series WHERE id = ?", (w["series_id"],))
        if w["series_id"]
        else None
    )
    return {
        "work_id": w["id"],
        "title": w["title"],
        "subtitle": w["subtitle"],
        "authors": [a["name"] for a in work_authors(app, work_id)],
        "first_published_year": w["first_published_year"],
        "managed": not w["manual"] and any(e["isbn13"] or e["work_isbns"] for e in eds),
        "series": series,
        "series_index": w["series_index"],
        "editions": eds,
    }


def search(app: App, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
    """Search works by ISBN, title, subtitle, author or series. Results are numbered."""
    isbn = normalise_isbn(query)
    ids: list[str] = []
    if isbn:
        ids = [
            r["work_id"]
            for r in app.db.all("SELECT work_id FROM editions WHERE isbn13 = ?", (isbn,))
        ]
    else:
        terms = fold(query).split()
        rows = app.db.all(
            "SELECT w.id, w.title, w.subtitle, s.name AS series,"
            " (SELECT group_concat(a.name || ' ' || a.aliases, ' ') FROM work_authors wa"
            "   JOIN authors a ON a.id = wa.author_id WHERE wa.work_id = w.id) AS names"
            " FROM works w LEFT JOIN series s ON s.id = w.series_id ORDER BY w.title, w.id"
        )
        for r in rows:
            hay = fold(
                " ".join(x or "" for x in (r["title"], r["subtitle"], r["series"], r["names"]))
            )
            hay_words = set(hay.split())
            if all(t in hay_words or t in hay for t in terms):
                ids.append(r["id"])
    out = []
    for n, wid in enumerate(ids[:limit], 1):
        out.append({"number": n, **work_summary(app, wid)})
    return out


def show(app: App, entity_id: str) -> dict[str, Any]:
    entity, row = find_entity(app, entity_id)
    from . import tags

    out: dict[str, Any] = {"entity": entity, **_decode(row)}
    if entity == "work":
        out.update(work_summary(app, entity_id))
        out["authors"] = work_authors(app, entity_id)
    elif entity == "edition":
        out["publishers"] = edition_publishers(app, entity_id)
        out["work"] = {
            "id": row["work_id"],
            "title": app.db.scalar("SELECT title FROM works WHERE id = ?", (row["work_id"],)),
        }
        out["copies"] = [
            dict(r)
            for r in app.db.all(
                "SELECT id, status, location_id FROM copies WHERE edition_id = ?", (entity_id,)
            )
        ]
    elif entity == "copy":
        ed = app.db.one("SELECT * FROM editions WHERE id = ?", (row["edition_id"],))
        out["location"] = locations.path_of(app, row["location_id"])
        out["edition"] = {
            "id": ed["id"],
            "isbn13": ed["isbn13"],
            "year": ed["year"],
            "format": ed["format"],
        }
        out["work"] = {
            "id": ed["work_id"],
            "title": app.db.scalar("SELECT title FROM works WHERE id = ?", (ed["work_id"],)),
        }
    elif entity == "author":
        out["works"] = [
            dict(r)
            for r in app.db.all(
                "SELECT w.id, w.title, wa.role FROM work_authors wa JOIN works w ON w.id = wa.work_id"
                " WHERE wa.author_id = ? ORDER BY w.title",
                (entity_id,),
            )
        ]
    elif entity == "location":
        out["path"] = locations.path_of(app, entity_id)
        out["copies"] = app.db.scalar(
            "SELECT count(*) FROM copies WHERE location_id = ?", (entity_id,)
        )
    if entity in ("work", "edition"):
        out["managed"] = managed(app, entity, row)
    if entity == "copy":
        from . import photos

        out["photos"] = photos.of_copy(app, entity_id)
    if entity in ("work", "edition", "copy"):
        out["tags"] = tags.tags_for(app, entity, entity_id)
    out["provenance"] = {
        r["field"]: r["source"]
        for r in app.db.all(
            "SELECT field, source FROM field_provenance WHERE entity_id = ?", (entity_id,)
        )
    }
    return out


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in row.items():
        if k in ("aliases", "provider_ids") and isinstance(v, str):
            v = json.loads(v)
        out[k] = v
    return out


# -- writes --------------------------------------------------------------------------------
def edit(
    app: App, entity_id: str, assignments: dict[str, str], *, unlock: bool = False
) -> dict[str, Any]:
    """Change fields by hand. A work or edition managed by its ISBN needs ``unlock``: it is
    then kept by hand from now on. ``unlock`` with no assignments only unlocks it."""
    entity, row = find_entity(app, entity_id)
    allowed = EDITABLE.get(entity)
    if not allowed:
        raise UsageError(f"{entity} records cannot be edited with `edit`")
    is_managed = managed(app, entity, row)
    if is_managed and not unlock and assignments:
        isbn = row.get("isbn13") if entity == "edition" else None
        raise UsageError(
            f"this {entity} is managed by {f'ISBN {isbn}' if isbn else 'its ISBN'}: its details"
            " come from the book providers. Pass --unlock to edit it by hand; it is then no"
            " longer managed.",
            data={"id": entity_id, "entity": entity, "managed": True},
        )
    if not assignments and not unlock:
        raise UsageError("nothing to change: give field=value, or --unlock")
    values: dict[str, Any] = {}
    for field, raw in assignments.items():
        if field not in allowed:
            raise UsageError(
                f"cannot edit {entity}.{field}; editable: {', '.join(sorted(allowed))}"
            )
        if raw in ("", "null", "none"):
            if field in REQUIRED.get(entity, ()):
                raise UsageError(f"{entity}.{field} cannot be empty")
            values[field] = None
        elif allowed[field] is int:
            try:
                values[field] = int(raw)
            except ValueError as e:
                raise UsageError(f"{field} must be a whole number") from e
        else:
            values[field] = raw
    if entity == "copy" and "status" in values and values["status"] not in COPY_STATUSES:
        raise UsageError(f"status must be one of {', '.join(COPY_STATUSES)}")
    if entity == "edition" and values.get("isbn13"):
        isbn = normalise_isbn(values["isbn13"])
        if not isbn:
            raise UsageError("invalid ISBN")
        values["isbn13"] = isbn
    if entity == "author" and "name" in values:
        values["normalised_name"] = normalise_person(values["name"])
        values.setdefault("sort_name", sort_name(values["name"]))
    if entity == "publisher" and "name" in values:
        values["normalised_name"] = normalise_publisher(values["name"])
    if entity == "publisher" and values.get("parent_id"):
        find_entity(app, values["parent_id"])
    if entity == "series" and "name" in values:
        values["normalised_name"] = normalise_title(values["name"])
    table = ENTITY_TABLES[entity]
    unlocked = entity in ("work", "edition") and not row["manual"]
    with app.write() as db:
        if unlocked:  # edited by hand: what was typed now outranks the providers
            values["manual"] = 1
        if "updated" in row:
            values["updated"] = timeutil.now()
        try:
            db.update(table, {"id": entity_id}, values)
        except sqlite3.IntegrityError as e:
            raise UsageError(f"another {entity} already has that value ({e})") from e
        if entity == "work" and "title" in values:
            refresh_match_key(app, entity_id)
        if entity == "author":
            for r in db.all("SELECT work_id FROM work_authors WHERE author_id = ?", (entity_id,)):
                refresh_match_key(app, r["work_id"])
        _set_provenance(app, entity, entity_id, {f: "manual" for f in assignments})
        change: dict[str, Any] = {
            "before": {k: row.get(k) for k in assignments},
            "after": {k: values[k] for k in assignments},
        }
        if is_managed:
            change["unlocked"] = True
        app.log(f"{entity}.edit", entity, entity_id, change)
    return show(app, entity_id)


def move(app: App, copy_id: str, location: str) -> dict[str, Any]:
    entity, row = find_entity(app, copy_id)
    if entity != "copy":
        raise UsageError("only copies can be moved")
    lid = locations.resolve(app, location)
    with app.write() as db:
        db.update("copies", {"id": copy_id}, {"location_id": lid, "updated": timeutil.now()})
        app.log(
            "copy.move",
            "copy",
            copy_id,
            {"from": locations.path_of(app, row["location_id"]), "to": locations.path_of(app, lid)},
        )
    return {"copy_id": copy_id, "location": locations.path_of(app, lid)}


def remove(app: App, entity_id: str) -> dict[str, Any]:
    """Copies are marked removed; works and editions with no copies are deleted."""
    entity, row = find_entity(app, entity_id)
    with app.write() as db:
        if entity == "copy":
            db.update("copies", {"id": entity_id}, {"status": "removed", "updated": timeutil.now()})
            app.log("copy.remove", "copy", entity_id, {"previous_status": row["status"]})
            return {"copy_id": entity_id, "status": "removed"}
        if entity == "edition":
            if db.scalar("SELECT count(*) FROM copies WHERE edition_id = ?", (entity_id,)):
                raise UsageError("edition still has copies; remove the copies first")
            db.conn.execute("DELETE FROM entity_tags WHERE entity_id = ?", (entity_id,))
            db.conn.execute("DELETE FROM editions WHERE id = ?", (entity_id,))
            app.log("edition.delete", "edition", entity_id, {"isbn13": row["isbn13"]})
            return {"edition_id": entity_id, "deleted": True}
        if entity == "work":
            if db.scalar("SELECT count(*) FROM editions WHERE work_id = ?", (entity_id,)):
                raise UsageError("work still has editions; remove those first")
            db.conn.execute("DELETE FROM entity_tags WHERE entity_id = ?", (entity_id,))
            db.conn.execute("DELETE FROM works WHERE id = ?", (entity_id,))
            app.log("work.delete", "work", entity_id, {"title": row["title"]})
            return {"work_id": entity_id, "deleted": True}
    raise UsageError(f"{entity} records cannot be removed; use merge for duplicates")


def set_visibility(app: App, entity_id: str, visibility: str) -> dict[str, Any]:
    if visibility not in (*VISIBILITIES, "default"):
        raise UsageError("visibility must be public, private or default")
    entity, row = find_entity(app, entity_id)
    if entity == "tag_group" and visibility == "default":
        visibility = "private"
    value = None if visibility == "default" else visibility
    with app.write() as db:
        db.update(ENTITY_TABLES[entity], {"id": entity_id}, {"visibility": value})
        app.log("visibility.set", entity, entity_id, {"from": row.get("visibility"), "to": value})
    return {"entity": entity, "id": entity_id, "visibility": value or "default"}


def merge_entities(app: App, entity: str, keep_id: str, drop_id: str) -> dict[str, Any]:
    """Merge duplicate authors or publishers: references move to ``keep_id``."""
    if keep_id == drop_id:
        raise UsageError("cannot merge a record into itself")
    table = {"author": "authors", "publisher": "publishers"}[entity]
    k = app.db.one(f"SELECT * FROM {table} WHERE id = ?", (keep_id,))
    d = app.db.one(f"SELECT * FROM {table} WHERE id = ?", (drop_id,))
    if not k or not d:
        raise NotFound(f"both ids must be {entity}s")
    with app.write() as db:
        aliases = sorted(
            set(json.loads(k["aliases"]) + json.loads(d["aliases"]) + [d["name"]]) - {k["name"]}
        )
        fill: dict[str, Any] = {"aliases": aliases, "updated": timeutil.now()}
        for col in ("ol_author_key", "wikidata_qid"):
            if col in k.keys() and not k[col] and d[col]:
                fill[col] = d[col]
        if entity == "author":
            for r in db.all(
                "SELECT work_id, role, position FROM work_authors WHERE author_id = ?", (drop_id,)
            ):
                db.conn.execute(
                    "INSERT OR IGNORE INTO work_authors (work_id, author_id, role, position)"
                    " VALUES (?, ?, ?, ?)",
                    (r["work_id"], keep_id, r["role"], r["position"]),
                )
            db.conn.execute("DELETE FROM work_authors WHERE author_id = ?", (drop_id,))
        else:
            for r in db.all(
                "SELECT edition_id, role FROM edition_publishers WHERE publisher_id = ?", (drop_id,)
            ):
                db.conn.execute(
                    "INSERT OR IGNORE INTO edition_publishers (edition_id, publisher_id, role)"
                    " VALUES (?, ?, ?)",
                    (r["edition_id"], keep_id, r["role"]),
                )
            db.conn.execute("DELETE FROM edition_publishers WHERE publisher_id = ?", (drop_id,))
            db.conn.execute(
                "UPDATE publishers SET parent_id = ? WHERE parent_id = ?", (keep_id, drop_id)
            )
        # unique keys move only after the dropped row is gone
        db.conn.execute(f"DELETE FROM {table} WHERE id = ?", (drop_id,))
        db.update(table, {"id": keep_id}, fill)
        app.log(f"{entity}.merge", entity, keep_id, {"merged": drop_id, "name": d["name"]})
    return {"kept": keep_id, "merged": drop_id, "aliases": aliases}


def list_entities(app: App, entity: str) -> list[dict[str, Any]]:
    if entity == "author":
        rows = app.db.all(
            "SELECT a.id, a.name, a.sort_name, a.ol_author_key, a.wikidata_qid,"
            " (SELECT count(*) FROM work_authors wa WHERE wa.author_id = a.id) AS works"
            " FROM authors a ORDER BY a.sort_name, a.id"
        )
    elif entity == "publisher":
        rows = app.db.all(
            "SELECT p.id, p.name, p.parent_id, p.wikidata_qid,"
            " (SELECT count(*) FROM edition_publishers ep WHERE ep.publisher_id = p.id) AS editions"
            " FROM publishers p ORDER BY p.normalised_name, p.id"
        )
    else:
        rows = app.db.all(
            "SELECT s.id, s.name, s.ol_series_key,"
            " (SELECT count(*) FROM works w WHERE w.series_id = s.id) AS works"
            " FROM series s ORDER BY s.normalised_name, s.id"
        )
    return [{"number": n, **dict(r)} for n, r in enumerate(rows, 1)]


def surname_of_first_author(app: App, work_id: str) -> str:
    return surname(first_author_name(app, work_id))
