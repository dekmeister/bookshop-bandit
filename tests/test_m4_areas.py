"""Location areas on photos (issue 6): books inside a polygon are there, latest photo wins."""

from __future__ import annotations

import json

import pytest

from bookshop_bandit_core import areas, catalogue, locations, photos, staging
from bookshop_bandit_core.errors import NotFound, UsageError
from bookshop_bandit_core.export import dumps, export_data, import_json
from bookshop_bandit_core.ids import uuid7

PIRANESI, HOBBIT = "9781526622426", "9780261102217"

# two shelves of a 1000x1000 photo, and where the books sit on them
TOP = [[0, 0], [1000, 0], [1000, 500], [0, 500]]
BOTTOM = [[0, 500], [1000, 500], [1000, 1000], [0, 1000]]
UPPER, LOWER = [100, 100, 50, 300], [100, 600, 50, 300]


@pytest.fixture
def places(app):
    for path in ("Attic/Study/Top", "Attic/Study/Bottom", "Office"):
        locations.add(app, path)


def photo(app, taken: str, location: str | None, *boxes) -> str:
    """A photo with a region for each box, numbered from 1."""
    pid = uuid7()
    with app.write() as db:
        db.insert(
            "photos",
            {
                "id": pid,
                "sha256": pid,
                "path": f"data/photos/{pid}.jpg",
                "taken_at": taken,
                "source": "cli",
                "width": 1000,
                "height": 1000,
                "location_id": location and locations.resolve(app, location),
                "created": "2020-01-01T00:00:00Z",
            },
        )
        for n, box in enumerate(boxes, 1):
            db.insert(
                "photo_regions",
                {"id": uuid7(), "photo_id": pid, "idx": n, "kind": "spine", "bbox": box},
            )
    return pid


def read(app, photo_id: str, *isbns: str) -> list[dict]:
    """Stage what was read from the photo's regions, in order."""
    regions = [{"index": n, "isbn": i} for n, i in enumerate(isbns, 1)]
    return staging.add_batch(app, {"photo_id": photo_id, "regions": regions})["items"]


def where(app, copy_id: str) -> str | None:
    return catalogue.show(app, copy_id)["location"]


def copy_of(app, isbn: str = PIRANESI) -> str:
    (held,) = catalogue.held_copies_of_isbn(app, isbn)
    return held["id"]


def test_books_read_inside_an_area_are_accepted_there(app, places):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER, LOWER)
    staging.add_area(app, shot, "Top", TOP)
    first, second = read(app, shot, PIRANESI, HOBBIT)
    assert first["location"] == "Attic/Study/Top" and second["location"] == "Attic"
    assert where(app, first["copy_id"]) == "Attic/Study/Top"
    assert where(app, second["copy_id"]) == "Attic"


def test_an_area_moves_books_already_catalogued_and_removing_it_undoes_that(app, places):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER, LOWER)
    read(app, shot, PIRANESI, HOBBIT)
    res = staging.add_area(app, shot, "Bottom", BOTTOM)
    assert res["moved"] == 1 and res["area"]["number"] == 1
    assert where(app, copy_of(app, HOBBIT)) == "Attic/Study/Bottom"
    assert where(app, copy_of(app)) == "Attic"
    assert photos.show_photo(app, shot)["areas"][0]["location"] == "Attic/Study/Bottom"
    assert staging.remove_area(app, shot, 1)["moved"] == 1
    assert where(app, copy_of(app, HOBBIT)) == "Attic"


def test_the_smaller_of_two_areas_wins(app, places):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    staging.add_area(app, shot, "Top", TOP)
    staging.add_area(app, shot, "Study", [[0, 0], [1000, 0], [1000, 1000], [0, 1000]])
    (item,) = read(app, shot, PIRANESI)
    assert where(app, item["copy_id"]) == "Attic/Study/Top"


def test_a_person_moving_a_book_after_the_photo_outranks_it(app, places):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    read(app, shot, PIRANESI)
    catalogue.move(app, copy_of(app), "Office")
    assert staging.add_area(app, shot, "Top", TOP)["moved"] == 0
    assert where(app, copy_of(app)) == "Office"


def test_a_location_typed_while_resolving_outranks_the_area(app, places):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    staging.add_area(app, shot, "Top", TOP)
    with app.write():  # held for a person, so that there is something to resolve
        app.config.data.setdefault("ingest", {})["auto_accept"] = False
        (item,) = read(app, shot, PIRANESI)
    assert item["location"] == "Attic/Study/Top"
    res = staging.resolve(app, item["id"], pick=1, location="Office")
    assert where(app, res["copy_id"]) == "Office"
    staging.add_area(app, shot, "Bottom", TOP)
    assert where(app, res["copy_id"]) == "Office"


def test_the_location_a_form_sends_back_is_not_typed(app, places):
    app.config.data.setdefault("ingest", {})["auto_accept"] = False
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    staging.add_area(app, shot, "Top", TOP)
    (item,) = read(app, shot, PIRANESI)
    res = staging.resolve(app, item["id"], pick=1, location="Attic/Study/Top")
    staging.remove_area(app, shot, 1)
    assert where(app, res["copy_id"]) == "Attic"


@pytest.mark.parametrize("newest_first", [False, True])
def test_the_latest_photo_wins_whatever_order_they_are_read_in(app, places, newest_first):
    old = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    new = photo(app, "2024-02-01T10:00:00", "Attic", LOWER)
    staging.add_area(app, old, "Top", TOP)
    staging.add_area(app, new, "Bottom", BOTTOM)
    first, second = (new, old) if newest_first else (old, new)
    read(app, first, PIRANESI)
    (again,) = read(app, second, PIRANESI)
    assert "POSSIBLE_DUPLICATE" in again["flags"]
    res = staging.resolve(app, again["id"], same_copy=True)
    assert res["status"] == "accepted" and res["copy_id"] == copy_of(app)  # still one copy
    assert where(app, copy_of(app)) == "Attic/Study/Bottom"
    assert len(photos.of_copy(app, copy_of(app))) == 2


def test_a_later_photo_of_the_whole_room_keeps_the_shelf(app, places):
    old = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    staging.add_area(app, old, "Top", TOP)
    read(app, old, PIRANESI)
    new = photo(app, "2024-02-01T10:00:00", "Attic", UPPER)
    (again,) = read(app, new, PIRANESI)  # the same place: a reshoot, linked without a question
    assert again["status"] == "accepted" and again["link"]["kind"] == "reshoot"
    assert where(app, copy_of(app)) == "Attic/Study/Top"
    assert catalogue.show(app, copy_of(app))["last_seen"] == "2024-02-01T10:00:00"


def test_seen_again_elsewhere_after_a_move_by_hand(app, places):
    old = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    read(app, old, PIRANESI)
    catalogue.move(app, copy_of(app), "Top")
    new = photo(app, "2999-01-01T10:00:00", "Office", UPPER)
    (again,) = read(app, new, PIRANESI)
    staging.resolve(app, again["id"], same_copy=True)
    assert where(app, copy_of(app)) == "Office"


def test_same_copy_guards(app, places, cli):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER, LOWER)
    first, second = read(app, shot, PIRANESI, PIRANESI)  # two copies side by side
    with pytest.raises(UsageError, match="already in this photo"):
        staging.resolve(app, second["id"], same_copy=True)
    with pytest.raises(UsageError, match="goes only with"):
        staging.resolve(app, second["id"], same_copy=True, location="Office")
    with pytest.raises(UsageError, match="outlined on a photo"):
        loose = staging.ingest(app, staging.IngestInput(isbn=PIRANESI, location="Office"))
        staging.resolve(app, loose["id"], same_copy=True)
    staging.resolve(app, second["id"], confirm_duplicate=True, pick=1)
    later = photo(app, "2024-02-01T10:00:00", "Attic", UPPER)
    (again,) = read(app, later, PIRANESI)
    code, out = cli("stage", "resolve", again["id"], "--same-copy")
    assert code == 2 and "several copies" in out["error"]["message"]
    code, out = cli("stage", "resolve", again["id"], "--copy", first["copy_id"])
    assert code == 0 and out["item"]["copy_id"] == first["copy_id"]


def test_an_area_gives_a_location_to_items_that_had_none(app, places):
    shot = photo(app, "2024-01-01T10:00:00", None, UPPER)
    (item,) = read(app, shot, PIRANESI)
    assert item["flags"] == ["NO_LOCATION"]
    staging.add_area(app, shot, "Top", TOP)
    assert staging.view(app, item["id"])["flags"] == []
    staging.remove_area(app, shot, 1)
    assert staging.view(app, item["id"])["flags"] == ["NO_LOCATION"]


def test_area_guards(app, places):
    shot = photo(app, "2024-01-01T10:00:00", "Attic")
    with pytest.raises(UsageError, match="three"):
        staging.add_area(app, shot, "Top", [[0, 0], [1, 1]])
    with pytest.raises(UsageError, match="inside"):
        staging.add_area(app, shot, "Top", [[0, 0], [2000, 0], [0, 10]])
    with pytest.raises(UsageError, match="no area"):
        staging.add_area(app, shot, "Top", [[0, 0], [5, 5], [10, 10]])
    with pytest.raises(NotFound):
        staging.add_area(app, shot, "Cellar", TOP)
    with pytest.raises(NotFound):
        staging.remove_area(app, shot, 1)
    assert areas.of_photo(app, shot) == []


def test_cli_areas_and_export_round_trip(app, places, cli, tmp_path):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    read(app, shot, PIRANESI)
    code, out = cli(
        "photos", "area", "add", shot, "-l", "Top", "--polygon", "0,0 1000,0 1000,500 0,500"
    )
    assert code == 0 and out["moved"] == 1 and out["area"]["location"] == "Attic/Study/Top"
    code, out = cli("photos", "show", shot)
    assert [a["number"] for a in out["photo"]["areas"]] == [1]
    code, out = cli("photos", "area", "add", shot, "-l", "Top", "--polygon", "0,0 nonsense")
    assert code == 2

    text = dumps(export_data(app.db))
    (tmp_path / "x.json").write_text(text)
    import_json(tmp_path / "x.json", tmp_path / "copy")
    from bookshop_bandit_core.app import App

    other = App.open(tmp_path / "copy")
    assert dumps(export_data(other.db)) == text
    other.close()
    assert json.loads(text)["tables"]["photo_areas"]

    code, out = cli("photos", "area", "remove", shot, "1")
    assert code == 0 and out["moved"] == 1


def test_correcting_an_outline_across_an_area_edge_moves_the_book(app, places):
    shot = photo(app, "2024-01-01T10:00:00", "Attic", UPPER)
    staging.add_area(app, shot, "Bottom", BOTTOM)
    (item,) = read(app, shot, PIRANESI)
    assert where(app, item["copy_id"]) == "Attic"
    photos.set_outline(app, shot, 1, [[100, 600], [150, 600], [150, 900], [100, 900]])
    assert where(app, item["copy_id"]) == "Attic/Study/Bottom"
