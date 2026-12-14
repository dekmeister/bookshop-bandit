"""Cut a photo into overlapping tiles, each framed by a ruler labelled in full-photo pixels.

The reader reports coordinates off the ruler, so they are in the photo's frame whatever
size the image reaches it at: no tile offsets or scale factors to get wrong downstream.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# Defaults sized for Claude's high-resolution image tier (2576 px long edge, ~4784 visual
# tokens, where an image costs ceil(w/28) * ceil(h/28)): a 1832 px tile plus a 48 px ruler
# border is 1928 px square, 69 * 69 = 4761 tokens, so it reaches the model unscaled.
# The overlap has to be at least the longest spine (about 900 photo px on a phone photo of a
# bookcase), or some books are cut in every tile. MAX_SIDE scales a 12 MP photo down just
# enough for that overlap to still fit in 2 x 3 tiles.
TILE = 1832
OVERLAP = 846
PAD = 48
MAX_SIDE = 3750  # photos larger than this are scaled down for tiling (coordinates are not)


@dataclass
class Tile:
    name: str
    x0: int  # bounds in full-photo pixels
    y0: int
    x1: int
    y1: int

    def bounds(self) -> dict[str, int]:
        return {"x0": self.x0, "y0": self.y0, "x1": self.x1, "y1": self.y1}

    def contains(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1


def spans(n: int, size: int, overlap: int) -> list[tuple[int, int]]:
    """Evenly spaced windows of ``size`` over ``n`` that overlap by at least ``overlap``."""
    if n <= size:
        return [(0, n)]
    k = math.ceil((n - overlap) / (size - overlap))
    stride = (n - size) / (k - 1)
    return [(round(i * stride), round(i * stride) + size) for i in range(k)]


def layout(
    width: int,
    height: int,
    *,
    tile: int = TILE,
    overlap: int = OVERLAP,
    max_side: int = MAX_SIDE,
) -> tuple[list[Tile], float]:
    """Tiles in full-photo pixels, and the scale (<= 1) they are rendered at."""
    if overlap * 2 >= tile:
        raise ValueError("overlap must be less than half the tile size")
    scale = min(1.0, max_side / max(width, height))
    # tile and overlap are rendered pixels; in photo pixels they grow as the photo shrinks
    t, o = round(tile / scale), round(overlap / scale)
    tiles = []
    for r, (y0, y1) in enumerate(spans(height, t, o)):
        for c, (x0, x1) in enumerate(spans(width, t, o)):
            tiles.append(Tile(f"r{r}c{c}", x0, y0, x1, y1))
    return tiles, scale


def _step(scale: float) -> int:
    """Photo pixels between labelled ticks: a round number about 200 rendered pixels apart."""
    raw = 200 / scale
    mag = 10 ** math.floor(math.log10(raw))
    return next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw * 0.75)


def render(image: Image.Image, tile: Tile, scale: float, pad: int = PAD) -> Image.Image:
    """The tile with a white ruler border labelled in full-photo pixels."""
    crop = image.crop((tile.x0, tile.y0, tile.x1, tile.y1))
    if scale < 1:
        crop = crop.resize(
            (round(crop.width * scale), round(crop.height * scale)), Image.Resampling.LANCZOS
        )
    w, h = crop.size
    out = Image.new("RGB", (w + 2 * pad, h + 2 * pad), "white")
    out.paste(crop, (pad, pad))
    d = ImageDraw.Draw(out)
    font = ImageFont.load_default(size=max(14, pad // 2 - 2))
    step = _step(scale)
    minor = step / 2

    def ticks(lo: int, hi: int):
        v = math.ceil(lo / minor) * minor
        while v <= hi:
            yield v, (v % step) < 1e-6
            v += minor

    for gx, major in ticks(tile.x0, tile.x1):
        px = pad + (gx - tile.x0) * scale
        ln = 14 if major else 7
        d.line([(px, pad - ln), (px, pad)], fill="black", width=2)
        d.line([(px, pad + h), (px, pad + h + ln)], fill="black", width=2)
        if major:
            label = str(int(gx))
            d.text((px, 2), label, fill="red", font=font, anchor="mt")
            d.text((px, pad + h + pad - 2), label, fill="red", font=font, anchor="mb")
    for gy, major in ticks(tile.y0, tile.y1):
        py = pad + (gy - tile.y0) * scale
        ln = 14 if major else 7
        d.line([(pad - ln, py), (pad, py)], fill="black", width=2)
        d.line([(pad + w, py), (pad + w + ln, py)], fill="black", width=2)
        if major:
            label = str(int(gy))
            # labels run along the side so long numbers fit in a narrow border
            for x in (pad // 2, pad + w + pad // 2):
                txt = Image.new("RGBA", (pad * 3, pad), (0, 0, 0, 0))
                ImageDraw.Draw(txt).text(
                    (pad * 1.5, pad / 2), label, fill="red", font=font, anchor="mm"
                )
                txt = txt.rotate(90, expand=True)
                out.paste(txt, (int(x - txt.width / 2), int(py - txt.height / 2)), txt)
    return out


def render_layout(image: Image.Image, tiles: list[Tile], path: Path, max_side: int = 1600) -> None:
    """The whole photo with the tile grid drawn on, for people checking what was sent."""
    f = min(1.0, max_side / max(image.size))
    small = image.resize((round(image.width * f), round(image.height * f)))
    d = ImageDraw.Draw(small)
    font = ImageFont.load_default(size=28)
    colours = [(230, 25, 75), (60, 180, 75), (0, 130, 200), (245, 130, 48), (145, 30, 180)]
    for n, t in enumerate(tiles):
        c = colours[n % len(colours)]
        box = [t.x0 * f + 2 * (n % 3), t.y0 * f + 2 * (n % 3), t.x1 * f - 2, t.y1 * f - 2]
        d.rectangle(box, outline=c, width=3)
        d.text((box[0] + 6, box[1] + 4), t.name, fill=c, font=font)
    small.save(path, quality=88)


def as_array(quad: list[list[float]]) -> np.ndarray:
    return np.asarray(quad, dtype=np.float64).reshape(4, 2)
