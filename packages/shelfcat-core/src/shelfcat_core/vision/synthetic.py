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
