"""`bookshop-bandit vision eval DATASET`: measure the pipeline on labelled photos.

DATASET/labels.json:
  [{"photo": "a.jpg", "location": "Attic/Study/Case 2",
    "regions": [{"bbox": [x, y, w, h], "kind": "spine", "title": "...", "isbn": "..."}],
    "readings": "a.readings.json"}]   # optional: an LLM read_regions output for this photo

A region may carry ``"readable": false`` (a book whose title can't be read:
hidden, cut off, too small). Such books count neither towards recall nor, when a
prediction covers one, against precision.

Reports segmentation recall and precision, barcode accuracy, and, where readings
are supplied, title accuracy and the false auto-accept rate (an auto-accepted
title that is not in the ground truth).

Matching is orientation-aware: a prediction must cover the book and have a
similar thickness across the spine (width for an upright book, height for one
lying flat) and a similar length along it. ``legacy`` scoring, the original rule,
compares widths only, so one box over several stacked books still matched; it is
reported alongside for comparison with older numbers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..app import App
from ..isbn import normalise_isbn
from ..normalise import normalise_title
from .pipeline import analyse


def _overlap(pred: list[int], truth: list[int]) -> float:
    """Intersection over the smaller box's area; robust to small crop trims."""
    px, py, pw, ph = pred
    tx, ty, tw, th = truth
    ix = max(0, min(px + pw, tx + tw) - max(px, tx))
    iy = max(0, min(py + ph, ty + th) - max(py, ty))
    inter = ix * iy
    return inter / max(1, min(pw * ph, tw * th)) if inter else 0.0


def _ratio(a: float, b: float) -> float:
    return min(a, b) / max(a, b, 1)


def _fit(p: list[int], t: list[int], legacy: bool) -> float:
    """How well box ``p`` fits book ``t``: 0 if it doesn't, else a score in (0, 1]."""
    o = _overlap(p, t)
    if legacy:
        wr = _ratio(p[2], t[2])
        return o * wr if o >= 0.6 and wr >= 0.5 else 0.0
    upright = t[3] >= t[2]
    thick = _ratio(p[2], t[2]) if upright else _ratio(p[3], t[3])
    length = _ratio(p[3], t[3]) if upright else _ratio(p[2], t[2])
    return o * thick * length if o >= 0.6 and thick >= 0.5 and length >= 0.5 else 0.0


def match_regions(
    pred: list[list[int]], truth: list[list[int]], *, legacy: bool = False
) -> list[tuple[int, int]]:
    """Greedy one-to-one matching of predicted boxes to labelled books."""
    pairs = []
    for i, p in enumerate(pred):
        for j, t in enumerate(truth):
            f = _fit(p, t, legacy)
            if f > 0:
                pairs.append((f, i, j))
    pairs.sort(reverse=True)
    used_p, used_t, out = set(), set(), []
    for _, i, j in pairs:
        if i not in used_p and j not in used_t:
            used_p.add(i)
            used_t.add(j)
            out.append((i, j))
    return out


def evaluate_image(
    app: App, image, truth: list[dict[str, Any]], *, use_ocr: bool = False
) -> dict[str, Any]:
    regions = analyse(app, image, use_ocr=use_ocr)
    return score(regions, truth)


def _core_box(quad) -> list[int]:
    """An upright box with the region's own thickness and length about its centre.

    A crop is cut along the region's quad, so a leaning book's crop is as thin as
    the book; its axis-aligned bounding box is not, and would look like a merge."""
    q = np.asarray(quad, dtype=float)
    across = (np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[2] - q[3])) / 2
    along = (np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2
    cx, cy = q.mean(axis=0)
    w, h = across, along  # the quad's own axes: tl->tr across, tl->bl down
    return [int(round(cx - w / 2)), int(round(cy - h / 2)), int(round(w)), int(round(h))]


def score(regions: list, truth: list[dict[str, Any]]) -> dict[str, Any]:
    """Score segmenter regions against labelled books (see the module docstring)."""
    books = [r for r in regions if r.kind != "barcode"]
    readable = [t for t in truth if t.get("readable", True)]
    hidden = [t["bbox"] for t in truth if not t.get("readable", True)]
    out: dict[str, Any] = {}
    for name, legacy in (("", False), ("legacy_", True)):
        boxes = [r.bbox if legacy else _core_box(r.quad) for r in books]
        matches = match_regions(boxes, [t["bbox"] for t in readable], legacy=legacy)
        hit = {i for i, _ in matches}
        # a box that fits only an unreadable book is neither right nor wrong
        ignored = {
            i
            for i, b in enumerate(boxes)
            if i not in hit and any(_fit(b, h, legacy) > 0 for h in hidden)
        }
        counted = len(boxes) - len(ignored)
        out[name + "matched"] = len(matches)
        out[name + "recall"] = round(len(matches) / max(1, len(readable)), 3)
        out[name + "precision"] = round(len(matches) / max(1, counted), 3)
        out[name + "counted"] = counted
        if not legacy:
            out["matches"] = matches
    codes_truth = {normalise_isbn(t["isbn"]) for t in truth if t.get("isbn")}
    codes_found = {normalise_isbn(r.barcode) for r in regions if r.barcode} - {None}
    return {
        "truth": len(readable),
        "predicted": len(books),
        **out,
        "barcodes_expected": len(codes_truth),
        "barcodes_found": len(codes_truth & codes_found),
        "regions": regions,
    }


def evaluate_dataset(app: App, dataset: Path, *, use_ocr: bool = False) -> dict[str, Any]:
    from .. import staging

    dataset = Path(dataset)
    labels = json.loads((dataset / "labels.json").read_text())
    per_photo, totals = [], {
        "truth": 0,
        "predicted": 0,
        "counted": 0,
        "matched": 0,
        "legacy_counted": 0,
        "legacy_matched": 0,
        "barcodes_expected": 0,
        "barcodes_found": 0,
        "read": 0,
        "read_correct": 0,
        "auto_accepts": 0,
        "false_auto_accepts": 0,
    }
    for entry in labels:
        image = cv2.imread(str(dataset / entry["photo"]))
        if image is None:
            per_photo.append({"photo": entry["photo"], "error": "unreadable image"})
            continue
        res = evaluate_image(app, image, entry["regions"], use_ocr=use_ocr)
        row = {
            k: res[k]
            for k in (
                "truth",
                "predicted",
                "matched",
                "recall",
                "precision",
                "legacy_recall",
                "legacy_precision",
                "barcodes_expected",
                "barcodes_found",
            )
        }
        row["photo"] = entry["photo"]
        for k in (
            "truth",
            "predicted",
            "counted",
            "matched",
            "legacy_counted",
            "legacy_matched",
            "barcodes_expected",
            "barcodes_found",
        ):
            totals[k] += res[k]
        if entry.get("readings"):
            readings = json.loads((dataset / entry["readings"]).read_text())
            titles = {normalise_title(t.get("title")) for t in entry["regions"] if t.get("title")}
            for reg in readings.get("regions", []):
                if not reg.get("title"):
                    continue
                totals["read"] += 1
                ok = normalise_title(reg["title"]) in titles
                totals["read_correct"] += ok
                a = staging.assess(
                    app,
                    staging.IngestInput(
                        source="eval",
                        title=reg["title"],
                        authors=reg.get("authors", []),
                        isbn=reg.get("isbn"),
                        confidence=reg.get("confidence"),
                        location=entry.get("location"),
                    ),
                )
                if a.auto_ok and a.isbn13 and a.location_id:
                    totals["auto_accepts"] += 1
                    if normalise_title(a.chosen.title) not in titles:
                        totals["false_auto_accepts"] += 1
        per_photo.append(row)
    summary = {
        "photos": len(labels),
        "recall": round(totals["matched"] / max(1, totals["truth"]), 3),
        "precision": round(totals["matched"] / max(1, totals["counted"]), 3),
        "legacy_recall": round(totals["legacy_matched"] / max(1, totals["truth"]), 3),
        "legacy_precision": round(totals["legacy_matched"] / max(1, totals["legacy_counted"]), 3),
        "barcode_accuracy": (
            round(totals["barcodes_found"] / max(1, totals["barcodes_expected"]), 3)
            if totals["barcodes_expected"]
            else None
        ),
        "title_accuracy": (
            round(totals["read_correct"] / totals["read"], 3) if totals["read"] else None
        ),
        "auto_accepts": totals["auto_accepts"],
        "false_auto_accepts": totals["false_auto_accepts"],
    }
    return {"summary": summary, "totals": totals, "photos": per_photo}
