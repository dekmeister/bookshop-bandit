"""Classical OpenCV segmentation: book edges -> blocks -> books.

Geometry only; reading is the LLM's job. The segmenter works up from the edges
of books rather than down from shelf boards, so a pile of books lying flat is
not mistaken for shelves, and upright rows and flat stacks can share a photo:

1. **Edges.** Straight line segments (LSD) longer than a fraction of the image,
   split into near-vertical and near-horizontal ones.
2. **Blocks.** On a coarse grid, cells where long vertical edges dominate are
   upright books, cells where horizontal ones dominate are flat stacks. Connected
   cells of one kind form a block. A block is cut where an edge runs across it
   with books ending at it (a shelf board between two rows).
3. **Books.** Each block is straightened by its own lean and turned so its books
   stand as columns. Boundaries are where an edge covers much of the block's
   extent, or the colour changes on most rows. Each book is trimmed to the span of
   its own side edges.
4. **Background.** Plain regions (bare board, wall, a paper bag) and blocks
   without the parallel edges of books are dropped.

Every length is a fraction of the image or of the block, so parameters hold
across resolutions. Tune against the evaluation set (docs/vision-eval.md).
"""

from __future__ import annotations

import cv2
import numpy as np

from .ports import RegionGeom

WORK_MAX = 1600  # analysis resolution (long side)

# -- parameters (fractions) ------------------------------------------------------------
SEG_MIN = 0.022  # shortest edge segment kept, of the long side
SEG_LONG = 0.05  # edges this long decide whether an area holds upright or flat books
ANGLE_TOL = 22.0  # degrees from vertical/horizontal for an edge to count as either
CELL = 1 / 40  # grid cell, of the long side
DOMINANCE = 1.6  # one orientation must outweigh the other by this much
SUPPORT = 0.28  # share of a block's extent an edge must cover to be a boundary
MIN_THICK = 0.028  # thinnest book, of the block's book length
COVER_RATIO = 0.45  # an upright region wider than this share of its height is a cover
BLOCK_MIN = 0.06  # shortest book a block can hold, of the long side
GAP = 0.25  # a band with less edge than this share of the block's median is a gap
THREAD = 0.35  # a band of a component narrower than this share of its median is a thread
FILL = 0.35  # a component must fill this share of its bounding box
SLIVER = 0.35  # a flat "book" thinner than this share of its pile's typical book is a sliver
LEAN_GAIN = 1.5  # a leaning boundary must score this much above an upright one
LEAN_MAX = 2.0  # degrees a book may lean against the rest of its row
CHANGE = 2.5  # a colour change this many times the block's median change is a boundary
MERGE_DIST = 12.0  # neighbours closer than this in Lab colour may be one book


# -- 1. edges --------------------------------------------------------------------------
def line_segments(gray: np.ndarray) -> np.ndarray:
    """Straight segments as rows of (x1, y1, x2, y2, length, angle).

    ``angle`` is in degrees, 0 = horizontal, folded into [-90, 90).
    """
    long_side = max(gray.shape)
    lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
    found = lsd.detect(cv2.GaussianBlur(gray, (3, 3), 0))[0]
    if found is None:
        return np.zeros((0, 6), np.float32)
    s = found.reshape(-1, 4)
    dx, dy = s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]
    length = np.hypot(dx, dy)
    ang = (np.degrees(np.arctan2(dy, dx)) + 90) % 180 - 90
    out = np.column_stack([s, length, ang]).astype(np.float32)
    return out[length >= SEG_MIN * long_side]


def _vertical(segs: np.ndarray) -> np.ndarray:
    return segs[np.abs(np.abs(segs[:, 5]) - 90) <= ANGLE_TOL]


def _horizontal(segs: np.ndarray) -> np.ndarray:
    return segs[np.abs(segs[:, 5]) <= ANGLE_TOL]


def edge_map(shape: tuple[int, int], segs: np.ndarray) -> np.ndarray:
    m = np.zeros(shape, np.uint8)
    for x1, y1, x2, y2, *_ in segs:
        cv2.line(m, (int(round(x1)), int(round(y1))), (int(round(x2)), int(round(y2))), 255, 1)
    return m


def _lean(segs: np.ndarray, vertical: bool) -> float:
    """Length-weighted median deviation (degrees) of segments from their axis."""
    if not len(segs):
        return 0.0
    dev = segs[:, 5].copy()
    if vertical:
        dev = np.where(dev < 0, dev + 90, dev - 90)
    order = np.argsort(dev)
    w = np.cumsum(segs[order, 4])
    return float(dev[order][np.searchsorted(w, w[-1] / 2)])


# -- 2. blocks -------------------------------------------------------------------------
def _cell_density(m: np.ndarray, cell: int) -> np.ndarray:
    h, w = m.shape
    gh, gw = -(-h // cell), -(-w // cell)
    pad = np.zeros((gh * cell, gw * cell), np.float32)
    pad[:h, :w] = m > 0
    return pad.reshape(gh, cell, gw, cell).sum(axis=(1, 3))


def find_blocks(gray: np.ndarray, segs: np.ndarray) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Blocks of books as (kind, (x0, y0, x1, y1)), kind 'upright' or 'flat'."""
    h, w = gray.shape
    cell = max(8, int(round(max(h, w) * CELL)))
    vmap = edge_map((h, w), _vertical(segs))
    hmap = edge_map((h, w), _horizontal(segs))
    long_segs = segs[segs[:, 4] >= SEG_LONG * max(h, w)]
    vd = _cell_density(edge_map((h, w), _vertical(long_segs)), cell)
    hd = _cell_density(edge_map((h, w), _horizontal(long_segs)), cell)
    k = np.ones((3, 3), np.float32)
    vs, hs = cv2.filter2D(vd, -1, k), cv2.filter2D(hd, -1, k)
    floor = cell * 1.5  # at least 1.5 cells' length of edge in a 3x3 neighbourhood
    # the cell itself must hold such edges: a board between two rows is next to
    # upright books but holds none, so it stays out and the rows stay apart
    up = (vs >= DOMINANCE * hs) & (vs >= floor) & (vd > 0)
    flat = (hs >= DOMINANCE * vs) & (hs >= floor) & (hd > 0)
    plain = _plain_cells(gray, cell, up.shape)
    blocks: list[tuple[str, tuple[int, int, int, int], int]] = []
    for kind, mask in (("upright", up), ("flat", flat)):
        mask = mask & ~plain  # boards, walls and curtains have long edges but no print
        # close gaps along the row (upright) or up the pile (flat), never across boards
        k = np.ones((1, 3) if kind == "upright" else (3, 1), np.uint8)
        m = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, k)
        m = _thin_bands(m, rows=kind == "upright")
        n, lab, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=4)
        for i in range(1, n):
            x, y, bw, bh, area = stats[i]
            if area < 4 or area < FILL * bw * bh:
                continue  # a sparse tangle (a case side joined to a frame), not a block
            box = (x * cell, y * cell, min(w, (x + bw) * cell), min(h, (y + bh) * cell))
            blocks.append((kind, box, int(area)))
    out: list[tuple[str, tuple[int, int, int, int]]] = []
    for kind, box in _resolve_overlaps(blocks):
        emap = vmap if kind == "upright" else hmap
        for b in cut_block(emap, box, across_rows=kind == "upright", cell=cell):
            along = b[3] - b[1] if kind == "upright" else b[2] - b[0]
            if along >= BLOCK_MIN * max(h, w):  # shorter: lettering, not books
                out.append((kind, b))
    return out


def cut_block(
    emap: np.ndarray, box: tuple[int, int, int, int], *, across_rows: bool, cell: int
) -> list[tuple[int, int, int, int]]:
    """Split a block where its books' edges stop.

    In an upright block the vertical edges stop at each shelf board, so rows with
    almost no vertical edge are cut out. In a flat block the horizontal edges stop
    between piles standing side by side, so columns with almost none are cut out.
    Leading and trailing bands without edges are trimmed.
    """
    x0, y0, x1, y1 = box
    sub = cv2.dilate((emap[y0:y1, x0:x1] > 0).astype(np.uint8), np.ones((3, 3), np.uint8))
    if sub.size == 0:
        return []
    prof = sub.mean(axis=1 if across_rows else 0)
    prof = _smooth(prof, max(1.0, cell * 0.05))
    nz = prof[prof > 0]
    if not len(nz):
        return []
    empty = prof < GAP * float(np.median(nz))
    pieces, start = [], None
    # piles side by side can nearly touch; shelf boards are thicker
    min_gap = max(2, int(cell * (0.6 if across_rows else 0.25)))
    min_len = max(4, cell)
    i, n = 0, len(prof)
    while i < n:
        if not empty[i]:
            if start is None:
                start = i
            i += 1
            continue
        j = i
        while j < n and empty[j]:
            j += 1
        if start is not None and (j - i >= min_gap or j == n):
            pieces.append((start, i))
            start = None
        elif start is not None:
            pass  # a short dip inside the block: keep going
        i = j
    if start is not None:
        pieces.append((start, n))
    out = []
    for a, b in pieces:
        if b - a < min_len:
            continue
        out.append((x0, y0 + a, x1, y0 + b) if across_rows else (x0 + a, y0, x0 + b, y1))
    return out


def _thin_bands(mask: np.ndarray, rows: bool) -> np.ndarray:
    """Clear grid rows (upright) or columns (flat) where a component is only a thread.

    Something long and thin can join two shelves: the bars of a rack in front of
    the case, the side of the case. Where a shelf board crosses the component it
    is only that thread, a small share of its usual breadth, so it is cut there.
    """
    out = mask.copy()
    n, lab = cv2.connectedComponents(mask, connectivity=4)
    for i in range(1, n):
        comp = lab == i
        counts = comp.sum(axis=1 if rows else 0)
        nz = counts[counts > 0]
        if len(nz) < 3:
            continue
        thin = (counts > 0) & (counts < THREAD * float(np.median(nz)))
        if rows:
            out[thin[:, None] & comp] = 0
        else:
            out[thin[None, :] & comp] = 0
    return out


def _plain_cells(gray: np.ndarray, cell: int, shape: tuple[int, int]) -> np.ndarray:
    """Cells with nothing printed in them (texture below a floor)."""
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    g = cv2.blur(gx + gy, (3, 3))
    out = np.zeros(shape, bool)
    for r in range(shape[0]):
        for c in range(shape[1]):
            patch = g[r * cell : (r + 1) * cell, c * cell : (c + 1) * cell]
            if patch.size:
                # printed matter: some pixels with strong gradient that is not just one line
                out[r, c] = float(np.mean(patch > 60)) < 0.06
    return out


def _resolve_overlaps(
    blocks: list[tuple[str, tuple[int, int, int, int], int]],
) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Bounding boxes of components can overlap; the block with more cells of its
    own keeps the overlap and the other is trimmed off it."""

    def area(b):
        return max(0, b[2] - b[0]) * max(0, b[3] - b[1])

    blocks = sorted(blocks, key=lambda kb: -kb[2])
    kept: list[tuple[str, tuple[int, int, int, int]]] = []
    for kind, b, _cells in blocks:
        x0, y0, x1, y1 = b
        for _, (a0, b0, a1, b1) in kept:
            ix = min(x1, a1) - max(x0, a0)
            iy = min(y1, b1) - max(y0, b0)
            if ix <= 0 or iy <= 0:
                continue
            # cut along the axis that loses least
            cuts = []
            if y0 < b0:
                cuts.append((x0, y0, x1, b0))
            if y1 > b1:
                cuts.append((x0, b1, x1, y1))
            if x0 < a0:
                cuts.append((x0, y0, a0, y1))
            if x1 > a1:
                cuts.append((a1, y0, x1, y1))
            if not cuts:
                x0 = x1  # fully inside a bigger block
                break
            x0, y0, x1, y1 = max(cuts, key=area)
        if x1 - x0 > 0 and y1 - y0 > 0:
            kept.append((kind, (x0, y0, x1, y1)))
    return kept


# -- 3. books within a block -----------------------------------------------------------
def rectify(img: np.ndarray, quad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Warp ``quad`` (tl, tr, br, bl) to an upright rectangle; returns (image, homography
    rect->img)."""
    w = max(1, int(round(np.linalg.norm(quad[1] - quad[0]))))
    h = max(1, int(round(np.linalg.norm(quad[3] - quad[0]))))
    dst = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    out = cv2.warpPerspective(
        img, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )
    return out, np.linalg.inv(m)


def _block_quad(box: tuple[int, int, int, int], lean: float, flat: bool) -> np.ndarray:
    """The block's corners, sheared by its lean, ordered so that rectifying it turns
    its books into upright columns (a flat block is turned a quarter)."""
    x0, y0, x1, y1 = box
    t = np.tan(np.radians(lean))
    if flat:
        dy = (x1 - x0) * t / 2  # horizontal edges sloping: shift ends up/down
        tl, tr = (x0, y0 - dy), (x1, y0 + dy)
        br, bl = (x1, y1 + dy), (x0, y1 - dy)
        # rect x runs down the block (across the books), rect y along them
        return np.float32([tl, bl, br, tr])
    # a vertical edge whose angle is short of 90 degrees moves right going down
    dx = -(y1 - y0) * t / 2
    return np.float32([(x0 - dx, y0), (x1 - dx, y0), (x1 + dx, y1), (x0 + dx, y1)])


def _smooth(x: np.ndarray, sigma: float) -> np.ndarray:
    k = int(max(3, sigma * 6)) | 1
    return cv2.GaussianBlur(x.reshape(1, -1).astype(np.float32), (k, 1), sigma).ravel()


def _peaks(profile: np.ndarray, min_dist: int, thresh: float) -> list[int]:
    order = np.argsort(-profile)
    taken = np.zeros(len(profile), bool)
    peaks = []
    for i in order:
        if profile[i] < thresh:
            break
        lo, hi = max(0, i - min_dist), min(len(profile), i + min_dist + 1)
        if taken[lo:hi].any():
            continue
        taken[i] = True
        peaks.append(int(i))
    return sorted(peaks)


def _shear(m: np.ndarray, t: float) -> np.ndarray:
    """Shear so that a line leaning by slope t (x grows by t per row) about the middle
    row becomes vertical."""
    h, w = m.shape[:2]
    mat = np.float32([[1, -t, t * h / 2], [0, 1, 0]])
    return cv2.warpAffine(m, mat, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)


def column_boundaries(
    rect_bgr: np.ndarray,
    emap: np.ndarray,
    min_w: int | None = None,
    colour: bool = True,
    lean: bool = False,
) -> list[tuple[int, float]]:
    """Book boundaries in a rectified block whose books are columns, as (x at the
    middle row, slope).

    Two cues: how much of the block's height a straight edge covers along the
    boundary, and how many rows change colour across it (a low percentile, so
    lettering, which changes colour on only some rows, scores low). With ``lean``,
    each boundary may lean a few degrees on its own: books in a row fan out.
    """
    h, w = rect_bgr.shape[:2]
    cover = cv2.dilate((emap > 0).astype(np.uint8), np.ones((1, 3), np.uint8))
    diff = np.zeros((h, w), np.float32)
    if colour:
        lab = cv2.cvtColor(cv2.GaussianBlur(rect_bgr, (3, 3), 0), cv2.COLOR_BGR2LAB).astype(
            np.float32
        )
        d = max(1, int(h * 0.006))
        if w > 2 * d:
            diff[:, d:-d] = np.linalg.norm(lab[:, 2 * d :] - lab[:, : -2 * d], axis=2)
    slopes = np.tan(np.radians(np.linspace(-LEAN_MAX, LEAN_MAX, 9))) if lean else [0.0]
    best = np.full(w, -1.0, np.float32)
    best_t = np.zeros(w, np.float32)
    cthresh = None
    for t in slopes:
        sup = _smooth(_shear(cover, t).mean(axis=0), 1.0) / SUPPORT
        if colour:
            ch = _smooth(np.percentile(_shear(diff, t), 30, axis=0), max(1.0, h * 0.003))
            if cthresh is None:  # the unsheared block sets the scale
                cthresh = max(10.0, float(np.percentile(ch, 50)) * CHANGE)
            sup = sup + ch / cthresh
        better = sup > best
        best[better], best_t[better] = sup[better], t
    if lean:
        # a slope must earn its keep: something leaning nearby (an ornament, the
        # next book) can score well at an angle without being this boundary
        flat_score = _smooth(_shear(cover, 0.0).mean(axis=0), 1.0) / SUPPORT
        if colour:
            flat_score = flat_score + _smooth(
                np.percentile(diff, 30, axis=0), max(1.0, h * 0.003)
            ) / (cthresh or 1.0)
        keep = best >= LEAN_GAIN * flat_score
        best_t[~keep] = 0.0
        best[~keep] = np.maximum(flat_score[~keep], 0)
    if min_w is None:
        min_w = max(3, int(h * MIN_THICK))
    return [(x, float(best_t[x])) for x in _peaks(best, min_w // 2 + 1, 1.0)]


def _segments(
    xs: list[tuple[int, float]], width: int, min_w: int
) -> list[tuple[tuple[int, float], tuple[int, float]]]:
    """Consecutive boundaries as (left, right) pairs; the block's sides close the ends
    and pieces thinner than ``min_w`` join their neighbour."""
    inner = [(x, t) for x, t in xs if 0 < x < width - 1]
    first = (0, inner[0][1] if inner else 0.0)
    last = (width - 1, inner[-1][1] if inner else 0.0)
    cuts = [first] + inner + [last]
    segs = [(p, q) for p, q in zip(cuts, cuts[1:]) if q[0] > p[0]]
    merged: list[tuple[tuple[int, float], tuple[int, float]]] = []
    for p, q in segs:
        if merged and (q[0] - p[0] < min_w or merged[-1][1][0] - merged[-1][0][0] < min_w):
            merged[-1] = (merged[-1][0], q)
        else:
            merged.append((p, q))
    return merged


def merge_similar(rect_bgr: np.ndarray, segs: list, emap: np.ndarray) -> list:
    """Merge neighbours with the same dominant colour and no strong edge between them:
    a split inside one spine (at the edge of its lettering) has the same background
    either side."""
    if len(segs) < 2:
        return segs
    h = rect_bgr.shape[0]
    lab = cv2.cvtColor(rect_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    cover = (emap > 0).mean(axis=0)

    def colour(a: int, b: int) -> np.ndarray:
        return np.median(lab[int(h * 0.1) : int(h * 0.9), a:b].reshape(-1, 3), axis=0)

    out = [segs[0]]
    for p, q in segs[1:]:
        a, b = p[0], q[0]
        pa, pb = out[-1][0][0], out[-1][1][0]
        edge = float(cover[max(0, a - 2) : a + 3].max()) if a < len(cover) else 0.0
        if edge < SUPPORT and np.linalg.norm(colour(pa, pb) - colour(a, b)) < MERGE_DIST:
            out[-1] = (out[-1][0], q)
        else:
            out.append((p, q))
    return out


def _line_rows(cover: np.ndarray, x: int, t: float) -> np.ndarray:
    """Rows where an edge runs along the line through (x, middle row) with slope t."""
    h, w = cover.shape
    ys = np.arange(h)
    xs = np.round(x + t * (ys - h / 2)).astype(int)
    hit = np.zeros(h, bool)
    for dx in (-2, -1, 0, 1, 2):
        c = np.clip(xs + dx, 0, w - 1)
        hit |= cover[ys, c] > 0
    return ys[hit]


def _extent(
    cover: np.ndarray, lab: np.ndarray, p: tuple[int, float], q: tuple[int, float], above
) -> tuple[int, int]:
    """Rows spanned by the book between boundaries p and q, each (x, slope).

    Its side edges run at least its own length (one side may run further, where
    a taller neighbour stands against the background), so take their union. Rows at
    the top that still match ``above`` (the colour over the whole block, the back of
    the shelf) are trimmed off.
    """
    h, w = cover.shape
    rows = [_line_rows(cover, x, t) for x, t in (p, q) if 1 < x < w - 2]
    rows = np.concatenate(rows) if rows else np.zeros(0, int)
    if len(rows) < max(3, h * 0.15):
        lo, hi = 0, h - 1
    else:
        lo, hi = int(np.percentile(rows, 2)), int(np.percentile(rows, 98))
    a, b = p[0], q[0]
    if above is not None and b - a >= 2:
        strip = np.median(lab[lo : hi + 1, a:b], axis=1)
        same = np.linalg.norm(strip - above, axis=1) < 18
        run = max(2, (hi - lo) // 60)
        y = 0
        while y < len(same) * 0.6 and same[y : y + run].any():
            y += 1
        lo += max(0, y - 1)
    return lo, hi


def strip_books(
    rect_bgr: np.ndarray, emap: np.ndarray, strip: int, min_w: int
) -> list[tuple[int, int, int, int]]:
    """Books in a rectified flat block as (a, b, top, bottom), found strip by strip.

    Piles standing side by side hold books of different thicknesses, so one set of
    boundaries can't serve the whole block. Each strip across the books (a band of
    rect rows, i.e. a slice along the books' length) gets its own boundaries; a book
    is a pair of boundaries that continues, within a tolerance, through neighbouring
    strips.
    """
    h, w = rect_bgr.shape[:2]
    tracks: list[dict] = []
    open_: list[dict] = []
    for top in range(0, h, strip):
        bottom = min(h, top + strip)
        if bottom - top < strip // 2:
            break
        # a short slice of a book is mostly lettering, so only long edges count here
        xs = column_boundaries(rect_bgr[top:bottom], emap[top:bottom], min_w=min_w, colour=False)
        segs = [(a, b) for (a, _), (b, _) in _segments(xs, w, min_w)]
        k = top // strip
        for a, b in segs:
            tol = max(2, int((b - a) * 0.3))
            match = next(
                (t for t in open_ if abs(t["a"] - a) <= tol and abs(t["b"] - b) <= tol), None
            )
            if match is not None:
                match["as"].append(a)
                match["bs"].append(b)
                match["bottom"], match["last"] = bottom, k
                match["a"], match["b"] = a, b
            else:
                t = {"a": a, "b": b, "as": [a], "bs": [b], "top": top, "bottom": bottom, "last": k}
                tracks.append(t)
                open_.append(t)
        open_ = [t for t in open_ if k - t["last"] <= 1]  # a book may skip one strip (glare)
    books = [
        (int(np.median(t["as"])), int(np.median(t["bs"])), t["top"], t["bottom"], len(t["as"]))
        for t in tracks
    ]
    books = _dedupe(_join(books, strip))
    if len(books) >= 3:
        # slivers: page edges and shadows between books are much thinner and
        # shorter than the books of the same pile; a thin book runs full length
        # (a high percentile: slivers can be as many as the books)
        thick = float(np.percentile([b - a for a, b, _, _ in books], 70))
        length = float(np.percentile([t1 - t0 for _, _, t0, t1 in books], 70))
        books = [
            t
            for t in books
            if t[3] - t[2] >= 0.5 * length
            and (t[1] - t[0] >= SLIVER * thick or t[3] - t[2] >= 0.8 * length)
        ]
    return books


def _join(books: list[tuple[int, int, int, int, int]], strip: int) -> list[tuple]:
    """Join pieces of one book: same boundaries, end to end or overlapping."""
    books = sorted(books, key=lambda t: t[2])
    changed = True
    while changed:
        changed = False
        for i in range(len(books)):
            for j in range(i + 1, len(books)):
                a, b, t0, t1, n = books[i]
                c, d, u0, u1, m = books[j]
                tol = max(2, int(min(b - a, d - c) * 0.3))
                if abs(a - c) <= tol and abs(b - d) <= tol and u0 <= t1 + 2 * strip:
                    books[i] = (
                        (a * n + c * m) // (n + m),
                        (b * n + d * m) // (n + m),
                        min(t0, u0),
                        max(t1, u1),
                        n + m,
                    )
                    del books[j]
                    changed = True
                    break
            if changed:
                break
    return [b for b in books if b[4] >= 2]


def _dedupe(books: list[tuple]) -> list[tuple[int, int, int, int]]:
    """Drop a box lying mostly inside a bigger one (a lettering split of the same book)."""

    def area(t):
        return (t[1] - t[0]) * (t[3] - t[2])

    kept: list[tuple] = []
    for t in sorted(books, key=lambda t: -area(t)):
        inside = False
        for k in kept:
            ix = max(0, min(t[1], k[1]) - max(t[0], k[0]))
            iy = max(0, min(t[3], k[3]) - max(t[2], k[2]))
            if ix * iy > 0.6 * area(t):
                inside = True
                break
        if not inside:
            kept.append(t)
    return [t[:4] for t in kept]


def _plain(gray: np.ndarray) -> bool:
    """Nothing printed: bare board, wall, a paper bag."""
    if gray.size < 16:
        return True
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    detail = float(np.percentile(gx + gy, 90))
    return float(gray.std()) < 9 and detail < 40


class ClassicalSegmenter:
    name = "classical"

    def segment(self, image: np.ndarray) -> list[RegionGeom]:
        h0, w0 = image.shape[:2]
        scale = min(1.0, WORK_MAX / max(h0, w0))
        small = (
            cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            if scale < 1
            else image
        )
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        segs = line_segments(gray)
        vmap = edge_map(gray.shape, _vertical(segs))
        hmap = edge_map(gray.shape, _horizontal(segs))
        blocks = find_blocks(gray, segs)
        blocks.sort(key=lambda kb: (kb[1][1] + kb[1][3], kb[1][0]))
        regions: list[RegionGeom] = []
        for bi, (kind, box) in enumerate(blocks):
            regions += self._block(small, gray, segs, vmap, hmap, kind, box, bi, scale)
        return regions

    def _block(self, small, gray, segs, vmap, hmap, kind, box, bi, scale) -> list[RegionGeom]:
        flat = kind == "flat"
        x0, y0, x1, y1 = box
        inside = segs[
            (np.minimum(segs[:, 0], segs[:, 2]) >= x0)
            & (np.maximum(segs[:, 0], segs[:, 2]) <= x1)
            & (np.minimum(segs[:, 1], segs[:, 3]) >= y0)
            & (np.maximum(segs[:, 1], segs[:, 3]) <= y1)
        ]
        lean = _lean(_horizontal(inside) if flat else _vertical(inside), vertical=not flat)
        # edges thin out at the ends of books, so the block can stop short of them
        hs, ws = gray.shape
        pad = int(max(hs, ws) * CELL * 0.75)
        if flat:
            box = (max(0, x0 - pad), y0, min(ws, x1 + pad), y1)
        else:
            box = (x0, max(0, y0 - pad), x1, min(hs, y1 + pad))
        quad = _block_quad(box, lean, flat)
        rect, back = rectify(small, quad)
        emap, _ = rectify(hmap if flat else vmap, quad)
        rgray, _ = rectify(gray, quad)
        rh, rw = rect.shape[:2]
        if rh < 8 or rw < 4:
            return []
        long_side = max(gray.shape)
        if flat:
            # thinnest book relative to the shortest plausible book, since a flat
            # block can hold several short piles side by side
            min_w = max(3, int(long_side * BLOCK_MIN * MIN_THICK * 4))
            strip = max(6, int(long_side * BLOCK_MIN / 3))
            spans = strip_books(rect, emap, strip, min_w)
        else:
            min_w = max(3, int(rh * MIN_THICK))
            xs = column_boundaries(rect, emap, lean=LEAN_MAX > 0)
            books = merge_similar(rect, _segments(xs, rw, min_w), emap)
            cover = cv2.dilate((emap > 0).astype(np.uint8), np.ones((1, 3), np.uint8))
            lab = cv2.cvtColor(rect, cv2.COLOR_BGR2LAB).astype(np.float32)
            above = np.median(lab[: max(2, rh // 40)].reshape(-1, 3), axis=0)  # over the books
            spans = [(p, q, *_extent(cover, lab, p, q, above)) for p, q in books]
        if flat:
            spans = [((a, 0.0), (b, 0.0), top, bottom) for a, b, top, bottom in spans]
        out: list[RegionGeom] = []
        for (a, ta), (b, tb), top, bottom in spans:
            if bottom - top < (long_side * BLOCK_MIN if flat else rh * 0.2):
                continue
            m = max(1, (b - a) // 6)
            if _plain(rgray[top:bottom, a + m : max(a + m + 1, b - m)]):
                continue
            ratio = (b - a) / max(1, bottom - top)
            if flat:
                kind_r, rotation = ("spine", 0) if ratio <= COVER_RATIO else ("cover", 0)
            else:
                kind_r, rotation = ("spine", 90) if ratio <= COVER_RATIO else ("cover", 0)
            mid = rh / 2  # boundaries are (x at the middle row, slope)
            for y in (top, bottom):  # sides that would cross share one slope
                if a + ta * (y - mid) >= b + tb * (y - mid):
                    ta = tb = (ta + tb) / 2
            rq = np.float32(
                [
                    [a + ta * (top - mid), top],
                    [b + tb * (top - mid), top],
                    [b + tb * (bottom - mid), bottom],
                    [a + ta * (bottom - mid), bottom],
                ]
            )
            pts = cv2.perspectiveTransform(rq.reshape(-1, 1, 2), back).reshape(-1, 2) / scale
            extra = {"order": float(pts[:, 1].min() if flat else pts[:, 0].min())}
            if flat and kind_r == "spine":
                extra["stack"] = True
            out.append(
                RegionGeom(
                    kind=kind_r,
                    quad=_order(pts).astype(np.float32),
                    row=bi,
                    rotation=rotation,
                    extra=extra,
                )
            )
        if len(out) < 2 and not any(r.kind == "cover" for r in out):
            return []  # one lone "book" is more often a curtain fold or a door edge
        return out


def _order(pts: np.ndarray) -> np.ndarray:
    """Corners as tl, tr, br, bl in image orientation."""
    s, d = pts.sum(axis=1), pts[:, 1] - pts[:, 0]
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]])
