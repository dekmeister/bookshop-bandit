"""M4: ingest service, reason codes, auto-accept rule, duplicates, resolution."""

from __future__ import annotations

import pytest

from bookshop_bandit_core import locations, staging
from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import NeedsInput, ProviderError
from bookshop_bandit_core.providers.base import AuthorRef, Candidate
from bookshop_bandit_core.staging import IngestInput, interpret_answer


@pytest.fixture
def app2(app):
    locations.add(app, "Attic/Study/Case 2")
    locations.add(app, "Attic/Lounge")
    return app


def ingest(app, **kw):
    return staging.ingest(app, IngestInput(**kw))


def test_auto_accept_when_all_four_hold(app2):
    r = ingest(app2, isbn="9781526622426", location="Study/Case 2")
    assert r["status"] == "accepted" and r["flags"] == [] and r["copy_id"]


def test_auto_accept_can_be_disabled(root):
    (root / "config.toml").write_text(
        (root / "config.toml").read_text() + "\n[ingest]\nauto_accept = false\n"
    )
    a = App.open(root)
    locations.add(a, "Attic/Lounge")
    r = staging.ingest(a, IngestInput(isbn="9781526622426", location="Lounge"))
    assert r["status"] == "staged" and r["flags"] == []
    r = staging.resolve(a, r["id"])
    assert r["status"] == "accepted"
    a.close()


def test_no_location_then_resolve(app2):
    r = ingest(app2, isbn="9781526622426")
    assert r["status"] == "staged" and r["flags"] == ["NO_LOCATION"]
    r = staging.resolve(app2, r["id"], location="Lounge")
    assert r["status"] == "accepted" and r["location"] == "Attic/Lounge"


def test_profile_default_location(root):
    (root / "profile.toml").write_text('default_location = "Attic/Lounge"\n')
    a = App.open(root)
    locations.add(a, "Attic/Lounge")
    assert staging.ingest(a, IngestInput(isbn="9781526622426"))["status"] == "accepted"
    a.close()


def test_duplicate_scan_staged_then_confirmed(app2):
    ingest(app2, isbn="9781526622426", location="Lounge")
    r = ingest(app2, isbn="9781526622426", location="Lounge")
    assert r["status"] == "staged" and r["flags"] == ["POSSIBLE_DUPLICATE"]
    assert r["duplicate"]["reason"] == "same_isbn"
    r = staging.resolve(app2, r["id"], answer="yes")
    assert r["status"] == "accepted"
    assert app2.db.scalar("SELECT count(*) FROM copies") == 2


def test_other_edition_of_held_work_is_duplicate(app2):
    ingest(app2, isbn="9781526622426", location="Lounge")
    r = ingest(app2, isbn="9781526622433", location="Lounge")
    assert r["flags"] == ["POSSIBLE_DUPLICATE"] and r["duplicate"]["reason"] == "same_work"


def test_same_isbn_twice_while_first_staged(app2):
    first = ingest(app2, isbn="9781526622426")  # staged: no location
    second = ingest(app2, isbn="9781526622426")
    assert first["flags"] == ["NO_LOCATION"]
    assert set(second["flags"]) == {"NO_LOCATION", "POSSIBLE_DUPLICATE"}


def test_non_isbn_barcode(app2):
    r = ingest(app2, barcode="5012345678900", location="Lounge")
    assert "NO_ISBN" in r["flags"] and r["input"]["raw_code"] == "5012345678900"


def test_unknown_isbn_no_match(app2):
    r = ingest(app2, isbn="9780000000002", location="Lounge")
    assert r["flags"] == ["NO_MATCH"]
    r = staging.resolve(
        app2, r["id"], manual=True, set_fields={"title": "Local History", "authors": "A. Person"}
    )
    assert r["status"] == "accepted"


def test_clear_title_read_auto_accepts(app2):
    r = ingest(
        app2, title="Piranesi", authors=["Susanna Clarke"], location="Lounge", confidence=0.95
    )
    assert r["status"] == "accepted" and r["flags"] == ["NO_ISBN"]
    assert len(r["candidates"]) == 1  # two editions from the provider grouped into one work


@pytest.mark.parametrize(
    "read",
    [
        {"title": "Piranesi", "authors": ["Susanna Clarke"], "confidence": 0.85},  # unsure
        {"title": "Piranesi", "authors": ["Susanna Clarke"]},  # no confidence given
        {"title": "Piranesi", "confidence": 0.99},  # no author read
        {"title": "Piranesi", "authors": ["Someone Else"], "confidence": 0.99},  # not exact
    ],
)
def test_title_read_held_when_unsure(app2, read):
    r = ingest(app2, location="Lounge", **read)
    assert r["status"] == "staged" and r["copy_id"] is None


def test_title_auto_accept_can_be_turned_off(app2):
    app2.config.data["ingest"]["auto_accept_titles"] = False
    r = ingest(
        app2, title="Piranesi", authors=["Susanna Clarke"], location="Lounge", confidence=0.95
    )
    assert r["status"] == "staged" and r["group"] == "exact"


def test_same_book_staged_twice_is_held(app2):
    first = ingest(app2, title="Piranesi", authors=["Susanna Clarke"], location="Lounge")
    second = ingest(
        app2, title="Piranesi", authors=["Susanna Clarke"], location="Lounge", confidence=0.99
    )
    assert first["status"] == "staged" and second["status"] == "staged"
    assert "POSSIBLE_DUPLICATE" in second["flags"]
    assert second["duplicate"]["reason"] == "staged_same_work"
    assert second["duplicate"]["item_id"] == first["id"]


def test_title_path_ambiguous(app2):
    r = ingest(app2, title="Hobbit Fellowship", location="Lounge")
    assert {"MULTIPLE_CANDIDATES", "LOW_CONFIDENCE"} & set(r["flags"])
    titles = [c["title"] for c in r["candidates"]]
    r = staging.resolve(app2, r["id"], answer=str(titles.index("The Hobbit") + 1))
    assert r["status"] == "accepted"


def test_low_reader_confidence_and_unreadable(app2):
    r = ingest(
        app2, title="Piranesi", authors=["Susanna Clarke"], location="Lounge", confidence=0.3
    )
    assert "LOW_CONFIDENCE" in r["flags"]
    r = ingest(app2, unreadable="glare", location="Lounge")
    assert r["flags"] == ["UNREADABLE_REGION"]
    r = staging.reject_item(app2, r["id"], "glare")
    assert r["status"] == "rejected"


def test_author_ambiguous_flag(app2):
    with app2.write():
        from bookshop_bandit_core import catalogue as cat

        cat.upsert_candidate(
            app2,
            Candidate(
                provider="t", title="Roverandom", authors=[AuthorRef(name="John R. R. Tolkien")]
            ),
        )
    r = ingest(app2, isbn="9780261102354", location="Lounge")  # 'J. R. R. Tolkien', no key
    assert r["flags"] == ["AUTHOR_AMBIGUOUS"] and r["near_authors"]


def test_partial_spine(app2):
    r = ingest(app2, title="Cloud Atlas", partial=True, location="Lounge")
    assert "PARTIAL_SPINE" in r["flags"]


def _flags(out):
    return {i["input"]["title"]: set(i["flags"]) for i in out["items"]}


def test_split_and_missed_books_read_confidently_are_not_partial(app2):
    out = staging.add_batch(
        app2,
        {
            "location": "Lounge",
            "regions": [
                {
                    "index": 1,
                    "split": True,
                    "books": [
                        {"title": "Cloud Atlas", "confidence": 0.95},
                        {"title": "The Dispossessed", "confidence": 0.7},
                        {"title": "The Hobbit"},  # no confidence given
                    ],
                }
            ],
            "missed": [
                {"title": "Piranesi", "confidence": 0.97, "after": 1},
                {"title": "Jonathan Strange & Mr Norrell", "confidence": 0.5, "after": 1},
            ],
        },
    )
    flags = _flags(out)
    assert "PARTIAL_SPINE" not in flags["Cloud Atlas"]
    assert "PARTIAL_SPINE" not in flags["Piranesi"]
    assert "PARTIAL_SPINE" in flags["The Dispossessed"]
    assert "PARTIAL_SPINE" in flags["The Hobbit"]
    assert "PARTIAL_SPINE" in flags["Jonathan Strange & Mr Norrell"]


def test_partial_confidence_is_configurable(root):
    (root / "config.toml").write_text(
        (root / "config.toml").read_text() + "\n[match]\npartial_confidence = 0.6\n"
    )
    a = App.open(root)
    locations.add(a, "Attic/Lounge")
    out = staging.add_batch(
        a,
        {
            "location": "Lounge",
            "missed": [{"title": "The Dispossessed", "confidence": 0.7}],
        },
    )
    assert "PARTIAL_SPINE" not in _flags(out)["The Dispossessed"]
    a.close()


def test_split_region_barcode_never_auto_accepts_a_book(app2):
    """The region's barcode is copied to every book in a split and belongs to one
    of them at most: however confident the readings, none may be auto-accepted."""
    out = staging.add_batch(
        app2,
        {
            "location": "Lounge",
            "regions": [
                {
                    "index": 1,
                    "split": True,
                    "barcode": "9781526622426",
                    "books": [
                        {"title": "Cloud Atlas", "confidence": 0.99},
                        {"title": "Piranesi", "confidence": 0.99},
                    ],
                }
            ],
        },
    )
    assert out["accepted"] == 0
    assert all("PARTIAL_SPINE" in f for f in _flags(out).values())


def test_network_down_stays_pending_then_retries(app2, monkeypatch):
    real = staging.providers.lookup_isbn

    def down(app, isbn):
        raise ProviderError("offline")

    monkeypatch.setattr(staging.providers, "lookup_isbn", down)
    r = ingest(app2, isbn="9781526622426", location="Lounge")
    assert r["state"] == "pending" and r["status"] == "staged"
    monkeypatch.setattr(staging.providers, "lookup_isbn", real)
    out = staging.retry_pending(app2)
    assert out[0]["status"] == "accepted"


@pytest.mark.parametrize(
    "answer,expected",
    [
        ("skip", {"reject": True}),
        ("2", {"pick": 2}),
        ("9780261102217", {"isbn": "9780261102217"}),
        ("hardback please", {"pick": 1}),
        ("2021", {"pick": 2}),
        ("the blue one", {}),
    ],
)
def test_interpret_answer(answer, expected):
    cands = [
        Candidate(provider="t", title="Piranesi", year=2020, format="Hardcover"),
        Candidate(provider="t", title="Piranesi", year=2021, format="Paperback"),
    ]
    got = interpret_answer(answer, cands)
    assert {
        k: v for k, v in got.items() if v is not None and k in expected
    } == expected or got == expected


def test_unclear_answer_needs_input(app2):
    r = ingest(app2, title="Hobbit Fellowship", location="Lounge")
    with pytest.raises(NeedsInput):
        staging.resolve(app2, r["id"], answer="the one with the dragon")


def test_staging_is_logged(app2):
    r = ingest(app2, isbn="9781526622426", location="Lounge")
    actions = [
        x["action"]
        for x in app2.db.all("SELECT action FROM events WHERE entity_id = ?", (r["id"],))
    ]
    assert actions == ["ingest.stage", "ingest.accept"]


def test_batch_with_items(app2):
    res = staging.add_batch(
        app2,
        {
            "location": "Lounge",
            "items": [
                {"isbn": "9780261102217"},
                {"title": "Cloud Atlas", "authors": ["David Mitchell"]},
            ],
        },
    )
    assert res["accepted"] == 1 and res["staged"] == 1
    assert [q["number"] for q in res["questions"]] == [2]
