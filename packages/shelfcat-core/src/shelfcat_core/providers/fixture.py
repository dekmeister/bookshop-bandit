"""Offline provider that answers from a JSON file of candidates.

For tests, demos and evaluation runs. Configure with:

    [providers]
    order = ["fixture"]
    fixture_path = "books.json"   # relative to the instance directory

The file is a list of Candidate objects (see providers/base.py).
"""

from __future__ import annotations

import json
from pathlib import Path

from ..normalise import fold, normalise_title, surname
from .base import Candidate


class FixtureProvider:
    name = "fixture"

    def __init__(self, app, path: str | Path | None = None):
        p = Path(path or app.config.get("providers.fixture_path", "books.json"))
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
