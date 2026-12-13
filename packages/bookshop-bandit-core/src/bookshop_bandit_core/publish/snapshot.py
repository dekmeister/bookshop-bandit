"""PublicSnapshot: the one place privacy is enforced (fail closed).

Only allow-listed columns of rows whose effective visibility is public are
read, so a column added by a later migration is never published unless it is
added to the allow-list. Publishers render this structure and nothing else.
"""

from __future__ import annotations

from typing import Any

from .. import __version__, timeutil
from ..app import App
from ..normalise import NORMALISER_VERSION, normalise_person, normalise_publisher, work_match_key

PUBLIC_SCHEMA_VERSION = "1.0.0"
HELD = ("present", "missing")


class Policy:
    def __init__(self, app: App):
        p = app.config.policy
        self.tables: dict[str, str] = p.get("tables", {})
        self.columns: dict[str, list[str]] = p.get("columns", {})
        self.tag_allow = {g.lower() for g in (p.get("tag_groups", {}) or {}).get("allow", [])}
        opts = p.get("public", {})
        self.copy_count = bool(opts.get("copy_count", True))
        self.formats = bool(opts.get("formats", True))
        self.show_site = bool(opts.get("show_site", False))

    def default(self, table: str) -> str:
        # anything not configured is private: fail closed
        return self.tables.get(table, "private")

    def is_public(self, table: str, row_visibility: str | None) -> bool:
        return (row_visibility or self.default(table)) == "public"


def _columns(app: App, policy: Policy, table: str) -> list[str]:
    existing = {r["name"] for r in app.db.all(f"PRAGMA table_info({table})")}
    allowed = [c for c in policy.columns.get(table, []) if c in existing]
    if "id" not in allowed:
        allowed.insert(0, "id")
    return allowed


def _rows(
    app: App, policy: Policy, table: str, where: str = "1", params: tuple = ()
) -> list[dict[str, Any]]:
    cols = _columns(app, policy, table)
    sql = f"SELECT {', '.join(cols)}, visibility AS _vis FROM {table} WHERE {where} ORDER BY id"
    out = []
    for r in app.db.all(sql, params):
        if policy.is_public(table, r["_vis"]):
            out.append({c: r[c] for c in cols})
    return out


def _public_tags(app: App, policy: Policy, entity: str, entity_id: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in app.db.all(
        "SELECT g.name, t.value FROM entity_tags et JOIN tags t ON t.id = et.tag_id"
        " JOIN tag_groups g ON g.id = t.group_id"
        " WHERE et.entity = ? AND et.entity_id = ? AND g.visibility = 'public' ORDER BY g.name, t.value",
        (entity, entity_id),
    ):
        if r["name"].lower() in policy.tag_allow:
            out.setdefault(r["name"], []).append(r["value"])
    return out


def _publisher_root(app: App, pid: str) -> str:
    seen = set()
    while pid and pid not in seen:
        seen.add(pid)
        parent = app.db.scalar("SELECT parent_id FROM publishers WHERE id = ?", (pid,))
        if not parent:
            break
        pid = parent
    return pid


def build(app: App) -> dict[str, Any]:
    policy = Policy(app)
    inst = app.instance
    authors = {a["id"]: a for a in _rows(app, policy, "authors")}
    publishers = {p["id"]: p for p in _rows(app, policy, "publishers")}
    series = {s["id"]: s for s in _rows(app, policy, "series")}
    works_out = []
    for w in _rows(app, policy, "works"):
        wid = w["id"]
        meta = app.db.one("SELECT series_id FROM works WHERE id = ?", (wid,))
        w_authors = []
        first_author_public: str | None = None
        n_authors = 0
        for i, wa in enumerate(
            app.db.all(
                "SELECT author_id, role, position FROM work_authors WHERE work_id = ?"
                " ORDER BY position, author_id",
                (wid,),
            )
        ):
            n_authors += 1
            a = authors.get(wa["author_id"])
            if not a:
                continue  # private author: omitted, and never used in a key
            entry = {**a, "role": wa["role"], "position": wa["position"]}
            if "name" in a:
                entry["match_key"] = normalise_person(a["name"])
                if i == 0:
                    first_author_public = a["name"]
            w_authors.append(entry)
        editions = []
        isbns = []
        for e in _rows(app, policy, "editions", "work_id = ?", (wid,)):
            if not policy.formats:
                e.pop("format", None)
            pubs = []
            for ep in app.db.all(
                "SELECT publisher_id, role FROM edition_publishers WHERE edition_id = ?"
                " ORDER BY publisher_id",
                (e["id"],),
            ):
                p = publishers.get(ep["publisher_id"])
                if p:
                    root = _publisher_root(app, ep["publisher_id"])
                    # imprints collapse to a public parent; a private parent is never named
                    key_name = (publishers.get(root) or p).get("name")
                    entry = {**p, "role": ep["role"]}
                    if key_name:
                        entry["match_key"] = normalise_publisher(key_name)
                    pubs.append(entry)
            e["publishers"] = pubs
            held = app.db.all(
                f"SELECT location_id, visibility FROM copies WHERE edition_id = ?"
                f" AND status IN {HELD} ORDER BY id",
                (e["id"],),
            )
            held = [
                c for c in held if c["visibility"] != "private"
            ]  # explicit private never counts
            if policy.copy_count:
                e["copy_count"] = len(held)
            if policy.show_site:
                from .. import locations

                sites = set()
                for c in held:
                    path = locations.path_of(app, c["location_id"]) or ""
                    root_name = path.split("/")[0] if path else None
                    root_vis = app.db.scalar(
                        "SELECT visibility FROM locations WHERE parent_id IS NULL AND name = ?",
                        (root_name,),
                    )
                    if root_name and root_vis != "private":
                        sites.add(root_name)
                e["sites"] = sorted(sites)
            tags = _public_tags(app, policy, "edition", e["id"])
            if tags:
                e["tags"] = tags
            if e.get("isbn13"):
                isbns.append(e["isbn13"])
            editions.append(e)
        work = dict(w)
        work["authors"] = w_authors
        work["editions"] = editions
        s = series.get(meta["series_id"]) if meta["series_id"] else None
        work["series"] = s
        if not s:
            work.pop("series_index", None)
        tags = _public_tags(app, policy, "work", wid)
        if tags:
            work["tags"] = tags
        work["match_keys"] = {"isbn13": sorted(isbns)}
        if "title" in w and (first_author_public or n_authors == 0):
            work["match_keys"]["title_author"] = work_match_key(w["title"], first_author_public)
        works_out.append(work)
    works_out.sort(key=lambda x: (x.get("title") or "", x["id"]))
    return {
        "schema_version": PUBLIC_SCHEMA_VERSION,
        "instance": {
            "id": inst["id"],
            "slug": inst["slug"],
            "display_name": inst["display_name"],
            "built_at": timeutil.now(),
            "schema_version": PUBLIC_SCHEMA_VERSION,
            "generator_version": __version__,
            "normaliser_version": NORMALISER_VERSION,
        },
        "counts": {"works": len(works_out), "editions": sum(len(w["editions"]) for w in works_out)},
        "works": works_out,
    }
