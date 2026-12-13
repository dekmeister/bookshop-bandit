"""LLM provider port (entry-point group ``bookshop_bandit.llm``).

A provider either does tasks itself when ``bookshop-bandit run`` calls it (headless
agent, API, local model) or is ``interactive``: tasks wait until an agent
session runs ``bookshop-bandit tasks next`` / ``tasks submit``.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from .. import tasks
from ..app import App
from ..errors import BookshopBanditError, ValidationError
from ..plugins import load, register_builtin

register_builtin(
    "bookshop_bandit.llm", "interactive", "bookshop_bandit_core.llm:InteractiveProvider"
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


def build(app: App) -> LLMProvider:
    injected = app.overridden("llm")
    if injected:
        return injected
    name = app.config.get("llm.provider", "interactive")
    return load("bookshop_bandit.llm", name)(app)


def run_provider(app: App) -> dict[str, Any]:
    """Let a non-interactive provider work through the queue (capped per run)."""
    provider = build(app)
    if provider.interactive:
        return {
            "provider": provider.name,
            "done": 0,
            "failed": 0,
            "waiting": len(tasks.list_tasks(app)),
        }
    cap = int(app.config.get("llm.max_tasks_per_run", 20))
    done = failed = 0
    tried: set[str] = set()  # a failure waits for the next run, not this one
    for _ in range(cap):
        task = tasks.claim(app, provider.name, interactive=False, exclude=tried)
        if not task:
            break
        tried.add(task["id"])
        try:
            output = provider.do(app, task)
            tasks.submit(app, task["id"], output, provider=provider.name)
            done += 1
        except ValidationError:
            failed += 1  # submit() already recorded the failed attempt
        except BookshopBanditError as e:
            tasks.fail(app, task["id"], e.message)
            failed += 1
        except Exception as e:  # noqa: BLE001 - provider failures must not stop the run
            tasks.fail(app, task["id"], f"{type(e).__name__}: {e}")
            failed += 1
    return {"provider": provider.name, "done": done, "failed": failed}
