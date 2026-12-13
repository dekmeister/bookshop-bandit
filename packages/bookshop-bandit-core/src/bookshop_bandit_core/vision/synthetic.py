"""Synthetic shelf photos with ground truth, for tests and pipeline smoke checks.

Not a substitute for the real evaluation set: real spines are worn, glossy,
patterned and touching. Thresholds must come from labelled real photos.
"""

from __future__ import annotations

import random
from typing import Any

import cv2
import numpy as np
import zxingcpp

WORDS = [
    "Night",
    "River",
    "Glass",
    "Winter",
    "Garden",
    "Silent",
    "Empire",
    "Atlas",
    "Ocean",
    "Paper",
    "Stone",
    "Mirror",
    "Hollow",
    "Orchard",
    "Comet",
    "Lantern",
    "Harbour",
    "Echo",
    "Velvet",
    "Ember",
]


def _spine(
    w: int, h: int, colour: tuple[int, int, int], title: str, rng: random.Random
) -> np.ndarray:
    img = np.full((h, w, 3), colour, np.uint8)
    # titles run along the spine: draw horizontally on a (w x h) canvas, then rotate
    canvas = np.full((w, h, 3), colour, np.uint8)
    lum = sum(colour) / 3
    ink = (20, 20, 20) if lum > 128 else (235, 235, 235)
    scale = max(0.4, w / 40)
    cv2.putText(
        canvas,
        title,
        (int(h * 0.08), int(w * 0.65)),
        cv2.FONT_HERSHEY_DUPLEX,
        scale,
        ink,
        max(1, int(scale * 1.5)),
        cv2.LINE_AA,
    )
    img[:] = cv2.rotate(canvas, cv2.ROTATE_90_CLOCKWISE)
    cv2.rectangle(img, (0, 0), (w - 1, h - 1), tuple(max(0, c - 40) for c in colour), 1)
    band = rng.randint(int(h * 0.75), int(h * 0.85))
    cv2.rectangle(img, (1, band), (w - 2, band + max(2, h // 40)), ink, -1)
    return img


def make_shelf(
    seed: int = 0,
    rows: int = 3,
    width: int = 2400,
    row_h: int = 600,
    barcode_isbn: str | None = "9781526622426",
    cover: bool = True,
    tilt_deg: float = 0.0,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Return (BGR image, ground truth). Ground truth bboxes are in image coords."""
    rng = random.Random(seed)
    board = max(20, row_h // 12)
    height = rows * (row_h + board) + board
    img = np.full((height, width, 3), (60, 90, 130), np.uint8)  # back panel
    noise = np.random.default_rng(seed).integers(0, 12, img.shape, dtype=np.uint8)
    img = cv2.add(img, noise)
    truth: list[dict[str, Any]] = []
    for r in range(rows):
        y_board = r * (row_h + board)
        cv2.rectangle(img, (0, y_board), (width - 1, y_board + board), (40, 70, 110), -1)
        floor = y_board + board + row_h
        x = rng.randint(20, 80)
        placed_cover = not cover or r != 1
        placed_code = barcode_isbn is None or r != rows - 1
        while x < width - 60:
            if not placed_cover and x > width * 0.4:
                w, h = int(row_h * 0.62), int(row_h * 0.9)
                if x + w >= width - 10:
                    break
                face = np.full(
                    (h, w, 3),
                    (rng.randint(80, 220), rng.randint(80, 220), rng.randint(80, 220)),
                    np.uint8,
                )
                cv2.putText(
                    face,
                    "COVER",
                    (int(w * 0.1), int(h * 0.3)),
                    cv2.FONT_HERSHEY_DUPLEX,
                    2.0,
                    (20, 20, 20),
                    3,
                    cv2.LINE_AA,
                )
                img[floor - h : floor, x : x + w] = face
                truth.append({"kind": "cover", "bbox": [x, floor - h, w, h], "title": "COVER"})
                placed_cover = True
                x += w + rng.randint(0, 3)
                continue
            if not placed_code and x > width * 0.55:
                w, h = int(row_h * 0.6), int(row_h * 0.88)
                if x + w >= width - 10:
                    break
                back = np.full((h, w, 3), (235, 235, 230), np.uint8)
                code = np.array(
                    zxingcpp.create_barcode(barcode_isbn, zxingcpp.BarcodeFormat.EAN13).to_image(
                        scale=3
                    )
                )
                code = cv2.cvtColor(code, cv2.COLOR_GRAY2BGR)
                ch, cw = code.shape[:2]
                if cw > w - 20:
                    f = (w - 20) / cw
                    code = cv2.resize(code, None, fx=f, fy=f, interpolation=cv2.INTER_NEAREST)
                    ch, cw = code.shape[:2]
                back[h - ch - 30 : h - 30, 10 : 10 + cw] = code
                img[floor - h : floor, x : x + w] = back
                truth.append(
                    {
                        "kind": "cover",
                        "bbox": [x, floor - h, w, h],
                        "title": "BACK",
                        "isbn": barcode_isbn,
                    }
                )
                placed_code = True
                x += w + rng.randint(0, 3)
                continue
            w = int(row_h * rng.uniform(0.06, 0.16))
            h = int(row_h * rng.uniform(0.7, 0.95))
            if x + w >= width - 10:
                break
            colour = (rng.randint(20, 235), rng.randint(20, 235), rng.randint(20, 235))
            title = f"{rng.choice(WORDS)} {rng.choice(WORDS)}"
            img[floor - h : floor, x : x + w] = _spine(w, h, colour, title, rng)
            truth.append({"kind": "spine", "bbox": [x, floor - h, w, h], "title": title})
            x += w + rng.randint(0, 3)
    cv2.rectangle(img, (0, height - board), (width - 1, height - 1), (40, 70, 110), -1)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    if tilt_deg:
        m = cv2.getRotationMatrix2D((width / 2, height / 2), tilt_deg, 1.0)
        img = cv2.warpAffine(img, m, (width, height), borderMode=cv2.BORDER_REPLICATE)
        for t in truth:
            x, y, w, h = t["bbox"]
            pts = cv2.transform(np.float32([[[x, y], [x + w, y], [x + w, y + h], [x, y + h]]]), m)[
                0
            ]
            x0, y0 = pts.min(axis=0)
            x1, y1 = pts.max(axis=0)
            t["bbox"] = [int(x0), int(y0), int(x1 - x0), int(y1 - y0)]
    return img, truth


# -- harder scenes: one generator per failure seen on real photos -----------------------
# Each returns (BGR image, ground truth) like make_shelf. Sizes and thicknesses are
# drawn relative to the image, so the cases exercise scale-free parameters.


def _colour(rng: random.Random) -> tuple[int, int, int]:
    return (rng.randint(20, 235), rng.randint(20, 235), rng.randint(20, 235))


def _title(rng: random.Random) -> str:
    return f"{rng.choice(WORDS)} {rng.choice(WORDS)}"


def _backdrop(h: int, w: int, rng: random.Random) -> np.ndarray:
    """An out-of-focus room: large soft blobs of colour."""
    img = np.full((h, w, 3), _colour(rng), np.uint8)
    for _ in range(14):
        cx, cy = rng.randint(0, w), rng.randint(0, h)
        r = rng.randint(min(h, w) // 10, min(h, w) // 3)
        cv2.circle(img, (cx, cy), r, _colour(rng), -1)
    k = (min(h, w) // 8) | 1
    return cv2.GaussianBlur(img, (k, k), 0)


def _flat_book(length: int, thick: int, rng: random.Random) -> np.ndarray:
    """A book lying flat, spine towards the camera: a spine image turned on its side."""
    spine = _spine(thick, length, _colour(rng), _title(rng), rng)
    return cv2.rotate(spine, cv2.ROTATE_90_COUNTERCLOCKWISE)


def _put(img: np.ndarray, patch: np.ndarray, x: int, y: int) -> None:
    h, w = patch.shape[:2]
    y0, x0 = max(0, y), max(0, x)
    y1, x1 = min(img.shape[0], y + h), min(img.shape[1], x + w)
    if y1 > y0 and x1 > x0:
        img[y0:y1, x0:x1] = patch[y0 - y : y1 - y, x0 - x : x1 - x]


def _stack(
    img: np.ndarray,
    truth: list[dict[str, Any]],
    x: int,
    floor: int,
    length: int,
    top: int,
    rng: random.Random,
    thin: float,
    thick: float,
) -> None:
    """Pile flat books upwards from ``floor`` until ``top``; thickness as a fraction of length."""
    y = floor
    while True:
        t = max(6, int(length * rng.uniform(thin, thick)))
        if y - t < top:
            break
        ln = int(length * rng.uniform(0.85, 1.0))
        bx = x + rng.randint(0, max(1, length - ln))
        _put(img, _flat_book(ln, t, rng), bx, y - t)
        title = _title(rng)
        truth.append({"kind": "spine", "bbox": [bx, y - t, ln, t], "title": title})
        y -= t + rng.randint(0, 2)


def make_flat_stack(seed: int = 0, width: int = 2400, height: int = 1800):
    """One pile of books on a blurred room background, several of them thin."""
    rng = random.Random(seed)
    img = _backdrop(height, width, rng)
    truth: list[dict[str, Any]] = []
    length = int(width * rng.uniform(0.7, 0.85))
    x = (width - length) // 2
    _stack(img, truth, x, int(height * 0.95), length, int(height * 0.05), rng, 0.02, 0.09)
    return cv2.GaussianBlur(img, (3, 3), 0), truth


def _upright_row(
    img: np.ndarray,
    truth: list[dict[str, Any]],
    x0: int,
    x1: int,
    floor: int,
    row_h: int,
    rng: random.Random,
    short: float = 0.7,
) -> None:
    x = x0
    while True:
        w = int(row_h * rng.uniform(0.06, 0.16))
        h = int(row_h * rng.uniform(short, 0.95))
        if x + w >= x1:
            break
        title = _title(rng)
        img[floor - h : floor, x : x + w] = _spine(w, h, _colour(rng), title, rng)
        truth.append({"kind": "spine", "bbox": [x, floor - h, w, h], "title": title})
        x += w + rng.randint(0, 3)


def make_cluttered_shelf(seed: int = 0, rows: int = 3, width: int = 2400, row_h: int = 520):
    """Upright rows seen from slightly above, so bare board shows in front of the books;
    ornaments stand in front of some spines and a large plain object fills a gap."""
    rng = random.Random(seed)
    board = max(20, row_h // 12)
    front = int(row_h * rng.uniform(0.25, 0.4))  # board surface between books and edge
    height = rows * (row_h + front + board) + board
    img = np.full((height, width, 3), (150, 160, 165), np.uint8)
    img = cv2.add(img, np.random.default_rng(seed).integers(0, 10, img.shape, dtype=np.uint8))
    truth: list[dict[str, Any]] = []
    for r in range(rows):
        y = r * (row_h + front + board)
        cv2.rectangle(img, (0, y), (width - 1, y + board), (200, 205, 205), -1)
        floor = y + board + row_h
        cv2.rectangle(img, (0, floor), (width - 1, floor + front), (185, 190, 192), -1)
        gap = (int(width * rng.uniform(0.2, 0.6)), 0)
        gap = (gap[0], gap[0] + int(row_h * 0.9))
        _upright_row(img, truth, 30, gap[0], floor, row_h, rng, short=0.45)
        _upright_row(img, truth, gap[1] + 4, width - 30, floor, row_h, rng, short=0.45)
        # the plain object (a paper bag): flat colour, a little crumpled texture
        bag = np.full((int(row_h * 0.95), gap[1] - gap[0], 3), (90, 140, 185), np.uint8)
        bag = cv2.add(bag, np.random.default_rng(seed + r).integers(0, 18, bag.shape, np.uint8))
        _put(img, cv2.GaussianBlur(bag, (9, 9), 0), gap[0], floor - bag.shape[0])
        for _ in range(rng.randint(2, 4)):  # ornaments on the board, in front of the spines
            cx = rng.randint(int(width * 0.05), int(width * 0.95))
            ax, ay = int(row_h * rng.uniform(0.1, 0.25)), int(row_h * rng.uniform(0.12, 0.3))
            cy = floor + front // 3 - ay
            cv2.ellipse(img, (cx, cy), (ax, ay), 0, 0, 360, _colour(rng), -1)
            cv2.ellipse(img, (cx, cy), (ax // 2, ay // 3), 0, 0, 360, _colour(rng), -1)
    cv2.rectangle(img, (0, height - board), (width - 1, height - 1), (200, 205, 205), -1)
    truth = [t for t in truth if _visible(img, t)]
    return cv2.GaussianBlur(img, (3, 3), 0), truth


def _visible(img: np.ndarray, t: dict[str, Any]) -> bool:
    return t["bbox"][2] > 0 and t["bbox"][3] > 0


def make_perspective_shelf(seed: int = 0, bars: int = 3):
    """A make_shelf case with low-contrast boards, photographed off-axis (keystone
    perspective) through thin vertical bars, as behind a drying rack."""
    rng = random.Random(seed)
    img, truth = make_shelf(seed=seed, rows=3, barcode_isbn=None, cover=False)
    h, w = img.shape[:2]
    # low-contrast boards: pull the board colour towards the back panel
    board_mask = cv2.inRange(img, (30, 60, 100), (50, 80, 120))
    img[board_mask > 0] = (55, 85, 125)
    for _ in range(bars):
        x = rng.randint(int(w * 0.1), int(w * 0.9))
        bw = max(6, w // 120)
        cv2.rectangle(img, (x, 0), (x + bw, h - 1), (200, 200, 205), -1)
        cv2.line(img, (x + bw // 3, 0), (x + bw // 3, h - 1), (240, 240, 245), max(1, bw // 4))
    d = w * rng.uniform(0.02, 0.04)
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([[d, d * 0.6], [w - d * 0.3, 0], [w, h], [0, h - d * 0.4]])
    m = cv2.getPerspectiveTransform(src, dst)
    img = cv2.warpPerspective(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
    for t in truth:
        x, y, bw, bh = t["bbox"]
        pts = cv2.perspectiveTransform(
            np.float32([[[x, y], [x + bw, y], [x + bw, y + bh], [x, y + bh]]]), m
        )[0]
        x0, y0 = pts.min(axis=0)
        x1, y1 = pts.max(axis=0)
        t["bbox"] = [int(x0), int(y0), int(x1 - x0), int(y1 - y0)]
    return img, truth


def _frame(img: np.ndarray, x: int, y: int, w: int, h: int, rng: random.Random) -> None:
    """A picture frame: a moulding with a busy photo inside. Not a book."""
    cv2.rectangle(img, (x, y), (x + w, y + h), _colour(rng), -1)
    m = max(6, min(w, h) // 8)
    inner = np.random.default_rng(rng.randint(0, 10**6)).integers(0, 255, (h - 2 * m, w - 2 * m, 3))
    inner = cv2.GaussianBlur(inner.astype(np.uint8), (15, 15), 0)
    _put(img, inner, x + m, y + m)


def make_stack_columns(seed: int = 0, width: int = 2400, row_h: int = 560):
    """Two shelves of short flat stacks side by side, with picture frames standing in
    front of the lower shelf and on top of the case."""
    rng = random.Random(seed)
    board = max(20, row_h // 14)
    top_space = int(row_h * 0.6)
    height = top_space + 2 * (row_h + board) + board
    img = np.full((height, width, 3), (35, 32, 30), np.uint8)
    img[:top_space] = _backdrop(top_space, width, rng)
    truth: list[dict[str, Any]] = []
    for r in range(2):
        y = top_space + r * (row_h + board)
        cv2.rectangle(img, (0, y), (width - 1, y + board), (25, 22, 20), -1)
        floor = y + board + row_h
        x = int(width * 0.04)
        while x < width * 0.9:
            length = int(width * rng.uniform(0.2, 0.28))
            if x + length > width * 0.97:
                break
            _stack(img, truth, x, floor, length, y + board + int(row_h * 0.08), rng, 0.04, 0.12)
            x += length + rng.randint(5, 25)
    cv2.rectangle(img, (0, height - board), (width - 1, height - 1), (25, 22, 20), -1)
    fw, fh = int(width * 0.18), int(row_h * 0.75)
    frames = [(int(width * 0.08), top_space - fh + 10, fw, fh)]
    floor = height - board
    for _ in range(2):
        fx = rng.randint(int(width * 0.1), int(width * 0.75))
        frames.append((fx, floor - int(row_h * 0.85), fw, int(row_h * 0.85)))
    for f in frames:
        _frame(img, *f, rng)
    truth = [t for t in truth if not _hidden(t["bbox"], frames)]
    return cv2.GaussianBlur(img, (3, 3), 0), truth


def _hidden(b: list[int], frames: list[tuple[int, int, int, int]]) -> bool:
    """A book mostly behind a frame is not labelled (it can't be read)."""
    x, y, w, h = b
    for fx, fy, fw, fh in frames:
        ix = max(0, min(x + w, fx + fw) - max(x, fx))
        iy = max(0, min(y + h, fy + fh) - max(y, fy))
        if ix * iy > 0.4 * w * h:
            return True
    return False


def make_mixed_shelf(seed: int = 0, rows: int = 2, width: int = 2400, row_h: int = 600):
    """Upright books and a flat stack on the same shelf."""
    rng = random.Random(seed)
    board = max(20, row_h // 12)
    height = rows * (row_h + board) + board
    img = np.full((height, width, 3), (60, 90, 130), np.uint8)
    img = cv2.add(img, np.random.default_rng(seed).integers(0, 12, img.shape, dtype=np.uint8))
    truth: list[dict[str, Any]] = []
    for r in range(rows):
        y = r * (row_h + board)
        cv2.rectangle(img, (0, y), (width - 1, y + board), (40, 70, 110), -1)
        floor = y + board + row_h
        length = int(row_h * rng.uniform(0.9, 1.3))
        sx = rng.randint(int(width * 0.1), int(width * 0.9) - length)
        _upright_row(img, truth, 40, sx - 10, floor, row_h, rng)
        _stack(img, truth, sx, floor, length, y + board + int(row_h * 0.15), rng, 0.04, 0.12)
        _upright_row(img, truth, sx + length + 10, width - 40, floor, row_h, rng)
    cv2.rectangle(img, (0, height - board), (width - 1, height - 1), (40, 70, 110), -1)
    return cv2.GaussianBlur(img, (3, 3), 0), truth


CASES = {
    "flat_stack": make_flat_stack,
    "cluttered_shelf": make_cluttered_shelf,
    "perspective_shelf": make_perspective_shelf,
    "stack_columns": make_stack_columns,
    "mixed_shelf": make_mixed_shelf,
}
