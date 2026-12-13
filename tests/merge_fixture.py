"""Builds three instances that exercise the merge edge cases; used by tests and
scripts/make_merge_fixture.py (which writes fixtures/merge/ for the viewer project)."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path

from conftest import make_instance

from bookshop_bandit_core import catalogue as cat
from bookshop_bandit_core import locations, staging
from bookshop_bandit_core.app import App
from bookshop_bandit_core.publish import snapshot

BUILT = {
    "attic": "2026-12-10T00:00:00Z",
    "office": "2026-12-11T00:00:00Z",
    "storage": "2026-10-01T00:00:00Z",
}
MERGE_NOW = "2026-12-12T00:00:00Z"


@contextmanager
def fake_now(value: str):
    old = os.environ.get("BOOKSHOP_BANDIT_FAKE_NOW")
    os.environ["BOOKSHOP_BANDIT_FAKE_NOW"] = value
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("BOOKSHOP_BANDIT_FAKE_NOW", None)
        else:
            os.environ["BOOKSHOP_BANDIT_FAKE_NOW"] = old


def _manual(app: App, title: str, author: str, year: int, loc: str) -> None:
    item = staging.ingest(app, staging.IngestInput(title=title, authors=[author], location=loc))
    staging.resolve(
        app,
        item["id"],
        manual=True,
        set_fields={"title": title, "authors": author, "year": str(year)},
    )


def build_instances(base: Path) -> dict[str, App]:
    apps = {}
    a = App.open(make_instance(base / "attic", "attic"))
    locations.add(a, "Attic/Study")
    for isbn in ("9781526622426", "9780261102217", "9780340822784", "9781857988826"):
        cat.add_isbn(a, isbn, "Attic/Study")
    _manual(a, "A Local History", "J. Smith", 1950, "Attic/Study")
    dispossessed = a.db.scalar("SELECT work_id FROM editions WHERE isbn13 = '9781857988826'")
    cat.set_visibility(a, dispossessed, "private")
    apps["attic"] = a

    b = App.open(make_instance(base / "office", "office"))
    locations.add(b, "Office/Lounge")
    for isbn in ("9781526622433", "9780261102217", "9780747579885"):
        cat.add_isbn(b, isbn, "Office/Lounge")
    _manual(b, "A Local History", "J Smith", 1951, "Office/Lounge")
    apps["office"] = b

    root_c = make_instance(base / "storage", "storage")
    books = json.loads((root_c / "books.json").read_text())
    for book in books:
        if book["isbn13"] == "9780340822784":
            book["ol_work_key"] = "OL99999W"  # provider data error: same ISBN, different work key
    (root_c / "books.json").write_text(json.dumps(books))
    c = App.open(root_c)
    locations.add(c, "Storage/Unit 4")
    for isbn in ("9780261102217", "9780340822784", "9781857988826"):
        cat.add_isbn(c, isbn, "Storage/Unit 4")
    apps["storage"] = c
    return apps


def build_artefacts(apps: dict[str, App]) -> dict[str, dict]:
    out = {}
    for slug, app in apps.items():
        with fake_now(BUILT[slug]):
            out[slug] = snapshot.build(app)
    return out
