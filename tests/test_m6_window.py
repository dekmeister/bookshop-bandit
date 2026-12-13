"""M6: the real window on Qt's offscreen platform: keys, clicks, drops, threads, polling."""

from __future__ import annotations

import os
import time

import pytest

# Override, not setdefault: a Wayland or X11 desktop often exports QT_QPA_PLATFORM already.
# To watch the windows, run with BOOKSHOP_BANDIT_TEST_QPA=wayland (or xcb).
os.environ["QT_QPA_PLATFORM"] = os.environ.get("BOOKSHOP_BANDIT_TEST_QPA", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEventLoop, QMimeData, QPointF, Qt, QTimer
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from bookshop_bandit_core import catalogue, locations, staging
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
    w = MainWindow(App.open(root, source="gui"))
    w.timer.stop()  # tests call tick() themselves
    w.show()
    w.activateWindow()
    wait_for(w.isActiveWindow)  # shortcuts fire only in the active window
    yield w
    w.close()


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
    assert review.queue.count() == 2 and review.heading.text() == "Piranesi"
    review.candidates.setFocus()
    QTest.keyClick(review.candidates, Qt.Key.Key_S)
    assert review.heading.text() == "Cloud Atlas"
    QTest.keyClick(review.candidates, Qt.Key.Key_1)
    wait_for(lambda: review.queue.count() == 1)
    assert "Added Cloud Atlas" in message(window)
    asked = []
    monkeypatch.setattr(type(review), "confirm", lambda self, q: asked.append(q) or True)
    QTest.keyClick(review.candidates, Qt.Key.Key_R)
    wait_for(lambda: review.queue.count() == 0)
    assert asked and review.heading.text() == "Nothing to review"


def test_clicking_the_queue_changes_item(app, window):
    for title in ("Piranesi", "Cloud Atlas"):
        staging.ingest(app, IngestInput(title=title, location="Lounge"))
    window.shell.tick()
    review = view(window, "review")
    review.queue.setCurrentRow(1)
    wait_for(lambda: review.heading.text() == "Cloud Atlas")
    assert review.queue.currentRow() == 1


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


@pytest.fixture
def stocked(app, places):
    for isbn in ("9781526622426", "9780261102217"):
        staging.ingest(app, IngestInput(isbn=isbn, location="Lounge"))
    return {w["title"]: w for w in catalogue.search(app, "")}


def test_edit_form_keeps_typing_through_a_poll_then_saves(app, stocked, window):
    cat = view(window, "catalogue")
    wid = stocked["Piranesi"]["work_id"]
    window.shell.open_record(wid)
    cat.edits["subtitle"].setText("half-typed")
    catalogue.edit(app, wid, {"language": "fre"})
    window.shell.tick()
    assert cat.edits["subtitle"].text() == "half-typed" and cat.edits["language"].text() == "fre"
    assert cat.has_unsaved_edits()
    cat.save.click()
    wait_for(lambda: message(window) == "Saved: Subtitle")
    assert not cat.has_unsaved_edits()
    assert catalogue.show(app, wid)["subtitle"] == "half-typed"


def test_saved_isbn_is_tidied_and_not_left_unsaved(app, stocked, window):
    cat = view(window, "catalogue")
    window.shell.open_record(stocked["Piranesi"]["editions"][0]["id"])
    cat.edits["isbn13"].setText("978-0-340-82278-4")
    cat.save.click()
    wait_for(lambda: message(window).startswith("Saved"))
    assert cat.edits["isbn13"].text() == "9780340822784" and not cat.has_unsaved_edits()


def test_opening_a_record_with_awkward_text_is_not_an_edit(app, stocked, window):
    copy_id = stocked["Piranesi"]["editions"][0]["copies"][0]["id"]
    catalogue.edit(app, copy_id, {"notes": " signed\nby the author "})
    cat = view(window, "catalogue")
    window.shell.open_record(copy_id)
    assert not cat.has_unsaved_edits()
    assert cat.edits["notes"].toPlainText() == "signed\nby the author"


def test_browse_and_select_by_mouse(app, stocked, window):
    cat = view(window, "catalogue")
    QTest.keyClicks(cat.search, "hobbit ")
    wait_for(lambda: cat.list.topLevelItemCount() == 1)
    assert cat.search.text() == "hobbit "
    cat.list.setCurrentItem(cat.list.topLevelItem(0))
    wait_for(lambda: cat.record is not None)
    assert cat.edits["title"].text() == "The Hobbit"


def test_drop_copies_on_a_location(app, stocked, window):
    screen = view(window, "locations")
    target = locations.resolve(app, "Case 2")
    screen.copies.selectAll()
    ids = selected_ids(screen.copies)
    assert len(ids) == 2
    item = next(i for i in walk(screen.tree) if i.data(0, Qt.ItemDataRole.UserRole) == target)
    data: QMimeData = screen.copies.mimeData(screen.copies.selectedItems())
    event = QDropEvent(
        QPointF(screen.tree.visualItemRect(item).center()),
        Qt.DropAction.MoveAction,
        data,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    screen.tree.dropEvent(event)
    wait_for(lambda: "Moved 2" in message(window))
    assert len(locations.contents(app, "Case 2")["copies"]) == 2
    assert screen.copies.topLevelItemCount() == 2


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
