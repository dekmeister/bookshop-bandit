"""Reconciling photo sightings: reshoots link, moves are asked (or linked by policy), second
copies are flagged, and every link can be undone."""

from __future__ import annotations

import json
import sqlite3

import pytest

from bookshop_bandit_core import catalogue, db, locations, photos, reconcile, schemas, staging
from bookshop_bandit_core.errors import UsageError
from test_m4_areas import HOBBIT, PIRANESI, UPPER, LOWER, copy_of, photo, read, where

CLARKE = ["Susanna Clarke"]


@pytest.fixture
def places(app):
    for path in ("Attic/Study/Top", "Attic/Study/Bottom", "Office"):
        locations.add(app, path)


@pytest.fixture
def held_back(app):
    """Nothing is auto-accepted, so that items stay open to be linked to."""
    app.config.data["ingest"]["auto_accept"] = False


def titles(app, photo_id: str, *books: dict) -> dict:
    regions = [{"index": n, "confidence": 0.95, **b} for n, b in enumerate(books, 1)]
    return staging.add_batch(app, {"photo_id": photo_id, "regions": regions})


def state(app, item_id: str) -> str:
    return app.db.scalar("SELECT status FROM ingest_items WHERE id = ?", (item_id,))


def test_reshoot_of_a_held_copy_links_without_a_question(app, places):
    read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    res = staging.add_batch(
        app,
        {
            "photo_id": photo(app, "2024-02-01T10:00:00", "Attic", UPPER),
            "regions": [{"index": 1, "isbn": PIRANESI}],
        },
    )
    assert (res["accepted"], res["linked"], res["staged"]) == (0, 1, 0)
    (again,) = res["items"]
    assert again["link"]["kind"] == "reshoot" and again["link"]["auto"] is True
    assert again["copy_id"] == copy_of(app)
    assert app.db.scalar("SELECT count(*) FROM copies") == 1
    assert catalogue.show(app, copy_of(app))["last_seen"] == "2024-02-01T10:00:00"
    assert app.db.scalar("SELECT count(*) FROM events WHERE action = 'ingest.linked'") == 1


def test_reshoot_of_an_open_item_follows_it(app, places, held_back):
    (first,) = read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    (again,) = read(app, photo(app, "2024-02-01T10:00:00", "Attic", UPPER), PIRANESI)
    assert first["status"] == "staged" and again["status"] == "linked"
    assert again["link"]["item_id"] == first["id"] and again["group"] is None
    assert [i["id"] for i in staging.list_items(app)] == [first["id"]]  # one question
    accepted = staging.resolve(app, first["id"], pick=1)
    assert staging.view(app, again["id"])["copy_id"] == accepted["copy_id"]
    assert state(app, again["id"]) == "accepted"
    assert len(photos.of_copy(app, accepted["copy_id"])) == 2
    assert app.db.scalar("SELECT count(*) FROM copies") == 1


def test_rejecting_an_item_rejects_its_sightings(app, places, held_back):
    (first,) = read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    (again,) = read(app, photo(app, "2024-02-01T10:00:00", "Attic", UPPER), PIRANESI)
    staging.reject_item(app, first["id"], "not a book")
    assert state(app, again["id"]) == "rejected"
    with pytest.raises(UsageError, match="already rejected"):
        staging.resolve(app, again["id"], pick=1)


def test_a_linked_item_is_settled(app, places, held_back):
    read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    (again,) = read(app, photo(app, "2024-02-01T10:00:00", "Attic", UPPER), PIRANESI)
    with pytest.raises(UsageError, match="already linked"):
        staging.resolve(app, again["id"], pick=1)
    with pytest.raises(UsageError, match="already linked"):
        staging.reject_item(app, again["id"])


def test_a_chain_of_reshoots_links_to_the_first(app, places, held_back):
    shots = [photo(app, f"2024-0{m}-01T10:00:00", "Attic", UPPER) for m in (1, 2, 3)]
    first, second, third = (read(app, s, HOBBIT)[0] for s in shots)
    assert second["link"]["item_id"] == third["link"]["item_id"] == first["id"]


def test_a_book_seen_elsewhere_is_asked_about_as_a_move(app, places, cli):
    read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    res = staging.add_batch(
        app,
        {
            "photo_id": photo(app, "2024-02-01T10:00:00", "Office", UPPER),
            "regions": [{"index": 1, "isbn": PIRANESI}],
        },
    )
    (q,) = res["questions"]
    assert q["group"] == "moved" and "moved from Attic?" in q["line"]
    assert where(app, copy_of(app)) == "Attic"
    code, out = cli("stage", "list", "--group", "moved")
    assert code == 0 and [i["id"] for i in out["items"]] == [q["id"]]
    code, out = cli("stage", "confirm", q["id"])
    assert code == 0 and out["linked"] == 1 and out["accepted"] == 0
    assert where(app, copy_of(app)) == "Office"  # the later photo decides
    assert app.db.scalar("SELECT count(*) FROM copies") == 1


def test_moves_can_be_linked_by_policy_and_recheck_applies_it(app, places):
    read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    (moved,) = read(app, photo(app, "2024-02-01T10:00:00", "Office", UPPER), PIRANESI)
    assert moved["group"] == "moved"
    app.config.data["reconcile"] = {"reshoot": "auto", "moved": "auto"}
    dry = staging.recheck(app, dry_run=True)
    assert dry["linked"] == 1 and state(app, moved["id"]) == "needs_input"
    assert staging.recheck(app)["linked"] == 1
    after = staging.view(app, moved["id"])
    assert after["status"] == "accepted" and after["link"]["policy"] == "auto"
    assert where(app, copy_of(app)) == "Office"
    (later,) = read(app, photo(app, "2024-03-01T10:00:00", "Attic", LOWER), PIRANESI)
    assert later["status"] == "accepted" and later["link"]["kind"] == "moved"


def test_reshoots_can_be_asked_about_too(app, places):
    app.config.data["reconcile"] = {"reshoot": "ask", "moved": "ask"}
    read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    (again,) = read(app, photo(app, "2024-02-01T10:00:00", "Attic", UPPER), PIRANESI)
    assert again["group"] == "reshoot" and "POSSIBLE_DUPLICATE" in again["flags"]
    assert staging.confirm(app, [again["id"]])["linked"] == 1


def test_an_invalid_policy_asks(app):
    app.config.data["reconcile"] = {"reshoot": "sometimes"}
    assert reconcile.policy(app, "reshoot") == "ask"


def test_two_in_one_photo_are_a_second_copy(app, places):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER, LOWER)
    _first, second = read(app, shot, PIRANESI, PIRANESI)
    assert second["duplicate"]["reason"] == "second_copy_same_photo"
    assert second["group"] == "check" and "link" not in second


def test_another_publisher_on_the_spine_is_a_second_copy(app, places):
    book = {"title": "Piranesi", "authors": CLARKE, "publisher_mark": "Bloomsbury"}
    assert titles(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), book)["accepted"] == 1
    res = titles(
        app,
        photo(app, "2024-02-01T10:00:00", "Attic", UPPER),
        {**book, "publisher_mark": "Penguin"},
    )
    (q,) = res["questions"]
    assert res["items"][0]["duplicate"]["reason"] == "second_copy_other_publisher"
    same = titles(
        app,
        photo(app, "2024-03-01T10:00:00", "Attic", UPPER),
        {**book, "publisher_mark": "Bloomsbury Publishing"},
    )
    assert same["linked"] == 1


def test_issue_numbers_tell_journals_apart():
    assert reconcile._numbers_differ(["Granta 161"], ["Granta 191"])
    assert not reconcile._numbers_differ(["Granta 161"], ["Granta: 161"])
    assert not reconcile._numbers_differ(["Granta"], ["Granta 191"])


def test_same_place_includes_the_rooms_around_it(app, places):
    top = locations.resolve(app, "Top")
    attic = locations.resolve(app, "Attic")
    office = locations.resolve(app, "Office")
    assert reconcile.same_place(app, top, attic) and reconcile.same_place(app, attic, top)
    assert not reconcile.same_place(app, top, office)
    assert not reconcile.same_place(app, None, None)


def test_the_same_reading_links_a_book_no_provider_knows(app, places):
    book = {"title": "Nothing Like It", "authors": ["Nobody"]}
    first = titles(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), book)
    again = titles(app, photo(app, "2024-02-01T10:00:00", "Attic", UPPER), book)
    assert first["staged"] == 1 and again["linked"] == 1 and again["staged"] == 0
    assert again["items"][0]["link"]["item_id"] == first["items"][0]["id"]


def test_unlink_a_linked_item(app, places, held_back, cli):
    (first,) = read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    (again,) = read(app, photo(app, "2024-02-01T10:00:00", "Attic", UPPER), PIRANESI)
    code, out = cli("stage", "unlink", again["id"])
    assert code == 3 and schemas.errors("cli/stage-resolve", {"ok": True, **out}) == []
    assert out["item"]["state"] == "needs_input" and "link" not in out["item"]
    assert "POSSIBLE_DUPLICATE" not in out["item"]["flags"]
    staging.recheck(app)
    assert state(app, again["id"]) == "needs_input"  # never linked to that one again
    staging.resolve(app, first["id"], pick=1)
    assert state(app, again["id"]) == "needs_input"
    with pytest.raises(UsageError, match="not linked"):
        staging.unlink(app, first["id"])


def test_unlink_a_sighting_of_a_held_copy(app, places):
    read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    later = photo(app, "2024-02-01T10:00:00", "Attic", UPPER)
    (again,) = read(app, later, PIRANESI)
    cid = copy_of(app)
    res = staging.unlink(app, again["id"])
    assert res["state"] == "needs_input" and res["copy_id"] is None
    assert (
        app.db.scalar("SELECT copy_id FROM photo_regions WHERE photo_id = ? AND idx = 1", (later,))
        is None
    )
    assert catalogue.show(app, cid)["last_seen"] == "2024-01-01T10:00:00"
    assert len(photos.of_copy(app, cid)) == 1
    out = staging.resolve(app, again["id"], confirm_duplicate=True, pick=1)
    assert out["status"] == "accepted" and out["copy_id"] != cid  # a second copy after all


def test_same_copy_takes_a_proposed_link_to_an_open_item(app, places, held_back):
    (first,) = read(app, photo(app, "2024-01-01T10:00:00", "Attic", UPPER), PIRANESI)
    (moved,) = read(app, photo(app, "2024-02-01T10:00:00", "Office", UPPER), PIRANESI)
    assert moved["group"] == "moved" and moved["link"]["target"] == "item"
    res = staging.resolve(app, moved["id"], same_copy=True)
    assert res["status"] == "linked" and res["link"]["item_id"] == first["id"]


def test_migration_keeps_items_that_regions_refer_to(tmp_path):
    path = tmp_path / "c.sqlite"
    d = db.Database(path)
    d.migrate(target=8)
    with d.write() as conn:
        conn.execute(
            "INSERT INTO ingest_items (id, source, status, created) VALUES ('i1', 'cli',"
            " 'needs_input', 'now')"
        )
        conn.execute(
            "INSERT INTO photos (id, sha256, path, source, width, height, created)"
            " VALUES ('p1', 'x', 'p', 'cli', 10, 10, 'now')"
        )
        conn.execute(
            "INSERT INTO photo_regions (id, photo_id, idx, kind, bbox, ingest_item_id)"
            " VALUES ('r1', 'p1', 1, 'spine', '[0,0,1,1]', 'i1')"
        )
    d.migrate()
    assert d.scalar("SELECT ingest_item_id FROM photo_regions") == "i1"
    assert d.all("PRAGMA foreign_key_check") == []
    with d.write() as conn:
        conn.execute("UPDATE ingest_items SET status = 'linked'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE ingest_items SET status = 'bogus'")
    d.close()
