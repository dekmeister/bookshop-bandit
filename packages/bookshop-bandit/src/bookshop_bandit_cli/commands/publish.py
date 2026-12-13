"""Publish command (M3)."""

from __future__ import annotations

from typing import Optional

import typer

from ..output import emit, get_app


def _text(d: dict) -> str:
    lines = [f"{d['counts']['works']} public works, {d['counts']['editions']} editions"]
    for o in d["outputs"]:
        df = o["diff"]
        state = "pushed to " + o["push"]["target"] if o["pushed"] else "preview only"
        lines.append(
            f"{o['name']} ({o['format']}): {state}; +{len(df['added'])} -{len(df['removed'])} "
            f"~{len(df['changed'])}  [{o['preview']}]"
        )
    return "\n".join(lines)


def register(app: typer.Typer) -> None:
    @app.command("publish")
    def publish(
        output: Optional[str] = typer.Option(
            None, "--output", help="Only this [[publish.outputs]] name."
        ),
        dry_run: bool = typer.Option(False, "--dry-run", help="Build the preview; push nothing."),
        show_diff: bool = typer.Option(
            False, "--diff", help="Include the full diff in text output."
        ),
    ) -> None:
        """Build the allow-listed public snapshot, render it, and push to configured targets."""
        from bookshop_bandit_core.publish.service import publish as do_publish

        res = do_publish(get_app(), output=output, push=not dry_run)
        if show_diff or dry_run:
            emit(
                res,
                lambda d: _text(d)
                + "\n"
                + "\n".join(
                    f"  {k}: " + ", ".join(x.get("title") or x["id"] for x in o["diff"][k])
                    for o in d["outputs"]
                    for k in ("added", "removed", "changed")
                    if o["diff"][k]
                ),
            )
        else:
            emit(res, _text)
