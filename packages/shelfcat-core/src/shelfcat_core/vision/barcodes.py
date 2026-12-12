"""Barcode hints with zxing-cpp: whole image, overlapping tiles, and every crop."""

from __future__ import annotations

import cv2
import numpy as np
import zxingcpp

from ..isbn import normalise_isbn


def _read(img: np.ndarray, dx: int = 0, dy: int = 0) -> list[tuple[str, np.ndarray]]:
    out = []
    try:
        results = zxingcpp.read_barcodes(img)
    except Exception:  # noqa: BLE001 - a decoder failure is just "no hint"
        return out
    for r in results:
        p = r.position
        pts = np.float32(
            [
                [p.top_left.x, p.top_left.y],
                [p.top_right.x, p.top_right.y],
                [p.bottom_right.x, p.bottom_right.y],
                [p.bottom_left.x, p.bottom_left.y],
            ]
        )
        pts += np.float32([dx, dy])
        if r.text:
            out.append((r.text, pts))
    return out


def scan_image(img: np.ndarray, tile: int = 1600) -> list[tuple[str, np.ndarray]]:
    """Find EAN/ISBN barcodes anywhere. Returns (text, quad) de-duplicated by text."""
    found = _read(img)
    h, w = img.shape[:2]
    if max(h, w) > tile:
        step = tile // 2
        for y in range(0, max(1, h - step), step):
            for x in range(0, max(1, w - step), step):
                found += _read(img[y : y + tile, x : x + tile], x, y)
    seen: dict[str, np.ndarray] = {}
    for text, quad in found:
        seen.setdefault(text, quad)
    return list(seen.items())


def scan_crop(crop: np.ndarray) -> str | None:
    for img in (crop, cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE)):
        for text, _ in _read(img):
            return text
    return None


def best_code(codes: list[str]) -> str | None:
    """Prefer an ISBN over any other code."""
    for c in codes:
        if normalise_isbn(c):
            return c
    return codes[0] if codes else None
