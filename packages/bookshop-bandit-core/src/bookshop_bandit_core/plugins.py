"""Entry-point plugin discovery. Built-ins are registered here; third-party
packages register under the same groups in their own metadata."""

from __future__ import annotations

from importlib import import_module, metadata
from typing import Any

from .errors import UsageError

BUILTIN: dict[str, dict[str, str]] = {
    "bookshop_bandit.providers": {
        "openlibrary": "bookshop_bandit_core.providers.openlibrary:OpenLibrary",
        "googlebooks": "bookshop_bandit_core.providers.googlebooks:GoogleBooks",
        "fixture": "bookshop_bandit_core.providers.fixture:FixtureProvider",
    },
    "bookshop_bandit.llm": {},
    "bookshop_bandit.feeds": {},
    "bookshop_bandit.notifiers": {},
    "bookshop_bandit.publishers": {},
    "bookshop_bandit.targets": {},
    "bookshop_bandit.segmenters": {},
    "bookshop_bandit.text_readers": {},
}


def register_builtin(group: str, name: str, target: str) -> None:
    BUILTIN.setdefault(group, {})[name] = target


def _load(target: str) -> Any:
    module, _, attr = target.partition(":")
    return getattr(import_module(module), attr)


def available(group: str) -> dict[str, str]:
    found = dict(BUILTIN.get(group, {}))
    for ep in metadata.entry_points(group=group):
        found.setdefault(ep.name, ep.value)
    return found


def load(group: str, name: str) -> Any:
    found = available(group)
    if name not in found:
        raise UsageError(
            f"no plugin '{name}' in {group}; available: {', '.join(sorted(found)) or 'none'}"
        )
    return _load(found[name])
