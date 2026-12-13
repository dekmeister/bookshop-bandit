"""Offline provider that answers from a JSON file of candidates.

For tests, demos and evaluation runs. Configure with:

    [providers]
    order = ["fixture"]

    [providers.fixture]
    path = "books.json"   # relative to the instance directory

``providers.fixture_path`` is still read when the table has no ``path``.

The file is a list of Candidate objects (see providers/base.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..normalise import fold, normalise_title, surname
from .base import Candidate


class FixtureProvider:
    def __init__(self, app, name: str = "fixture", cfg: dict[str, Any] | None = None):
        self.name = name
        p = Path(
            (cfg or {}).get("path") or app.config.get("providers.fixture_path") or "books.json"
        )
        if not p.is_absolute():
            p = app.root / p
        self.books = [
            Candidate(provider=self.name, **{k: v for k, v in b.items() if k != "provider"})
            for b in json.loads(p.read_text(encoding="utf-8"))
        ]

    def lookup_isbn(self, isbn13: str) -> Candidate | None:
        for b in self.books:
            if b.isbn13 == isbn13:
                return b.model_copy(deep=True)
        return None

    def search(self, title: str, author: str | None = None) -> list[Candidate]:
        t = normalise_title(title)
        out = []
        for b in self.books:
            bt = normalise_title(b.title)
            if t and (t in bt or bt in t or set(t.split()) & set(bt.split())):
                if (
                    author
                    and b.authors
                    and fold(surname(author)) not in fold(" ".join(a.name for a in b.authors))
                ):
                    continue
                c = b.model_copy(deep=True)
                out.append(c)
        return out
