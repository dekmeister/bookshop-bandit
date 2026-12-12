"""`shelfcat vision eval DATASET`: measure the pipeline on labelled photos.

DATASET/labels.json:
  [{"photo": "a.jpg", "location": "Attic/Study/Case 2",
    "regions": [{"bbox": [x, y, w, h], "kind": "spine", "title": "...", "isbn": "..."}],
    "readings": "a.readings.json"}]   # optional: an LLM read_regions output for this photo

Reports segmentation recall and precision (horizontal overlap matching), barcode
accuracy, and, where readings are supplied, title accuracy and the false
auto-accept rate (an auto-accepted title that is not in the ground truth).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cv2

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


def match_regions(
    pred: list[list[int]], truth: list[list[int]], thresh: float = 0.6
) -> list[tuple[int, int]]:
    """Greedy one-to-one matching by overlap, with a width-ratio sanity check."""
    pairs = []
    for i, p in enumerate(pred):
        for j, t in enumerate(truth):
            o = _overlap(p, t)
            wr = min(p[2], t[2]) / max(p[2], t[2], 1)
            if o >= thresh and wr >= 0.5:
                pairs.append((o * wr, i, j))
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
    books = [r for r in regions if r.kind != "barcode"]
    matches = match_regions([r.bbox for r in books], [t["bbox"] for t in truth])
    codes_truth = {normalise_isbn(t["isbn"]) for t in truth if t.get("isbn")}
    codes_found = {normalise_isbn(r.barcode) for r in regions if r.barcode} - {None}
    return {
        "truth": len(truth),
        "predicted": len(books),
        "matched": len(matches),
        "recall": round(len(matches) / max(1, len(truth)), 3),
        "precision": round(len(matches) / max(1, len(books)), 3),
        "barcodes_expected": len(codes_truth),
        "barcodes_found": len(codes_truth & codes_found),
        "matches": matches,
        "regions": regions,
    }


def evaluate_dataset(app: App, dataset: Path, *, use_ocr: bool = False) -> dict[str, Any]:
    from .. import staging

    dataset = Path(dataset)
    labels = json.loads((dataset / "labels.json").read_text())
    per_photo, totals = [], {
        "truth": 0,
        "predicted": 0,
        "matched": 0,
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
                "barcodes_expected",
                "barcodes_found",
            )
        }
        row["photo"] = entry["photo"]
        for k in ("truth", "predicted", "matched", "barcodes_expected", "barcodes_found"):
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
        "precision": round(totals["matched"] / max(1, totals["predicted"]), 3),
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
