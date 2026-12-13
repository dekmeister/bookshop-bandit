"""Data commands: export json, import json."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from bookshop_bandit_core import export as core_export
from bookshop_bandit_core.config import default_instance_dir

from ..output import emit, get_app, state


def register(app: typer.Typer) -> None:
    exp = typer.Typer(help="Export data.", no_args_is_help=True)
    imp = typer.Typer(help="Import data.", no_args_is_help=True)
    app.add_typer(exp, name="export")
    app.add_typer(imp, name="import")

    @exp.command("json")
    def export_json(
        path: Optional[Path] = typer.Argument(None, help="File to write; stdout if omitted.")
    ) -> None:
        """Deterministic JSON export of the whole catalogue."""
        text = core_export.export_json(get_app(), path)
        if path:
            emit({"path": str(path), "bytes": len(text.encode())}, f"wrote {path}")
        else:
            print(text, end="")

    @imp.command("json")
    def import_json(
        path: Path,
        force: bool = typer.Option(False, "--force", help="Replace an existing database."),
    ) -> None:
        """Rebuild the instance database from a JSON export."""
        root = state.instance or default_instance_dir()
        res = core_export.import_json(path, root, force=force)
        emit(res, f"rebuilt {res['path']} ({sum(res['rows'].values())} rows)")
