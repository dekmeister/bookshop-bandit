"""M6: the real window on Qt's offscreen platform: keys, clicks, drops, threads, polling."""

from __future__ import annotations

import gc
import os
import time

import pytest

# Override, not setdefault: a Wayland or X11 desktop often exports QT_QPA_PLATFORM already.
# To watch the windows, run with BOOKSHOP_BANDIT_TEST_QPA=wayland (or xcb).
os.environ["QT_QPA_PLATFORM"] = os.environ.get("BOOKSHOP_BANDIT_TEST_QPA", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEventLoop, QMimeData, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QDragMoveEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QTreeWidgetItem

from bookshop_bandit_core import catalogue, locations, photos, staging
from bookshop_bandit_core.app import App
from bookshop_bandit_core.staging import IngestInput
from bookshop_bandit_gui.views.widgets import selected_ids, walk


def spin(ms: int) -> None:
    """A real event loop. QTest.qWait keeps the GIL, which starves the worker thread."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_for(condition, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        spin(10)


@pytest.fixture(scope="module")
def qt():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def places(app):
    locations.add(app, "Attic/Study/Case 2")
    locations.add(app, "Attic/Lounge")


@pytest.fixture
def window(qt, app, places, root, monkeypatch):
    from bookshop_bandit_gui.window import MainWindow

    def unexpected(*args):
        raise AssertionError(f"unexpected dialog: {args}")

    for name in ("confirm", "ask_text", "choose", "edit_form"):  # modal: would hang the test
        monkeypatch.setattr(f"bookshop_bandit_gui.views.widgets.Screen.{name}", unexpected)
    monkeypatch.setattr("bookshop_bandit_gui.views.review.ReviewScreen.compare", unexpected)
    w = MainWindow(App.open(root, source="gui"))
    w.timer.stop()  # tests call tick() themselves
    w.show()
    w.activateWindow()
    wait_for(w.isActiveWindow)  # shortcuts fire only in the active window
    yield w
    w.close()


def row_of(tree) -> int:
    return tree.indexOfTopLevelItem(tree.currentItem())


def view(window, name):
    window.show_screen(name)
    spin(20)
    return window.shell.screens[name].view


def message(window):
    return window.statusBar().currentMessage()


def test_review_by_keyboard(app, window, monkeypatch):
    for title in ("Piranesi", "Cloud Atlas"):
        staging.ingest(app, IngestInput(title=title, location="Lounge"))
    window.shell.tick()
    review = view(window, "review")
    assert review.queue.topLevelItemCount() == 2 and review.heading.text() == "Piranesi"
    review.candidates.setFocus()
    QTest.keyClick(review.candidates, Qt.Key.Key_S)
    assert review.heading.text() == "Cloud Atlas"
    QTest.keyClick(review.candidates, Qt.Key.Key_1)
    wait_for(lambda: review.queue.topLevelItemCount() == 1)
    assert "Added Cloud Atlas" in message(window)
    asked = []
    monkeypatch.setattr(type(review), "confirm", lambda self, q: asked.append(q) or True)
    QTest.keyClick(review.candidates, Qt.Key.Key_R)
    wait_for(lambda: review.queue.topLevelItemCount() == 0)
    assert asked and review.heading.text() == "Nothing to review"


def test_clicking_the_queue_changes_item(app, window):
    for title in ("Piranesi", "Cloud Atlas"):
        staging.ingest(app, IngestInput(title=title, location="Lounge"))
    window.shell.tick()
    review = view(window, "review")
    review.queue.setCurrentItem(review.queue.topLevelItem(1))
    wait_for(lambda: review.heading.text() == "Cloud Atlas")
    assert row_of(review.queue) == 1


def test_typing_a_location_does_not_trigger_the_keys(app, window):
    staging.ingest(app, IngestInput(isbn="9781526622426"))
    window.shell.tick()
    review = view(window, "review")
    edit = review.place.lineEdit()
    edit.setFocus()
    QTest.keyClicks(edit, "case 2 r1")
    assert edit.text() == "case 2 r1"
    edit.clear()
    QTest.keyClicks(edit, "loun")
    popup = review.place.completer().popup()
    assert popup.model().rowCount() == 1
    review.place.completer().activated.emit(popup.model().index(0, 0).data())
    QTest.keyClick(popup, Qt.Key.Key_Down)
    QTest.keyClick(popup, Qt.Key.Key_Return)
    wait_for(lambda: review.presenter.location_id == locations.resolve(app, "Lounge"))


def test_photo_region_click_opens_review(app, window, tmp_path):
    import cv2

    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    res = prep(app, tmp_path / "s.jpg", location="Lounge", use_ocr=False)
    staging.add_batch(
        app,
        {"photo_id": res["photo_id"], "regions": [{"index": 5, "title": "Cloud Atlas"}]},
    )
    photo = view(window, "photo")
    canvas = photo.canvas
    assert len(canvas._shapes) == len(res["regions"])
    shape = next(s for s in canvas._shapes if s.data(0) == 5)
    point = canvas.mapFromScene(shape.polygon().boundingRect().center())
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
    wait_for(lambda: window.shell.current == "review")
    review = window.shell.screens["review"].view
    assert review.heading.text() == "Cloud Atlas" and review.crop._pixmap is not None
    # all three levels: the whole photo with the book marked, its surroundings, the book
    assert review.whole.isVisibleTo(review) and review.whole._pixmap is not None
    assert review.whole.outline.size() == 4 and review.context.outline.size() == 4


@pytest.fixture
def stocked(app, places):
    for isbn in ("9781526622426", "9780261102217"):
        staging.ingest(app, IngestInput(isbn=isbn, location="Lounge"))
    return {w["title"]: w for w in catalogue.search(app, "")}


def test_edit_form_keeps_typing_through_a_poll_then_saves(app, stocked, window):
    cat = view(window, "catalogue")
    wid = stocked["Piranesi"]["work_id"]
    catalogue.edit(app, wid, {}, unlock=True)
    window.shell.open_record(wid)
    cat.box("work").edits["subtitle"].setText("half-typed")
    catalogue.edit(app, wid, {"language": "fre"}, unlock=True)
    window.shell.tick()
    assert (
        cat.box("work").edits["subtitle"].text() == "half-typed"
        and cat.box("work").edits["language"].text() == "fre"
    )
    assert cat.has_unsaved_edits()
    cat.save.click()
    wait_for(lambda: message(window) == "Saved: Subtitle")
    assert not cat.has_unsaved_edits()
    assert catalogue.show(app, wid)["subtitle"] == "half-typed"


def test_saved_isbn_is_tidied_and_not_left_unsaved(app, stocked, window):
    cat = view(window, "catalogue")
    edition = stocked["Piranesi"]["editions"][0]["id"]
    catalogue.edit(app, edition, {}, unlock=True)
    window.shell.open_record(edition)
    cat.box("edition").edits["isbn13"].setText("978-0-340-82278-4")
    cat.save.click()
    wait_for(lambda: message(window).startswith("Saved"))
    assert (
        cat.box("edition").edits["isbn13"].text() == "9780340822784" and not cat.has_unsaved_edits()
    )


def test_opening_a_record_with_awkward_text_is_not_an_edit(app, stocked, window):
    copy_id = stocked["Piranesi"]["editions"][0]["copies"][0]["id"]
    catalogue.edit(app, copy_id, {"notes": " signed\nby the author "})
    cat = view(window, "catalogue")
    window.shell.open_record(copy_id)
    assert not cat.has_unsaved_edits()
    assert cat.box("copy").edits["notes"].toPlainText() == "signed\nby the author"


def test_browse_and_select_by_mouse(app, stocked, window):
    cat = view(window, "catalogue")
    QTest.keyClicks(cat.search, "hobbit ")
    wait_for(lambda: cat.list.topLevelItemCount() == 1)
    assert cat.search.text() == "hobbit "
    cat.list.setCurrentItem(cat.list.topLevelItem(0))
    wait_for(lambda: len(cat.boxes) == 3)
    assert cat.box("work").edits["title"].text() == "The Hobbit"
    assert [b.title() for b in cat.boxes] == ["Work", "Edition", "Copy"]
    assert cat.box("copy").place.currentText() == "Attic/Lounge"


def test_a_managed_book_is_greyed_until_unlocked(app, stocked, window, monkeypatch):
    cat = view(window, "catalogue")
    window.shell.open_record(stocked["Piranesi"]["work_id"])
    assert (
        not cat.box("work").edits["title"].isEnabled()
        and not cat.box("edition").edits["isbn13"].isEnabled()
    )
    assert cat.box("copy").edits["notes"].isEnabled()  # the copy is ours
    assert cat.box("work").note.isVisibleTo(cat) and cat.unlock.isVisibleTo(cat)
    monkeypatch.setattr(type(cat), "confirm", lambda self, q: True)
    cat.unlock.click()
    wait_for(lambda: cat.box("work").edits["title"].isEnabled())
    assert cat.box("edition").edits["isbn13"].isEnabled() and not cat.unlock.isVisibleTo(cat)


def test_drop_copies_on_a_location(app, stocked, window):
    screen = view(window, "locations")
    target = locations.resolve(app, "Case 2")
    screen.copies.selectAll()
    ids = selected_ids(screen.copies)
    assert len(ids) == 2
    item = next(i for i in walk(screen.tree) if i.data(0, Qt.ItemDataRole.UserRole) == target)
    data: QMimeData = screen.copies.mimeData(screen.copies.selectedItems())
    where = screen.tree.visualItemRect(item).center()
    hover = QDragMoveEvent(
        QPointF(where),
        Qt.DropAction.MoveAction,
        data,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    screen.tree.dragMoveEvent(hover)
    assert hover.isAccepted() and screen.tree.target is item  # where they would go is lit
    assert item.background(0).style() != Qt.BrushStyle.NoBrush and item.font(0).bold()
    event = QDropEvent(
        QPointF(where),
        Qt.DropAction.MoveAction,
        data,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    screen.tree.dropEvent(event)
    assert screen.tree.target is None
    wait_for(lambda: "Moved 2" in message(window))
    assert len(locations.contents(app, "Case 2")["copies"]) == 2
    assert screen.copies.topLevelItemCount() == 2


def test_a_drag_shows_a_small_label_not_the_rows(window):
    from bookshop_bandit_gui.views.locations import drag_badge

    screen = view(window, "locations")
    badge = drag_badge("12 copies", screen.font(), screen.palette())
    assert badge.height() < 60 and badge.width() < 400
    long = drag_badge("“" + "A very long title " * 20 + "”", screen.font(), screen.palette())
    assert long.width() < 400  # elided


def test_publish_screen_builds_on_the_worker(stocked, window):
    screen = view(window, "publish")
    wait_for(lambda: screen.outputs.topLevelItemCount() == 1)
    assert "2 public works" in screen.summary.text()


def test_window_closes_cleanly_mid_command(app, window):
    """The write finishes; its callback never reaches a window that is gone."""
    reached = []
    window.runner.submit(
        lambda a: (time.sleep(0.2), locations.add(a, "Office")), reached.append, reached.append
    )
    window.close()
    spin(50)
    assert reached == [] and locations.resolve(app, "Office")


def test_main_without_an_instance(tmp_path, capsys):
    from bookshop_bandit_gui.main import main

    assert main(["--instance", str(tmp_path / "none")]) == 4
    assert "no instance" in capsys.readouterr().err


def click(widget, row: int, modifier=Qt.KeyboardModifier.NoModifier) -> None:
    where = widget.visualItemRect(widget.topLevelItem(row)).center()
    QTest.mouseClick(widget.viewport(), Qt.MouseButton.LeftButton, modifier, where)
    spin(20)


def test_ctrl_shift_and_select_all_in_the_queue(app, window):
    for n in range(5):
        staging.ingest(app, IngestInput(title=f"Unknown {n}", location="Lounge"))
    window.shell.tick()
    review = view(window, "review")
    presenter = window.shell.screens["review"]
    click(review.queue, 1)
    click(review.queue, 3, Qt.KeyboardModifier.ShiftModifier)
    assert len(presenter.selected) == 3 and review.heading.text() == "3 books selected"
    click(review.queue, 2, Qt.KeyboardModifier.ControlModifier)
    assert len(presenter.selected) == 2
    QTest.keyClick(review.queue, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    spin(20)
    assert len(presenter.selected) == 5 and review.buttons["pick"].text().startswith("Add top")
    locations.add(app, "Office")
    window.shell.tick()
    assert len(review.queue.selectedItems()) == 5
    click(review.queue, 0)
    assert len(presenter.selected) == 1 and review.heading.text() == "Unknown 0"


def test_selecting_does_not_move_the_queue(app, window):
    for n in range(60):
        staging.ingest(app, IngestInput(title=f"Unknown {n:02}", location="Lounge"))
    window.shell.tick()
    review = view(window, "review")
    bar = review.queue.verticalScrollBar()
    bar.setValue(20)
    click(review.queue, 22)
    assert bar.value() == 20 and review.heading.text() == "Unknown 22"
    staging.ingest(app, IngestInput(title="Unknown 99", location="Lounge"))
    window.shell.tick()  # a redraw with new rows stays put too
    assert bar.value() == 20 and review.queue.topLevelItemCount() == 61


def test_a_poll_keeps_the_highlighted_candidate(app, window):
    staging.ingest(app, IngestInput(title="Dune", location="Lounge"))
    staging.ingest(app, IngestInput(title="Piranesi", location="Lounge"))
    window.shell.tick()
    review = view(window, "review")
    for text in ("one", "two"):  # stand for further candidates
        review.candidates.addTopLevelItem(QTreeWidgetItem([text]))
    last = review.candidates.topLevelItemCount() - 1
    review.candidates.setCurrentItem(review.candidates.topLevelItem(last))
    chosen = row_of(review.candidates)
    locations.add(app, "Office")
    window.shell.tick()
    assert chosen > 0 and row_of(review.candidates) == chosen


@pytest.mark.parametrize("button", [Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton])
def test_click_on_the_bare_photo_keeps_it(app, window, tmp_path, button):
    import cv2
    from PySide6.QtWidgets import QGraphicsPixmapItem

    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    prep(app, tmp_path / "s.jpg", location="Lounge", use_ocr=False)
    canvas = view(window, "photo").canvas

    def photos_shown():
        return sum(isinstance(i, QGraphicsPixmapItem) for i in canvas.scene().items())

    assert photos_shown() == 1
    point = canvas.mapFromScene(2, 2)  # the photo's corner, clear of every outline
    QTest.mouseClick(canvas.viewport(), button, pos=point)
    gc.collect()
    assert photos_shown() == 1


def test_double_click_on_a_region_zooms_to_fit(app, window, tmp_path):
    import cv2

    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    res = prep(app, tmp_path / "s.jpg", location="Lounge", use_ocr=False)
    staging.add_batch(
        app, {"photo_id": res["photo_id"], "regions": [{"index": 5, "title": "Cloud Atlas"}]}
    )
    photo = view(window, "photo")
    canvas = photo.canvas
    shape = next(s for s in canvas._shapes if s.data(0) == 5)
    point = canvas.mapFromScene(shape.polygon().boundingRect().center())
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseDClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
    spin(QApplication.doubleClickInterval() + 100)
    assert window.shell.current == "photo"


def test_half_typed_tag_and_several_records(app, stocked, window):
    cat = view(window, "catalogue")
    window.shell.open_record(stocked["Piranesi"]["work_id"])
    cat.box("work").tag.setEditText("shelf:fa")
    locations.add(app, "Office")
    window.shell.tick()
    assert cat.box("work").tag.currentText() == "shelf:fa"
    window.shell.screens["catalogue"].on_search("")
    QTest.keyClick(cat.list, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    wait_for(lambda: cat.heading.text() == "2 works selected")
    (box,) = cat.boxes
    assert not cat.save.isVisible() and box.remove.isVisible() and box.place.isVisible()
    assert box.remove.text() == "Remove 2 copies…"


def test_find_save_delete_and_refresh_keys(app, stocked, window, monkeypatch):
    ctrl = Qt.KeyboardModifier.ControlModifier
    screen = view(window, "locations")
    QTest.keyClick(screen.tree, Qt.Key.Key_F, ctrl)
    assert window.shell.current == "catalogue"
    cat = view(window, "catalogue")
    assert cat.search.hasFocus()
    catalogue.edit(app, stocked["Piranesi"]["work_id"], {}, unlock=True)
    window.shell.open_record(stocked["Piranesi"]["work_id"])
    cat.box("work").edits["subtitle"].setText("by keyboard")
    cat.box("work").edits["subtitle"].setFocus()
    QTest.keyClick(cat.box("work").edits["subtitle"], Qt.Key.Key_S, ctrl)
    wait_for(lambda: message(window) == "Saved: Subtitle")
    asked = []
    monkeypatch.setattr(type(cat), "confirm", lambda self, q: asked.append(q) or False)
    QTest.keyClick(cat.box("work").edits["subtitle"], Qt.Key.Key_Delete)  # edits the text only
    assert not asked
    cat.list.setFocus()
    QTest.keyClick(cat.list, Qt.Key.Key_Delete)
    assert len(asked) == 1

    cat.search.clear()
    redrawn = []
    monkeypatch.setattr(window.shell.screens["catalogue"], "refresh", lambda: redrawn.append(1))
    QTest.keyClick(cat.list, Qt.Key.Key_F5)
    assert redrawn == [1]


def test_delete_rejects_in_review(app, window, monkeypatch):
    staging.ingest(app, IngestInput(title="Piranesi", location="Lounge"))
    window.shell.tick()
    review = view(window, "review")
    monkeypatch.setattr(type(review), "confirm", lambda self, q: True)
    review.queue.setFocus()
    QTest.keyClick(review.queue, Qt.Key.Key_Delete)
    wait_for(lambda: review.queue.topLevelItemCount() == 0)


def test_click_a_header_to_sort(app, stocked, window):
    screen = view(window, "locations")
    header = screen.copies.header()

    def titles(tree):
        return [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())]

    def click_header():
        where = QPoint(header.sectionViewportPosition(0) + 10, header.height() // 2)
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=where)

    click_header()
    ascending = titles(screen.copies)
    assert ascending == ["Piranesi", "The Hobbit"]
    click_header()
    assert titles(screen.copies) == ascending[::-1]
    locations.add(app, "Office")
    window.shell.tick()  # a redraw keeps the chosen order
    assert titles(screen.copies) == ascending[::-1]

    cat = view(window, "catalogue")
    cat.list.sortItems(0, Qt.SortOrder.DescendingOrder)
    staging.ingest(app, IngestInput(isbn="9780340822784", location="Lounge"))
    window.shell.tick()
    assert titles(cat.list) == ["The Hobbit", "Piranesi", "Cloud Atlas"]


def test_numbers_sort_by_value():
    from bookshop_bandit_gui.views.widgets import natural_key

    assert sorted(["12 works", "9 works", "1 works"], key=natural_key) == [
        "1 works",
        "9 works",
        "12 works",
    ]
    assert sorted(["b", "A", "Vol 10", "vol 2"], key=natural_key) == ["A", "b", "vol 2", "Vol 10"]


def test_dragging_a_corner_stores_the_new_outline(app, window, tmp_path):
    import cv2

    from bookshop_bandit_core import photos
    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    res = prep(app, tmp_path / "s.jpg", location="Lounge", use_ocr=False)
    staging.add_batch(
        app, {"photo_id": res["photo_id"], "regions": [{"index": 5, "title": "Cloud Atlas"}]}
    )
    window.shell.tick()
    review = view(window, "review")
    pane = review.context

    def region():
        return photos.show_photo(app, res["photo_id"])["regions"][4]

    was = region()
    start = pane.corner_at(0).toPoint()
    end = start + QPoint(-8, -6)
    QTest.mousePress(pane, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(pane, end)
    QTest.mouseRelease(pane, Qt.MouseButton.LeftButton, pos=end)
    wait_for(lambda: message(window) == "Outline saved")
    now = region()
    assert now["quad"][0][0] < was["quad"][0][0] and now["quad"][0][1] < was["quad"][0][1]
    assert now["quad"][1:] == was["quad"][1:] and now["crop"] != was["crop"]


def test_a_photographed_copy_shows_its_photo_at_three_levels(app, window, tmp_path):
    import cv2

    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    res = prep(app, tmp_path / "s.jpg", location="Lounge", use_ocr=False)
    coded = next(r["index"] for r in res["regions"] if r["barcode"])
    staging.add_batch(app, {"photo_id": res["photo_id"], "regions": [{"index": coded}]})
    copy_id = app.db.scalar("SELECT id FROM copies")
    assert copy_id, "the barcode region is added at once"
    cat = view(window, "catalogue")
    window.shell.open_record(copy_id)
    photos = cat.box("copy").photos
    assert photos.isVisibleTo(cat) and not photos.choice.isVisibleTo(cat)  # one photo
    assert photos.whole._pixmap is not None and photos.whole.outline.size() == 4
    assert photos.context._pixmap is not None and not photos.context.editable
    assert photos.crop._pixmap is not None
    assert not cat.box("work").photos.isVisibleTo(cat)


def test_an_area_is_drawn_by_clicking_its_corners(app, window, tmp_path, monkeypatch):
    import cv2

    from bookshop_bandit_core import photos
    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    res = prep(app, tmp_path / "s.jpg", location="Lounge", use_ocr=False)
    window.shell.open_photo(res["photo_id"])
    screen = view(window, "photo")
    monkeypatch.setattr(screen, "choose", lambda question, options: 0)
    canvas = screen.canvas
    screen.draw.click()
    frame = canvas.sceneRect()
    corners = [frame.topLeft(), frame.topRight(), frame.bottomRight()]
    for corner in corners:
        point = canvas.mapFromScene(corner)
        QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QTest.keyClick(canvas, Qt.Key.Key_Return)
    wait_for(lambda: len(canvas._areas) == 1)
    assert not screen.draw.isChecked() and window.shell.current == "photo"
    (area,) = photos.show_photo(app, res["photo_id"])["areas"]
    assert len(area["polygon"]) == 3
    inside = canvas.mapFromScene(frame.width() * 0.9, frame.height() * 0.1)
    assert canvas.area_at(inside) == area["number"]
    assert canvas.area_at(canvas.mapFromScene(5, frame.height() - 5)) is None


def test_comparison_shows_each_book_in_its_surroundings(qt, app, places, tmp_path):
    import cv2

    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf
    from bookshop_bandit_gui.presenters.catalogue import Shot
    from bookshop_bandit_gui.presenters.review import Comparison
    from bookshop_bandit_gui.views.review import comparison_dialog

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    res = prep(app, tmp_path / "s.jpg", location="Lounge", use_ocr=False)
    shown = photos.show_photo(app, res["photo_id"])
    a, b = (
        Shot(f"book {r['index']}", shown["path"], tuple(map(tuple, r["quad"])))
        for r in shown["regions"][:2]
    )
    ask = Comparison(
        "Same?", a, [b, Shot("never photographed", "", ())], [True, False], "Another copy"
    )
    dialog = comparison_dialog(None, ask)
    dialog.show()
    spin(20)
    this, held, unseen = dialog.panes
    assert this._pixmap is not None and this.outline.size() == 4 and not this.editable
    assert held._pixmap is not None and unseen._pixmap is None
    buttons = {x.text(): x for x in dialog.findChildren(QPushButton)}
    assert set(buttons) == {"Same copy, seen again", "Another copy", "Decide later"}
    buttons["Same copy, seen again"].click()
    assert dialog.result() == 2  # the first of the others
    dialog = comparison_dialog(None, ask)
    next(x for x in dialog.findChildren(QPushButton) if x.text() == "Another copy").click()
    assert dialog.result() == 1
