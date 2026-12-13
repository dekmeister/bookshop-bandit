"""Text readers. OCR output is a hint for the LLM, never a decision."""

from __future__ import annotations

import os
import shutil
import subprocess

import cv2
import numpy as np

from ..plugins import register_builtin

register_builtin(
    "bookshop_bandit.text_readers", "tesseract", "bookshop_bandit_core.vision.ocr:TesseractReader"
)
register_builtin(
    "bookshop_bandit.text_readers", "none", "bookshop_bandit_core.vision.ocr:NullReader"
)
register_builtin(
    "bookshop_bandit.text_readers", "rapidocr", "bookshop_bandit_core.vision.ocr:RapidOCRReader"
)
register_builtin(
    "bookshop_bandit.segmenters",
    "classical",
    "bookshop_bandit_core.vision.classical:ClassicalSegmenter",
)


class NullReader:
    name = "none"

    def read(self, image: np.ndarray) -> tuple[str, float]:
        return "", 0.0


class TesseractReader:
    name = "tesseract"

    def __init__(self, binary: str | None = None, lang: str = "eng"):
        self.binary = binary or shutil.which("tesseract")
        self.lang = lang

    @property
    def available(self) -> bool:
        return bool(self.binary)

    def _run(self, image: np.ndarray) -> list[tuple[int, str, float]]:
        """(top_y, word, confidence) for each recognised word."""
        if not self.binary:
            return []
        ok, png = cv2.imencode(".png", image)
        if not ok:
            return []
        env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
        try:
            proc = subprocess.run(
                [self.binary, "stdin", "stdout", "--psm", "6", "-l", self.lang, "tsv"],
                input=png.tobytes(),
                capture_output=True,
                timeout=120,
                env=env,
            )
        except (subprocess.TimeoutExpired, OSError):
            return []
        out = []
        for line in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
            cols = line.split("\t")
            if len(cols) < 12:
                continue
            try:
                top, height, conf = int(cols[7]), int(cols[9]), float(cols[10])
            except ValueError:
                continue
            text = cols[11].strip()
            if conf >= 0 and text:
                out.append((top + height // 2, text, conf))
        return out

    @staticmethod
    def _prepare(image: np.ndarray, height: int = 64) -> np.ndarray:
        f = height / max(1, image.shape[0])
        img = cv2.resize(
            image, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC if f > 1 else cv2.INTER_AREA
        )
        return img[:, :2400]

    def read(self, image: np.ndarray) -> tuple[str, float]:
        return self.read_many([image])[0]

    def read_many(self, images: list[np.ndarray], batch: int = 25) -> list[tuple[str, float]]:
        """Stack crops into one tall image per batch: one tesseract process per batch."""
        results: list[tuple[str, float]] = []
        gap = 40
        for s in range(0, len(images), batch):
            tiles = [self._prepare(im) for im in images[s : s + batch]]
            width = max(t.shape[1] for t in tiles) + 2 * gap
            spans, rows, y = [], [], 0
            for t in tiles:
                canvas = np.full((t.shape[0] + gap, width, 3), 255, np.uint8)
                canvas[gap // 2 : gap // 2 + t.shape[0], gap : gap + t.shape[1]] = t
                rows.append(canvas)
                spans.append((y, y + canvas.shape[0]))
                y += canvas.shape[0]
            words = self._run(np.vstack(rows))
            for y0, y1 in spans:
                mine = [(w, c) for cy, w, c in words if y0 <= cy < y1]
                if mine:
                    results.append(
                        (
                            " ".join(w for w, _ in mine),
                            round(float(np.mean([c for _, c in mine])) / 100, 3),
                        )
                    )
                else:
                    results.append(("", 0.0))
        return results


class RapidOCRReader:
    name = "rapidocr"

    def __init__(self):
        from rapidocr_onnxruntime import RapidOCR  # optional dependency

        self.engine = RapidOCR()

    def read(self, image: np.ndarray) -> tuple[str, float]:
        result, _ = self.engine(image)
        if not result:
            return "", 0.0
        texts = [r[1] for r in result]
        confs = [float(r[2]) for r in result]
        return " ".join(texts), round(float(np.mean(confs)), 3)


def read_many(reader, images: list[np.ndarray]) -> list[tuple[str, float]]:
    if hasattr(reader, "read_many"):
        return reader.read_many(images)
    return [reader.read(im) for im in images]


def _quality(text: str, conf: float) -> float:
    return conf * min(1.0, len(text.replace(" ", "")) / 6)


def read_spines(reader, crops_tall: list[np.ndarray]) -> list[tuple[str, float, int]]:
    """Spine titles run either way: read every crop at 90° and 270°, keep the better."""
    cw = read_many(reader, [cv2.rotate(c, cv2.ROTATE_90_CLOCKWISE) for c in crops_tall])
    ccw = read_many(reader, [cv2.rotate(c, cv2.ROTATE_90_COUNTERCLOCKWISE) for c in crops_tall])
    out = []
    for (t1, c1), (t2, c2) in zip(cw, ccw):
        out.append((t1, c1, 90) if _quality(t1, c1) >= _quality(t2, c2) else (t2, c2, 270))
    return out
