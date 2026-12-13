"""M4: task submit under load and review of spine matches (ISSUES_SUBMIT_SKILL A2-A5, B)."""

from __future__ import annotations

import json

import pytest

from bookshop_bandit_core import locations, matching, providers, staging, tasks
from bookshop_bandit_core.errors import UsageError
from bookshop_bandit_core.providers.base import AuthorRef, Candidate

BOOKS = {
    "books": [
        {"title": "Piranesi", "authors": ["Susanna Clarke"]},
        {"title": "The Hobbit", "isbn": "9780261102217"},
        {"title": "Cloud Atlas", "authors": ["David Mitchell"]},
    ]
}


def _task(app, kind="parse_text"):
    locations.add(app, "Attic/Lounge")
    tid = tasks.enqueue(app, kind, {"text": "...", "location": "Lounge"})
    tasks.claim(app, "interactive")
    return tid


def _staged(app) -> int:
    return app.db.scalar("SELECT count(*) FROM ingest_items")


def test_lookups_run_outside_the_write_lock(app, monkeypatch):
    """A4: other writers (tasks next, the GUI, feeds) are not locked out by lookups."""
    tid = _task(app)
    depths = []
    for name in ("search", "search_batch", "lookup_isbn"):
        real = getattr(providers, name)

        def spy(*a, _real=real, **kw):
            depths.append(app.db._depth)
            return _real(*a, **kw)

        monkeypatch.setattr(providers, name, spy)
    res = tasks.submit(app, tid, BOOKS)
    assert depths and set(depths) == {0}
    assert res["applied"]["accepted"] + res["applied"]["staged"] == 3


def test_overlapping_submits_apply_once(app, monkeypatch):
    """A2: a second submit that finishes while the first is looking books up wins; the
    first then refuses instead of staging everything again."""
    tid = _task(app)
    real = tasks.PREPARERS["parse_text"]
    calls = []

    def racing(a, payload, output):
        prepared = real(a, payload, output)
        if not calls:
            calls.append(1)
            tasks.submit(a, tid, output)  # the other submit, done in the meantime
        return prepared

    monkeypatch.setitem(tasks.PREPARERS, "parse_text", racing)
    with pytest.raises(UsageError, match="already done"):
        tasks.submit(app, tid, BOOKS)
    assert _staged(app) == 3
    assert app.db.scalar("SELECT status FROM llm_tasks WHERE id = ?", (tid,)) == "done"


def test_submit_missing_file_is_a_json_usage_error(cli, app, tmp_path):
    """A3: a relative path that does not resolve gives exit 2 and JSON, not a traceback."""
    tid = _task(app)
    code, out = cli("tasks", "submit", tid, "--output", str(tmp_path / "nope.json"))
    assert code == 2 and out["ok"] is False and out["error"]["code"] == "USAGE"
    assert "nope.json" in out["error"]["message"]
    assert app.db.scalar("SELECT status FROM llm_tasks WHERE id = ?", (tid,)) == "claimed"


def test_unexpected_error_still_gives_json(cli, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(staging, "list_items", boom)
    code, out = cli("stage", "list")
    assert code == 1 and out["error"] == {
        "code": "INTERNAL",
        "message": "RuntimeError: disk on fire",
    }


def test_submit_output_is_compact(cli, app, tmp_path):
    """A5: no full items (unless --full), no echoed output, one line per question."""
    tid = _task(app)
    (tmp_path / "out.json").write_text(json.dumps(BOOKS))
    code, out = cli("tasks", "submit", tid, "--output", str(tmp_path / "out.json"))
    assert code in (0, 3)
    assert "output" not in out["task"] and "items" not in out["applied"]
    assert out["applied"]["accepted"] == 1
    assert all(isinstance(q["line"], str) and q["group"] for q in out["applied"]["questions"])

    tid = tasks.enqueue(app, "parse_text", {"text": "...", "location": "Lounge"})
    tasks.claim(app, "interactive")
    code, out = cli("tasks", "submit", tid, "--output", str(tmp_path / "out.json"), "--full")
    assert len(out["applied"]["items"]) == 3


def _cand(title, author, work, provider="openlibrary"):
    return Candidate(
        provider=provider, title=title, authors=[AuthorRef(name=author)], ol_work_key=work
    )


def test_duplicate_open_library_works_are_one_candidate():
    """B: two OL work records for one book used to tie and give MULTIPLE_CANDIDATES."""
    ranked = matching.rank(
        [
            _cand("Piranesi", "Susanna Clarke", "OL1W"),
            _cand("Piranesi", "S. Clarke", "OL2W"),
            _cand("Piranesi: A Novel", "Susanna Clarke", "OL3W"),
            _cand("Piranesi", "Someone Else", "OL4W"),
        ],
        "Piranesi",
        ["Susanna Clarke"],
        None,
    )
    assert [c.ol_work_key for c in ranked] == ["OL1W", "OL4W"]
    assert matching.is_single_match(ranked, 0.85, 0.1)


def _stage_reads(app, reads):
    locations.add(app, "Attic/Lounge")
    return staging.add_batch(app, {"location": "Lounge", "items": reads})


def test_groups_and_confirm(app):
    res = _stage_reads(
        app,
        [
            {"title": "Piranesi", "authors": ["Susanna Clarke"]},  # exact
            {"title": "Cloud Atlas", "authors": ["David Mitchell"]},  # exact
            {"title": "Hobbit"},  # no author read: check
            {"title": "Nothing Like It", "authors": ["Nobody"]},  # no match
        ],
    )
    assert res["accepted"] == 0 and res["staged"] == 4  # title-only reads never auto-accept
    assert res["groups"] == {"exact": 2, "check": 1, "no_match": 1}
    exact = [q["id"] for q in res["questions"] if q["group"] == "exact"]
    other = [q["id"] for q in res["questions"] if q["group"] != "exact"]

    with pytest.raises(UsageError, match="one by one"):
        staging.confirm(app, exact + other[:1])
    assert app.db.scalar("SELECT count(*) FROM copies") == 0  # all or nothing

    out = staging.confirm(app, exact)
    assert out == {"accepted": 2, "left": []}
    row = app.db.one("SELECT status, resolution FROM ingest_items WHERE id = ?", (exact[0],))
    assert row["status"] == "accepted" and json.loads(row["resolution"])["confirm"] == "group"
    with pytest.raises(UsageError):
        staging.confirm(app, exact)  # no longer open


def test_confirm_leaves_a_second_copy_for_a_question(app):
    res = _stage_reads(app, [{"title": "Piranesi", "authors": ["Susanna Clarke"]}] * 2)
    ids = [q["id"] for q in res["questions"]]
    out = staging.confirm(app, ids)
    assert out["accepted"] == 1 and [r["id"] for r in out["left"]] == [ids[1]]
    assert "POSSIBLE_DUPLICATE" in out["left"][0]["flags"] and out["left"][0]["group"] == "check"


def test_cli_list_by_group_and_confirm(cli, app):
    _stage_reads(app, [{"title": "Piranesi", "authors": ["Susanna Clarke"]}, {"title": "Hobbit"}])
    code, out = cli("stage", "list", "--group", "exact")
    assert [i["input"]["title"] for i in out["items"]] == ["Piranesi"]
    code, out = cli("stage", "confirm", out["items"][0]["id"])
    assert code == 0 and out["accepted"] == 1
    code, out = cli("stage", "list", "--group", "nonsense")
    assert code == 2
