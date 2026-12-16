"""M4: the privacy screen. Personal items are blacked out of a new photo, for good, before
anything else is made from it (vision/redact.py)."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from bookshop_bandit_core import photos, schemas, tasks
from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import ValidationError
from bookshop_bandit_core.vision import redact
from bookshop_bandit_core.vision.pipeline import prep
from bookshop_bandit_core.vision.synthetic import make_shelf

ITEM = {"quad": [[100, 80], [260, 80], [260, 240], [100, 240]], "kind": "photo"}


def screen_on(root: Path) -> None:
    cfg = root / "config.toml"
    cfg.write_text(cfg.read_text().replace('mode = "off"', 'mode = "llm"'))


@pytest.fixture
def sapp(root):
    screen_on(root)
    a = App.open(root, actor="test")
    yield a
    a.close()


@pytest.fixture
def shelf(tmp_path):
    img, _ = make_shelf(seed=1)
    p = tmp_path / "shelf.jpg"
    cv2.imwrite(str(p), img)
    return p


def stored(app):
    return cv2.imread(str(app.root / app.db.one("SELECT path FROM photos")["path"]))


def find(app, tid, items):
    tasks.claim(app, "test", kind=redact.KIND)
    return tasks.submit(app, tid, {"items": items})["applied"]


def submit(app, tid, items):
    """The whole screen: find ``items`` roughly, then confirm them on the close-ups."""
    applied = find(app, tid, items)
    if not items:
        return applied
    answer = [{"n": n, "quad": i["quad"]} for n, i in enumerate(items, 1)]
    return tasks.submit(app, applied["refine_task"], {"items": answer})["applied"]


def test_new_photo_waits_for_its_screen(sapp, shelf):
    res = prep(sapp, shelf, use_ocr=False)
    assert res["pipeline"] == "redact" and res["regions"] == []
    assert not Path(res["dir"]).exists()  # nothing cut from the photo yet
    task = tasks.get(sapp, res["redact_task"])
    assert task["kind"] == "redact_photo"
    inp = task["input"]
    assert Path(inp["image"]).exists() and inp["image"] == res["preview"]
    h, w = cv2.imread(inp["image"]).shape[:2]
    assert max(h, w) <= redact.PREVIEW
    assert inp["then"]["pipeline"] == "classical" and "Privacy screen" in inp["instructions"]
    again = prep(sapp, shelf, use_ocr=False)  # the same task while it waits
    assert again["redact_task"] == res["redact_task"]
    assert photos.show_photo(sapp, res["photo_id"])["redaction"]["status"] == "pending"


def test_screen_blacks_out_items_for_good_and_carries_on(sapp, shelf):
    res = prep(sapp, shelf, use_ocr=False)
    before = stored(sapp).astype(int)
    applied = submit(sapp, res["redact_task"], [ITEM])
    assert applied["redacted"] == 1 and applied["kinds"] == {"photo": 1}
    after = stored(sapp).astype(int)
    m = redact._margin(sapp, after.shape[1], after.shape[0])
    assert after[80:241, 100:261].max() <= 8  # black (JPEG leaves a trace at most)
    assert after[80 - m : 241 + m, 100 - m : 261 + m].mean() < 5  # the margin too
    # the surroundings are untouched (apart from JPEG noise next to the box)
    outside = np.ones(after.shape[:2], bool)
    outside[80 - m - 16 : 241 + m + 16, 100 - m - 16 : 261 + m + 16] = False
    assert np.abs(after - before)[outside].mean() < 2
    assert not Path(res["preview"]).exists()  # the unscreened preview is gone
    # the prep carried on from the screened photo
    assert applied["prep"]["counts"]
    shown = photos.show_photo(sapp, res["photo_id"])
    assert shown["regions"] and Path(shown["overview"]).exists()
    assert shown["redaction"] == {"status": "done", "items": 1, "kinds": {"photo": 1}}
    again = prep(sapp, shelf, use_ocr=False)
    assert again.get("reused") and "redact_task" not in again
    ev = sapp.db.one("SELECT * FROM events WHERE action = 'photo.redact'")
    assert json.loads(ev["data"])["items"] == 1


def test_found_items_get_close_ups_before_anything_is_painted(sapp, shelf):
    res = prep(sapp, shelf, use_ocr=False)
    raw = (sapp.root / sapp.db.one("SELECT path FROM photos")["path"]).read_bytes()
    rough = {"quad": [[90, 70], [270, 70], [270, 250], [90, 250]], "kind": "photo"}
    second = {"quad": [[400, 300], [480, 300], [480, 380], [400, 380]], "kind": "card"}
    applied = find(sapp, res["redact_task"], [rough, second])
    assert applied["found"] == 2
    task = tasks.get(sapp, applied["refine_task"])
    assert task["kind"] == "redact_refine" and "close-ups" in task["input"]["instructions"]
    shots = task["input"]["closeups"]
    assert [c["n"] for c in shots] == [1, 2] and all(Path(c["image"]).exists() for c in shots)
    b = shots[0]["bounds"]  # the item and some of what is around it
    assert b["x0"] < 90 and b["y0"] < 70 and b["x1"] > 270 and b["y1"] > 250
    # nothing painted, nothing cut, until the close-ups are answered
    assert (sapp.root / sapp.db.one("SELECT path FROM photos")["path"]).read_bytes() == raw
    assert not Path(res["dir"]).exists()
    assert photos.show_photo(sapp, res["photo_id"])["redaction"]["status"] == "pending"
    # every close-up answered once
    for bad in ([{"n": 1, "quad": ITEM["quad"]}], [{"n": 1}, {"n": 2, "drop": True}]):
        with pytest.raises(ValidationError):
            tasks.submit(sapp, applied["refine_task"], {"items": bad})
    # the close-up tightens the first and drops the second (part of a book after all)
    out = tasks.submit(
        sapp,
        applied["refine_task"],
        {"items": [{"n": 1, "quad": ITEM["quad"]}, {"n": 2, "drop": True}]},
    )["applied"]
    assert out["redacted"] == 1 and out["dropped"] == 1 and out["kinds"] == {"photo": 1}
    img = stored(sapp)
    assert img[80:241, 100:261].max() <= 8
    assert img[330:351, 430:451].mean() > 20  # the dropped item is untouched
    assert not any(Path(c["image"]).exists() for c in shots)  # close-ups deleted


def test_nothing_personal_changes_nothing(sapp, shelf):
    res = prep(sapp, shelf, use_ocr=False)
    raw = (sapp.root / sapp.db.one("SELECT path FROM photos")["path"]).read_bytes()
    submit(sapp, res["redact_task"], [])
    assert (sapp.root / sapp.db.one("SELECT path FROM photos")["path"]).read_bytes() == raw
    assert photos.show_photo(sapp, res["photo_id"])["redaction"]["status"] == "done"


def test_tiles_are_cut_from_the_screened_photo(sapp, shelf):
    res = prep(sapp, shelf, pipeline="tiles")
    assert res["pipeline"] == "redact"
    assert not sapp.db.scalar("SELECT count(*) FROM llm_tasks WHERE kind = 'read_tile'")
    applied = submit(sapp, res["redact_task"], [ITEM])
    ids = applied["prep"]["task_ids"]
    assert ids and applied["prep"]["pipeline"] == "tiles"
    tile = cv2.imread(tasks.get(sapp, ids[0])["input"]["image"]).astype(int)
    # the tile is the photo inside a ruler: the item's place in it is black
    pad = sapp.config.get("vision.tiles.ruler")
    assert tile[pad + 90 : pad + 230, pad + 110 : pad + 250].max() <= 8
    again = prep(sapp, shelf, pipeline="tiles")
    assert again["task_ids"] == ids


def test_a_lost_photo_is_stored_again_screened(sapp, shelf):
    res = prep(sapp, shelf, use_ocr=False)
    submit(sapp, res["redact_task"], [ITEM])
    path = sapp.root / sapp.db.one("SELECT path FROM photos")["path"]
    path.unlink()
    prep(sapp, shelf, use_ocr=False)
    assert cv2.imread(str(path))[80:241, 100:261].max() <= 8


def test_an_old_photo_is_screened_only_when_forced(root, shelf):
    a = App.open(root, actor="test")
    old = prep(a, shelf, pipeline="tiles")  # prepared before the screen existed
    a.close()
    screen_on(root)
    a = App.open(root, actor="test")
    try:
        assert prep(a, shelf, pipeline="tiles")["reused"]
        res = prep(a, shelf, pipeline="tiles", force=True)
        assert res["pipeline"] == "redact"
        layout = Path(old["layout"])
        applied = submit(a, res["redact_task"], [ITEM])
        assert layout.exists() and applied["prep"]["task_ids"] != old["task_ids"]
        assert cv2.imread(str(layout)) is not None
    finally:
        a.close()


def test_outlines_are_kept_inside_the_photo_and_retries_paint_nothing_new(sapp, shelf):
    res = prep(sapp, shelf, use_ocr=False)
    big = {"quad": [[-50, -50], [120, -50], [120, 60], [-50, 60]], "kind": "card"}
    submit(sapp, res["redact_task"], [big])
    rec = redact.record(sapp.db.one("SELECT * FROM photos"))
    assert rec["items"][0]["quad"][0] == [0, 0]
    first = stored(sapp)
    out = redact.apply(sapp, res["photo_id"], [big], by="test")  # a retried submit
    assert out["redacted"] == 1 and np.array_equal(stored(sapp), first)


def test_invalid_output_is_refused(sapp, shelf):
    res = prep(sapp, shelf, use_ocr=False)
    tasks.claim(sapp, "test", kind=redact.KIND)
    bad = {"items": [{"quad": [[0, 0], [1, 0], [1, 1]], "kind": "photo", "what": "Mum"}]}
    with pytest.raises(ValidationError):
        tasks.submit(sapp, res["redact_task"], bad)
    assert photos.show_photo(sapp, res["photo_id"])["redaction"]["status"] == "pending"


def test_cli_shape(root, cli, shelf):
    screen_on(root)
    code, out = cli("vision", "prep", str(shelf), "--no-ocr")
    assert code == 0 and out["pipeline"] == "redact"
    assert schemas.errors("cli/vision-prep", out) == []
    code, ctx = cli("context")
    assert ctx["agent_models"]["redact_photo"] == "sonnet"
