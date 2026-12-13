"""Feeds, notifications, reports and the batch run (M5)."""

from __future__ import annotations

import json
from typing import Optional

import typer

from bookshop_bandit_core.errors import EXIT_OK, EXIT_STAGED

from ..output import emit, get_app


def _feed_text(f: dict) -> str:
    """One feed's result: the counts, then every message that was not processed and why."""
    from bookshop_bandit_core.feeds import sentence

    if "plan" in f:
        plan = f["plan"]
        counts = [
            f"would be {o}: {sum(p['outcome'] == o for p in plan)}"
            for o in ("processed", "quarantined", "unrouted")
        ]
    else:
        counts = [f"{k} {f[k]}" for k in ("processed", "quarantined", "unrouted", "failed")]
    counts += [f"already processed {f['skipped']}", f"held since an earlier run {f['held']}"]
    lines = [f"{f['feed']}: " + ", ".join(counts)]
    for p in f.get("plan", []):
        if p["outcome"] == "processed":
            files = f", attachments: {', '.join(p['attachments'])}" if p["attachments"] else ""
            lines.append(
                f"  '{p['subject'] or '(no subject)'}' from {p['sender']} ({p['received'][:10]}):"
                f" would be processed{files}"
            )
        else:
            lines.append("  " + sentence({**p, "status": p["outcome"]}))
    lines += [f"  {sentence(m)}" for m in f["messages"]]
    listed = {m["message_id"] for m in f["messages"]}
    lines += [
        f"  checked again: {sentence(m)}"
        for m in f.get("rechecked", [])
        if m["message_id"] not in listed
    ]
    return "\n".join(lines + [f"  warning: {w}" for w in f["warnings"]])


def register(app: typer.Typer) -> None:
    fd = typer.Typer(help="Asynchronous input feeds.", no_args_is_help=True)
    app.add_typer(fd, name="feeds")

    @fd.command("list")
    def feeds_list() -> None:
        """List configured feeds and notifiers."""
        from bookshop_bandit_core.feeds import feed_configs
        from bookshop_bandit_core.plugins import available

        a = get_app()
        feeds = [
            {"name": n, "plugin": c.get("plugin", n)} for n, c in sorted(feed_configs(a).items())
        ]
        notifiers = [
            {"name": n, "plugin": c.get("plugin", n)}
            for n, c in sorted((a.config.get("notifiers") or {}).items())
        ]
        emit(
            {
                "feeds": feeds,
                "notifiers": notifiers,
                "plugins": {
                    "feeds": sorted(available("bookshop_bandit.feeds")),
                    "notifiers": sorted(available("bookshop_bandit.notifiers")),
                },
            },
            lambda d: "feeds: "
            + (", ".join(f"{f['name']} ({f['plugin']})" for f in feeds) or "none")
            + "\nnotifiers: "
            + (", ".join(f"{n['name']} ({n['plugin']})" for n in notifiers) or "none"),
        )

    @fd.command("process")
    def feeds_process(
        feed: Optional[str] = typer.Option(None, "--feed"),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Fetch and classify; change nothing."
        ),
    ) -> None:
        """Fetch messages and turn them into staged items and LLM tasks."""
        from bookshop_bandit_core.feeds import process

        res = process(get_app(), feed, dry_run=dry_run)
        emit(
            res,
            lambda d: "\n".join(_feed_text(f) for f in d["feeds"]) or "no feeds configured",
        )

    @fd.command("test")
    def feeds_test(name: str) -> None:
        """Connect to a feed and list what it would process (no changes)."""
        from bookshop_bandit_core.feeds import process

        res = process(get_app(), name, dry_run=True)
        emit(res, lambda d: _feed_text(d["feeds"][0]))

    @fd.command("release")
    def feeds_release(
        message_id: str = typer.Argument(..., help="message_id from `feeds process --json`."),
        feed: Optional[str] = typer.Option(None, "--feed", help="If several feeds have it."),
    ) -> None:
        """Check one quarantined message again and process it if it now passes."""
        from bookshop_bandit_core.feeds import release, sentence

        res = release(get_app(), message_id, feed)
        if res["released"]:
            text = (
                f"released '{res['subject']}': {len(res['item_ids'])} staged items,"
                f" {len(res['task_ids'])} tasks"
            ) + (f" ({res['notes']})" if res["notes"] else "")
        else:
            text = f"not released: {sentence(res['message'])}"
        text = "\n".join([text, *(f"warning: {w}" for w in res["warnings"])])
        emit(res, text, code=EXIT_OK if res["released"] else EXIT_STAGED)

    @fd.command("dismiss")
    def feeds_dismiss(
        message_id: str = typer.Argument(..., help="message_id from held_mail in `context`."),
        feed: Optional[str] = typer.Option(None, "--feed", help="If several feeds have it."),
        undo: bool = typer.Option(False, "--undo", help="List the message again."),
    ) -> None:
        """Stop listing a held message in context and reports. It can still be released."""
        from bookshop_bandit_core.feeds import dismiss, sentence

        res = dismiss(get_app(), message_id, feed, undo=undo)
        emit(
            res,
            f"{'dismissed' if res['dismissed'] else 'listed again'}: {sentence(res['message'])}",
        )

    nt = typer.Typer(help="Outbound notifications.", no_args_is_help=True)
    app.add_typer(nt, name="notify")

    @nt.command("test")
    def notify_test(name: str) -> None:
        """Send the current report through a notifier, even if nothing is new."""
        from bookshop_bandit_core import reports

        res = reports.send(get_app(), name, force=True)
        emit(res, f"sent '{res.get('subject')}' via {name}")

    rp = typer.Typer(help="Reports people can answer.", no_args_is_help=True)
    app.add_typer(rp, name="reports")

    @rp.command("preview")
    def reports_preview() -> None:
        """Show the report the next run would send (nothing is recorded)."""
        from bookshop_bandit_core import reports

        data = reports.build(get_app())
        emit(data, lambda d: f"Subject: {d['subject']}\n\n{d['body']}")

    @rp.command("list")
    def reports_list() -> None:
        """Recent reports."""
        from bookshop_bandit_core import reports

        rows = reports.list_reports(get_app())
        emit(
            {"reports": rows},
            lambda d: "\n".join(
                f"{r['sent'] or 'unsent'}  {r['channel']}  {r['subject']}" for r in rows
            )
            or "no reports",
        )

    @rp.command("show")
    def reports_show(report_id: str) -> None:
        """One report: its text and which questions are still open."""
        from bookshop_bandit_core import reports

        res = reports.show(get_app(), report_id)
        emit({"report": res}, lambda d: f"Subject: {res['subject']}\n\n{res['body']}")

    @app.command("run")
    def run_cmd(no_notify: bool = typer.Option(False, "--no-notify")) -> None:
        """Batch run: feeds, mechanical work, LLM provider, publish preview, reports."""
        from bookshop_bandit_core.run import run

        res = run(get_app(), notify=not no_notify)
        emit(res, lambda d: json.dumps(d, indent=2, default=str), code=1 if res["errors"] else 0)
