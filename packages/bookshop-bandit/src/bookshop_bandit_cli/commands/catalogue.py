"""Catalogue and entity commands."""

from __future__ import annotations

from typing import List, Optional

import typer

from bookshop_bandit_core import catalogue as cat
from bookshop_bandit_core.errors import EXIT_STAGED, UsageError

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


def _added_text(r: dict) -> str:
    title = r["candidates"][0]["title"] if r["candidates"] else r["input"].get("isbn13")
    if r["status"] == "accepted":
        return f"added {title} at {r['location'] or 'no location'}"
    return f"staged {title}: {', '.join(r['flags'])} (stage resolve {r['id']})"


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
        """Add a book by ISBN. Accepted when the auto-accept rule holds, otherwise staged (exit 3)."""
        from bookshop_bandit_core import locations, staging
        from bookshop_bandit_core.isbn import normalise_isbn

        a = get_app()
        if not normalise_isbn(isbn):
            raise UsageError(f"'{isbn}' is not a valid ISBN")
        loc_id = locations.resolve(a, location) if location else None
        res = staging.ingest(
            a,
            staging.IngestInput(
                source="cli",
                isbn=isbn,
                location=loc_id,
                notes=notes,
                confirm_duplicate=allow_duplicate,
            ),
        )
        emit(
            {"item": res},
            lambda d: _added_text(res),
            code=EXIT_STAGED if res["status"] == "staged" else 0,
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
        entity_id: str,
        assignments: Optional[List[str]] = typer.Argument(None, help="field=value"),
        unlock: bool = typer.Option(
            False,
            "--unlock",
            help="Edit a work or edition managed by its ISBN. It is then kept by hand.",
        ),
    ) -> None:
        """Edit fields of a work, edition, copy, author, publisher or series.

        A work or edition with an ISBN takes its details from the book providers and is
        refused (exit 2) unless --unlock is given. --unlock alone only unlocks it."""
        res = cat.edit(get_app(), entity_id, _assignments(assignments or []), unlock=unlock)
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
