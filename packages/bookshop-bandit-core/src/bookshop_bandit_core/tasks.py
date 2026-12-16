"""Persistent LLM task queue. Providers claim tasks under a lease, do them, and
submit JSON validated against schema/llm/<kind>.json. The core never knows
which provider ran."""

from __future__ import annotations

import json
from importlib import import_module
from typing import Any, Callable

from . import schemas, timeutil
from .app import App
from .errors import NotFound, UsageError, ValidationError
from .ids import uuid7

KINDS = (
    "redact_photo",
    "redact_refine",
    "read_regions",
    "read_tile",
    "review_tiles",
    "parse_text",
    "parse_correction",
    "audit_match",
)
# Modules that register a kind's preparer and applier, imported when such a task is submitted
# (read_tile's needs OpenCV, which the core does not import otherwise).
APPLIER_MODULES = {
    "parse_correction": "bookshop_bandit_core.reports",
    "redact_photo": "bookshop_bandit_core.vision.redact",
    "redact_refine": "bookshop_bandit_core.vision.redact",
    "read_tile": "bookshop_bandit_core.vision.tiles.pipeline",
    "review_tiles": "bookshop_bandit_core.vision.tiles.pipeline",
}
APPLIERS: dict[str, Callable[..., dict[str, Any]]] = {}
PREPARERS: dict[str, Callable[[App, dict[str, Any], dict[str, Any]], Any]] = {}


def applier(kind: str):
    """What a valid output does, inside the submit's write transaction. If the kind also
    has a preparer, the applier gets its result as ``prepared``."""

    def deco(fn):
        APPLIERS[kind] = fn
        return fn

    return deco


def preparer(kind: str):
    """Slow work for an output (book lookups), done before the write lock is taken."""

    def deco(fn):
        PREPARERS[kind] = fn
        return fn

    return deco


def enqueue(app: App, kind: str, payload: dict[str, Any], *, dedupe_key: str | None = None) -> str:
    if kind not in KINDS:
        raise UsageError(f"unknown task kind {kind}")
    if dedupe_key:
        existing = app.db.scalar("SELECT id FROM llm_tasks WHERE dedupe_key = ?", (dedupe_key,))
        if existing:
            return existing
    tid = uuid7()
    with app.write() as db:
        db.insert(
            "llm_tasks",
            {
                "id": tid,
                "kind": kind,
                "status": "queued",
                "input": payload,
                "dedupe_key": dedupe_key,
                "created": timeutil.now(),
            },
        )
        app.log("task.enqueue", "llm_task", tid, {"kind": kind})
    return tid


def _view(row: Any, *, with_input: bool = True, with_output: bool = True) -> dict[str, Any]:
    out = {
        k: row[k]
        for k in (
            "id",
            "kind",
            "status",
            "provider",
            "attempts",
            "lease_until",
            "created",
            "completed",
            "error",
        )
    }
    if with_input:
        out["input"] = json.loads(row["input"])
        out["output_schema"] = f"schema/llm/{row['kind']}.json"
        out["schema"] = schemas.load(f"llm/{row['kind']}")
    if with_output and row["output"]:
        out["output"] = json.loads(row["output"])
    return out


def brief(task: dict[str, Any]) -> dict[str, Any]:
    """A task as an agent needs it: region hints without empty fields (most regions have no
    OCR text or barcode) and spine as the default kind. The stored input is unchanged."""
    inp = task.get("input")
    if not isinstance(inp, dict) or not isinstance(inp.get("regions"), list):
        return task
    regions = [
        {
            k: v
            for k, v in r.items()
            if v not in (None, "", [])
            and not (k == "kind" and v == "spine")
            and not (k == "ocr_text" and sum(ch.isalnum() for ch in str(v)) < 3)
        }
        for r in inp["regions"]
    ]
    return {**task, "input": {**inp, "regions": regions}}


def list_tasks(
    app: App, kind: str | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM llm_tasks WHERE 1", []
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if status:
        sql += " AND status = ?"
        params.append(status)
    else:
        sql += " AND status != 'done'"
    rows = app.db.all(sql + " ORDER BY created, id", params)
    return [{"number": n, **_view(r, with_input=False)} for n, r in enumerate(rows, 1)]


def claim(
    app: App,
    provider: str,
    *,
    kind: str | None = None,
    interactive: bool = True,
    exclude: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """Claim the oldest available task. Interactive providers also take failed tasks
    (results that exhausted their attempts with another provider)."""
    now = timeutil.now()
    max_attempts = int(app.config.get("llm.max_attempts", 3))
    lease = float(app.config.get("llm.lease_seconds", 1800))
    statuses = "('queued', 'failed')" if interactive else "('queued')"
    sql = (
        f"SELECT * FROM llm_tasks WHERE (status IN {statuses}"
        " OR (status = 'claimed' AND lease_until < ?))"
    )
    params: list[Any] = [now]
    if not interactive:
        sql += " AND attempts < ?"
        params.append(max_attempts)
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if exclude:
        sql += f" AND id NOT IN ({', '.join('?' * len(exclude))})"
        params.extend(sorted(exclude))
    with app.write() as db:
        row = db.one(sql + " ORDER BY created, id LIMIT 1", params)
        if not row:
            return None
        db.update(
            "llm_tasks",
            {"id": row["id"]},
            {
                "status": "claimed",
                "provider": provider,
                "lease_until": timeutil.plus(lease),
                "attempts": row["attempts"] + 1,
            },
        )
        app.log("task.claim", "llm_task", row["id"], {"provider": provider})
        row = db.one("SELECT * FROM llm_tasks WHERE id = ?", (row["id"],))
    return _view(row)


def claim_all(
    app: App, provider: str, *, kind: str | None = None, interactive: bool = True
) -> list[dict[str, Any]]:
    """Claim every claimable task (of ``kind``), for handing out to parallel workers.
    Returns short entries without inputs: each worker reads its own with ``get``."""
    out: list[dict[str, Any]] = []
    while True:
        t = claim(app, provider, kind=kind, interactive=interactive, exclude={x["id"] for x in out})
        if not t:
            return out
        inp = t["input"]
        out.append(
            {
                "id": t["id"],
                "kind": t["kind"],
                "lease_until": t["lease_until"],
                **{k: inp[k] for k in ("photo_id", "tile") if isinstance(inp.get(k), str)},
            }
        )


def submit(app: App, task_id: str, output: Any, *, provider: str | None = None) -> dict[str, Any]:
    """Validate an output, then mark the task done and apply the output as one transaction.

    Lookups run first, outside the write lock, so a long submit does not lock out
    ``tasks next``, the GUI or the feeds. The status is checked again under the lock: of two
    submits of one task, only the first applies.
    """
    row = app.db.one("SELECT * FROM llm_tasks WHERE id = ?", (task_id,))
    if not row:
        raise NotFound(f"no task {task_id}")
    if row["status"] == "done":
        raise UsageError("task is already done")
    errs = schemas.errors(f"llm/{row['kind']}", output)
    if errs:
        fail(app, task_id, "invalid output: " + "; ".join(errs[:5]))
        raise ValidationError(
            f"output does not match schema/llm/{row['kind']}.json",
            data={"errors": errs[:20], "task_id": task_id},
        )
    kind, payload = row["kind"], json.loads(row["input"])
    if kind in APPLIER_MODULES:
        import_module(APPLIER_MODULES[kind])
    extra = {"prepared": PREPARERS[kind](app, payload, output)} if kind in PREPARERS else {}
    with app.write() as db:
        row = db.one("SELECT * FROM llm_tasks WHERE id = ?", (task_id,))
        if row["status"] == "done":
            raise UsageError("task is already done: another submit finished first")
        db.update(
            "llm_tasks",
            {"id": task_id},
            {
                "status": "done",
                "output": output,
                "completed": timeutil.now(),
                "lease_until": None,
                "error": None,
                "provider": provider or row["provider"] or app.actor,
            },
        )
        app.log("task.done", "llm_task", task_id, {"kind": kind})
        applied = APPLIERS[kind](app, payload, output, **extra) if kind in APPLIERS else {}
    return {
        "task": _view(
            db.one("SELECT * FROM llm_tasks WHERE id = ?", (task_id,)),
            with_input=False,
            with_output=False,  # the caller sent it; echoing it doubles a large result
        ),
        "applied": applied,
    }


def fail(app: App, task_id: str, error: str) -> None:
    """Record a failed attempt; back to the queue, or 'failed' once attempts are spent."""
    max_attempts = int(app.config.get("llm.max_attempts", 3))
    with app.write() as db:
        row = db.one("SELECT attempts FROM llm_tasks WHERE id = ?", (task_id,))
        status = "failed" if row["attempts"] >= max_attempts else "queued"
        db.update(
            "llm_tasks",
            {"id": task_id},
            {"status": status, "error": error[:2000], "lease_until": None},
        )
        app.log("task.fail", "llm_task", task_id, {"error": error[:500], "status": status})


def release(app: App, task_id: str, error: str) -> None:
    """Give a claimed task back without counting the attempt: the provider failed, not
    the task."""
    with app.write() as db:
        row = db.one("SELECT status, attempts FROM llm_tasks WHERE id = ?", (task_id,))
        if row["status"] != "claimed":
            return
        db.update(
            "llm_tasks",
            {"id": task_id},
            {
                "status": "queued",
                "attempts": max(0, row["attempts"] - 1),
                "error": error[:2000],
                "lease_until": None,
            },
        )
        app.log("task.release", "llm_task", task_id, {"error": error[:500]})


def retry(app: App, task_id: str) -> dict[str, Any]:
    with app.write() as db:
        if not db.update(
            "llm_tasks",
            {"id": task_id},
            {"status": "queued", "attempts": 0, "lease_until": None, "error": None},
        ):
            raise NotFound(f"no task {task_id}")
        app.log("task.retry", "llm_task", task_id)
    return _view(app.db.one("SELECT * FROM llm_tasks WHERE id = ?", (task_id,)), with_input=False)


def get(app: App, task_id: str) -> dict[str, Any]:
    row = app.db.one("SELECT * FROM llm_tasks WHERE id = ?", (task_id,))
    if not row:
        raise NotFound(f"no task {task_id}")
    return _view(row)


# -- appliers: what a valid output does -------------------------------------------------
def _regions_batch(payload: dict[str, Any], output: dict[str, Any]) -> dict[str, Any]:
    regions = [
        r
        for r in output.get("regions", [])
        if not r.get("not_a_book") and not r.get("same_book_as")
    ]
    return {
        "photo_id": payload.get("photo_id"),
        "location": payload.get("location"),
        "regions": regions,
        "missed": output.get("missed", []),
        "source": payload.get("source", "vision"),
        "tags": payload.get("tags", []),
    }


@preparer("read_regions")
def _prepare_read_regions(app: App, payload: dict[str, Any], output: dict[str, Any]) -> Any:
    from . import staging

    if payload.get("audit_id"):
        return None
    return staging.prepare_batch(app, _regions_batch(payload, output))


@applier("read_regions")
def _apply_read_regions(
    app: App, payload: dict[str, Any], output: dict[str, Any], prepared: Any = None
) -> dict[str, Any]:
    from . import staging

    if payload.get("audit_id"):
        return {"audit_id": payload["audit_id"], "note": "audit observations arrive in M7"}
    if prepared is None:
        prepared = staging.prepare_batch(app, _regions_batch(payload, output))
    return staging.stage_prepared(app, prepared)


def _text_batch(payload: dict[str, Any], output: dict[str, Any]) -> dict[str, Any]:
    location = payload.get("location") or output.get("location")
    items = []
    for b in output.get("books", []):
        items.append(
            {
                **{k: v for k, v in b.items() if v is not None},
                "source_ref": payload.get("source_ref"),
                "location": b.get("location") or location,
            }
        )
    return {
        "items": items,
        "source": payload.get("source", "parse_text"),
        "tags": payload.get("tags", []),
    }


@preparer("parse_text")
def _prepare_parse_text(app: App, payload: dict[str, Any], output: dict[str, Any]) -> Any:
    from . import staging

    return staging.prepare_batch(app, _text_batch(payload, output))


@applier("parse_text")
def _apply_parse_text(
    app: App, payload: dict[str, Any], output: dict[str, Any], prepared: Any = None
) -> dict[str, Any]:
    from . import staging

    if prepared is None:
        prepared = staging.prepare_batch(app, _text_batch(payload, output))
    return staging.stage_prepared(app, prepared)
