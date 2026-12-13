"""M6: presenters, headless, against a real catalogue and fake views (SC-20)."""

from __future__ import annotations

import pytest
from gui_fakes import FakeView, SyncRunner

from bookshop_bandit_core import catalogue, locations, staging, tags
from bookshop_bandit_core.app import App
from bookshop_bandit_core.staging import IngestInput
from bookshop_bandit_gui import presenters
from bookshop_bandit_gui.presenters.catalogue import Field, Record, keep_typed


class ShellView(FakeView):
    def show_screen(self, name: str) -> None:
        self.screen = name


@pytest.fixture
def gui(app, root):
    """Every presenter wired up over one catalogue, as the window does it."""
    locations.add(app, "Attic/Study/Case 2")
    locations.add(app, "Attic/Lounge")
    worker = App.open(root, source="gui")
    runner = SyncRunner(worker)
    shell = presenters.ShellPresenter(app, ShellView())
    shell.runner = runner
    for name, cls in presenters.SCREENS.items():
        shell.screens[name] = cls(app, FakeView(), runner, shell)
    yield shell
    worker.close()


def ingest(app, **kw):
    return staging.ingest(app, IngestInput(**kw))


def loc(app, text):
    return locations.resolve(app, text)


def open_screen(gui, name):
    gui.activate(name)
    return gui.screens[name], gui.screens[name].view


def titles(view):
    return [r.title for r in view.shown["show_queue"][0]]


# -- review ----------------------------------------------------------------------------------
def test_pick_accepts_and_moves_to_the_next_item(app, gui):
    ingest(app, title="Piranesi", authors=["Susanna Clarke"], location="Lounge")
    ingest(app, title="Cloud Atlas", authors=["David Mitchell"], location="Lounge")
    review, view = open_screen(gui, "review")
    assert titles(view) == ["Piranesi", "Cloud Atlas"]
    assert view.shown["show_item"][0].position == "1 of 2"
    review.on_pick(1)
    assert view.last == ("Added Piranesi to Attic/Lounge", False)
    assert titles(view) == ["Cloud Atlas"] and review.current["input"]["title"] == "Cloud Atlas"
    assert app.db.scalar("SELECT source FROM events WHERE action = 'ingest.accept'") == "gui"
    review.on_pick(1)
    assert view.shown["show_item"] == (None,)
    review.on_pick(1)  # nothing left: every key is harmless
    review.on_reject()
    review.on_edit()
    review.on_skip()


def test_missing_location_then_pick_again(app, gui):
    ingest(app, isbn="9781526622426")
    review, view = open_screen(gui, "review")
    assert view.shown["show_locations"][1] is None
    review.on_pick(1)
    assert view.last == ("Choose a location first.", True) and view.focused
    review.on_location(loc(app, "Lounge"))
    review.on_pick(1)
    assert locations.contents(app, "Lounge")["copies"][0]["title"] == "Piranesi"


def test_chosen_location_survives_polling_but_not_the_next_item(app, gui):
    ingest(app, isbn="9781526622426")
    ingest(app, isbn="9780261102217")
    review, view = open_screen(gui, "review")
    review.on_location(loc(app, "Lounge"))
    locations.add(app, "Attic/Cellar")  # someone else's change
    gui.tick()
    assert view.shown["show_locations"][1] == loc(app, "Lounge")
    review.on_skip()
    assert view.shown["show_locations"][1] is None


def test_duplicate_asks_before_adding_a_second_copy(app, gui):
    ingest(app, isbn="9781526622426", location="Lounge")
    ingest(app, isbn="9781526622426", location="Case 2")
    review, view = open_screen(gui, "review")
    view.yes = False
    review.on_pick(1)
    assert "already held (Attic/Lounge)" in view.questions[0]
    assert app.db.scalar("SELECT count(*) FROM copies") == 1
    view.yes = True
    review.on_pick(1)
    assert app.db.scalar("SELECT count(*) FROM copies") == 2


def test_skip_leaves_the_item_staged_and_wraps(app, gui):
    for t in ("Piranesi", "Cloud Atlas"):
        ingest(app, title=t, location="Lounge")
    review, view = open_screen(gui, "review")
    review.on_skip()
    assert review.current["input"]["title"] == "Cloud Atlas"
    review.on_skip()
    assert review.current["input"]["title"] == "Piranesi"
    assert len(staging.list_items(app)) == 2


def test_reject_needs_confirmation(app, gui):
    ingest(app, unreadable="glare", location="Lounge")
    review, view = open_screen(gui, "review")
    view.yes = False
    review.on_reject()
    assert len(staging.list_items(app)) == 1
    view.yes = True
    review.on_reject()
    assert staging.list_items(app) == [] and staging.list_items(app, "rejected")


def test_edit_a_candidate_sends_only_the_changes(app, gui):
    ingest(app, title="Piranesi", authors=["Susanna Clarke"], location="Lounge")
    review, view = open_screen(gui, "review")
    review.on_edit(1)  # cancelled
    assert len(staging.list_items(app)) == 1
    view.form = {"year": "2022"}
    review.on_edit(1)
    work = catalogue.search(app, "piranesi")[0]
    assert work["editions"][0]["year"] == 2022
    resolution = staging.list_items(app, "accepted")[0]["resolution"]
    assert resolution["pick"] == 1 and resolution["set"] == {"year": "2022"}


def test_edit_without_candidates_enters_the_book_by_hand(app, gui):
    ingest(app, isbn="9780000000002", location="Lounge")
    review, view = open_screen(gui, "review")
    view.form = {"title": "Local History", "authors": "A. Person; B. Person"}
    review.on_edit()
    work = catalogue.search(app, "9780000000002")[0]
    assert work["title"] == "Local History" and work["authors"] == ["A. Person", "B. Person"]


def test_isbn_lookup(app, gui):
    ingest(app, unreadable="glare", location="Lounge")
    review, view = open_screen(gui, "review")
    view.form = {"isbn": "9780000000002"}
    review.on_isbn()
    assert view.last[1] and "No book found" in view.last[0]
    view.form = {"isbn": "978-0-340-82278-4"}
    review.on_isbn()
    assert catalogue.search(app, "cloud atlas")


def test_number_means_the_candidate_that_was_on_screen(app, gui):
    item = ingest(app, title="Hobbit Fellowship", location="Lounge")
    review, view = open_screen(gui, "review")
    with app.write() as db:  # an agent changes the candidates before the key is pressed
        db.update("ingest_items", {"id": item["id"]}, {"candidates": []})
    review.on_pick(1)
    assert view.last[1] and "candidates changed" in view.last[0]
    assert app.db.scalar("SELECT count(*) FROM copies") == 0


def test_item_resolved_elsewhere_reports_and_refreshes(app, gui):
    item = ingest(app, title="Piranesi", location="Lounge")
    review, view = open_screen(gui, "review")
    staging.resolve(app, item["id"])
    review.on_pick(1)
    assert view.last == ("item is already accepted", True)
    assert titles(view) == []


def test_one_command_at_a_time(app, gui):
    ingest(app, title="Piranesi", location="Lounge")
    ingest(app, title="Cloud Atlas", location="Lounge")
    review, view = open_screen(gui, "review")
    gui.runner.hold = True
    review.on_pick(1)
    assert view.busy
    review.on_pick(1)  # a second press while the first is running
    gui.tick()  # polling leaves a busy screen alone
    gui.runner.release()
    assert not view.busy and titles(view) == ["Cloud Atlas"]


def test_lock_held_is_a_message(app, gui, root):
    from bookshop_bandit_core.db import Database

    ingest(app, title="Piranesi", location="Lounge")
    review, view = open_screen(gui, "review")
    holder = Database(root / "catalogue.sqlite")
    with holder.write():
        review.on_pick(1)
    holder.close()
    assert view.last[1] and "another writer" in view.last[0]
    review.on_pick(1)
    assert not view.last[1]


# -- polling -----------------------------------------------------------------------------------
def test_tick_redraws_only_after_a_change(app, gui):
    review, view = open_screen(gui, "review")
    view.shown.clear()
    gui.tick()
    assert view.shown == {}
    ingest(app, title="Piranesi", location="Lounge")
    gui.tick()
    assert titles(view) == ["Piranesi"]


def test_a_hidden_screen_catches_up_when_shown(app, gui):
    open_screen(gui, "review")
    open_screen(gui, "catalogue")
    ingest(app, title="Piranesi", location="Lounge")
    gui.tick()
    review = gui.screens["review"]
    assert titles(review.view) == []
    gui.activate("review")
    assert titles(review.view) == ["Piranesi"]


# -- photos --------------------------------------------------------------------------------------
@pytest.fixture
def photo(app, gui, tmp_path):
    import cv2

    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    res = prep(app, tmp_path / "s.jpg", location="Lounge", use_ocr=False)
    coded = next(r["index"] for r in res["regions"] if r["barcode"])
    others = [r["index"] for r in res["regions"] if r["index"] != coded]
    staging.add_batch(
        app,
        {
            "photo_id": res["photo_id"],
            "regions": [
                {"index": coded, "title": "Piranesi"},
                {"index": others[0], "title": "Cloud Atlas", "authors": ["David Mitchell"]},
                {"index": others[1], "unreadable": "blur"},
            ],
        },
    )
    return {"id": res["photo_id"], "coded": coded, "others": others, "dir": res["dir"]}


def test_photo_regions_show_their_state_and_open_their_record(app, gui, photo):
    screen, view = open_screen(gui, "photo")
    page = view.shown["show_photo"][0]
    state = {r.index: r.state for r in page.regions}
    assert state[photo["coded"]] == "accepted" and state[photo["others"][0]] == "open"
    assert state[photo["others"][2]] == "unread"
    assert "2 to review" in view.shown["show_photos"][0][0].detail

    screen.on_region(photo["others"][2])
    assert "not been read" in view.last[0]
    screen.on_region(photo["others"][0])
    assert gui.view.screen == "review" and gui.current == "review"
    review = gui.screens["review"]
    assert review.current["input"]["title"] == "Cloud Atlas"
    shown = review.view.shown["show_item"][0]
    assert shown.crop.endswith(f"crops/{photo['others'][0]:03d}.jpg")

    review.on_open_photo()
    assert gui.current == "photo" and screen.photo_id == photo["id"]
    screen.on_region(photo["coded"])
    assert gui.current == "catalogue"
    assert gui.screens["catalogue"].record.entity == "copy"
    assert gui.screens["catalogue"].record.heading == "Piranesi"


def test_split_region_keeps_both_books(app, gui, photo):
    index = photo["others"][3]
    staging.add_batch(
        app,
        {
            "photo_id": photo["id"],
            "regions": [
                {
                    "index": index,
                    "split": True,
                    "books": [{"title": "The Hobbit"}, {"title": "The Dispossessed"}],
                }
            ],
        },
    )
    from bookshop_bandit_core import photos

    region = next(r for r in photos.show_photo(app, photo["id"])["regions"] if r["index"] == index)
    assert len(region["items"]) == 2 and region["state"] == "open"


# -- catalogue --------------------------------------------------------------------------------------
@pytest.fixture
def stocked(app, gui):
    for isbn, where in (
        ("9781526622426", "Lounge"),
        ("9780261102217", "Lounge"),
        ("9780340822784", "Case 2"),
    ):
        ingest(app, isbn=isbn, location=where)
    return {w["title"]: w for w in catalogue.search(app, "")}


def test_browse_search_and_select(app, gui, stocked):
    cat, view = open_screen(gui, "catalogue")
    kind, query, nodes, selected = view.shown["show_list"]
    assert [n.text for n in nodes] == ["Cloud Atlas", "Piranesi", "The Hobbit"]
    assert nodes[1].children[0].children[0].text == "Attic/Lounge"
    cat.on_search("clarke ")
    _, query, nodes, _ = view.shown["show_list"]
    assert query == "clarke " and [n.text for n in nodes] == ["Piranesi"]
    cat.on_select(nodes[0].id)
    record = view.shown["show_record"][0]
    assert record.entity == "work" and record.fields[0].value == "Piranesi"


def test_save_sends_only_changed_fields(app, gui, stocked):
    cat, view = open_screen(gui, "catalogue")
    cat.on_select(stocked["Piranesi"]["work_id"])
    values = {f.name: f.value for f in cat.record.fields}
    cat.on_save(values)
    assert view.last[0] == "Nothing to save."
    catalogue.edit(app, stocked["Piranesi"]["work_id"], {"language": "fre"})  # meanwhile, an agent
    cat.on_save({**values, "subtitle": "A Novel"})
    work = catalogue.show(app, stocked["Piranesi"]["work_id"])
    assert work["subtitle"] == "A Novel" and work["language"] == "fre"
    assert view.last == ("Saved: Subtitle", False)
    cat.on_save({**{f.name: f.value for f in cat.record.fields}, "title": ""})
    assert view.last == ("work.title cannot be empty", True)


def test_typed_text_survives_a_redraw():
    def record(id, **fields):
        fs = [Field(k, k, v) for k, v in fields.items()]
        return Record(id, "work", "", fs, "default", [], [], True, True)

    old, new = record("a", title="One", year="1999"), record("a", title="One", year="2001")
    typed = {"title": "One!", "year": "1999"}
    assert keep_typed(old, typed, new) == {"title": "One!", "year": "2001"}
    assert keep_typed(old, typed, record("b", title="X", year="")) == {"title": "X", "year": ""}
    assert keep_typed(None, {}, new) == {"title": "One", "year": "2001"}


def test_unsaved_edits_are_not_dropped_silently(app, gui, stocked):
    cat, view = open_screen(gui, "catalogue")
    first, second = stocked["Piranesi"]["work_id"], stocked["The Hobbit"]["work_id"]
    cat.on_select(first)
    view.unsaved, view.yes = True, False
    cat.on_select(second)
    cat.on_kind("author")
    assert cat.selected == first and cat.kind == "work"
    view.yes = True
    cat.on_select(second)
    assert cat.selected == second


def test_copy_move_visibility_tags_remove(app, gui, stocked):
    tags.group_add(app, "owner", "copy", one=True, values=["alex", "sam"])
    cat, view = open_screen(gui, "catalogue")
    copy_id = stocked["Piranesi"]["editions"][0]["copies"][0]["id"]
    cat.on_open(copy_id)
    record = view.shown["show_record"][0]
    assert record.location == loc(app, "Lounge") and record.tag_choices == [
        "owner:alex",
        "owner:sam",
    ]
    cat.on_move(loc(app, "Case 2"))
    cat.on_visibility("public")
    cat.on_tag("owner:alex")
    record = view.shown["show_record"][0]
    assert record.location == loc(app, "Case 2")
    assert record.visibility == "public" and record.tags == ["owner:alex"]
    cat.on_tag("nonsense")
    assert view.last[1]
    cat.on_untag("owner:alex")
    assert view.shown["show_record"][0].tags == []
    cat.on_remove()
    assert catalogue.show(app, copy_id)["status"] == "removed"


def test_internal_ids_are_never_form_fields(app, gui, stocked):
    cat, _ = open_screen(gui, "catalogue")
    cat.on_select(catalogue.list_entities(app, "publisher")[0]["id"])
    assert "parent_id" not in {f.name for f in cat.record.fields}


def test_merge_authors(app, gui, stocked):
    ingest(app, title="Extra", location="Lounge")
    item = staging.list_items(app)[0]
    staging.resolve(
        app, item["id"], manual=True, set_fields={"title": "Extra", "authors": "S. Clarke"}
    )
    cat, view = open_screen(gui, "catalogue")
    cat.on_kind("author")
    ids = {n.text: n.id for n in view.shown["show_list"][2]}
    cat.on_merge_authors([ids["S. Clarke"]])
    assert view.last[1]
    view.choice = None
    cat.on_merge_authors([ids["S. Clarke"], ids["Susanna Clarke"]])
    assert len(catalogue.list_entities(app, "author")) == 4
    view.choice = 1
    cat.on_merge_authors([ids["S. Clarke"], ids["Susanna Clarke"]])
    names = {a["name"]: a for a in catalogue.list_entities(app, "author")}
    assert "S. Clarke" not in names and names["Susanna Clarke"]["works"] == 2
    assert cat.record.heading == "Susanna Clarke"


def test_record_removed_elsewhere_clears_the_form(app, gui, stocked):
    cat, view = open_screen(gui, "catalogue")
    authors = {a["name"]: a["id"] for a in catalogue.list_entities(app, "author")}
    cat.on_kind("author")
    cat.on_select(authors["David Mitchell"])
    catalogue.merge_entities(app, "author", authors["Susanna Clarke"], authors["David Mitchell"])
    gui.tick()
    assert view.shown["show_record"] == (None,) and cat.selected is None


# -- locations and publish ------------------------------------------------------------------------------
def test_locations_drag_moves_all_or_nothing(app, gui, stocked):
    places, view = open_screen(gui, "locations")
    places.on_select(loc(app, "Lounge"))
    heading, rows = view.shown["show_copies"]
    assert heading == "Attic/Lounge · 2 copies"
    places.on_move([rows[0].id, "no-such-copy"], loc(app, "Case 2"))
    assert view.last[1] and len(locations.contents(app, "Lounge")["copies"]) == 2
    places.on_move([r.id for r in rows], loc(app, "Case 2"))
    assert view.last == ("Moved 2 to Attic/Study/Case 2", False)
    assert view.shown["show_copies"] == ("Attic/Lounge · 0 copies", [])


def test_locations_add_rename_alias(app, gui):
    places, view = open_screen(gui, "locations")
    view.text = "Cellar"
    places.on_add(loc(app, "Attic"))
    cellar = loc(app, "Attic/Cellar")
    view.text = "Loft"
    places.on_rename(cellar)
    view.text = "top"
    places.on_alias(cellar)
    assert loc(app, "top") == cellar and locations.path_of(app, cellar) == "Attic/Loft"
    view.text = None  # cancelled
    places.on_add(None)
    assert len(locations.tree(app)) == 1


def test_no_location_node_survives_polling(app, gui):
    places, view = open_screen(gui, "locations")
    places.on_select(None)
    locations.add(app, "Attic/Cellar")
    gui.tick()
    assert view.shown["show_tree"][1] is None
    assert view.shown["show_copies"][0].startswith("No location")


def test_publish_preview_never_pushes(app, gui, stocked, root, tmp_path):
    (root / "config.toml").write_text(
        (root / "config.toml").read_text()
        + f'\n[publish]\nauto = true\n[[publish.outputs]]\nname = "web"\nformat = "json"\n'
        f'target = "local:{tmp_path / "web"}"\n'
    )
    from bookshop_bandit_core.config import Config

    gui.runner.app.config = Config(root)
    screen, view = open_screen(gui, "publish")
    assert view.shown["show_summary"][0].startswith("3 public works")
    out = view.shown["show_outputs"][0][0]
    assert out.name == "web (json)" and sorted(out.added) == [
        "Cloud Atlas",
        "Piranesi",
        "The Hobbit",
    ]
    assert not (tmp_path / "web").exists()
    catalogue.set_visibility(app, stocked["Piranesi"]["work_id"], "private")
    gui.tick()
    assert "changed since" in view.shown["show_summary"][0]
    screen.on_build()
    assert "Piranesi" not in view.shown["show_outputs"][0][0].added


# -- notifications ---------------------------------------------------------------------------
def test_gui_notifier_reports_are_listed_and_lead_to_review(app, gui):
    from bookshop_bandit_core import reports

    app.config.data["notifiers"] = {"gui": {"plugin": "gui"}}
    ingest(app, title="Piranesi", location="Lounge")
    assert reports.send(app, "gui")["sent"]
    screen, view = open_screen(gui, "notifications")
    (row,), selected = view.shown["show_reports"]
    assert row.id == selected and "1 question" in row.title
    (question,) = view.shown["show_report"][0].questions
    assert question.open and "Piranesi" in question.text
    screen.on_open_question(question.item_id)
    assert gui.view.screen == "review"
    assert gui.screens["review"].current["id"] == question.item_id
    staging.reject_item(app, question.item_id)
    gui.activate("notifications")
    (question,) = view.shown["show_report"][0].questions
    assert not question.open and question.text.endswith("(answered)")


def test_no_reports_yet(gui):
    _, view = open_screen(gui, "notifications")
    assert view.shown["show_reports"] == ([], None) and view.shown["show_report"] == (None,)


# -- several at once ---------------------------------------------------------------------
def queued(app, review):
    return {i["input"].get("title") or i["input"].get("isbn13"): i["id"] for i in review.items}


def test_reject_several_asks_once(app, gui):
    for t in ("Piranesi", "Cloud Atlas", "The Hobbit"):
        ingest(app, title=t, location="Lounge")
    review, view = open_screen(gui, "review")
    ids = queued(app, review)
    review.on_select(ids["Piranesi"], [ids["Piranesi"], ids["The Hobbit"]])
    assert view.shown["show_item"][0].count == 2
    assert view.shown["show_item"][0].heading == "2 books selected"
    review.on_pick(1)  # single-book keys do nothing but say why
    review.on_skip()
    assert "2 books are selected" in view.last[0] and len(staging.list_items(app)) == 3
    view.yes = False
    review.on_reject()
    assert len(staging.list_items(app)) == 3
    view.yes = True
    review.on_reject()
    assert view.last == ("Rejected 2 books", False) and len(view.questions) == 2
    assert [i["input"]["title"] for i in staging.list_items(app)] == ["Cloud Atlas"]


def test_add_several_leaves_those_needing_an_answer(app, gui):
    ingest(app, title="Piranesi", authors=["Susanna Clarke"], location="Lounge")
    ingest(app, title="Cloud Atlas", authors=["David Mitchell"])  # nowhere to go
    ingest(app, unreadable="glare", location="Lounge")  # nothing to pick
    review, view = open_screen(gui, "review")
    ids = [i["id"] for i in review.items]
    review.on_select(ids[0], ids)
    review.on_accept_all()
    assert "Add 3 books" in view.questions[0]
    text, error = view.last
    assert error and text.startswith("Added 1 books; left 2")
    assert "1 without a location" in text and "1 with no candidate" in text
    assert len(staging.list_items(app)) == 2 and len(review.selected) == 2


def test_location_applies_to_every_selected_item(app, gui):
    ingest(app, isbn="9781526622426")
    ingest(app, title="The Hobbit", location="Lounge")  # a title alone waits for a person
    review, view = open_screen(gui, "review")
    ids = [i["id"] for i in review.items]
    review.on_select(ids[0], ids)
    assert len(ids) == 2 and view.shown["show_locations"][1] is None  # they differ
    review.on_location(loc(app, "Case 2"))
    locations.add(app, "Attic/Cellar")  # a poll keeps the choice and the selection
    gui.tick()
    assert view.shown["show_locations"][1] == loc(app, "Case 2") and len(review.selected) == 2
    review.on_accept_all()
    assert len(locations.contents(app, "Case 2")["copies"]) == 2


def test_context_is_the_items_outline_on_its_photo(app, gui, photo):
    from bookshop_bandit_core import photos

    review, view = open_screen(gui, "review")
    context = view.shown["show_item"][0].context
    shown = photos.show_photo(app, photo["id"])
    region = next(r for r in shown["regions"] if r["index"] == photo["others"][0])
    assert context.path == shown["path"]
    assert context.quad == tuple((x, y) for x, y in region["quad"])


def test_change_several_records_at_once(app, gui, stocked):
    cat, view = open_screen(gui, "catalogue")
    copies = [w["editions"][0]["copies"][0]["id"] for w in stocked.values()]
    cat.on_select(copies[0], copies)
    record = view.shown["show_record"][0]
    assert record.heading == "3 copies selected" and not record.fields
    assert record.location is None and record.locations  # they are in different places
    cat.on_move(loc(app, "Case 2"))
    assert view.last == ("Moved 3 to Attic/Study/Case 2", False)
    cat.on_visibility("public")
    assert view.shown["show_record"][0].visibility == "public"
    cat.on_remove()
    assert {catalogue.show(app, c)["status"] for c in copies} == {"removed"}


def test_removing_several_is_all_or_nothing(app, gui, stocked):
    cat, view = open_screen(gui, "catalogue")
    piranesi, hobbit = stocked["Piranesi"], stocked["The Hobbit"]
    copy_id = piranesi["editions"][0]["copies"][0]["id"]
    cat.on_select(copy_id, [copy_id, hobbit["work_id"]])  # the work still has editions
    record = view.shown["show_record"][0]
    assert record.locations is None and not record.taggable and record.removable
    cat.on_remove()
    assert view.last[1] and catalogue.show(app, copy_id)["status"] != "removed"
