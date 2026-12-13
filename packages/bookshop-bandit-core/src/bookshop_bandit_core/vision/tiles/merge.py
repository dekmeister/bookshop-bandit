"""Merge the books seen in overlapping tiles into one set per photo. Pure geometry: no app.

Rules, from the first real-photo trial (docs/spec-notes.md):
- Two boxes from the same tile are always different books. Without this, plain union-find
  chained a run of touching spines into one box.
- A book is matched across tiles by overlap. Flat books are ~30 px thick, so a small error
  in y kills polygon overlap; they get an axis test (parallel, centre lines close, overlapping
  along the length) instead.
- Spine text can veto a match, except when one box is cut off by an inner tile edge: a cut-off
  fragment shows a different part of the spine.
- The outline comes from a view that is not cut off; the reading from the most confident
  view, preferring uncut ones.
- ``support`` = tiles that saw the book / tiles covering its centre. A book only one of
  several readers saw is probably not there.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from .tiling import Tile

MATCH_OVERLAP = 0.55  # overlap of the smaller box to call two boxes one book
READING_KEYS = ("title", "authors", "series", "publisher_mark", "isbn", "confidence", "unreadable")


@dataclass
class TileBox:
    tile: str
    quad: np.ndarray  # 4x2, full-photo pixels, clockwise from top-left
    pose: str
    box_confidence: float
    cut: list[str]  # tile edges it runs past that are inside the photo
    occluded: bool = False
    text: str = ""
    reading: dict[str, Any] = field(default_factory=dict)


@dataclass
class MergedBook:
    quad: np.ndarray
    pose: str
    members: list[TileBox]
    seen_in: list[str]
    covering: list[str]
    support: float
    box_confidence: float
    complete: bool  # some tile saw it whole
    reading: dict[str, Any]
    readings_disagree: bool = False


# -- geometry -----------------------------------------------------------------------------
def order_quad(q: np.ndarray) -> np.ndarray:
    """Corners clockwise from the top-left (y grows downwards), whatever order they came in."""
    c = q.mean(axis=0)
    ang = np.arctan2(q[:, 1] - c[1], q[:, 0] - c[0])
    q = q[np.argsort(ang)]  # clockwise on screen
    start = int(np.argmin(q.sum(axis=1)))
    return np.roll(q, -start, axis=0)


def area(q: np.ndarray) -> float:
    return abs(float(cv2.contourArea(q.astype(np.float32))))


def _inter(a: np.ndarray, b: np.ndarray) -> float:
    r, _ = cv2.intersectConvexConvex(
        cv2.convexHull(a.astype(np.float32)), cv2.convexHull(b.astype(np.float32))
    )
    return float(r)


def overlap_small(a: np.ndarray, b: np.ndarray) -> float:
    s = min(area(a), area(b))
    return _inter(a, b) / s if s > 0 else 0.0


def iou(a: np.ndarray, b: np.ndarray) -> float:
    i = _inter(a, b)
    u = area(a) + area(b) - i
    return i / u if u > 0 else 0.0


def _axis(q: np.ndarray) -> tuple[np.ndarray, np.ndarray, float, float]:
    (cx, cy), (w, h), ang = cv2.minAreaRect(q.astype(np.float32))
    t = np.deg2rad(ang if w >= h else ang + 90)
    return np.array([cx, cy]), np.array([np.cos(t), np.sin(t)]), max(w, h), min(w, h)


def thin_match(a: np.ndarray, b: np.ndarray) -> bool:
    """One thin book seen twice: long axes parallel, centre lines within about half a
    thickness (and 40 px), similar thickness, overlapping along the length."""
    ca, da, la, ta = _axis(a)
    cb, db, lb, tb = _axis(b)
    if abs(float(da @ db)) < 0.97 or min(ta, tb) <= 0:
        return False
    off = cb - ca
    perp = abs(float(off @ np.array([-da[1], da[0]])))
    if perp > min(0.6 * max(ta, tb), 40) or min(ta, tb) / max(ta, tb) < 0.5:
        return False
    s = float(off @ da)
    shared = min(la / 2, s + lb / 2) - max(-la / 2, s - lb / 2)
    return shared / min(la, lb) > 0.5


def _norm(s: str) -> str:
    return " ".join("".join(ch.lower() if ch.isalnum() else " " for ch in s).split())


def text_similarity(a: str, b: str) -> float | None:
    a, b = _norm(a), _norm(b)
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else None


# -- input --------------------------------------------------------------------------------
def boxes_from_output(
    tile: Tile, output: dict[str, Any], width: int, height: int
) -> tuple[list[TileBox], list[str]]:
    """A read_tile output as TileBoxes, clamped to the tile. Returns (boxes, problems)."""
    inner = {
        "left": tile.x0 > 0,
        "right": tile.x1 < width,
        "top": tile.y0 > 0,
        "bottom": tile.y1 < height,
    }
    boxes, problems = [], []
    for n, b in enumerate(output.get("books", []), 1):
        q = np.asarray(b["quad"], dtype=np.float64).reshape(4, 2)
        q[:, 0] = q[:, 0].clip(tile.x0, tile.x1)
        q[:, 1] = q[:, 1].clip(tile.y0, tile.y1)
        q = order_quad(q)
        if area(q) < 25:
            problems.append(f"{tile.name} book {n}: outline outside the tile or empty")
            continue
        boxes.append(
            TileBox(
                tile=tile.name,
                quad=q,
                pose=b["pose"],
                box_confidence=float(b["box_confidence"]),
                cut=[e for e in b.get("clipped") or [] if inner[e]],
                occluded=bool(b.get("occluded")),
                text=b.get("text") or b.get("title") or "",
                reading={k: b[k] for k in READING_KEYS if b.get(k) not in (None, "", [])},
            )
        )
    return boxes, problems


# -- merge --------------------------------------------------------------------------------
def _match_score(a: TileBox, b: TileBox) -> float | None:
    """How well two boxes from different tiles fit one book, or None if they don't."""
    o_small = overlap_small(a.quad, b.quad)
    fragment = bool(a.cut or b.cut)
    ts = None if fragment else text_similarity(a.text, b.text)
    if o_small >= MATCH_OVERLAP:
        o = iou(a.quad, b.quad)
        if (ts is None or ts > 0.3) and (o >= 0.4 or fragment):
            return max(o, o_small if fragment else 0.0)
    if ts is not None and ts > 0.7 and o_small >= 0.3:
        return o_small
    if o_small < 0.3 and thin_match(a.quad, b.quad):
        return 0.3
    return None


def _pick_reading(members: list[TileBox]) -> tuple[dict[str, Any], bool]:
    """The most confident reading, preferring views not cut off; and whether whole views
    read the book differently."""
    whole = [m for m in members if not m.cut]
    titled = [m for m in (whole or members) if m.reading.get("title")] or [
        m for m in members if m.reading.get("title")
    ]
    if not titled:
        reasons = [m.reading["unreadable"] for m in members if m.reading.get("unreadable")]
        return ({"unreadable": reasons[0] if reasons else "no title legible"}, False)
    best = max(titled, key=lambda m: m.reading.get("confidence", 0.0))
    disagree = any(
        (text_similarity(best.reading["title"], m.reading["title"]) or 0) < 0.5
        for m in whole
        if m.reading.get("title") and m is not best
    )
    reading = {k: v for k, v in best.reading.items() if k != "unreadable"}
    return reading, disagree


def merge(tiles: list[Tile], boxes: list[TileBox], width: int, height: int) -> list[MergedBook]:
    n = len(boxes)
    parent = list(range(n))
    tiles_of = {i: {boxes[i].tile} for i in range(n)}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    cands = []
    for i in range(n):
        for j in range(i + 1, n):
            if boxes[i].tile == boxes[j].tile:
                continue
            s = _match_score(boxes[i], boxes[j])
            if s is not None:
                cands.append((s, i, j))
    for _, i, j in sorted(cands, reverse=True):  # best matches first
        ri, rj = find(i), find(j)
        if ri == rj or tiles_of[ri] & tiles_of[rj]:
            continue  # never two boxes of one tile in one book
        parent[ri] = rj
        tiles_of[rj] |= tiles_of.pop(ri)

    groups: dict[int, list[TileBox]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(boxes[i])
    out = []
    for members in groups.values():
        whole = [m for m in members if not m.cut]
        rep = max(whole or members, key=lambda m: (m.box_confidence, area(m.quad)))
        c = rep.quad.mean(axis=0)
        seen = sorted({m.tile for m in members})
        # a tile that saw even a cut-off part of the book covers it, centre or not
        covering = sorted({t.name for t in tiles if t.contains(c[0], c[1])} | set(seen))
        reading, disagree = _pick_reading(members)
        out.append(
            MergedBook(
                quad=rep.quad,
                pose=rep.pose,
                members=members,
                seen_in=seen,
                covering=covering,
                support=len(seen) / max(len(covering), 1),
                box_confidence=max(m.box_confidence for m in members),
                complete=bool(whole),
                reading=reading,
                readings_disagree=disagree,
            )
        )
    return reading_order(out, height)


def reading_order(books: list[MergedBook], height: int) -> list[MergedBook]:
    return [books[k] for k in order_indices([b.quad for b in books], height)]


def order_indices(quads: list[np.ndarray], height: int) -> list[int]:
    """Reading order of outlines: shelf bands from the top (outlines whose vertical extents
    overlap share a band), left to right within a band, top to bottom within a pile."""
    spans_ = sorted(
        ((q[:, 1].min(), q[:, 1].max(), k) for k, q in enumerate(quads)),
        key=lambda s: (s[0] + s[1]) / 2,
    )
    band_of, band, top, bottom = {}, 0, None, None
    for y0, y1, k in spans_:
        mid = (y0 + y1) / 2
        if bottom is not None and mid > bottom:
            band += 1
            top, bottom = None, None
        if top is None:
            top, bottom = y0, y1
        else:
            bottom = max(bottom, min(y1, top + (bottom - top) * 1.5))
        band_of[k] = band
    return sorted(
        range(len(quads)),
        key=lambda k: (
            band_of[k],
            round(float(quads[k][:, 0].min()) / 40),
            float(quads[k][:, 1].min()),
        ),
    )
