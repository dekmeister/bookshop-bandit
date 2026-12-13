"""M4: persistent LLM task queue with leases, schema validation, providers."""

from __future__ import annotations

import pytest

from bookshop_bandit_core import llm, locations, tasks
from bookshop_bandit_core.errors import ValidationError


def test_claim_lease_and_expiry(app, monkeypatch):
    tid = tasks.enqueue(app, "parse_text", {"text": "Piranesi by Susanna Clarke"})
    t = tasks.claim(app, "interactive")
    assert t["id"] == tid and t["status"] == "claimed" and t["attempts"] == 1
    assert t["schema"]["title"] == "parse_text output"
    assert tasks.claim(app, "interactive") is None  # leased
    monkeypatch.setenv("BOOKSHOP_BANDIT_FAKE_NOW", "2099-01-01T00:00:00Z")
    assert tasks.claim(app, "interactive")["id"] == tid  # lease expired


def test_dedupe_key(app):
    a = tasks.enqueue(app, "parse_text", {"text": "x"}, dedupe_key="m1")
    assert tasks.enqueue(app, "parse_text", {"text": "x"}, dedupe_key="m1") == a


def test_invalid_output_rejected_then_valid_applied(app):
    locations.add(app, "Attic/Lounge")
    tid = tasks.enqueue(app, "parse_text", {"text": "...", "location": "Lounge"})
    tasks.claim(app, "interactive")
    with pytest.raises(ValidationError) as e:
        tasks.submit(app, tid, {"books": [{"author": "no title"}]})
    assert e.value.data["errors"]
    assert app.db.scalar("SELECT status FROM llm_tasks WHERE id = ?", (tid,)) == "queued"
    res = tasks.submit(app, tid, {"books": [{"title": "The Hobbit", "isbn": "9780261102217"}]})
    assert res["task"]["status"] == "done" and res["applied"]["accepted"] == 1
    with pytest.raises(Exception):
        tasks.submit(app, tid, {"books": []})


def test_exhausted_attempts_left_for_interactive(app):
    tid = tasks.enqueue(app, "parse_text", {"text": "..."})
    for _ in range(3):
        tasks.claim(app, "api", interactive=False)
        tasks.fail(app, tid, "model error")
    assert app.db.scalar("SELECT status FROM llm_tasks WHERE id = ?", (tid,)) == "failed"
    assert tasks.claim(app, "api", interactive=False) is None
    assert tasks.claim(app, "interactive")["id"] == tid
    assert tasks.retry(app, tid)["status"] == "queued"


class MockProvider:
    name = "mock"
    interactive = False

    def __init__(self, outputs):
        self.outputs = outputs

    def do(self, app, task):
        return self.outputs.pop(0)


def test_non_interactive_provider_run(app):
    locations.add(app, "Attic/Lounge")
    tasks.enqueue(app, "parse_text", {"text": "a", "location": "Lounge"})
    tasks.enqueue(app, "parse_text", {"text": "b", "location": "Lounge"})
    app.override(
        "llm",
        MockProvider(
            [{"books": [{"title": "Cloud Atlas", "isbn": "9780340822784"}]}, {"bad": True}]
        ),
    )
    res = llm.run_provider(app)
    assert (res["provider"], res["done"], res["failed"]) == ("mock", 1, 1)
    assert app.db.scalar("SELECT count(*) FROM copies") == 1


def test_interactive_provider_does_nothing_in_run(app):
    tasks.enqueue(app, "parse_text", {"text": "a"})
    res = llm.run_provider(app)
    assert res["provider"] == "interactive" and res["done"] == 0 and res["waiting"] == 1


def test_read_regions_schema_variants(app):
    from bookshop_bandit_core import schemas

    ok = {
        "regions": [
            {"index": 1, "title": "Piranesi", "authors": ["Susanna Clarke"], "confidence": 0.9},
            {"index": 2, "unreadable": "glare"},
            {"index": 3, "split": True, "books": [{"title": "A"}, {"title": "B"}]},
            {"index": 4, "same_book_as": 3},
            {"index": 5, "not_a_book": True},
        ],
        "missed": [{"title": "C", "after": 4}],
    }
    assert schemas.errors("llm/read_regions", ok) == []
    assert schemas.errors("llm/read_regions", {"regions": [{"index": 1}]})
    assert schemas.errors(
        "llm/read_regions", {"regions": [{"index": 1, "title": "x", "rm": "-rf"}]}
    )
