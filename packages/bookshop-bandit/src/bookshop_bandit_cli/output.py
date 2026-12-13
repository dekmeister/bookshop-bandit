"""Output conventions: JSON on stdout with --json, human text otherwise; logs on stderr."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from bookshop_bandit_core.errors import EXIT_OK


@dataclass
class State:
    json: bool = False
    instance: Path | None = None
    exit_code: int = EXIT_OK
    _app: Any = field(default=None, repr=False)


state = State()


def reset() -> None:
    global state
    if state._app is not None:
        state._app.close()
    state.json = False
    state.instance = None
    state.exit_code = EXIT_OK
    state._app = None


def get_app():
    """Open the instance once per invocation."""
    if state._app is None:
        from bookshop_bandit_core.app import App

        state._app = App.open(state.instance)
    return state._app


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def emit(
    data: Any, human: Callable[[Any], str] | str | None = None, *, code: int = EXIT_OK
) -> None:
    """Print a result. ``code`` is the exit code (3 for staged/needs input)."""
    state.exit_code = max(state.exit_code, code)
    if state.json:
        payload = {"ok": True, **data} if isinstance(data, dict) else {"ok": True, "result": data}
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return
    if callable(human):
        text = human(data)
    elif isinstance(human, str):
        text = human
    else:
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    if text:
        print(text)


def emit_error(err: dict[str, Any]) -> None:
    if state.json:
        print(json.dumps({"ok": False, "error": err}, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"error: {err.get('message')}", file=sys.stderr)
        extra = err.get("data")
        if extra:
            print(json.dumps(extra, ensure_ascii=False, indent=2, default=str), file=sys.stderr)


def fmt_work(w: dict[str, Any]) -> str:
    authors = ", ".join(w.get("authors") or []) or "unknown author"
    line = f"{w.get('number', '-')}. {w['title']} — {authors}"
    if w.get("first_published_year"):
        line += f" ({w['first_published_year']})"
    for e in w.get("editions", []):
        copies = e.get("copies") or []
        where = (
            "; ".join(f"{c['location'] or 'no location'} [{c['status']}]" for c in copies)
            or "no copies"
        )
        line += f"\n     {e.get('isbn13') or 'no ISBN'} {e.get('year') or ''} {e.get('format') or ''} — {where}"
    return line
