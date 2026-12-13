"""Review of a merged photo by a stronger model (``review_tiles`` tasks).

The tile readers are fast and cheap but miss things. The reviewer doesn't re-read
the photo. The core works out where to look, and the reviewer gets:

- an overview: the whole photo, scaled down, with every merged book outlined and
  numbered, for spotting areas nobody outlined;
- a few patches: full-resolution close-ups of the spots that need a look (flagged
  books, dropped guesses, areas the readers say they skipped), with the same ruler.

It answers with changes only (drop, same book as, replace, add), so its output is
short and every book it doesn't mention stands.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .merge import order_indices, order_quad
from .tiling import Tile, render

PATCH = 1100  # longest patch side, rendered px (~1,850 image tokens with the ruler)
MAX_PATCHES = 8
OVERVIEW = 2000  # overview long side, rendered px (~4,300 tokens for a 3:4 photo)
MARGIN = 80  # photo px of context round a spot

FLAG_TEXT = {
    "missed_by_some_tiles": "not every tile that shows it outlined it",
    "readings_disagree": "tiles read it differently",
    "doubtful_outline": "the reader was unsure it is one whole book",
    "only_seen_cut_off": "only ever seen cut off by a tile edge",
    "unreadable": "no reading",
    "doubtful_reading": "low-confidence reading",
}


# -- what to look at ------------------------------------------------------------------------
def flags(rec: dict[str, Any], read_floor: float) -> list[str]:
    out = []
    if rec["support"] < 1:
        out.append("missed_by_some_tiles")
    if rec.get("disagree"):
        out.append("readings_disagree")
    if rec["box_confidence"] < 0.7:
        out.append("doubtful_outline")
    if not rec["complete"]:
        out.append("only_seen_cut_off")
    r = rec["reading"]
    if "title" not in r:
        out.append("unreadable")
    elif float(r.get("confidence", 0)) < read_floor:
        out.append("doubtful_reading")
    return out


def _bbox(quad: Any) -> list[float]:
    q = np.asarray(quad, float)
    return [q[:, 0].min(), q[:, 1].min(), q[:, 0].max(), q[:, 1].max()]


def spots(state: dict[str, Any], read_floor: float) -> list[dict[str, Any]]:
    """Everything worth a closer look, labelled as the reviewer sees it: book numbers,
    D1… for dropped guesses, S1… for areas a reader skipped."""
    out = []
    for n, rec in enumerate(state["records"], 1):
        f = flags(rec, read_floor)
        if f:
            out.append({"label": str(n), "kind": "book", "bbox": _bbox(rec["quad"]), "flags": f})
    for n, d in enumerate(state["dropped"], 1):
        out.append({"label": f"D{n}", "kind": "dropped", "bbox": _bbox(d["quad"])})
    for n, s in enumerate(state["skipped"], 1):
        out.append({"label": f"S{n}", "kind": "skipped", "bbox": _bbox(s["quad"])})
    return out


def plan_patches(
    found: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    size: int = PATCH,
    max_patches: int = MAX_PATCHES,
    margin: int = MARGIN,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Group nearby spots into patches of at most ``size`` photo px a side (a spot larger
    than that gets its own patch, shown scaled down). The busiest patches are kept.
    Returns (patches, labels of spots left out)."""
    groups: list[dict[str, Any]] = []
    for s in sorted(found, key=lambda s: (s["bbox"][1], s["bbox"][0])):
        x0, y0, x1, y1 = s["bbox"]
        for g in groups:
            u = [min(g["box"][0], x0), min(g["box"][1], y0), max(g["box"][2], x1)]
            u.append(max(g["box"][3], y1))
            if u[2] - u[0] + 2 * margin <= size and u[3] - u[1] + 2 * margin <= size:
                g["box"], g["spots"] = u, g["spots"] + [s]
                break
        else:
            groups.append({"box": [x0, y0, x1, y1], "spots": [s]})
    groups.sort(key=lambda g: -len(g["spots"]))
    kept, left = groups[:max_patches], groups[max_patches:]
    kept.sort(key=lambda g: (g["box"][1], g["box"][0]))
    patches = []
    for n, g in enumerate(kept, 1):
        x0, y0, x1, y1 = g["box"]
        # at least a little context: a patch never smaller than half the size
        w, h = max(x1 - x0 + 2 * margin, size / 2), max(y1 - y0 + 2 * margin, size / 2)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        bx0 = int(max(0, min(cx - w / 2, width - w)))
        by0 = int(max(0, min(cy - h / 2, height - h)))
        patches.append(
            {
                "name": f"p{n}",
                "x0": bx0,
                "y0": by0,
                "x1": int(min(width, bx0 + w)),
                "y1": int(min(height, by0 + h)),
                "spots": [s["label"] for s in g["spots"]],
            }
        )
    return patches, [s["label"] for g in left for s in g["spots"]]


# -- pictures -------------------------------------------------------------------------------
def annotate(image: Image.Image, state: dict[str, Any], flagged: set[str], font_px: int):
    """The photo with every merged book outlined and numbered: flagged ones orange,
    the rest green; dropped guesses grey (D1…), skipped areas blue (S1…)."""
    out = image.copy()
    d = ImageDraw.Draw(out, "RGBA")
    font = ImageFont.load_default(size=font_px)
    width = max(2, font_px // 8)

    def mark(quad, label, colour):
        pts = [tuple(p) for p in np.asarray(quad, float).tolist()]
        d.polygon(pts, outline=colour, width=width)
        x, y = pts[0]
        l, t, r, b = d.textbbox((x + width, y + width), label, font=font)
        d.rectangle((l - 2, t - 2, r + 2, b + 2), fill=(0, 0, 0, 170))
        d.text((x + width, y + width), label, fill=(255, 255, 255), font=font)

    for n, d_ in enumerate(state["dropped"], 1):
        mark(d_["quad"], f"D{n}", (170, 170, 170, 255))
    for n, s in enumerate(state["skipped"], 1):
        mark(s["quad"], f"S{n}", (0, 120, 255, 255))
    for n, rec in enumerate(state["records"], 1):
        colour = (255, 140, 0, 255) if str(n) in flagged else (0, 200, 0, 200)
        mark(rec["quad"], str(n), colour)
    return out


def render_review(
    image: Image.Image,
    state: dict[str, Any],
    patches: list[dict[str, Any]],
    flagged: set[str],
    out_dir,
    *,
    overview_side: int = OVERVIEW,
    patch_size: int = PATCH,
) -> dict[str, Any]:
    W, H = image.size
    scale = min(1.0, overview_side / max(W, H))
    over = annotate(image, state, flagged, font_px=max(18, round(22 / scale)))
    overview = out_dir / "overview.jpg"
    render(over, Tile("overview", 0, 0, W, H), scale).save(overview, quality=88)
    close = annotate(image, state, flagged, font_px=22)
    paths = {}
    for p in patches:
        t = Tile(p["name"], p["x0"], p["y0"], p["x1"], p["y1"])
        s = min(1.0, patch_size / max(t.x1 - t.x0, t.y1 - t.y0))
        path = out_dir / f"{p['name']}.jpg"
        render(close, t, s).save(path, quality=90)
        paths[p["name"]] = str(path)
    return {"overview": str(overview), "patches": paths}


# -- applying the reviewer's changes --------------------------------------------------------
def reviewed_record(book: dict[str, Any]) -> dict[str, Any]:
    reading = {
        k: book[k]
        for k in (
            "title",
            "authors",
            "series",
            "publisher_mark",
            "isbn",
            "confidence",
            "unreadable",
        )
        if book.get(k) not in (None, "", [])
    }
    if "title" in reading:
        reading.pop("unreadable", None)
    elif "unreadable" not in reading:
        reading["unreadable"] = "no title legible"
    return {
        "quad": order_quad(np.asarray(book["quad"], float).reshape(4, 2)).tolist(),
        "pose": book["pose"],
        "reading": reading,
        "box_confidence": 1.0,
        "seen_in": ["review"],
        "support": 1.0,
        "complete": True,
        "disagree": False,
        "reviewed": True,
    }


def apply_changes(
    records: list[dict[str, Any]], changes: list[dict[str, Any]], height: int
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The records after the reviewer's changes, in reading order. Raises ValueError for a
    change that names a book that doesn't exist or changes one book twice."""
    n = len(records)
    touched: set[int] = set()
    removed: set[int] = set()
    merged_into: dict[int, list[int]] = {}
    added: list[dict[str, Any]] = []
    counts = {"dropped": 0, "joined": 0, "replaced": 0, "added": 0}

    def check(i: int) -> int:
        if not 1 <= i <= n:
            raise ValueError(f"there is no book {i}: the books are numbered 1 to {n}")
        if i in touched:
            raise ValueError(f"book {i} is changed more than once")
        touched.add(i)
        return i

    for c in changes:
        if "add" in c:
            added.append(reviewed_record(c["add"]))
            counts["added"] += 1
            continue
        i = check(c["index"])
        if "drop" in c:
            removed.add(i)
            counts["dropped"] += 1
        elif "same_book_as" in c:
            j = c["same_book_as"]
            if not 1 <= j <= n or j == i:
                raise ValueError(f"book {i}: same_book_as {j} is not another book")
            removed.add(i)
            merged_into.setdefault(j, []).append(i)
            counts["joined"] += 1
        else:
            removed.add(i)
            added += [reviewed_record(b) for b in c["replace"]]
            counts["replaced"] += 1
    for j, parts in merged_into.items():
        if j in removed:
            raise ValueError(f"book {j} is dropped or replaced, so nothing can join it")
        target = records[j - 1]
        pts = np.vstack([np.asarray(records[k - 1]["quad"], float) for k in [j, *parts]])
        box = cv2.boxPoints(cv2.minAreaRect(pts.astype(np.float32)))
        target = {**target, "quad": order_quad(box.astype(float)).tolist()}
        if "title" not in target["reading"]:
            titled = [records[k - 1] for k in parts if "title" in records[k - 1]["reading"]]
            if titled:
                target["reading"] = titled[0]["reading"]
        records = [target if k == j - 1 else r for k, r in enumerate(records)]
    out = [r for k, r in enumerate(records, 1) if k not in removed] + added
    order = order_indices([np.asarray(r["quad"], float) for r in out], height)
    return [out[k] for k in order], counts
