"""Tag and location commands."""

from __future__ import annotations

from typing import List, Optional

import typer

from bookshop_bandit_core import locations as loc
from bookshop_bandit_core import tags as core_tags
from bookshop_bandit_core.errors import UsageError

from ..output import emit, get_app


def register(app: typer.Typer) -> None:
    tags = typer.Typer(help="User-defined tag groups and values.", no_args_is_help=True)
    group = typer.Typer(help="Tag groups.", no_args_is_help=True)
    value = typer.Typer(
        help="Tag values (for closed vocabularies or aliases).", no_args_is_help=True
    )
    tags.add_typer(group, name="group")
    tags.add_typer(value, name="value")
    app.add_typer(tags, name="tags")

    @group.command("add")
    def group_add(
        name: str,
        applies_to: str = typer.Option(..., "--applies-to", help="work|edition|copy"),
        one: bool = typer.Option(False, "--one", help="At most one value per record."),
        closed: bool = typer.Option(False, "--closed", help="Only predefined values."),
        visibility: str = typer.Option("private", "--visibility"),
        values: Optional[str] = typer.Option(None, "--values", help="Comma-separated values."),
    ) -> None:
        """Create a tag group, e.g. `tags group add owner --applies-to copy --one`."""
        vals = [v.strip() for v in values.split(",")] if values else []
        res = core_tags.group_add(
            get_app(), name, applies_to, one=one, closed=closed, visibility=visibility, values=vals
        )
        emit({"group": res}, f"created tag group {name}")

    @value.command("add")
    def value_add(
        group_name: str, val: str, alias: List[str] = typer.Option([], "--alias")
    ) -> None:
        """Add a value (with optional aliases) to a tag group."""
        res = core_tags.value_add(get_app(), group_name, val, list(alias))
        emit({"group": res}, f"added {group_name}:{val}")

    @tags.command("list")
    def list_() -> None:
        """List tag groups and their values."""
        groups = core_tags.list_groups(get_app())
        emit(
            {"groups": groups},
            lambda d: "\n".join(
                f"{g['name']} ({g['applies_to']}, {g['cardinality']}, {g['vocabulary']}, {g['visibility']}): "
                + ", ".join(v["value"] for v in g["values"])
                for g in groups
            )
            or "no tag groups",
        )

    @app.command("tag")
    def tag(entity_id: str, spec: str = typer.Argument(..., help="group:value")) -> None:
        """Apply a tag to a work, edition or copy."""
        res = core_tags.tag(get_app(), entity_id, spec)
        emit(res, f"tagged {res['entity']} {res['id']}: {res['tags']}")

    @app.command("untag")
    def untag(entity_id: str, spec: str = typer.Argument(..., help="group:value")) -> None:
        """Remove a tag."""
        res = core_tags.untag(get_app(), entity_id, spec)
        emit(res, f"tags now {res['tags']}")

    locs = typer.Typer(help="Location tree: site > room > case > shelf.", no_args_is_help=True)
    app.add_typer(locs, name="locations")

    @locs.command("list")
    def locs_list() -> None:
        """List locations as a tree with paths and aliases."""
        a = get_app()
        rows = loc.flat(a)
        emit(
            {"locations": rows, "tree": loc.tree(a)},
            lambda d: "\n".join(
                f"{r['path']} [{r['kind']}]"
                + (f" aliases: {', '.join(r['aliases'])}" if r["aliases"] else "")
                for r in rows
            )
            or "no locations",
        )

    @locs.command("show")
    def locs_show(
        location: Optional[str] = typer.Argument(None),
        unplaced: bool = typer.Option(False, "--unplaced", help="Copies with no location."),
    ) -> None:
        """List the copies held at a location and everything below it."""
        if bool(location) == unplaced:
            raise UsageError("give a location or --unplaced")
        res = loc.contents(get_app(), location)
        emit(
            res,
            lambda d: "\n".join(
                f"{c['number']}. {c['title']} — {c['author'] or 'unknown author'}"
                f"  [{c['location'] or 'no location'}]"
                for c in res["copies"]
            )
            or "no copies",
        )

    @locs.command("add")
    def locs_add(path: str, kind: Optional[str] = typer.Option(None, "--kind")) -> None:
        """Add a location path, creating any missing parents."""
        res = loc.add(get_app(), path, kind)
        emit(res, f"location {res['path']} ready")

    @locs.command("rename")
    def locs_rename(location: str, new_name: str) -> None:
        """Rename one location node."""
        res = loc.rename(get_app(), location, new_name)
        emit(res, f"renamed to {res['path']}")

    @locs.command("alias")
    def locs_alias(location: str, alias: str) -> None:
        """Add an alias for a location (e.g. 'lounge')."""
        res = loc.alias(get_app(), location, alias)
        emit(res, f"{res['path']} aliases: {', '.join(res['aliases'])}")
