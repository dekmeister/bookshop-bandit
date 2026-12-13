"""LLM provider port (entry-point group ``bookshop_bandit.llm``).

A provider either does tasks itself when ``bookshop-bandit run`` or ``tasks run``
calls it (API, local model) or is ``interactive``: tasks wait until an agent
session runs ``bookshop-bandit tasks next`` / ``tasks submit``.

``llm.provider`` names a ``[llm.providers.<name>]`` table (its ``plugin`` defaults to
``openai-compat``, built as ``cls(app, name, settings)``) or a plugin (``cls(app)``).
A provider may set ``concurrency`` to have ``do`` called on that many threads at once;
``do`` must then leave the database alone.
"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any, Protocol, runtime_checkable

from .. import tasks
from ..app import App
from ..errors import BookshopBanditError, ProviderError, UsageError
from ..plugins import load, register_builtin

register_builtin(
    "bookshop_bandit.llm", "interactive", "bookshop_bandit_core.llm:InteractiveProvider"
)
register_builtin(
    "bookshop_bandit.llm",
    "openai-compat",
    "bookshop_bandit_core.llm.openai_compat:OpenAICompatProvider",
)


@runtime_checkable
class LLMProvider(Protocol):
    name: str
    interactive: bool

    def do(self, app: App, task: dict[str, Any]) -> dict[str, Any]:
        """Return the task's output JSON (validated by the core)."""
        ...


class InteractiveProvider:
    """The default: your next Claude Code session does the work via the CLI."""

    name = "interactive"
    interactive = True

    def __init__(self, app: App):
        self.app = app

    def do(self, app: App, task: dict[str, Any]) -> dict[str, Any]:  # pragma: no cover
        raise BookshopBanditError(
            "interactive tasks are done by an agent session: `bookshop-bandit tasks next`"
        )


def build(app: App, name: str | None = None) -> LLMProvider:
    """The provider called ``name``, or the configured one."""
    injected = app.overridden("llm")
    if injected and not name:
        return injected
    name = name or app.config.get("llm.provider", "interactive")
    settings = (app.config.get("llm.providers") or {}).get(name)
    if settings is None:
        return load("bookshop_bandit.llm", name)(app)
    plugin = settings.get("plugin", "openai-compat")
    return load("bookshop_bandit.llm", plugin)(app, name, settings)


def run_provider(
    app: App, *, name: str | None = None, kind: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    """Let a non-interactive provider work through the queue: at most ``limit`` tasks
    (default ``llm.max_tasks_per_run``), including ones queued along the way, such as a
    photo's review after its last tile. A failed task waits for the next run. If the
    provider itself fails (key, credit, network), the run stops and the tasks it held go
    back to the queue without using up an attempt."""
    provider = build(app, name)
    if provider.interactive:
        return {
            "provider": provider.name,
            "done": 0,
            "failed": 0,
            "waiting": len(tasks.list_tasks(app, kind)),
        }
    cap = int(app.config.get("llm.max_tasks_per_run", 20)) if limit is None else limit
    if cap < 0:
        raise UsageError("the task limit cannot be negative")
    workers = max(1, int(getattr(provider, "concurrency", 1)))
    out: dict[str, Any] = {
        "provider": provider.name,
        "done": 0,
        "failed": 0,
        "waiting": 0,
        "stopped": None,
        "errors": [],
        "usage": {"input_tokens": 0, "output_tokens": 0, "cost": 0.0},
    }
    tried: set[str] = set()  # a failure waits for the next run, not this one
    running: dict[Future, dict[str, Any]] = {}
    pool = ThreadPoolExecutor(workers) if workers > 1 else None
    try:
        while True:
            while not out["stopped"] and len(running) < workers and len(tried) < cap:
                task = tasks.claim(app, provider.name, kind=kind, interactive=False, exclude=tried)
                if not task:
                    break
                tried.add(task["id"])
                running[_start(pool, provider, app, task)] = task
            if not running:
                break
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                _finish(app, provider, running.pop(future), future, out)
    finally:
        if pool:
            pool.shutdown(cancel_futures=True)
    out["waiting"] = len(tasks.list_tasks(app, kind, "queued"))
    return out


def _start(pool: ThreadPoolExecutor | None, provider: Any, app: App, task: dict) -> Future:
    """Call ``do`` on a worker, or here when the provider takes one task at a time."""
    if pool:
        return pool.submit(provider.do, app, task)
    future: Future = Future()
    try:
        future.set_result(provider.do(app, task))
    except Exception as e:  # noqa: BLE001 - handled with the result in _finish
        future.set_exception(e)
    return future


def _finish(
    app: App, provider: Any, task: dict[str, Any], future: Future, out: dict[str, Any]
) -> None:
    """Submit a result, or record why there is none. Runs on the caller's thread."""
    tid = task["id"]
    usage = task.get("usage")
    if usage:  # spent whether or not the output is any good
        total = out["usage"]
        total["input_tokens"] += usage["input_tokens"]
        total["output_tokens"] += usage["output_tokens"]
        total["cost"] += float(usage.get("cost") or 0)
        with app.write():
            app.log("llm.usage", "llm_task", tid, {"provider": provider.name, **usage})
    try:
        output = future.result()
        by = f"{provider.name}:{task['model']}" if task.get("model") else provider.name
        tasks.submit(app, tid, output, provider=by)
        out["done"] += 1
        return
    except ProviderError as e:
        tasks.release(app, tid, e.message)
        out["stopped"] = e.message
        return
    except BookshopBanditError as e:
        message = e.message
    except Exception as e:  # noqa: BLE001 - provider failures must not stop the run
        message = f"{type(e).__name__}: {e}"
    # submit() records schema failures itself; anything else is still claimed
    if tasks.get(app, tid)["status"] == "claimed":
        tasks.fail(app, tid, message)
    out["failed"] += 1
    out["errors"].append({"task_id": tid, "kind": task["kind"], "error": message[:500]})
