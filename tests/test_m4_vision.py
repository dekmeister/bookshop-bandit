"""M4: photo pipeline on synthetic shelves; evaluation; zero false auto-accepts."""

from __future__ import annotations

import json

import cv2
import numpy as np
import pytest
from PIL import Image

from shelfcat_core import locations, staging, tasks
from shelfcat_core.vision.evaluate import evaluate_dataset, evaluate_image
from shelfcat_core.vision.pipeline import prep
from shelfcat_core.vision.synthetic import make_shelf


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
    assert applied["staged"] == 2 and applied["accepted"] == 0  # title path: never auto-accepted
    assert {tuple(q["flags"]) for q in applied["questions"]} == {
        ("NO_ISBN",),
        ("UNREADABLE_REGION",),
    }


def test_exif_orientation_applied_and_metadata_stripped(app, tmp_path):
    from shelfcat_core.vision.pipeline import normalise_photo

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
    """SC-14: readings that are wrong, confident and plausible must never auto-accept."""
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
        and s["false_auto_accepts"] == 0
        and s["title_accuracy"] == pytest.approx(1 / 3, 0.01)
    )
