"""M4: the tiled LLM pipeline (vision/tiles). Tile outputs are simulated from ground truth:
these tests cover tiling, merging and staging, not the model's eyesight."""

from __future__ import annotations

import json
from pathlib import Path
import math
import random

import cv2
import numpy as np
import pytest
from PIL import Image

from bookshop_bandit_core import locations, photos, schemas, tasks
from bookshop_bandit_core.errors import UsageError, ValidationError
from bookshop_bandit_core.vision.pipeline import prep
from bookshop_bandit_core.vision.synthetic import make_shelf
from bookshop_bandit_core.vision.tiles import merge as tmerge
from bookshop_bandit_core.vision.tiles.pipeline import export_labels, merge_outputs
from bookshop_bandit_core.vision.tiles.tiling import PAD, TILE, Tile, layout, render, spans


def _quad(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def simulate(meta, truth, *, jitter=3, seed=0, extra=None):
    """What a careful reader would return for each tile: every truth book that shows in the
    tile, clipped to it, flagged at the edges it runs past, with a little coordinate noise."""
    rng = random.Random(seed)
    outputs = {}
    for t in meta["tiles"]:
        books = []
        for b in truth:
            x, y, w, h = b["bbox"]
            x0, y0 = max(x, t["x0"]), max(y, t["y0"])
            x1, y1 = min(x + w, t["x1"]), min(y + h, t["y1"])
            if x1 - x0 < 8 or y1 - y0 < 8:
                continue
            clipped = [
                e
                for e, out in (
                    ("left", x < t["x0"]),
                    ("right", x + w > t["x1"]),
                    ("top", y < t["y0"]),
                    ("bottom", y + h > t["y1"]),
                )
                if out
            ]
            j = lambda v: v + rng.uniform(-jitter, jitter)  # noqa: E731
            entry = {
                "quad": [[j(px), j(py)] for px, py in _quad(x0, y0, x1 - x0, y1 - y0)],
                "pose": b.get("pose", "face_out" if b["kind"] == "cover" else "upright"),
                "clipped": clipped,
                "box_confidence": 0.9,
                "text": b["title"] if not clipped else b["title"][:3],
                "title": b["title"],
                "confidence": 0.95 if not clipped else 0.5,
            }
            if b.get("author"):
                entry["authors"] = [b["author"]]
            books.append(entry)
        books += (extra or {}).get(t["name"], [])
        outputs[t["name"]] = {"books": books}
    return outputs


def _meta(width, height, **kw):
    tiles, scale = layout(width, height, **kw)
    return {
        "width": width,
        "height": height,
        "scale": scale,
        "tiles": [{"name": t.name, **t.bounds()} for t in tiles],
    }


def _matched(kept, truth):
    """Each truth book matched by exactly one merged book (IoU >= 0.6)."""
    hits = []
    for b in truth:
        q = np.array(_quad(*b["bbox"]), float)
        hits.append(sum(tmerge.iou(q, m.quad) >= 0.6 for m in kept))
    return hits


# -- tiling ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "n,size,overlap", [(3000, 1760, 400), (4000, 1760, 400), (1500, 1760, 400)]
)
def test_spans_cover_with_overlap(n, size, overlap):
    s = spans(n, size, overlap)
    assert s[0][0] == 0 and s[-1][1] == n
    for (a0, a1), (b0, b1) in zip(s, s[1:]):
        assert a1 - b0 >= overlap


@pytest.mark.parametrize("w,h", [(3000, 4000), (3024, 4032), (4000, 3000), (4032, 3024)])
def test_default_layout_overlaps_a_spine_in_six_tiles(w, h):
    tiles, scale = layout(w, h)
    assert len(tiles) == 6
    for start, end in (("x0", "x1"), ("y0", "y1")):
        s = sorted({(getattr(t, start), getattr(t, end)) for t in tiles})
        assert all(a[1] - b[0] >= 900 for a, b in zip(s, s[1:]))
    side = round((tiles[0].x1 - tiles[0].x0) * scale) + 2 * PAD
    assert (-(-side // 28)) ** 2 <= 4784  # reaches the model unscaled


def test_layout_scales_large_photos_but_keeps_photo_coordinates():
    tiles, scale = layout(8000, 6000, tile=1760, overlap=400, max_side=4032)
    assert scale == pytest.approx(4032 / 8000)
    assert max(t.x1 for t in tiles) == 8000 and max(t.y1 for t in tiles) == 6000
    assert all(round((t.x1 - t.x0) * scale) <= 1761 for t in tiles)


def test_rendered_tile_fits_the_high_resolution_image_tier():
    img = Image.new("RGB", (3000, 4000), "grey")
    tiles, scale = layout(3000, 4000)
    out = render(img, tiles[0], scale)
    assert out.size == (TILE + 2 * PAD, TILE + 2 * PAD)
    assert max(out.size) <= 2576
    assert math.ceil(out.width / 28) * math.ceil(out.height / 28) <= 4784


# -- merging --------------------------------------------------------------------------------
def test_merge_recovers_every_book_once_across_overlapping_tiles():
    meta = _meta(3000, 4000)
    rng = random.Random(3)
    truth, x = [], 40
    while x < 2900:  # a run of touching thin spines across both tile columns
        w = rng.randint(28, 60)
        truth.append({"kind": "spine", "bbox": [x, 1300, w, 700], "title": f"Vol {len(truth)}"})
        x += w + 1
    for k in range(12):  # a pile of flat books crossing the row seam at y=1120..1760
        truth.append(
            {
                "kind": "spine",
                "pose": "flat",
                "bbox": [900, 1000 + k * 30, 800, 28],
                "title": f"Flat {k}",
            }
        )
    truth = [t for t in truth if not (t.get("pose") != "flat" and 900 <= t["bbox"][0] <= 1700)]
    kept, dropped, problems = merge_outputs(meta, simulate(meta, truth, jitter=4))
    assert not problems and not dropped
    assert len(kept) == len(truth)
    assert _matched(kept, truth) == [1] * len(truth)
    assert {m.reading["title"] for m in kept} == {t["title"] for t in truth}


def test_flat_books_seen_offset_in_two_tiles_are_one_book():
    tiles = [Tile("a", 0, 0, 1000, 1000), Tile("b", 600, 0, 1600, 1000)]
    a = tmerge.TileBox("a", np.array(_quad(300, 500, 700, 30), float), "flat", 0.9, ["right"])
    b = tmerge.TileBox("b", np.array(_quad(600, 515, 700, 30), float), "flat", 0.9, ["left"])
    assert tmerge.overlap_small(a.quad, b.quad) < 0.55  # polygon overlap alone would miss it
    assert len(tmerge.merge(tiles, [a, b], 1600, 1000)) == 1


def test_boxes_from_one_tile_are_never_merged():
    """A slightly wide box in one tile overlaps two neighbours in the other: it may join one
    of them, never chain them together."""
    tiles = [Tile("a", 0, 0, 1000, 1000), Tile("b", 0, 0, 1000, 1000)]
    a1 = tmerge.TileBox("a", np.array(_quad(100, 100, 40, 600), float), "upright", 0.9, [])
    a2 = tmerge.TileBox("a", np.array(_quad(141, 100, 40, 600), float), "upright", 0.9, [])
    wide = tmerge.TileBox("b", np.array(_quad(110, 100, 66, 600), float), "upright", 0.9, [])
    assert len(tmerge.merge(tiles, [a1, a2, wide], 1000, 1000)) == 2


def test_cut_fragment_text_does_not_block_the_match():
    tiles = [Tile("a", 0, 0, 1000, 1000), Tile("b", 600, 0, 1600, 1000)]
    whole = tmerge.TileBox(
        "a", np.array(_quad(200, 500, 760, 40), float), "flat", 0.9, [], text="GREAT CITIES/CAIRO"
    )
    frag = tmerge.TileBox(
        "b",
        np.array(_quad(600, 500, 360, 40), float),
        "flat",
        0.9,
        ["left"],
        text="TIME-LIFE BOOKS",
    )
    merged = tmerge.merge(tiles, [whole, frag], 1600, 1000)
    assert len(merged) == 1 and merged[0].complete
    assert merged[0].quad[:, 0].min() == pytest.approx(200)  # outline from the uncut view


def test_unconfirmed_guesses_are_dropped_and_disagreements_capped():
    meta = _meta(3000, 4000)
    truth = [{"kind": "spine", "bbox": [1400, 300, 50, 600], "title": "Piranesi"}]
    guess = {
        "quad": _quad(200, 2500, 40, 300),
        "pose": "upright",
        "box_confidence": 0.35,
        "unreadable": "behind a frame",
    }
    outputs = simulate(meta, truth, extra={"r2c0": [guess]})
    other = next(n for n, o in outputs.items() if o["books"] and n != "r0c0")
    outputs[other]["books"][0]["title"] = "Something Else Entirely"
    kept, dropped, _ = merge_outputs(meta, outputs)
    assert len(kept) == 1 and len(dropped) == 1
    assert kept[0].readings_disagree


def test_two_doubtful_views_confirm_nothing():
    meta = _meta(3000, 4000)
    stretch = {
        "quad": _quad(1300, 2500, 400, 600),
        "pose": "flat",
        "box_confidence": 0.2,
        "unreadable": "pile of thin items",
    }
    outputs = simulate(meta, [], extra={"r1c0": [stretch], "r1c1": [stretch]})
    kept, dropped, _ = merge_outputs(meta, outputs)
    assert not kept and len(dropped) == 1 and len(dropped[0].seen_in) == 2


# -- end to end through the task queue -------------------------------------------------------
@pytest.fixture
def shelf(tmp_path):
    img, truth = make_shelf(seed=1)
    p = tmp_path / "shelf.jpg"
    cv2.imwrite(str(p), img)
    truth[0].update(title="Cloud Atlas", author="David Mitchell")
    return p, truth


def test_tiles_prep_queues_one_task_per_tile(app, shelf):
    res = prep(app, shelf[0], pipeline="tiles")
    assert res["pipeline"] == "tiles" and len(res["tiles"]) == len(res["task_ids"]) == 4
    again = prep(app, shelf[0], pipeline="tiles")
    assert again["reused"] and again["task_ids"] == res["task_ids"]
    t = tasks.claim(app, "interactive", kind="read_tile")
    assert t["input"]["bounds"] and t["input"]["instructions"].startswith("# Read one tile")
    assert t["schema"]["title"] == "read_tile output"


def test_last_tile_merges_and_stages(app, shelf):
    locations.add(app, "Attic/Study/Case 2")
    path, truth = shelf
    res = prep(app, path, location="Study/Case 2", pipeline="tiles")
    meta = json.loads((app.data_dir / "vision" / res["photo_id"] / "tiles/tiles.json").read_text())
    outputs = simulate(meta, truth)
    applied = []
    for _ in res["task_ids"]:
        t = tasks.claim(app, "interactive", kind="read_tile")
        applied.append(tasks.submit(app, t["id"], outputs[t["input"]["tile"]])["applied"])
    assert [a.get("tiles_done") for a in applied[:-1]] == [1, 2, 3]
    final = applied[-1]
    assert final["merged"]["books"] == len(truth)
    assert final["staged"] + final["accepted"] == len(truth)
    assert final["accepted"] >= 1  # Cloud Atlas, read whole with its author

    shown = photos.show_photo(app, res["photo_id"])
    assert len(shown["regions"]) == len(truth) and shown["overview"]
    linked = app.db.scalar(
        "SELECT count(*) FROM photo_regions WHERE photo_id = ? AND ingest_item_id IS NOT NULL",
        (res["photo_id"],),
    )
    assert linked == len(truth)
    manifest = json.loads((app.data_dir / "vision" / res["photo_id"] / "manifest.json").read_text())
    assert manifest["segmenter"] == "llm-tiles"


def test_invalid_tile_output_is_rejected(app, shelf):
    prep(app, shelf[0], pipeline="tiles")
    t = tasks.claim(app, "interactive", kind="read_tile")
    bad = {
        "books": [
            {
                "quad": _quad(0, 0, 10, 10),
                "pose": "upright",
                "box_confidence": 0.9,
                "spine_colour": "red",
            }
        ]
    }
    with pytest.raises(ValidationError):
        tasks.submit(app, t["id"], bad)


def test_labels_export_for_training(app, shelf, tmp_path):
    path, truth = shelf
    res = prep(app, path, pipeline="tiles")
    meta = json.loads((app.data_dir / "vision" / res["photo_id"] / "tiles/tiles.json").read_text())
    outputs = simulate(meta, truth)
    for _ in res["task_ids"]:
        t = tasks.claim(app, "interactive", kind="read_tile")
        tasks.submit(app, t["id"], outputs[t["input"]["tile"]])
    out = export_labels(app, [res["photo_id"]], tmp_path / "dataset")
    labels = json.loads((tmp_path / "dataset" / "labels.json").read_text())
    assert out["photos"][0]["regions"] == len(truth) and len(labels) == 1
    assert (tmp_path / "dataset" / labels[0]["photo"]).exists()
    assert labels[0]["reviewed"] is False


def test_tiles_prep_cli_shape(cli, tmp_path):
    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    code, out = cli("vision", "prep", str(tmp_path / "s.jpg"), "--pipeline", "tiles")
    assert code == 0
    assert schemas.errors("cli/vision-prep", out) == []
    assert len(out["tiles"]) == 4 and out["overview"] is None


def test_merge_still_happens_when_prepare_missed_it(app, shelf, monkeypatch):
    """Two last tiles submitted together: neither prepare sees the run complete, so the
    applier of whichever commits second merges and looks up under the lock."""
    path, truth = shelf
    res = prep(app, path, pipeline="tiles")
    meta = json.loads((app.data_dir / "vision" / res["photo_id"] / "tiles/tiles.json").read_text())
    outputs = simulate(meta, truth)
    monkeypatch.setitem(tasks.PREPARERS, "read_tile", lambda *a: None)
    for _ in res["task_ids"]:
        t = tasks.claim(app, "interactive", kind="read_tile")
        applied = tasks.submit(app, t["id"], outputs[t["input"]["tile"]])["applied"]
    assert applied["merged"]["books"] == len(truth)
    assert applied["staged"] + applied["accepted"] == len(truth)


def test_claim_all_lists_tiles_without_inputs(cli, tmp_path):
    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    cli("vision", "prep", str(tmp_path / "s.jpg"), "--pipeline", "tiles")
    code, out = cli("tasks", "next", "--kind", "read_tile", "--all")
    assert code == 0 and schemas.errors("cli/tasks-next", out) == []
    assert len(out["tasks"]) == 4 and {t["tile"] for t in out["tasks"]} >= {"r0c0"}
    assert "input" not in out["tasks"][0]
    assert cli("tasks", "next", "--kind", "read_tile", "--all")[1]["tasks"] == []


def test_support_never_exceeds_one():
    meta = _meta(3000, 4000)
    truth = [{"kind": "spine", "pose": "flat", "bbox": [200, 1500, 1500, 30], "title": "Long"}]
    kept, _, _ = merge_outputs(meta, simulate(meta, truth))
    assert len(kept) == 1 and 0 < kept[0].support <= 1


# -- the review -----------------------------------------------------------------------------
from bookshop_bandit_core.vision.tiles import review as treview  # noqa: E402


def _run_tiles(app, path, truth, *, mutate=None, location=None):
    res = prep(app, path, pipeline="tiles", location=location)
    meta = json.loads((app.data_dir / "vision" / res["photo_id"] / "tiles/tiles.json").read_text())
    outputs = simulate(meta, truth)
    if mutate:
        mutate(outputs)
    last = None
    for _ in res["task_ids"]:
        t = tasks.claim(app, "interactive", kind="read_tile")
        last = tasks.submit(app, t["id"], outputs[t["input"]["tile"]])["applied"]
    return res, last


def _flaw(outputs):
    """Only one tile sees a book that several cover, and a reader skips an area."""
    seen = {}
    for name, out in outputs.items():
        for book in out["books"]:
            if book.get("title") and not book["clipped"]:
                seen.setdefault(book["title"], []).append((name, book))
    for name, book in max(seen.values(), key=len)[1:]:
        outputs[name]["books"].remove(book)
    outputs["r1c1"]["skipped"] = [
        {"quad": _quad(1900, 1500, 200, 300), "reason": "thin items, could not separate"}
    ]


def test_flagged_photo_waits_for_review_then_stages(app, shelf):
    locations.add(app, "Attic/Study/Case 2")
    path, truth = shelf
    res, last = _run_tiles(app, path, truth, mutate=_flaw, location="Study/Case 2")
    assert last["review_task"] and "staged" not in last
    assert (
        app.db.scalar("SELECT count(*) FROM photo_regions WHERE photo_id = ?", (res["photo_id"],))
        == 0
    )

    t = tasks.claim(app, "interactive", kind="review_tiles")
    inp = t["input"]
    assert t["id"] == last["review_task"] and inp["instructions"].startswith("# Review")
    assert inp["patches"] and all(Path(p["image"]).exists() for p in inp["patches"])
    assert Path(inp["overview"]).exists() and inp["skipped"][0]["label"] == "S1"
    flagged = [b for b in inp["books"] if b.get("flags")]
    assert flagged and any(p["shows"] for p in inp["patches"])
    n = len(inp["books"])

    first = inp["books"][0]
    q0 = truth[0]["bbox"]
    changes = [
        {"index": n, "drop": "not a book"},
        {
            "index": 1,
            "replace": [
                {
                    "quad": _quad(q0[0], q0[1], q0[2], q0[3] // 2),
                    "pose": first["pose"],
                    "title": "Cloud Atlas",
                    "authors": ["David Mitchell"],
                    "confidence": 0.95,
                },
                {
                    "quad": _quad(q0[0], q0[1] + q0[3] // 2, q0[2], q0[3] // 2),
                    "pose": first["pose"],
                    "unreadable": "worn",
                },
            ],
        },
        {
            "add": {
                "quad": _quad(1950, 1550, 40, 200),
                "pose": "upright",
                "title": "Piranesi",
                "authors": ["Susanna Clarke"],
                "confidence": 0.95,
            }
        },
    ]
    out = tasks.submit(app, t["id"], {"changes": changes})["applied"]
    assert out["merged"]["review"] == {"dropped": 1, "joined": 0, "replaced": 1, "added": 1}
    assert out["merged"]["books"] == n + 1
    assert out["staged"] + out["accepted"] == n + 1
    assert out["accepted"] >= 2  # the reviewer's clear readings stand uncapped
    manifest = json.loads((app.data_dir / "vision" / res["photo_id"] / "manifest.json").read_text())
    assert sum(r["reviewed"] for r in manifest["regions"]) == 3


def test_review_naming_a_missing_book_is_rejected_and_stays_claimed(app, shelf):
    path, truth = shelf
    _, last = _run_tiles(app, path, truth, mutate=_flaw)
    t = tasks.claim(app, "interactive", kind="review_tiles")
    with pytest.raises(ValidationError):
        tasks.submit(app, t["id"], {"changes": [{"index": 999, "drop": "x"}]})
    assert tasks.get(app, t["id"])["status"] == "claimed"
    assert tasks.submit(app, t["id"], {"changes": []})["applied"]["merged"]["books"] > 0


def test_review_never_stages_straight_away(root, shelf):
    from bookshop_bandit_core.app import App as CoreApp

    with open(root / "config.toml", "a") as f:
        f.write('\n[vision.tiles]\nreview = "never"\n')
    a = CoreApp.open(root)
    try:
        _, last = _run_tiles(a, *shelf, mutate=_flaw)
        assert "review_task" not in last and last["staged"] + last["accepted"] > 0
    finally:
        a.close()


def test_apply_changes_joins_and_refuses_double_changes():
    recs = [
        {
            "quad": _quad(0, 0, 40, 300),
            "pose": "upright",
            "reading": {"title": "A"},
            "box_confidence": 0.9,
            "seen_in": ["a"],
            "support": 1,
            "complete": True,
        },
        {
            "quad": _quad(0, 300, 40, 300),
            "pose": "upright",
            "reading": {"unreadable": "x"},
            "box_confidence": 0.9,
            "seen_in": ["a"],
            "support": 1,
            "complete": True,
        },
    ]
    out, counts = treview.apply_changes(recs, [{"index": 2, "same_book_as": 1}], 1000)
    assert counts["joined"] == 1 and len(out) == 1
    ys = [p[1] for p in out[0]["quad"]]
    assert min(ys) == pytest.approx(0, abs=1) and max(ys) == pytest.approx(600, abs=1)
    with pytest.raises(ValueError):
        treview.apply_changes(recs, [{"index": 1, "drop": "x"}, {"index": 1, "drop": "y"}], 1000)


def test_patches_group_nearby_spots_and_cap():
    spots = [
        {"label": str(i), "kind": "book", "bbox": [100 + 50 * i, 100, 130 + 50 * i, 400]}
        for i in range(5)
    ]
    spots += [
        {"label": f"S{i}", "kind": "skipped", "bbox": [2000, 400 * i, 2100, 400 * i + 300]}
        for i in range(1, 9)
    ]
    spots.append({"label": "D1", "kind": "dropped", "bbox": [0, 2000, 2900, 2100]})
    patches, left = treview.plan_patches(spots, 3000, 4000, size=1100, max_patches=3)
    assert len(patches) == 3 and left
    assert set(map(str, range(5))) <= set(patches[0]["spots"]) or any(
        set(map(str, range(5))) <= set(p["spots"]) for p in patches
    )
    for p in patches:
        assert 0 <= p["x0"] < p["x1"] <= 3000 and 0 <= p["y0"] < p["y1"] <= 4000


def test_tiles_prep_restores_a_lost_photo_file(app, shelf):
    path, _ = shelf
    first = prep(app, path, pipeline="tiles")
    stored = app.root / app.db.one("SELECT path FROM photos")["path"]
    stored.unlink()
    res = prep(app, path, pipeline="tiles", force=True)
    assert stored.exists() and res["photo_id"] == first["photo_id"]
    assert len(res["tiles"]) == len(first["tiles"])


def test_forced_tiles_prep_keeps_old_tiles_when_the_photo_cannot_be_read(app, shelf):
    path, _ = shelf
    res = prep(app, path, pipeline="tiles")
    (app.root / app.db.one("SELECT path FROM photos")["path"]).write_bytes(b"not a jpeg")
    before = sorted(Path(res["dir"]).rglob("*"))
    with pytest.raises(UsageError):
        prep(app, path, pipeline="tiles", force=True)
    assert sorted(Path(res["dir"]).rglob("*")) == before
