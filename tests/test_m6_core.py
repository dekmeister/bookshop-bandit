"""M6: the core read models and guards the GUI relies on, through the CLI where it has one."""

from __future__ import annotations

import pytest

from bookshop_bandit_core import catalogue, locations, staging
from bookshop_bandit_core.errors import ProviderError, UsageError
from bookshop_bandit_core.staging import IngestInput


@pytest.fixture
def stocked(app):
    locations.add(app, "Attic/Study/Case 2")
    locations.add(app, "Attic/Lounge")
    staging.ingest(app, IngestInput(isbn="9781526622426", location="Case 2"))
    staging.ingest(app, IngestInput(isbn="9780261102217", location="Lounge"))
    return app


def test_locations_show(stocked, cli):
    code, out = cli("locations", "show", "Attic")
    assert code == 0 and [c["title"] for c in out["copies"]] == ["Piranesi", "The Hobbit"]
    code, out = cli("locations", "show", "Study")
    assert [c["location"] for c in out["copies"]] == ["Attic/Study/Case 2"]
    assert cli("locations", "show", "--unplaced")[1]["copies"] == []
    assert cli("locations", "show")[0] == 2
    assert cli("photos", "list")[1]["photos"] == []
    assert cli("photos", "show", "nope")[0] == 4


def test_removed_copies_are_not_at_a_location(stocked):
    copy = locations.contents(stocked, "Lounge")["copies"][0]
    catalogue.remove(stocked, copy["id"])
    assert locations.contents(stocked, "Lounge")["copies"] == []


def test_rename_location_guards(stocked):
    for bad in ("", "  ", "a/b", "study"):
        with pytest.raises(UsageError):
            locations.rename(stocked, "Lounge", bad)
    assert locations.rename(stocked, "Lounge", "lounge")["path"] == "Attic/lounge"


def test_edit_guards(stocked, cli):
    works = {w["title"]: w for w in catalogue.search(stocked, "")}
    wid = works["Piranesi"]["work_id"]
    assert cli("edit", wid, "--unlock", "title=")[0] == 2
    edition = works["Piranesi"]["editions"][0]["id"]
    code, out = cli("edit", edition, "--unlock", "isbn13=9780261102217")
    assert code == 2 and "already" in out["error"]["message"]
    assert catalogue.show(stocked, wid)["title"] == "Piranesi"
    assert catalogue.show(stocked, wid)["managed"]  # a refused edit unlocks nothing
    assert cli("edit", wid)[0] == 2  # nothing to change


def test_unlock_alone_and_copies_are_never_managed(stocked, cli):
    work = catalogue.search(stocked, "piranesi")[0]
    edition, copy = work["editions"][0]["id"], work["editions"][0]["copies"][0]["id"]
    assert work["managed"] and work["editions"][0]["managed"]
    code, out = cli("edit", edition, "--unlock")
    assert code == 0 and out["record"]["managed"] is False
    assert catalogue.show(stocked, work["work_id"])["managed"]  # the work is still managed
    event = stocked.db.one("SELECT * FROM events WHERE action = 'edition.edit'")
    assert event is not None and '"unlocked": true' in event["data"]
    assert cli("edit", copy, "notes=signed")[0] == 0


def test_resolve_names_what_it_needs(stocked):
    r = staging.ingest(stocked, IngestInput(isbn="9781526622426"))
    r = staging.resolve(stocked, r["id"])
    assert r["needs_codes"] == ["location", "confirm_duplicate"] and len(r["needs"]) == 2
    assert r["duplicate"]["reason"] == "same_isbn"


def test_failed_isbn_lookup_keeps_candidates(stocked, monkeypatch):
    r = staging.ingest(
        stocked, IngestInput(title="Cloud Atlas", authors=["David Mitchell"], location="Lounge")
    )
    assert r["candidates"]

    def down(app, isbn):
        raise ProviderError("offline")

    monkeypatch.setattr(staging.providers, "lookup_isbn", down)
    after = staging.resolve(stocked, r["id"], isbn="9780340822784")
    assert after["needs_codes"] == ["lookup_failed"]
    assert after["candidates"] == r["candidates"]


def test_manual_record_keeps_the_scanned_isbn(stocked):
    r = staging.ingest(stocked, IngestInput(isbn="9780000000002", location="Lounge"))
    assert r["flags"] == ["NO_MATCH"]
    staging.resolve(stocked, r["id"], manual=True, set_fields={"title": "Local History"})
    assert catalogue.search(stocked, "9780000000002")[0]["title"] == "Local History"


def test_set_can_clear_a_candidate_field_and_rejects_bad_numbers(stocked):
    r = staging.ingest(stocked, IngestInput(isbn="9780340822784"))
    with pytest.raises(UsageError):
        staging.resolve(stocked, r["id"], location="Lounge", set_fields={"year": "soon"})
    staging.resolve(stocked, r["id"], location="Lounge", set_fields={"format": "", "year": ""})
    edition = catalogue.search(stocked, "cloud atlas")[0]["editions"][0]
    assert edition["format"] is None and edition["year"] is None


def test_events_position_moves_with_every_change(stocked):
    before = stocked.events_position()
    locations.add(stocked, "Attic/Cellar")
    assert stocked.events_position() > before
