"""Instance commands: init, instance show|fork|rename, context, doctor."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from bookshop_bandit_core import context as core_context
from bookshop_bandit_core import instance as core_instance
from bookshop_bandit_core.config import default_instance_dir
from bookshop_bandit_core.feeds import sentence

from ..output import emit, get_app, state


def register(app: typer.Typer) -> None:
    inst = typer.Typer(help="Instance identity.", no_args_is_help=True)
    app.add_typer(inst, name="instance")

    @app.command("init")
    def init(
        slug: str = typer.Option(..., "--slug", help="Short name, e.g. attic."),
        name: Optional[str] = typer.Option(None, "--name", help="Display name."),
    ) -> None:
        """Create a new instance with a fresh, permanent instance ID."""
        root = state.instance or default_instance_dir()
        a = core_instance.init(root, slug, name)
        info = core_instance.show(a)
        a.close()
        emit(
            {"instance": info},
            lambda d: f"created instance {info['slug']} ({info['id']}) at {info['path']}",
        )

    @inst.command("show")
    def show() -> None:
        """Show this instance's identity and versions."""
        info = core_instance.show(get_app())
        emit({"instance": info}, lambda d: "\n".join(f"{k}: {v}" for k, v in info.items()))

    @inst.command("rename")
    def rename(
        slug: Optional[str] = typer.Option(None, "--slug"),
        name: Optional[str] = typer.Option(None, "--name"),
    ) -> None:
        """Change the slug or display name (the instance ID never changes)."""
        info = core_instance.rename(get_app(), slug, name)
        emit({"instance": info}, f"renamed to {info['slug']} ({info['display_name']})")

    @inst.command("fork")
    def fork(
        dest: Path = typer.Argument(..., help="Directory for the new instance."),
        slug: str = typer.Option(..., "--slug"),
        name: Optional[str] = typer.Option(None, "--name"),
    ) -> None:
        """Copy this database to DEST with a new instance identity."""
        info = core_instance.fork(get_app(), dest, slug, name)
        emit({"instance": info}, f"forked to {info['path']} as {info['slug']} ({info['id']})")

    @app.command("context")
    def context() -> None:
        """Everything a skill needs: instance, locations, profile, thresholds, open work."""
        data = core_context.build(get_app())
        emit(data, _human_context)

    @app.command("doctor")
    def doctor() -> None:
        """Check database integrity, migrations and configuration."""
        from bookshop_bandit_core.db import latest_version

        a = get_app()
        checks = {
            "integrity": a.db.scalar("PRAGMA integrity_check"),
            "foreign_keys": len(a.db.all("PRAGMA foreign_key_check")) == 0,
            "schema_version": a.db.user_version,
            "latest_schema": latest_version(),
            "journal_mode": a.db.scalar("PRAGMA journal_mode"),
            "providers": a.config.get("providers.order"),
            "llm_provider": a.config.get("llm.provider"),
        }
        ok = (
            checks["integrity"] == "ok"
            and checks["foreign_keys"]
            and checks["schema_version"] == checks["latest_schema"]
        )
        emit(
            {"healthy": ok, "checks": checks},
            lambda d: "\n".join(f"{k}: {v}" for k, v in checks.items()) + f"\nhealthy: {ok}",
            code=0 if ok else 1,
        )


def _human_context(d: dict) -> str:
    inst = d["instance"]
    lines = [
        f"instance {inst['slug']} ({inst['display_name']}) {inst['id']}",
        f"works: {d['counts']['works']}, copies: {d['counts']['copies']}",
        f"staged: {d['staged'] or 'none'}; tasks: {d['tasks'] or 'none'}",
    ]
    held = d["held_mail"]
    if held["messages"]:
        lines.append(
            "mail not processed: " + ", ".join(f"{n} {s}" for s, n in held["counts"].items())
        )
        lines += [f"  {sentence(m)}" for m in held["messages"]]
    lines.append("locations:")

    def walk(nodes, depth):
        for n in nodes:
            alias = f"  (aliases: {', '.join(n['aliases'])})" if n["aliases"] else ""
            lines.append("  " * (depth + 1) + f"{n['name']} [{n['kind']}]{alias}")
            walk(n["children"], depth + 1)

    walk(d["locations"], 0)
    return "\n".join(lines)
