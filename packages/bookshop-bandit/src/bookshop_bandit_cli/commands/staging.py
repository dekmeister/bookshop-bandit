"""Staging, LLM task and vision commands (M4)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import List, Optional

import typer

from bookshop_bandit_core import llm, photos, staging, tasks
from bookshop_bandit_core.errors import EXIT_PROVIDER, EXIT_STAGED, UsageError

from ..output import emit, get_app


def _read_json(path: Path) -> object:
    try:
        text = sys.stdin.read() if str(path) == "-" else Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        where = Path(path).resolve() if str(path) != "-" else "stdin"
        raise UsageError(f"cannot read {where}: {e}") from e
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise UsageError(f"{path}: invalid JSON ({e})") from e


def _kv(pairs: list[str]) -> dict[str, str]:
    out = {}
    for p in pairs:
        k, sep, v = p.partition("=")
        if not sep:
            raise UsageError(f"expected field=value, got '{p}'")
        out[k.strip()] = v.strip()
    return out


def _points(text: str, usage: str) -> list[list[float]]:
    try:
        return [[float(v) for v in point.split(",")] for point in text.split()]
    except ValueError as e:
        raise UsageError(usage) from e


def _item_line(r: dict) -> str:
    title = r["input"].get("title") or r["input"].get("isbn13") or r["input"].get("raw_code") or "?"
    n = f"{r['number']}. " if "number" in r else ""
    line = f"{n}[{r['status']}] {title}"
    if r["flags"]:
        line += f"  ({', '.join(r['flags'])})"
    for c in r["candidates"][:5]:
        line += f"\n     {c['number']}) {c['title']} — {', '.join(c['authors'])} {c['year'] or ''} {c['format'] or ''}"
    if r.get("needs"):
        line += "\n     needs: " + "; ".join(r["needs"])
    return line


def _summary_text(d: dict) -> str:
    head = f"accepted {d['accepted']}, staged {d['staged']}"
    if d.get("linked"):
        head += f", seen again {d['linked']}"
    if d.get("groups"):
        head += " (" + ", ".join(f"{g} {n}" for g, n in d["groups"].items()) + ")"
    lines = [f"{q['number'] or '-'}. [{q['group']}] {q['line']}" for q in d["questions"]]
    return "\n".join([head] + lines)


def _compact(summary: dict, full: bool) -> dict:
    """Leave out the full items unless --full: stage list --json gives them too."""
    return summary if full else {k: v for k, v in summary.items() if k != "items"}


_FULL = typer.Option(False, "--full", help="Include every item in full (large).")


def register(app: typer.Typer) -> None:
    stage = typer.Typer(
        help="Staging queue: uncertain items waiting for a decision.", no_args_is_help=True
    )
    app.add_typer(stage, name="stage")

    @stage.command("add")
    def stage_add(
        batch: Optional[Path] = typer.Option(None, "--batch", help="JSON file ('-' for stdin)."),
        isbn: Optional[str] = typer.Option(None, "--isbn"),
        barcode: Optional[str] = typer.Option(None, "--barcode"),
        title: Optional[str] = typer.Option(None, "--title"),
        author: List[str] = typer.Option([], "--author"),
        location: Optional[str] = typer.Option(None, "--location", "-l"),
        confidence: Optional[float] = typer.Option(None, "--confidence"),
        source: str = typer.Option("agent", "--source"),
        full: bool = _FULL,
    ) -> None:
        """Submit candidates: one item from options, or a batch (schema/cli/stage-add.json)."""
        a = get_app()
        if batch:
            data = _read_json(batch)
            from bookshop_bandit_core import schemas

            schemas.validate("cli/stage-add", data)
            res = staging.add_batch(a, data, source=source)
        else:
            if not (isbn or barcode or title):
                raise UsageError("give --batch, or at least one of --isbn, --barcode, --title")
            item = staging.IngestInput(
                source=source,
                isbn=isbn,
                barcode=barcode,
                title=title,
                authors=list(author),
                location=location,
                confidence=confidence,
            )
            res = staging.summarise([staging.ingest(a, item)])
        emit(_compact(res, full), _summary_text, code=EXIT_STAGED if res["staged"] else 0)

    @stage.command("list")
    def stage_list(
        status: str = typer.Option(
            "open", "--status", help="open|all|pending|needs_input|accepted|rejected|linked"
        ),
        group: Optional[str] = typer.Option(
            None, "--group", help="exact|choose|check|no_match|unreadable|pending|reshoot|moved"
        ),
        photo: Optional[str] = typer.Option(None, "--photo", help="Only items from this photo."),
    ) -> None:
        """List staged items, numbered, with candidates, reason codes and group."""
        if group and group not in staging.GROUPS:
            raise UsageError(f"group must be one of {', '.join(staging.GROUPS)}")
        items = [
            r
            for r in staging.list_items(get_app(), status)
            if (not group or r["group"] == group)
            and (not photo or (r["photo"] or {}).get("photo_id") == photo)
        ]
        emit(
            {"items": items}, lambda d: "\n".join(_item_line(r) for r in items) or "nothing staged"
        )

    @stage.command("confirm")
    def stage_confirm(item_ids: List[str]) -> None:
        """Accept several single exact matches (stage list --group exact), or link books seen
        again (--group reshoot, moved) to what they were seen as, after one yes from a person
        who has seen their titles. Anything else must be resolved one by one."""
        res = staging.confirm(get_app(), item_ids)
        emit(
            res,
            lambda d: f"accepted {d['accepted']}, linked {d['linked']}"
            + "".join(f"\nleft staged: {_item_line(r)}" for r in d["left"]),
            code=EXIT_STAGED if res["left"] else 0,
        )

    @stage.command("unlink")
    def stage_unlink(item_id: str) -> None:
        """Undo a link (automatic or confirmed): the book is not that copy or staged item after
        all. It is staged again as a book of its own, never linked to that one again."""
        res = staging.unlink(get_app(), item_id)
        emit({"item": res}, lambda d: _item_line(res), code=EXIT_STAGED)

    @stage.command("recheck")
    def stage_recheck(
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Report what would be accepted; change nothing."
        ),
        photo: Optional[str] = typer.Option(None, "--photo", help="Only items from this photo."),
    ) -> None:
        """Apply the current matching and auto-accept rules to open items again, from their
        stored candidates (no lookups). Clear matches are accepted, unless --dry-run."""
        res = staging.recheck(get_app(), dry_run=dry_run, photo_id=photo)
        verb = "would accept" if res["dry_run"] else "accepted"
        link = "would link" if res["dry_run"] else "linked"
        emit(
            res,
            lambda d: f"checked {d['checked']}, {verb} {d['accepted']}, {link} {d['linked']}; held: "
            + ", ".join(f"{k} {v}" for k, v in d["held"].items())
            + "".join(f"\n  {x['line']}" for x in d["items"]),
        )

    @stage.command("resolve")
    def stage_resolve(
        item_id: str,
        pick: Optional[int] = typer.Option(None, "--pick", help="Candidate number."),
        isbn: Optional[str] = typer.Option(None, "--isbn"),
        location: Optional[str] = typer.Option(None, "--location", "-l"),
        confirm_duplicate: bool = typer.Option(
            False, "--confirm-duplicate", help="Yes, this is another copy."
        ),
        manual: bool = typer.Option(False, "--manual", help="Enter the book by hand (--set)."),
        set_: List[str] = typer.Option([], "--set", help="field=value (title, authors, year, ...)"),
        answer: Optional[str] = typer.Option(
            None, "--answer", help="Short answer: '2', 'skip', 'yes', '1994', 'hardback'."
        ),
        same_copy: bool = typer.Option(
            False,
            "--same-copy",
            help="It is the held copy, seen again in this photo: add nothing.",
        ),
        copy: Optional[str] = typer.Option(
            None, "--copy", help="Which held copy was seen again (when there are several)."
        ),
    ) -> None:
        """Resolve a staged item; it is accepted once a book and a location are settled."""
        res = staging.resolve(
            get_app(),
            item_id,
            pick=pick,
            isbn=isbn,
            location=location,
            confirm_duplicate=confirm_duplicate,
            manual=manual,
            set_fields=_kv(set_),
            answer=answer,
            same_copy=same_copy,
            copy_id=copy,
        )
        emit(
            {"item": res},
            lambda d: _item_line(res),
            code=EXIT_STAGED if res["status"] == "staged" else 0,
        )

    @stage.command("reject")
    def stage_reject(item_id: str, reason: Optional[str] = typer.Option(None, "--reason")) -> None:
        """Reject a staged item (not a book, unwanted, duplicate)."""
        res = staging.reject_item(get_app(), item_id, reason)
        emit({"item": res}, "rejected")

    @stage.command("retry")
    def stage_retry() -> None:
        """Retry lookups for items left pending (e.g. the network was down)."""
        res = staging.retry_pending(get_app())
        emit({"items": res}, f"retried {len(res)}")

    tsk = typer.Typer(help="LLM task queue (reading and judgement).", no_args_is_help=True)
    app.add_typer(tsk, name="tasks")

    @tsk.command("list")
    def tasks_list(
        kind: Optional[str] = typer.Option(None, "--kind"),
        status: Optional[str] = typer.Option(None, "--status"),
    ) -> None:
        """List open tasks (or by --status)."""
        rows = tasks.list_tasks(get_app(), kind, status)
        emit(
            {"tasks": rows},
            lambda d: "\n".join(
                f"{t['number']}. {t['kind']} [{t['status']}] {t['id']}" for t in rows
            )
            or "no tasks",
        )

    @tsk.command("next")
    def tasks_next(
        kind: Optional[str] = typer.Option(None, "--kind"),
        full: bool = typer.Option(
            False, "--full", help="Every region field, including empty ones and stray OCR."
        ),
        all_: bool = typer.Option(
            False,
            "--all",
            help="Claim every claimable task (of --kind) and list them without their inputs, "
            "for handing out to parallel workers; each reads its own with tasks show.",
        ),
    ) -> None:
        """Claim the next task under a lease. Its input carries everything needed. Region
        hints leave out empty fields (kind is spine unless given) unless --full."""
        a = get_app()
        if all_:
            claimed = tasks.claim_all(a, "interactive", kind=kind)
            emit(
                {"tasks": claimed},
                lambda d: "\n".join(
                    f"{t['kind']} {t.get('tile', '')} {t['id']}".replace("  ", " ") for t in claimed
                )
                or "queue empty",
            )
            return
        t = tasks.claim(a, "interactive", kind=kind)
        if not t:
            emit({"task": None}, "queue empty")
            return
        t = t if full else tasks.brief(t)
        emit({"task": t}, lambda d: json.dumps(t, indent=2, ensure_ascii=False))

    @tsk.command("show")
    def tasks_show(
        task_id: str,
        full: bool = typer.Option(False, "--full", help="Every region field."),
    ) -> None:
        """Show a task with its input and the output schema."""
        t = tasks.get(get_app(), task_id)
        emit({"task": t if full else tasks.brief(t)})

    @tsk.command("submit")
    def tasks_submit(
        task_id: str,
        output: Path = typer.Option(..., "--output", help="JSON file ('-' for stdin)."),
        full: bool = _FULL,
    ) -> None:
        """Submit a task's output; it is schema-validated, then applied (e.g. staged)."""
        res = tasks.submit(get_app(), task_id, _read_json(output))
        applied = res.get("applied") or {}
        if "accepted" in applied:
            applied = res["applied"] = _compact(applied, full)
        staged = applied.get("staged", 0) if isinstance(applied, dict) else 0
        emit(
            res,
            lambda d: _summary_text(applied) if "accepted" in applied else "done",
            code=EXIT_STAGED if staged else 0,
        )

    @tsk.command("run")
    def tasks_run(
        provider: Optional[str] = typer.Option(
            None, "--provider", help="Instead of llm.provider, e.g. openrouter."
        ),
        kind: Optional[str] = typer.Option(None, "--kind"),
        limit: Optional[int] = typer.Option(
            None, "--limit", help="Most tasks to do (default llm.max_tasks_per_run)."
        ),
    ) -> None:
        """Have an API provider do the queued tasks, with no agent session."""
        a = get_app()
        if llm.build(a, provider).interactive:
            raise UsageError(
                "the provider is interactive: pass --provider (e.g. openrouter) or set "
                "llm.provider"
            )
        res = llm.run_provider(a, name=provider, kind=kind, limit=limit)
        emit(
            res,
            lambda d: f"{res['done']} done, {res['failed']} failed, {res['waiting']} waiting"
            + (f"\nstopped: {res['stopped']}" if res["stopped"] else ""),
            code=EXIT_PROVIDER if res["stopped"] else 0,
        )

    @tsk.command("retry")
    def tasks_retry(task_id: str) -> None:
        """Put a failed task back in the queue."""
        emit({"task": tasks.retry(get_app(), task_id)}, "queued")

    vis = typer.Typer(help="Shelf photo preprocessing.", no_args_is_help=True)
    app.add_typer(vis, name="vision")

    @vis.command("prep")
    def vision_prep(
        photo: Path,
        location: Optional[str] = typer.Option(None, "--location", "-l"),
        audit: Optional[str] = typer.Option(None, "--audit", help="Audit ID (M7)."),
        queue: bool = typer.Option(
            False, "--queue", help="Queue a read_regions task (the tiles pipeline always queues)."
        ),
        no_ocr: bool = typer.Option(False, "--no-ocr"),
        force: bool = typer.Option(False, "--force", help="Re-run even if already prepared."),
        pipeline: Optional[str] = typer.Option(
            None,
            "--pipeline",
            help="classical (segmenter + crops) or tiles (one read_tile task per tile); "
            "default: config vision.pipeline.",
        ),
    ) -> None:
        """Prepare a shelf photo: numbered crops with OCR and barcode hints (classical), or
        overlapping ruler-framed tiles queued as read_tile tasks (tiles)."""
        from bookshop_bandit_core.vision.pipeline import prep

        res = prep(
            get_app(),
            photo,
            location=location,
            audit_id=audit,
            queue=queue,
            use_ocr=not no_ocr,
            force=force,
            pipeline=pipeline,
        )

        def text(d):
            if d.get("pipeline") == "redact":
                return (
                    f"waiting for its privacy screen: task {d['redact_task']}\n"
                    "once that is submitted, the prep carries on by itself"
                )
            if d.get("pipeline") == "tiles":
                return (
                    f"{len(d['tiles'])} tiles queued as read_tile tasks"
                    + (" (already prepared)" if d.get("reused") else "")
                    + f"\nlayout: {d['layout']}"
                )
            return (
                f"{sum(d['counts'].values())} regions {d['counts']}\n"
                f"overview: {d['overview']}\nsheets: " + ", ".join(d["sheets"])
            )

        emit(res, text)

    @vis.command("redact")
    def vision_redact(
        photo_ids: Optional[list[str]] = typer.Argument(None, help="Photo IDs (photos list)."),
        all_: bool = typer.Option(False, "--all", help="Every photo not yet screened."),
    ) -> None:
        """Screen photos prepared before the privacy screen existed: queue a redact_photo task
        for each. Their books are not read again; once it is applied, their overview, tiles
        and crops are redrawn from the screened photo."""
        from bookshop_bandit_core.vision.redact import screen_existing

        if bool(photo_ids) == all_:
            raise UsageError("give photo IDs or --all")
        res = screen_existing(get_app(), None if all_ else photo_ids)
        emit(
            res,
            lambda d: f"{len(d['queued'])} queued as redact_photo tasks, {len(d['skipped'])} skipped"
            + "".join(f"\n  {s['photo_id']}: {s['reason']}" for s in d["skipped"]),
        )

    @vis.command("labels")
    def vision_labels(
        photo_ids: list[str],
        out: Path = typer.Option(..., "--out", help="Dataset directory (labels.json is updated)."),
    ) -> None:
        """Add photos and their merged regions (tiles pipeline) to an eval/training dataset,
        marked reviewed: false until a person has corrected them."""
        from bookshop_bandit_core.vision.tiles.pipeline import export_labels

        res = export_labels(get_app(), photo_ids, out)
        emit(
            res,
            lambda d: "\n".join(f"{p['photo']}: {p['regions']} regions" for p in d["photos"])
            + f"\n{d['labels']}",
        )

    @vis.command("eval")
    def vision_eval(dataset: Path, ocr: bool = typer.Option(False, "--ocr")) -> None:
        """Measure segmentation, barcodes and (with readings) false auto-accepts on a labelled set."""
        from bookshop_bandit_core.vision.evaluate import evaluate_dataset

        res = evaluate_dataset(get_app(), dataset, use_ocr=ocr)
        emit(res, lambda d: json.dumps(d["summary"], indent=2))

    pho = typer.Typer(help="Shelf photos and their regions.", no_args_is_help=True)
    app.add_typer(pho, name="photos")

    @pho.command("list")
    def photos_list() -> None:
        """List photos, newest first, with open question counts."""
        rows = photos.list_photos(get_app())
        emit(
            {"photos": rows},
            lambda d: "\n".join(
                f"{r['number']}. {r['location'] or 'no location'}  {r['taken_at'] or r['created']}"
                f"  {r['regions']} regions, {r['open']} open  {r['id']}"
                for r in rows
            )
            or "no photos",
        )

    @pho.command("locate")
    def photos_locate(
        photo_id: str,
        location: str = typer.Option(..., "--location", "-l", help="Where the photo was taken."),
    ) -> None:
        """Set where a photo was taken, and move its open staged items there (those not given
        a location of their own). Accepted copies are not moved."""
        res = staging.locate_photo(get_app(), photo_id, location)
        emit(
            res,
            lambda d: f"{d['location']}: {d['updated']} open items updated, {d['kept']} kept"
            + (
                f"; {d['accepted_not_moved']} accepted copies not moved"
                if d["accepted_not_moved"]
                else ""
            ),
        )

    @pho.command("outline")
    def photos_outline(
        photo_id: str,
        region: int,
        quad: str = typer.Option(
            ...,
            "--quad",
            help="Corners as 'x,y x,y x,y x,y' in photo pixels: top-left, top-right, "
            "bottom-right, bottom-left.",
        ),
    ) -> None:
        """Correct a region's four corners; its crop is cut again."""
        corners = _points(quad, "--quad takes four x,y pairs separated by spaces")
        res = photos.set_outline(get_app(), photo_id, region, corners)
        emit({"region": res}, f"region {region} outline saved")

    area = typer.Typer(help="Location areas drawn on a photo.", no_args_is_help=True)
    pho.add_typer(area, name="area")

    @area.command("add")
    def area_add(
        photo_id: str,
        location: str = typer.Option(..., "--location", "-l", help="Where the books in it are."),
        polygon: str = typer.Option(
            ..., "--polygon", help="Corners as 'x,y x,y x,y ...' in photo pixels, at least three."
        ),
    ) -> None:
        """Draw an area: books centred inside it are at that location. A copy seen in several
        photos goes where the latest one shows it, unless a person has moved it since."""
        corners = _points(polygon, "--polygon takes x,y pairs separated by spaces")
        res = staging.add_area(get_app(), photo_id, location, corners)
        emit(
            res,
            lambda d: f"area {d['area']['number']}: {d['area']['location']},"
            f" {d['moved']} copies moved",
        )

    @area.command("remove")
    def area_remove(photo_id: str, number: int) -> None:
        """Delete a photo's area by its number (see photos show)."""
        res = staging.remove_area(get_app(), photo_id, number)
        emit(res, lambda d: f"area {d['number']} removed, {d['moved']} copies moved")

    @pho.command("show")
    def photos_show(photo_id: str) -> None:
        """Show a photo's numbered regions and what became of each."""
        res = photos.show_photo(get_app(), photo_id)
        emit(
            {"photo": res},
            lambda d: "\n".join(
                [f"area {a['number']}: {a['location']}" for a in res["areas"]]
                + [
                    f"{r['index']}. {r['kind']} [{r['state']}] {r['ocr_text'] or ''}"
                    for r in res["regions"]
                ]
            )
            or "no regions",
        )
