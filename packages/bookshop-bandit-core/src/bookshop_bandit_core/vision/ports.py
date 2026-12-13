"""Vision ports: Segmenter and TextReader. Classical OpenCV is the default;
learned backends (bookshop-bandit[vision-ml]) plug in without changing callers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np


@dataclass
class RegionGeom:
    kind: str  # spine | cover | barcode
    quad: np.ndarray  # 4x2 float32, original image coords: tl, tr, br, bl
    row: int
    rotation: int = 90  # degrees clockwise applied to the crop for reading (0 for covers)
    crop: np.ndarray | None = None  # upright, reading orientation
    ocr_text: str = ""
    ocr_confidence: float | None = None
    barcode: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def bbox(self) -> list[int]:
        x0, y0 = self.quad.min(axis=0)
        x1, y1 = self.quad.max(axis=0)
        return [int(round(x0)), int(round(y0)), int(round(x1 - x0)), int(round(y1 - y0))]


class Segmenter(Protocol):
    name: str

    def segment(self, image: np.ndarray) -> list[RegionGeom]:
        """Regions with quads in image coordinates (crops are cut by the pipeline)."""
        ...


class TextReader(Protocol):
    name: str

    def read(self, image: np.ndarray) -> tuple[str, float]:
        """Return (text, confidence 0..1) for an upright crop."""
        ...
