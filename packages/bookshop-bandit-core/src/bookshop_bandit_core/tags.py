"""User-extensible tags. No built-in behaviour depends on any particular group."""

from __future__ import annotations

import json
from typing import Any

from . import locations, timeutil
from .app import App
from .errors import NotFound, UsageError
from .ids import uuid7
from .normalise import fold

APPLIES_TO = ("work", "edition", "copy")


def _group(app: App, name: str) -> dict[str, Any]:
    row = app.db.one("SELECT * FROM tag_groups WHERE name = ? COLLATE NOCASE", (name,))
    if not row:
        raise NotFound(f"no tag group '{name}'; create it with `bookshop-bandit tags group add`")
    return dict(row)


def group_add(
    app: App,
    name: str,
    applies_to: str,
    *,
    one: bool = False,
    closed: bool = False,
    visibility: str = "private",
    values: list[str] | None = None,
) -> dict[str, Any]:
    if applies_to not in APPLIES_TO:
        raise UsageError(f"--applies-to must be one of {', '.join(APPLIES_TO)}")
    if visibility not in ("public", "private"):
        raise UsageError("visibility must be public or private")
    if not name or ":" in name:
        raise UsageError("group names cannot be empty or contain ':'")
    if app.db.one("SELECT 1 FROM tag_groups WHERE name = ? COLLATE NOCASE", (name,)):
        raise UsageError(f"tag group '{name}' already exists")
    gid = uuid7()
    with app.write() as db:
        db.insert(
            "tag_groups",
            {
                "id": gid,
                "name": name,
                "applies_to": applies_to,
                "cardinality": "one" if one else "many",
                "vocabulary": "closed" if closed else "open",
                "visibility": visibility,
                "created": timeutil.now(),
            },
        )
        app.log("tag_group.add", "tag_group", gid, {"name": name, "applies_to": applies_to})
        for v in values or []:
            _ensure_value(app, gid, v)
    return group_info(app, name)


def _ensure_value(app: App, group_id: str, value: str, aliases: list[str] | None = None) -> str:
    row = app.db.one("SELECT id FROM tags WHERE group_id = ? AND value = ?", (group_id, value))
    if row:
        return row["id"]
    tid = uuid7()
    app.db.insert(
        "tags", {"id": tid, "group_id": group_id, "value": value, "aliases": aliases or []}
    )
    app.log("tag.value_add", "tag", tid, {"group_id": group_id, "value": value})
    return tid


def value_add(app: App, group: str, value: str, aliases: list[str] | None = None) -> dict[str, Any]:
    g = _group(app, group)
    with app.write():
        _ensure_value(app, g["id"], value, aliases)
    return group_info(app, group)


def group_info(app: App, name: str) -> dict[str, Any]:
    g = _group(app, name)
    vals = app.db.all(
        "SELECT t.value, t.aliases, (SELECT count(*) FROM entity_tags et WHERE et.tag_id = t.id) AS uses"
        " FROM tags t WHERE t.group_id = ? ORDER BY t.value",
        (g["id"],),
    )
    return {
        **g,
        "values": [
            {"value": v["value"], "aliases": json.loads(v["aliases"]), "uses": v["uses"]}
            for v in vals
        ],
    }


def list_groups(app: App) -> list[dict[str, Any]]:
    return [
        group_info(app, r["name"]) for r in app.db.all("SELECT name FROM tag_groups ORDER BY name")
    ]


def _resolve_value(app: App, g: dict[str, Any], value: str, *, create: bool) -> str | None:
    want = fold(value)
    for r in app.db.all("SELECT id, value, aliases FROM tags WHERE group_id = ?", (g["id"],)):
        if want == fold(r["value"]) or want in [fold(a) for a in json.loads(r["aliases"])]:
            return r["id"]
    if g["vocabulary"] == "closed":
        raise UsageError(f"'{value}' is not in the closed vocabulary of '{g['name']}'")
    return _ensure_value(app, g["id"], value) if create else None


def _parse(spec: str) -> tuple[str, str]:
    group, sep, value = spec.partition(":")
    if not sep or not group or not value:
        raise UsageError("tags are written group:value, e.g. owner:alex")
    return group.strip(), value.strip()


def _target(app: App, entity_id: str, applies_to: str) -> tuple[str, str]:
    """Map an id to the entity the group applies to (a copy tag on a copy, etc.)."""
    from .catalogue import find_entity

    entity, row = find_entity(app, entity_id)
    if entity == applies_to:
        return entity, entity_id
    if applies_to == "edition" and entity == "copy":
        return "edition", row["edition_id"]
    if applies_to == "work" and entity == "edition":
        return "work", row["work_id"]
    if applies_to == "work" and entity == "copy":
        return "work", app.db.scalar(
            "SELECT work_id FROM editions WHERE id = ?", (row["edition_id"],)
        )
    raise UsageError(f"this tag group applies to {applies_to}s, not {entity}s")


def tag(app: App, entity_id: str, spec: str) -> dict[str, Any]:
    group, value = _parse(spec)
    g = _group(app, group)
    entity, eid = _target(app, entity_id, g["applies_to"])
    with app.write() as db:
        tid = _resolve_value(app, g, value, create=True)
        if g["cardinality"] == "one":
            db.conn.execute(
                "DELETE FROM entity_tags WHERE entity = ? AND entity_id = ? AND tag_id IN"
                " (SELECT id FROM tags WHERE group_id = ?) AND tag_id != ?",
                (entity, eid, g["id"], tid),
            )
        db.conn.execute(
            "INSERT OR IGNORE INTO entity_tags (entity, entity_id, tag_id) VALUES (?, ?, ?)",
            (entity, eid, tid),
        )
        app.log("tag.apply", entity, eid, {"group": g["name"], "value": value})
    return {"entity": entity, "id": eid, "tags": tags_for(app, entity, eid)}


def untag(app: App, entity_id: str, spec: str) -> dict[str, Any]:
    group, value = _parse(spec)
    g = _group(app, group)
    entity, eid = _target(app, entity_id, g["applies_to"])
    with app.write() as db:
        tid = _resolve_value(app, g, value, create=False)
        if tid:
            db.conn.execute(
                "DELETE FROM entity_tags WHERE entity = ? AND entity_id = ? AND tag_id = ?",
                (entity, eid, tid),
            )
            app.log("tag.remove", entity, eid, {"group": g["name"], "value": value})
    return {"entity": entity, "id": eid, "tags": tags_for(app, entity, eid)}


def tags_for(app: App, entity: str, entity_id: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in app.db.all(
        "SELECT g.name, t.value FROM entity_tags et JOIN tags t ON t.id = et.tag_id"
        " JOIN tag_groups g ON g.id = t.group_id WHERE et.entity = ? AND et.entity_id = ?"
        " ORDER BY g.name, t.value",
        (entity, entity_id),
    ):
        out.setdefault(r["name"], []).append(r["value"])
    return out


def apply_specs(app: App, entity_id: str, specs: list[str]) -> None:
    """Apply default tags (from a profile); groups that don't exist are skipped."""
    for spec in specs:
        group, _ = _parse(spec)
        if app.db.one("SELECT 1 FROM tag_groups WHERE name = ? COLLATE NOCASE", (group,)):
            tag(app, entity_id, spec)


def apply_location_defaults(app: App, copy_id: str, location_id: str | None) -> None:
    """profile.toml [location_tags] "Attic/Study" = ["owner:alex"] applies to everything below."""
    rules = app.config.profile.get("location_tags") or {}
    if not rules or not location_id:
        return
    parts = [fold(x) for x in (locations.path_of(app, location_id) or "").split("/")]
    for prefix, specs in sorted(rules.items()):
        want = [fold(x) for x in prefix.strip("/").split("/")]
        if parts[: len(want)] == want:
            apply_specs(app, copy_id, list(specs))
