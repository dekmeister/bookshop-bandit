"""Location tree (site > room > case > shelf) with aliases."""

from __future__ import annotations

import json
from typing import Any

from . import timeutil
from .app import App
from .errors import NotFound, UsageError
from .ids import uuid7
from .normalise import fold
from .isbn import work_isbns

KINDS = ["site", "room", "case", "shelf"]


def _rows(app: App) -> list[dict[str, Any]]:
    return [dict(r) for r in app.db.all("SELECT * FROM locations ORDER BY name, id")]


def path_of(app: App, loc_id: str | None) -> str | None:
    if not loc_id:
        return None
    parts = []
    seen = set()
    cur = loc_id
    while cur and cur not in seen:
        seen.add(cur)
        row = app.db.one("SELECT name, parent_id FROM locations WHERE id = ?", (cur,))
        if not row:
            break
        parts.append(row["name"])
        cur = row["parent_id"]
    return "/".join(reversed(parts))


def site_of(app: App, loc_id: str | None) -> str | None:
    p = path_of(app, loc_id)
    return p.split("/")[0] if p else None


def descendants(app: App, loc_id: str) -> list[str]:
    rows = app.db.all(
        "WITH RECURSIVE d(id) AS (SELECT ? UNION ALL SELECT l.id FROM locations l JOIN d ON l.parent_id = d.id)"
        " SELECT id FROM d",
        (loc_id,),
    )
    return [r["id"] for r in rows]


def tree(app: App) -> list[dict[str, Any]]:
    rows = _rows(app)
    by_parent: dict[str | None, list[dict[str, Any]]] = {}
    for r in rows:
        by_parent.setdefault(r["parent_id"], []).append(r)

    def build(parent: str | None, prefix: str) -> list[dict[str, Any]]:
        out = []
        for r in by_parent.get(parent, []):
            path = f"{prefix}/{r['name']}" if prefix else r["name"]
            out.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "kind": r["kind"],
                    "path": path,
                    "aliases": json.loads(r["aliases"]),
                    "children": build(r["id"], path),
                }
            )
        return out

    return build(None, "")


def flat(app: App) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def walk(nodes):
        for n in nodes:
            out.append({k: v for k, v in n.items() if k != "children"})
            walk(n["children"])

    walk(tree(app))
    return out


def contents(app: App, loc: str | None) -> dict[str, Any]:
    """Held copies at a location and everything below it; ``None`` lists copies with no location."""
    from .catalogue import ACTIVE_COPY

    if loc is None:
        lid, where, params = None, "c.location_id IS NULL", []
    else:
        lid = resolve(app, loc)
        params = descendants(app, lid)
        where = f"c.location_id IN ({', '.join('?' * len(params))})"
    rows = app.db.all(
        "SELECT c.id, c.status, c.shelf_position, c.location_id, w.id AS work_id, w.title,"
        " e.isbn13, e.year, e.format, e.provider_ids, e.manual,"
        " (SELECT a.name FROM work_authors wa JOIN authors a ON a.id = wa.author_id"
        "   WHERE wa.work_id = w.id ORDER BY wa.position, a.sort_name LIMIT 1) AS author"
        " FROM copies c JOIN editions e ON e.id = c.edition_id JOIN works w ON w.id = e.work_id"
        f" WHERE {where} AND c.status IN {ACTIVE_COPY} ORDER BY w.title, c.id",
        params,
    )
    paths = {r["location_id"] for r in rows}
    paths = {p: path_of(app, p) for p in paths}
    return {
        "id": lid,
        "path": path_of(app, lid),
        "copies": [
            {
                "number": n,
                **{k: r[k] for k in r.keys() if k not in ("provider_ids", "manual")},
                "work_isbns": work_isbns(r["provider_ids"]),
                "managed": not r["manual"] and bool(r["isbn13"] or work_isbns(r["provider_ids"])),
                "location": paths[r["location_id"]],
            }
            for n, r in enumerate(rows, 1)
        ],
    }


def profile_aliases(app: App) -> dict[str, str]:
    return {fold(k): v for k, v in (app.config.profile.get("aliases") or {}).items()}


def _names(row: Any) -> list[str]:
    return [fold(row["name"])] + [fold(a) for a in json.loads(row["aliases"])]


def _match_path(app: App, parts: list[str], start: list[dict[str, Any]]) -> list[str]:
    """Ids of nodes matching ``parts``, where parts[0] matches a node in ``start``."""
    frontier = [r["id"] for r in start if fold(parts[0]) in _names(r)]
    for part in parts[1:]:
        want = fold(part)
        frontier = [
            c["id"]
            for pid in frontier
            for c in app.db.all(
                "SELECT id, name, aliases FROM locations WHERE parent_id = ?", (pid,)
            )
            if want in _names(c)
        ]
    return frontier


def resolve(app: App, text: str | None, *, required: bool = True) -> str | None:
    """Resolve a location from an id, alias, full path or a path relative to a site."""
    if not text:
        if required:
            raise UsageError("a location is required")
        return None
    text = text.strip().strip("/")
    if app.db.one("SELECT 1 FROM locations WHERE id = ?", (text,)):
        return text
    aliased = profile_aliases(app).get(fold(text))
    if aliased and aliased != text:
        return resolve(app, aliased, required=required)
    parts = [p.strip() for p in text.split("/") if p.strip()]
    all_rows = _rows(app)
    roots = [r for r in all_rows if r["parent_id"] is None]
    hits = _match_path(app, parts, roots)
    if not hits:
        # relative to a site, or a single alias anywhere in the tree
        hits = _match_path(app, parts, [r for r in all_rows if r["parent_id"] is not None])
    hits = sorted(set(hits))
    if len(hits) == 1:
        return hits[0]
    if not required:
        return None
    if len(hits) > 1:
        raise UsageError(
            f"location '{text}' is ambiguous", data={"matches": [path_of(app, h) for h in hits]}
        )
    raise NotFound(
        f"no location '{text}'; add it with `bookshop-bandit locations add`",
        data={"location": text},
    )


def add(app: App, path: str, kind: str | None = None) -> dict[str, Any]:
    parts = [p.strip() for p in path.strip("/").split("/") if p.strip()]
    if not parts:
        raise UsageError("empty location path")
    if kind and kind not in KINDS:
        raise UsageError(f"kind must be one of {', '.join(KINDS)}")
    parent = None
    created = []
    with app.write() as db:
        for depth, name in enumerate(parts):
            row = db.one(
                "SELECT id FROM locations WHERE parent_id IS ? AND name = ? COLLATE NOCASE",
                (parent, name),
            )
            if row:
                parent = row["id"]
                continue
            node_kind = (
                kind if (kind and depth == len(parts) - 1) else KINDS[min(depth, len(KINDS) - 1)]
            )
            lid = uuid7()
            now = timeutil.now()
            db.insert(
                "locations",
                {
                    "id": lid,
                    "parent_id": parent,
                    "name": name,
                    "kind": node_kind,
                    "aliases": [],
                    "created": now,
                    "updated": now,
                },
            )
            app.log(
                "location.add",
                "location",
                lid,
                {"path": "/".join(parts[: depth + 1]), "kind": node_kind},
            )
            created.append(lid)
            parent = lid
    return {"id": parent, "path": path_of(app, parent), "created": len(created)}


def rename(app: App, loc: str, new_name: str) -> dict[str, Any]:
    lid = resolve(app, loc)
    new_name = new_name.strip()
    if not new_name or "/" in new_name:
        raise UsageError("a location name cannot be empty or contain '/'")
    if app.db.one(
        "SELECT 1 FROM locations s JOIN locations me ON me.id = ? AND s.parent_id IS me.parent_id"
        " WHERE s.id != me.id AND s.name = ? COLLATE NOCASE",
        (lid, new_name),
    ):
        raise UsageError(f"there is already a '{new_name}' beside it")
    with app.write() as db:
        old = path_of(app, lid)
        db.update("locations", {"id": lid}, {"name": new_name, "updated": timeutil.now()})
        app.log("location.rename", "location", lid, {"from": old, "to": new_name})
    return {"id": lid, "path": path_of(app, lid)}


def alias(app: App, loc: str, alias_text: str) -> dict[str, Any]:
    lid = resolve(app, loc)
    with app.write() as db:
        aliases = json.loads(db.scalar("SELECT aliases FROM locations WHERE id = ?", (lid,)))
        if alias_text not in aliases:
            aliases.append(alias_text)
        db.update("locations", {"id": lid}, {"aliases": sorted(aliases), "updated": timeutil.now()})
        app.log("location.alias", "location", lid, {"alias": alias_text})
    return {"id": lid, "path": path_of(app, lid), "aliases": aliases}
