"""Catalogue and entity commands."""

from __future__ import annotations

from typing import List, Optional

import typer

from shelfcat_core import catalogue as cat
from shelfcat_core.errors import UsageError

from ..output import emit, fmt_work, get_app


def _assignments(pairs: list[str]) -> dict[str, str]:
    out = {}
    for p in pairs:
        k, sep, v = p.partition("=")
        if not sep or not k:
            raise UsageError(f"expected field=value, got '{p}'")
        out[k.strip()] = v
    return out


def _entity_group(app: typer.Typer, entity: str, plural: str) -> None:
    grp = typer.Typer(help=f"{entity.title()} records.", no_args_is_help=True)
    app.add_typer(grp, name=plural)

    @grp.command("list")
    def list_() -> None:
        rows = cat.list_entities(get_app(), entity)
        emit(
            {plural: rows},
            lambda d: "\n".join(f"{r['number']}. {r['name']}  {r['id']}" for r in rows),
        )

    @grp.command("edit")
    def edit(
        entity_id: str, assignments: List[str] = typer.Argument(..., help="field=value")
    ) -> None:
        res = cat.edit(get_app(), entity_id, _assignments(assignments))
        emit({entity: res}, f"updated {entity} {entity_id}")

    if entity in ("author", "publisher"):

        @grp.command("merge")
        def merge(
            keep: str = typer.Argument(..., help="Id to keep."),
            drop: str = typer.Argument(..., help="Id merged into KEEP and removed."),
        ) -> None:
            res = cat.merge_entities(get_app(), entity, keep, drop)
            emit(res, f"merged {drop} into {keep}")


def register(app: typer.Typer) -> None:
    @app.command("add")
    def add(
        isbn: str = typer.Option(..., "--isbn"),
        location: Optional[str] = typer.Option(None, "--location", "-l"),
        notes: Optional[str] = typer.Option(None, "--notes"),
        allow_duplicate: bool = typer.Option(
            False, "--allow-duplicate", help="Confirm a further copy of a book already held."
        ),
    ) -> None:
        """Add a book by ISBN."""
        res = cat.add_isbn(get_app(), isbn, location, allow_duplicate=allow_duplicate, notes=notes)
        emit(
            res, lambda d: f"added {d['title']} ({d['isbn13']}) at {d['location'] or 'no location'}"
        )

    @app.command("search")
    def search(
        query: List[str] = typer.Argument(...), limit: int = typer.Option(20, "--limit")
    ) -> None:
        """Search the catalogue by title, author, series or ISBN."""
        results = cat.search(get_app(), " ".join(query), limit=limit)
        emit(
            {"results": results}, lambda d: "\n".join(fmt_work(w) for w in results) or "no matches"
        )

    @app.command("show")
    def show(entity_id: str) -> None:
        """Show any record by id."""
        emit(cat.show(get_app(), entity_id))

    @app.command("edit")
    def edit(
        entity_id: str, assignments: List[str] = typer.Argument(..., help="field=value")
    ) -> None:
        """Edit fields of a work, edition, copy, author, publisher or series."""
        res = cat.edit(get_app(), entity_id, _assignments(assignments))
        emit({"record": res}, f"updated {res['entity']} {entity_id}")

    @app.command("move")
    def move(copy_id: str, location: str = typer.Option(..., "--location", "-l")) -> None:
        """Move a copy to another location."""
        res = cat.move(get_app(), copy_id, location)
        emit(res, f"moved to {res['location']}")

    @app.command("remove")
    def remove(entity_id: str) -> None:
        """Mark a copy removed, or delete a work/edition that has no copies."""
        emit(cat.remove(get_app(), entity_id), "removed")

    @app.command("set-visibility")
    def set_visibility(
        entity_id: str, visibility: str = typer.Argument(..., help="public|private|default")
    ) -> None:
        """Override a record's visibility ('default' clears the override)."""
        res = cat.set_visibility(get_app(), entity_id, visibility)
        emit(res, f"{res['entity']} {entity_id} is now {res['visibility']}")

    _entity_group(app, "author", "authors")
    _entity_group(app, "publisher", "publishers")
    _entity_group(app, "series", "series")
