"""M1: catalogue services, entities, locations, tags, event log, JSON round trip."""

from __future__ import annotations

import json

import pytest

from bookshop_bandit_core import catalogue as cat
from bookshop_bandit_core import export, locations, tags
from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import NeedsInput, NotFound, UsageError
from bookshop_bandit_core.ids import is_uuid7
from bookshop_bandit_core.providers.base import AuthorRef, Candidate


@pytest.fixture
def stocked(app):
    locations.add(app, "Attic/Study/Case 2")
    locations.add(app, "Attic/Lounge")
    a = cat.add_isbn(app, "9781526622426", "Study/Case 2")
    b = cat.add_isbn(app, "9780261102217", "Attic/Lounge")
    c = cat.add_isbn(app, "9780261102354", "Lounge")
    return app, a, b, c


def test_instance_identity(app):
    inst = app.instance
    assert is_uuid7(inst["id"]) and inst["slug"] == "attic"


def test_add_creates_entities_with_uuid7_and_external_ids(stocked):
    app, a, *_ = stocked
    w = app.db.one("SELECT * FROM works WHERE id = ?", (a["work_id"],))
    e = app.db.one("SELECT * FROM editions WHERE id = ?", (a["edition_id"],))
    assert is_uuid7(w["id"]) and is_uuid7(e["id"]) and is_uuid7(a["copy_id"])
    assert w["ol_work_key"] == "OL20893680W" and e["isbn13"] == "9781526622426"
    assert (
        app.db.scalar("SELECT ol_author_key FROM authors WHERE name = 'Susanna Clarke'")
        == "OL1391085A"
    )
    prov = cat.show(app, a["edition_id"])["provenance"]
    assert prov["year"] == "fixture"


def test_second_edition_attaches_to_same_work(stocked):
    app, a, *_ = stocked
    with pytest.raises(NeedsInput) as exc:  # another edition of a held work is a double-up
        cat.add_isbn(app, "9781526622433", "Study/Case 2")
    assert exc.value.data["reason"] == "same_work"
    other = cat.add_isbn(app, "9781526622433", "Study/Case 2", allow_duplicate=True)
    assert other["work_id"] == a["work_id"] and other["edition_id"] != a["edition_id"]
    assert app.db.scalar("SELECT count(*) FROM works WHERE title = 'Piranesi'") == 1


def test_duplicate_isbn_needs_input(stocked):
    app, *_ = stocked
    with pytest.raises(NeedsInput) as exc:
        cat.add_isbn(app, "9781526622426", "Lounge")
    assert exc.value.data["flags"] == ["POSSIBLE_DUPLICATE"]
    res = cat.add_isbn(app, "9781526622426", "Lounge", allow_duplicate=True)
    assert len(cat.held_copies_of_isbn(app, "9781526622426")) == 2 and res["copy_id"]


def test_author_resolution_by_key_then_normalised_name(stocked):
    app, *_ = stocked
    # Hobbit has OL key and 'J.R.R. Tolkien'; Fellowship has 'J. R. R. Tolkien' with no key
    rows = app.db.all("SELECT * FROM authors WHERE normalised_name = 'j r r tolkien'")
    assert len(rows) == 1 and rows[0]["ol_author_key"] == "OL26320A"


def test_author_near_match_flagged_not_merged(stocked):
    app, *_ = stocked
    aid, flags, near = cat.match_author(app, AuthorRef(name="John R. R. Tolkien"))
    assert aid is None and flags == ["AUTHOR_AMBIGUOUS"] and near
    with app.write():
        res = cat.upsert_candidate(
            app,
            Candidate(
                provider="t", title="Roverandom", authors=[AuthorRef(name="John R. R. Tolkien")]
            ),
        )
    assert res["flags"] == ["AUTHOR_AMBIGUOUS"]
    assert app.db.scalar("SELECT count(*) FROM authors WHERE name LIKE '%Tolkien'") == 2


def test_same_name_different_key_is_ambiguous(stocked):
    app, *_ = stocked
    _aid, flags, _ = cat.match_author(app, AuthorRef(name="Susanna Clarke", ol_author_key="OL999A"))
    assert flags == ["AUTHOR_AMBIGUOUS"]


def test_publishers_normalised(stocked):
    app, *_ = stocked
    assert (
        app.db.scalar("SELECT count(*) FROM publishers WHERE normalised_name = 'harpercollins'")
        == 1
    )


def test_series_created(stocked):
    app, _, _, c = stocked
    w = cat.show(app, c["work_id"])
    assert w["series"] == "The Lord of the Rings" and w["series_index"] == "1"


def test_search(stocked):
    app, *_ = stocked
    assert [r["title"] for r in cat.search(app, "tolkien")] == [
        "The Fellowship of the Ring",
        "The Hobbit",
    ]
    assert cat.search(app, "lord rings")[0]["title"] == "The Fellowship of the Ring"
    assert cat.search(app, "978-1-5266-2242-6")[0]["title"] == "Piranesi"
    assert cat.search(app, "clarke")[0]["number"] == 1
    assert cat.search(app, "nonexistent") == []


def test_edit_move_remove_visibility(stocked):
    app, a, *_ = stocked
    cat.edit(app, a["work_id"], {"title": "Piranesi (novel)"}, unlock=True)
    assert app.db.scalar("SELECT match_key FROM works WHERE id = ?", (a["work_id"],)).startswith(
        "piranesi novel|"
    )
    with pytest.raises(UsageError):
        cat.edit(app, a["work_id"], {"bogus": "1"})
    cat.move(app, a["copy_id"], "Lounge")
    assert cat.show(app, a["copy_id"])["location"] == "Attic/Lounge"
    cat.set_visibility(app, a["work_id"], "private")
    assert app.db.scalar("SELECT visibility FROM works WHERE id = ?", (a["work_id"],)) == "private"
    cat.set_visibility(app, a["work_id"], "default")
    assert app.db.scalar("SELECT visibility FROM works WHERE id = ?", (a["work_id"],)) is None
    cat.remove(app, a["copy_id"])
    assert app.db.scalar("SELECT status FROM copies WHERE id = ?", (a["copy_id"],)) == "removed"
    assert cat.held_copies_of_isbn(app, "9781526622426") == []
    with pytest.raises(NotFound):
        cat.show(app, "01890000-0000-7000-8000-000000000000")


def test_merge_authors(stocked):
    app, *_ = stocked
    with app.write():
        dup, _ = cat.resolve_author(app, AuthorRef(name="Susie Clarke"))
    keep = app.db.scalar("SELECT id FROM authors WHERE name = 'Susanna Clarke'")
    res = cat.merge_entities(app, "author", keep, dup)
    assert "Susie Clarke" in res["aliases"]
    aid, flags, _ = cat.match_author(app, AuthorRef(name="Susie Clarke"))
    assert aid == keep and not flags


def test_locations_aliases_and_ambiguity(app):
    locations.add(app, "Attic/Study/Case 2")
    locations.add(app, "Office/Study/Case 2")
    with pytest.raises(UsageError):
        locations.resolve(app, "Study/Case 2")
    lid = locations.resolve(app, "Attic/Study/Case 2")
    locations.alias(app, "Attic/Study", "den")
    assert locations.resolve(app, "den/case 2") == lid
    with pytest.raises(NotFound):
        locations.resolve(app, "Garage")


def test_profile_alias(root):
    (root / "profile.toml").write_text('[aliases]\nlounge = "Attic/Lounge"\n')
    a = App.open(root)
    locations.add(a, "Attic/Lounge")
    assert locations.path_of(a, locations.resolve(a, "Lounge")) == "Attic/Lounge"
    a.close()


def test_tags(stocked):
    app, a, b, _ = stocked
    tags.group_add(app, "owner", "copy", one=True)
    tags.group_add(app, "genre", "work", visibility="public")
    tags.group_add(app, "signed", "copy", closed=True, values=["yes"])
    tags.tag(app, a["copy_id"], "owner:alex")
    tags.tag(app, a["copy_id"], "owner:sam")
    assert tags.tags_for(app, "copy", a["copy_id"]) == {"owner": ["sam"]}
    res = tags.tag(app, a["copy_id"], "genre:fantasy")  # copy id, work-level group
    assert res["entity"] == "work" and res["id"] == a["work_id"]
    tags.tag(app, a["work_id"], "genre:literary")
    assert tags.tags_for(app, "work", a["work_id"]) == {"genre": ["fantasy", "literary"]}
    with pytest.raises(UsageError):
        tags.tag(app, a["copy_id"], "signed:no")
    with pytest.raises(UsageError):
        tags.tag(app, a["work_id"], "owner:alex")  # copy group on a work
    assert app.db.scalar("SELECT visibility FROM tag_groups WHERE name = 'owner'") == "private"


def test_profile_location_tags(root):
    (root / "profile.toml").write_text('[location_tags]\n"Attic/Study" = ["owner:alex"]\n')
    a = App.open(root)
    tags.group_add(a, "owner", "copy", one=True)
    locations.add(a, "Attic/Study/Case 2")
    locations.add(a, "Attic/Study Annex")
    r1 = cat.add_isbn(a, "9781526622426", "Attic/Study/Case 2")
    r2 = cat.add_isbn(a, "9780261102217", "Attic/Study Annex")
    assert tags.tags_for(a, "copy", r1["copy_id"]) == {"owner": ["alex"]}
    assert tags.tags_for(a, "copy", r2["copy_id"]) == {}
    a.close()


def test_every_change_is_logged(stocked):
    app, a, *_ = stocked
    actions = [r["action"] for r in app.db.all("SELECT action FROM events ORDER BY id")]
    for expected in (
        "instance.init",
        "location.add",
        "work.add",
        "edition.add",
        "author.add",
        "copy.add",
    ):
        assert expected in actions
    cat.move(app, a["copy_id"], "Lounge")
    last = app.db.one("SELECT * FROM events ORDER BY id DESC LIMIT 1")
    assert last["action"] == "copy.move" and last["actor"] == "test" and last["source"] == "cli"
    assert json.loads(last["data"])["to"] == "Attic/Lounge"


def test_json_round_trip_identical(stocked, tmp_path):
    app, a, *_ = stocked
    tags.group_add(app, "owner", "copy")
    tags.tag(app, a["copy_id"], "owner:alex")
    first = export.export_json(app, tmp_path / "one.json")
    export.import_json(tmp_path / "one.json", tmp_path / "rebuilt")
    rebuilt = App.open(tmp_path / "rebuilt")
    second = export.export_json(rebuilt)
    assert first == second
    assert rebuilt.instance == app.instance
    assert export.export_json(app) == first  # deterministic
    with pytest.raises(UsageError):
        export.import_json(tmp_path / "one.json", tmp_path / "rebuilt")
    rebuilt.close()
