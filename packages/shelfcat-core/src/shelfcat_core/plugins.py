"""Entry-point plugin discovery. Built-ins are registered here; third-party
packages register under the same groups in their own metadata."""

from __future__ import annotations

from importlib import import_module, metadata
from typing import Any

from .errors import UsageError

BUILTIN: dict[str, dict[str, str]] = {
    "shelfcat.providers": {
        "openlibrary": "shelfcat_core.providers.openlibrary:OpenLibrary",
        "googlebooks": "shelfcat_core.providers.googlebooks:GoogleBooks",
        "fixture": "shelfcat_core.providers.fixture:FixtureProvider",
    },
    "shelfcat.llm": {},
    "shelfcat.feeds": {},
    "shelfcat.notifiers": {},
    "shelfcat.publishers": {},
    "shelfcat.targets": {},
    "shelfcat.segmenters": {},
    "shelfcat.text_readers": {},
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
