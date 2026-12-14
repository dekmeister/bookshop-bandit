"""M4: photo pipeline on synthetic shelves; evaluation; zero false auto-accepts."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from bookshop_bandit_core import locations, staging, tasks
from bookshop_bandit_core.errors import UsageError
from bookshop_bandit_core.vision.classical import ClassicalSegmenter
from bookshop_bandit_core.vision.evaluate import evaluate_dataset, evaluate_image, score
from bookshop_bandit_core.vision.pipeline import analyse, prep
from bookshop_bandit_core.vision.ports import RegionGeom
from bookshop_bandit_core.vision.synthetic import CASES, make_shelf


@pytest.fixture
def shelf_photo(tmp_path):
    img, truth = make_shelf(seed=1)
    p = tmp_path / "shelf.jpg"
    cv2.imwrite(str(p), img)
    return p, truth


@pytest.mark.parametrize("seed,tilt", [(0, 0.0), (1, 0.0), (3, -2.5)])
def test_segmentation_on_synthetic_shelves(app, seed, tilt):
    img, truth = make_shelf(seed=seed, tilt_deg=tilt)
    r = evaluate_image(app, img, truth)
    assert r["recall"] >= 0.85 and r["precision"] >= 0.7, r
    assert r["barcodes_found"] == r["barcodes_expected"] == 1


# Each case reproduces a failure seen on real photos (docs/vision-eval.md). The seeds
# were not used for tuning; floors sit a little below what the segmenter reaches.
HARD = {
    "flat_stack": (0.85, 0.75),  # a pile of books lying flat, several thin
    "cluttered_shelf": (0.85, 0.8),  # bare board in front, ornaments, a plain bag
    "perspective_shelf": (0.85, 0.8),  # keystone view through rack bars, faint boards
    "stack_columns": (0.65, 0.55),  # short piles side by side on two shelves, frames
    "mixed_shelf": (0.85, 0.85),  # upright books and a flat pile on one shelf
}


@pytest.mark.parametrize("case", sorted(HARD))
@pytest.mark.parametrize("seed", [7, 8])
def test_segmentation_on_hard_synthetic_cases(case, seed):
    img, truth = CASES[case](seed=seed)
    r = score(ClassicalSegmenter().segment(img), truth)
    floor_r, floor_p = HARD[case]
    assert r["recall"] >= floor_r and r["precision"] >= floor_p, (
        case,
        seed,
        r["recall"],
        r["precision"],
    )


def _box(x, y, w, h, kind="spine"):
    q = np.float32([[x, y], [x + w, y], [x + w, y + h], [x, y + h]])
    return RegionGeom(kind=kind, quad=q, row=0)


def test_one_box_over_a_pile_is_not_a_match():
    """Legacy scoring compared widths only, so one box over a pile matched a book."""
    pile = [{"kind": "spine", "bbox": [0, i * 50, 800, 50]} for i in range(5)]
    r = score([_box(0, 0, 800, 250)], pile)
    assert r["matched"] == 0 and r["legacy_matched"] == 1
    r = score([_box(0, i * 50, 800, 50) for i in range(5)], pile)
    assert r["recall"] == r["precision"] == 1.0


def test_unreadable_books_count_neither_way():
    truth = [
        {"kind": "spine", "bbox": [0, 0, 50, 600]},
        {"kind": "spine", "bbox": [50, 0, 50, 600], "readable": False},
    ]
    r = score([_box(0, 0, 50, 600), _box(50, 0, 50, 600)], truth)
    assert r["truth"] == 1 and r["recall"] == 1.0 and r["precision"] == 1.0
    r = score([_box(0, 0, 50, 600), _box(300, 0, 50, 600)], truth)
    assert r["precision"] == 0.5  # a box on nothing is still wrong


def test_leaning_book_is_scored_by_its_own_thickness():
    """A crop is cut along its quad; a leaning box's bounding box would look merged."""
    q = np.float32([[100, 0], [150, 0], [190, 600], [140, 600]])  # 50 wide, leaning
    r = score([RegionGeom(kind="spine", quad=q, row=0)], [{"bbox": [120, 0, 50, 600]}])
    assert r["recall"] == 1.0


def test_flat_pile_is_numbered_top_to_bottom(app):
    from bookshop_bandit_core.vision.synthetic import make_flat_stack

    img, _ = make_flat_stack(seed=7)
    app.config.data.setdefault("vision", {})["barcode"] = False
    regions = [r for r in analyse(app, img, use_ocr=False) if r.extra.get("stack")]
    tops = [float(r.quad[:, 1].min()) for r in regions]
    assert len(tops) > 5 and tops == sorted(tops)


def test_prep_outputs_and_regions(app, shelf_photo):
    locations.add(app, "Attic/Study/Case 2")
    res = prep(app, shelf_photo[0], location="Study/Case 2", use_ocr=False)
    from pathlib import Path

    assert Path(res["overview"]).is_file() and Path(res["manifest"]).is_file()
    assert res["sheets"] and all(Path(s).is_file() for s in res["sheets"])
    manifest = json.loads(Path(res["manifest"]).read_text())
    assert [r["index"] for r in manifest["regions"]] == list(range(1, len(manifest["regions"]) + 1))
    assert all(Path(res["dir"], r["crop"]).is_file() for r in manifest["regions"])
    assert app.db.scalar("SELECT count(*) FROM photo_regions") == len(manifest["regions"])
    assert res["location"] == "Attic/Study/Case 2"
    again = prep(app, shelf_photo[0], use_ocr=False)
    assert again["reused"] and again["photo_id"] == res["photo_id"]
    assert app.db.scalar("SELECT count(*) FROM photos") == 1


def test_barcode_region_auto_accepts_through_staging(app, shelf_photo):
    locations.add(app, "Attic/Study/Case 2")
    res = prep(app, shelf_photo[0], location="Study/Case 2", use_ocr=False)
    coded = [r for r in res["regions"] if r["barcode"]]
    assert coded and coded[0]["barcode"] == "9781526622426"
    out = staging.add_batch(
        app,
        {
            "photo_id": res["photo_id"],
            "regions": [
                {
                    "index": coded[0]["index"],
                    "title": "Piranesi",
                    "authors": ["Susanna Clarke"],
                    "confidence": 0.9,
                }
            ],
        },
    )
    assert out["accepted"] == 1
    assert app.db.scalar("SELECT copy_id FROM photo_regions WHERE idx = ?", (coded[0]["index"],))


def test_queue_read_regions_and_submit(app, shelf_photo):
    locations.add(app, "Attic/Study/Case 2")
    res = prep(app, shelf_photo[0], location="Study/Case 2", use_ocr=False, queue=True)
    t = tasks.claim(app, "interactive", kind="read_regions")
    assert t["id"] == res["task_id"] and t["input"]["sheets"]
    out = {
        "regions": [
            {"index": 1, "title": "Cloud Atlas", "authors": ["David Mitchell"], "confidence": 0.9},
            {"index": 2, "same_book_as": 1},
            {"index": 3, "unreadable": "glare"},
        ]
    }
    applied = tasks.submit(app, t["id"], out)["applied"]
    assert applied["staged"] == 1 and applied["accepted"] == 1  # a clear title read is accepted
    assert {tuple(q["flags"]) for q in applied["questions"]} == {("UNREADABLE_REGION",)}


def test_exif_orientation_applied_and_metadata_stripped(app, tmp_path):
    from bookshop_bandit_core.vision.pipeline import normalise_photo

    arr = np.zeros((100, 200, 3), np.uint8)
    im = Image.fromarray(arr)
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW on display
    exif[0x010F] = "PhoneMaker"
    p = tmp_path / "o.jpg"
    im.save(p, exif=exif.tobytes())
    row, new = normalise_photo(app, p)
    assert new and (row["width"], row["height"]) == (100, 200)
    with Image.open(app.root / row["path"]) as stored:
        assert not stored.getexif()


def test_eval_dataset_zero_false_auto_accepts(app, tmp_path):
    """SC-14: the evaluation counts confident, plausible but wrong readings that would be
    auto-accepted. Title reads can be accepted, so this is measured, not guaranteed."""
    locations.add(app, "Attic/Study/Case 2")
    ds = tmp_path / "ds"
    ds.mkdir()
    img, truth = make_shelf(seed=2, barcode_isbn=None)
    cv2.imwrite(str(ds / "a.jpg"), img)
    readings = {
        "regions": [
            {"index": 1, "title": "Cloud Atlas", "authors": ["David Mitchell"], "confidence": 0.99},
            {"index": 2, "title": "The Hobbit", "authors": ["J.R.R. Tolkien"], "confidence": 0.99},
            {"index": 3, "title": truth[0]["title"], "confidence": 0.9},
        ]
    }
    (ds / "a.readings.json").write_text(json.dumps(readings))
    (ds / "labels.json").write_text(
        json.dumps(
            [
                {
                    "photo": "a.jpg",
                    "location": "Attic/Study/Case 2",
                    "regions": truth,
                    "readings": "a.readings.json",
                }
            ]
        )
    )
    res = evaluate_dataset(app, ds)
    s = res["summary"]
    assert (
        s["recall"] >= 0.85
        and s["auto_accepts"] == 2  # region 3 has no author read, so it is held
        and s["false_auto_accepts"] == 2
        and s["title_accuracy"] == pytest.approx(1 / 3, 0.01)
    )


def test_outline_is_kept_in_the_catalogue_and_can_be_corrected(app, root, cli, tmp_path):
    import cv2

    from bookshop_bandit_core import export, photos
    from bookshop_bandit_core.vision.pipeline import prep
    from bookshop_bandit_core.vision.synthetic import make_shelf

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    pid = prep(app, tmp_path / "s.jpg", use_ocr=False)["photo_id"]
    stored = app.db.scalar("SELECT quad FROM photo_regions WHERE photo_id = ? AND idx = 1", (pid,))
    assert stored

    with app.write() as db:  # as an instance from before the column existed
        db.conn.execute("UPDATE photo_regions SET quad = NULL")
    assert photos.backfill_outlines(app) > 0
    assert (
        app.db.scalar("SELECT quad FROM photo_regions WHERE photo_id = ? AND idx = 1", (pid,))
        == stored
    )

    code, out = cli("photos", "outline", pid, "1", "--quad", "10,10 60,12 58,200 11,198")
    assert code == 0 and out["region"]["quad"][0] == [10, 10]
    (app.root / "data" / "vision" / pid / "manifest.json").unlink()  # the database is enough
    region = photos.show_photo(app, pid)["regions"][0]
    assert region["quad"] == [[10, 10], [60, 12], [58, 200], [11, 198]]
    assert export.export_data(app.db)["tables"]["photo_regions"]

    code, _ = cli("photos", "outline", pid, "1", "--quad", "10,10 58,200 60,12 11,198")
    assert code == 2  # crossed corners
    code, _ = cli("photos", "outline", pid, "1", "--quad", "-5,0 60,12 58,200 11,198")
    assert code == 2  # off the photo


@pytest.mark.parametrize("force", [False, True])
def test_prep_restores_a_lost_photo_file(app, shelf_photo, force):
    path, _ = shelf_photo
    first = prep(app, path, use_ocr=False)
    stored = app.root / app.db.one("SELECT path FROM photos")["path"]
    stored.unlink()
    res = prep(app, path, use_ocr=False, force=force)
    assert stored.exists() and res["photo_id"] == first["photo_id"]
    assert res["counts"] == first["counts"]


def test_forced_prep_keeps_old_outputs_when_the_photo_cannot_be_read(app, shelf_photo):
    path, _ = shelf_photo
    res = prep(app, path, use_ocr=False)
    (app.root / app.db.one("SELECT path FROM photos")["path"]).write_bytes(b"not a jpeg")
    before = sorted(Path(res["dir"]).rglob("*"))
    with pytest.raises(UsageError):
        prep(app, path, use_ocr=False, force=True)
    assert sorted(Path(res["dir"]).rglob("*")) == before
