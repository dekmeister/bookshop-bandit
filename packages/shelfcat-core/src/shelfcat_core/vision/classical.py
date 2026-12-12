"""Classical OpenCV segmentation: shelf boards -> rectified rows -> spine boundaries.

Geometry only; reading is the LLM's job. Parameters are fractions of row height
so they hold across photo resolutions. Tune against the evaluation set.
"""

from __future__ import annotations

import cv2
import numpy as np

from .ports import RegionGeom

WORK_MAX = 1600  # analysis resolution (long side)


def estimate_skew(gray: np.ndarray) -> float:
    """Median deviation from vertical of long near-vertical edges (spine sides), in degrees."""
    h, w = gray.shape
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 120)
    lines = cv2.HoughLinesP(
        edges,
        1,
        np.pi / 720,
        threshold=int(h * 0.05),
        minLineLength=int(h * 0.08),
        maxLineGap=int(h * 0.01),
    )
    angles = []
    for x1, y1, x2, y2 in (lines.reshape(-1, 4) if lines is not None else []):
        dx, dy = x2 - x1, y2 - y1
        if dy == 0:
            continue
        if dy < 0:
            dx, dy = -dx, -dy
        ang = np.degrees(np.arctan2(dx, dy))
        if abs(ang) <= 15:
            angles.append(ang)
    return float(np.median(angles)) if len(angles) >= 5 else 0.0


def find_boards(gray: np.ndarray) -> list[float]:
    """y positions of shelf-board edges in a deskewed image: rows where a horizontal
    edge runs across most of the width (book bottoms meet the board, board meets panel)."""
    h, w = gray.shape
    gy = np.abs(cv2.Sobel(cv2.GaussianBlur(gray, (5, 5), 0), cv2.CV_32F, 0, 1, ksize=3))
    mask = (gy > 40).astype(np.uint8)
    mask = cv2.dilate(mask, np.ones((5, 1), np.uint8))  # tolerate 2px of residual tilt
    # keep only long horizontal runs: lettering and single book tops don't survive
    run = max(9, int(w * 0.04))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, run), np.uint8))
    frac = mask.mean(axis=1)
    hits = np.where(frac > 0.45)[0]
    ys, run = [], []
    for y in hits:
        if run and y - run[-1] > 3:
            ys.append(float(np.mean(run)))
            run = []
        run.append(y)
    if run:
        ys.append(float(np.mean(run)))
    return ys


def find_rows(gray: np.ndarray) -> list[tuple[float, float]]:
    """(top, bottom) of each shelf row in a deskewed image."""
    h, _w = gray.shape
    lines = [0.0] + find_boards(gray) + [float(h - 1)]
    min_h = h * 0.08
    return [(a, b) for a, b in zip(lines, lines[1:]) if b - a >= min_h]


def _rect_size(quad: np.ndarray) -> tuple[int, int]:
    wtop = np.linalg.norm(quad[1] - quad[0])
    hleft = np.linalg.norm(quad[3] - quad[0])
    return max(1, int(round(wtop))), max(1, int(round(hleft)))


def rectify(img: np.ndarray, quad: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Warp ``quad`` to an upright rectangle; returns (image, homography rect->img)."""
    w, h = _rect_size(quad)
    dst = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    out = cv2.warpPerspective(
        img, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )
    return out, np.linalg.inv(m)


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


def spine_boundaries(row_bgr: np.ndarray) -> tuple[list[int], np.ndarray]:
    """x positions of spine boundaries in a rectified row, plus the boundary profile.

    For each column, the colour difference between a few pixels left and right is
    taken per image row and summarised with a low percentile across rows. A real
    spine edge differs on nearly every row; lettering only on some, so it scores low.
    """
    h, w = row_bgr.shape[:2]
    band = row_bgr[int(h * 0.45) : int(h * 0.97)]  # books stand on the board: use the lower band
    lab = cv2.cvtColor(cv2.GaussianBlur(band, (3, 3), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
    d = max(1, int(h * 0.006))
    diff = np.zeros((band.shape[0], w), np.float32)
    diff[:, d:-d] = np.linalg.norm(lab[:, 2 * d :] - lab[:, : -2 * d], axis=2)
    profile = np.percentile(diff, 25, axis=0)
    profile = _smooth(profile, sigma=max(1.0, h * 0.003))
    min_w = max(3, int(h * 0.035))
    thresh = max(8.0, float(np.percentile(profile, 50)) * 2.5)
    return _peaks(profile, min_w // 2 + 1, thresh), profile


def segments_from_boundaries(xs: list[int], width: int, row_h: int) -> list[tuple[int, int]]:
    cuts = [0] + [x for x in xs if 0 < x < width - 1] + [width - 1]
    segs = [(a, b) for a, b in zip(cuts, cuts[1:]) if b > a]
    min_w = max(3, int(row_h * 0.035))
    merged: list[tuple[int, int]] = []
    for a, b in segs:
        if merged and (b - a < min_w or merged[-1][1] - merged[-1][0] < min_w):
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


def merge_similar(
    rect_bgr: np.ndarray, segs: list[tuple[int, int]], dist: float = 12.0
) -> list[tuple[int, int]]:
    """Merge neighbours with the same dominant colour: a split inside one spine
    (usually at the edge of its lettering) leaves the same background either side."""
    if len(segs) < 2:
        return segs
    h = rect_bgr.shape[0]
    lab = cv2.cvtColor(rect_bgr[int(h * 0.45) : int(h * 0.97)], cv2.COLOR_BGR2LAB).astype(
        np.float32
    )

    def colour(a: int, b: int) -> np.ndarray:
        return np.median(lab[:, a:b].reshape(-1, 3), axis=0)

    out = [segs[0]]
    for a, b in segs[1:]:
        pa, pb = out[-1]
        if np.linalg.norm(colour(pa, pb) - colour(a, b)) < dist:
            out[-1] = (pa, b)
        else:
            out.append((a, b))
    return out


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
        hs, ws = gray.shape
        skew = estimate_skew(gray)
        rot = cv2.getRotationMatrix2D((ws / 2, hs / 2), -skew, 1.0)  # deskewed = rot @ small
        inv = cv2.invertAffineTransform(rot)
        deskewed = cv2.warpAffine(gray, rot, (ws, hs), borderMode=cv2.BORDER_REPLICATE)
        regions: list[RegionGeom] = []
        for row_i, (top, bottom) in enumerate(find_rows(deskewed)):
            dq = np.float32([[0, top], [ws - 1, top], [ws - 1, bottom], [0, bottom]])
            quad = cv2.transform(dq.reshape(-1, 1, 2), inv).reshape(-1, 2).astype(np.float32)
            rect, back = rectify(small, quad)
            rh, rw = rect.shape[:2]
            xs, _profile = spine_boundaries(rect)
            segs = merge_similar(rect, segments_from_boundaries(xs, rw, rh))
            energies = []
            rgray = cv2.cvtColor(rect, cv2.COLOR_BGR2GRAY)
            gx = np.abs(cv2.Sobel(rgray, cv2.CV_32F, 1, 0, ksize=3))
            gy = np.abs(cv2.Sobel(rgray, cv2.CV_32F, 0, 1, ksize=3))
            for a, b in segs:
                inner = slice(a + max(1, (b - a) // 6), max(a + 2, b - max(1, (b - a) // 6)))
                energies.append(
                    float(rgray[int(rh * 0.3) :, inner].std()) + float(gx[:, inner].mean()) * 0.2
                )
            floor = 0.35 * float(np.median(energies)) if energies else 0
            for (a, b), e in zip(segs, energies):
                if e < floor:
                    continue  # empty shelf space
                width = b - a
                kind, rotation = "spine", 90
                ratio = width / rh
                if ratio > 0.45:
                    sub = slice(a, b)
                    if gy[:, sub].mean() > gx[:, sub].mean() * 1.3 and ratio > 0.6:
                        regions += self._stack(rect, back, a, b, row_i, scale)
                        continue
                    kind, rotation = "cover", 0
                top_px = self._top_of_books(rect, a, b)
                rq = np.float32([[a, top_px], [b, top_px], [b, rh - 1], [a, rh - 1]])
                regions.append(
                    RegionGeom(
                        kind=kind,
                        quad=self._to_image(rq, back, scale),
                        row=row_i,
                        rotation=rotation,
                    )
                )
        return regions

    @staticmethod
    def _top_of_books(rect_bgr: np.ndarray, a: int, b: int) -> int:
        """Trim empty space above a short book: first row whose colour leaves the
        background seen at the top of the row (just under the board above)."""
        strip = cv2.cvtColor(rect_bgr[:, a:b], cv2.COLOR_BGR2LAB).astype(np.float32)
        h = strip.shape[0]
        if h < 10 or strip.shape[1] < 2:
            return 0
        rows = np.median(strip, axis=1)
        bg = np.median(rows[: max(2, h // 30)], axis=0)
        dist = np.linalg.norm(rows - bg, axis=1)
        changed = dist > 18
        run = max(3, h // 60)
        for y in range(h - run):
            if changed[y : y + run].all():
                return max(0, min(y - 2, int(h * 0.5)))
        return 0

    def _stack(self, rect, back, a, b, row_i, scale) -> list[RegionGeom]:
        """A horizontal stack: split by horizontal boundaries, crops read unrotated."""
        sub = rect[:, a:b]
        rotated = cv2.rotate(sub, cv2.ROTATE_90_CLOCKWISE)  # treat stack layers as columns
        xs, _ = spine_boundaries(rotated)
        segs = segments_from_boundaries(xs, rotated.shape[1], rotated.shape[0])
        out = []
        h = rect.shape[0]
        for s0, s1 in segs:
            # rotated column x maps back to rect row y = h - 1 - x
            y0, y1 = h - 1 - s1, h - 1 - s0
            rq = np.float32([[a, y0], [b, y0], [b, y1], [a, y1]])
            out.append(
                RegionGeom(
                    kind="spine",
                    quad=self._to_image(rq, back, scale),
                    row=row_i,
                    rotation=0,
                    extra={"stack": True},
                )
            )
        return out

    @staticmethod
    def _to_image(rq: np.ndarray, back: np.ndarray, scale: float) -> np.ndarray:
        pts = cv2.perspectiveTransform(rq.reshape(-1, 1, 2), back).reshape(-1, 2)
        return (pts / scale).astype(np.float32)
