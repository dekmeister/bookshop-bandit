"""`bookshop-bandit vision prep`: one shelf photo -> numbered regions, legible crops, hints.

Stages: normalise (EXIF orientation, metadata stripped, SHA-256, stored), shelf
rows, regions per row, OCR hints, barcodes, outputs (overview.jpg, sheets/,
crops/, manifest.json). Classical CV does the geometry; the LLM reads.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from importlib import resources
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps

from .. import locations, tasks, timeutil
from ..app import App
from ..errors import UsageError
from ..ids import uuid7
from ..plugins import load
from . import ocr  # noqa: F401 - registers built-in readers and segmenters
from . import redact
from .barcodes import best_code, scan_crop, scan_image
from .ports import RegionGeom

ALLOWED_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
MANIFEST_VERSION = 1


# -- 1. normalise ------------------------------------------------------------------------
def _taken_at(img: Image.Image) -> str | None:
    try:
        exif = img.getexif()
        raw = exif.get_ifd(0x8769).get(36867) or exif.get(306)
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    try:
        date, time_ = str(raw).strip().split(" ")
        return f"{date.replace(':', '-')}T{time_}"
    except ValueError:
        return None


def normalise_photo(
    app: App, src: Path, *, source: str = "cli", location_id: str | None = None
) -> tuple[dict[str, Any], bool]:
    """Store the photo (orientation applied, metadata stripped). Returns (row, is_new).
    A known photo whose stored file is missing is stored again."""
    src = Path(src)
    if src.suffix.lower() not in ALLOWED_SUFFIXES:
        raise UsageError(f"unsupported photo type {src.suffix}; use JPEG, PNG or HEIC")
    data = src.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    existing = app.db.one("SELECT * FROM photos WHERE sha256 = ?", (sha,))
    if existing and (app.root / existing["path"]).exists():
        return dict(existing), False
    if src.suffix.lower() in (".heic", ".heif"):
        try:
            from pillow_heif import register_heif_opener

            register_heif_opener()
        except ImportError as e:
            raise UsageError("HEIC photos need pillow-heif (pip install pillow-heif)") from e
    with Image.open(src) as im:
        taken = _taken_at(im)
        im = ImageOps.exif_transpose(im).convert("RGB")
        rec = redact.record(existing) if existing else None
        if rec and rec.get("status") == "done":  # stored again: never without its screen
            im = redact.paint_pil(im, rec)
        dest = (
            app.root / existing["path"]
            if existing
            else app.data_dir / "photos" / sha[:2] / f"{sha}.jpg"
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        im.save(tmp, "JPEG", quality=95)  # no exif passed: metadata stripped
        tmp.replace(dest)  # never leave a half-written photo that would pass for the real one
        w, h = im.size
    if existing:
        with app.write():
            app.log("photo.restore", "photo", existing["id"], {"sha256": sha, "source": source})
        return dict(existing), False
    row = {
        "id": uuid7(),
        "sha256": sha,
        "path": str(dest.relative_to(app.root)),
        "taken_at": taken,
        "source": source,
        "width": w,
        "height": h,
        "location_id": location_id,
        "created": timeutil.now(),
    }
    with app.write() as db:
        db.insert("photos", row)
        app.log("photo.add", "photo", row["id"], {"sha256": sha, "source": source})
    return row, True


# -- 2-5. regions, crops, hints ------------------------------------------------------------
def _crop(image: np.ndarray, quad: np.ndarray) -> np.ndarray:
    w = int(round(max(np.linalg.norm(quad[1] - quad[0]), np.linalg.norm(quad[2] - quad[3]))))
    h = int(round(max(np.linalg.norm(quad[3] - quad[0]), np.linalg.norm(quad[2] - quad[1]))))
    w, h = max(w, 2), max(h, 2)
    dst = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    return cv2.warpPerspective(
        image, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )


def _orient(crop: np.ndarray, rotation: int) -> np.ndarray:
    if rotation == 90:
        return cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE)
    if rotation == 270:
        return cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return crop


def _segmenter(app: App):
    return (
        app.overridden("segmenter")
        or load("bookshop_bandit.segmenters", app.config.get("vision.segmenter", "classical"))()
    )


def _reader(app: App, use_ocr: bool):
    if not use_ocr:
        return ocr.NullReader()
    return (
        app.overridden("text_reader")
        or load("bookshop_bandit.text_readers", app.config.get("vision.ocr", "tesseract"))()
    )


def analyse(app: App, image: np.ndarray, *, use_ocr: bool = True) -> list[RegionGeom]:
    regions = _segmenter(app).segment(image)
    reader = _reader(app, use_ocr)

    raws = [_crop(image, r.quad) for r in regions]
    if use_ocr:
        spine_ix = [
            i for i, r in enumerate(regions) if r.kind == "spine" and r.rotation in (90, 270)
        ]
        for i, (text, conf, rot) in zip(
            spine_ix, ocr.read_spines(reader, [raws[i] for i in spine_ix])
        ):
            regions[i].ocr_text, regions[i].ocr_confidence, regions[i].rotation = text, conf, rot
        other_ix = [i for i in range(len(regions)) if i not in set(spine_ix)]
        for i, (text, conf) in zip(
            other_ix,
            ocr.read_many(reader, [_orient(raws[i], regions[i].rotation) for i in other_ix]),
        ):
            regions[i].ocr_text, regions[i].ocr_confidence = text, conf

    def work(i: int) -> None:
        regions[i].crop = _orient(raws[i], regions[i].rotation)
        if app.config.get("vision.barcode", True):
            regions[i].barcode = scan_crop(raws[i])

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(work, range(len(regions))))

    if app.config.get("vision.barcode", True):
        for text, quad in scan_image(image):
            centre = quad.mean(axis=0)
            owner = next(
                (
                    r
                    for r in regions
                    if cv2.pointPolygonTest(
                        r.quad.reshape(-1, 1, 2), (float(centre[0]), float(centre[1])), False
                    )
                    >= 0
                ),
                None,
            )
            if owner:
                owner.barcode = best_code([c for c in (owner.barcode, text) if c])
            else:
                pad = np.float32([[-20, -20], [20, -20], [20, 20], [-20, 20]])
                q = quad + pad
                regions.append(
                    RegionGeom(
                        kind="barcode",
                        quad=q,
                        row=10_000,
                        rotation=0,
                        crop=_crop(image, q),
                        barcode=text,
                    )
                )
    # reading order: rows (blocks) in turn; along a row left to right, down a stack top to bottom
    regions.sort(key=lambda r: (r.row, r.extra.get("order", float(r.quad[:, 0].min()))))
    return regions


# -- 6. outputs ---------------------------------------------------------------------------
def _label(img: np.ndarray, text: str, org: tuple[int, int], scale: float) -> None:
    font = cv2.FONT_HERSHEY_SIMPLEX
    thick = max(1, int(scale * 2))
    (tw, th), base = cv2.getTextSize(text, font, scale, thick)
    x, y = org
    cv2.rectangle(img, (x - 2, y - th - 4), (x + tw + 2, y + base), (0, 0, 0), -1)
    cv2.putText(img, text, (x, y), font, scale, (255, 255, 255), thick, cv2.LINE_AA)


def render_overview(
    image: np.ndarray, regions: list[RegionGeom], path: Path, max_side: int = 2000
) -> None:
    scale = min(1.0, max_side / max(image.shape[:2]))
    out = (
        cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if scale < 1
        else image.copy()
    )
    colours = {"spine": (0, 200, 255), "cover": (255, 120, 0), "barcode": (0, 220, 0)}
    fs = max(0.5, out.shape[1] / 2000)
    for n, r in enumerate(regions, 1):
        pts = (r.quad * scale).astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(out, [pts], True, colours.get(r.kind, (255, 255, 255)), max(1, int(fs * 2)))
        c = (r.quad * scale).mean(axis=0)
        _label(out, str(n), (int(c[0]) - 8, int(c[1])), fs)
    cv2.imwrite(str(path), out, [cv2.IMWRITE_JPEG_QUALITY, 90])


def render_sheets(
    regions: list[RegionGeom], sheet_dir: Path, per_sheet: int = 10, width: int = 1600
) -> list[Path]:
    sheet_dir.mkdir(parents=True, exist_ok=True)
    margin = 90
    paths = []
    numbered = list(enumerate(regions, 1))
    for s in range(0, len(numbered), per_sheet):
        tiles = []
        for n, r in numbered[s : s + per_sheet]:
            crop = r.crop if r.crop is not None else np.zeros((10, 10, 3), np.uint8)
            target_h = 380 if r.kind in ("cover", "barcode") else 130
            f = min(target_h / crop.shape[0], (width - margin - 10) / crop.shape[1])
            tile = cv2.resize(
                crop, None, fx=f, fy=f, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC
            )
            canvas = np.full((tile.shape[0] + 16, width, 3), 255, np.uint8)
            canvas[8 : 8 + tile.shape[0], margin : margin + tile.shape[1]] = tile
            _label(canvas, str(n), (10, 8 + tile.shape[0] // 2 + 12), 1.2)
            tiles.append(canvas)
        sheet = np.vstack(tiles)
        p = sheet_dir / f"{s // per_sheet + 1:02d}.jpg"
        cv2.imwrite(str(p), sheet, [cv2.IMWRITE_JPEG_QUALITY, 92])
        paths.append(p)
    return paths


def prep(
    app: App,
    photo: Path | str,
    *,
    location: str | None = None,
    audit_id: str | None = None,
    queue: bool = False,
    source: str = "cli",
    use_ocr: bool = True,
    force: bool = False,
    tags: list[str] | None = None,
    pipeline: str | None = None,
) -> dict[str, Any]:
    """Prepare a photo with the pipeline ``pipeline`` or config ``vision.pipeline``:
    ``classical`` (segmenter, crops and hints for a read_regions task) or ``tiles``
    (vision/tiles: one read_tile task per tile, always queued).

    First the photo is stored. Unless it has been screened (vision/redact.py), the prep stops
    there and queues a ``redact_photo`` task (``pipeline: "redact"``); applying that task
    carries on with the rest. A photo prepared before screening existed is screened only
    with ``force``."""
    pipeline = pipeline or app.config.get("vision.pipeline", "classical")
    if pipeline not in ("classical", "tiles"):
        raise UsageError(f"unknown vision pipeline {pipeline!r}: use classical or tiles")
    loc_id = locations.resolve(app, location) if location else None
    row, is_new = normalise_photo(app, Path(photo), source=source, location_id=loc_id)
    if loc_id and loc_id != row.get("location_id"):
        with app.write() as db:
            db.update("photos", {"id": row["id"]}, {"location_id": loc_id})
        row["location_id"] = loc_id
    then = {
        "pipeline": pipeline,
        "audit_id": audit_id,
        "queue": queue,
        "source": source,
        "use_ocr": use_ocr,
        "force": force,
        "tags": tags or [],
    }
    if (
        redact.mode(app) == "llm"
        and not redact.is_done(app.db.one("SELECT * FROM photos WHERE id = ?", (row["id"],)))
        and (force or not (app.data_dir / "vision" / row["id"]).exists())
    ):
        return redact.request(app, row, then)
    return _prep_row(app, row, is_new=is_new, **then)


def prep_stored(app: App, photo_id: str, **then: Any) -> dict[str, Any]:
    """Carry on with a stored photo's prep (after its screen): ``then`` as ``prep`` gives it."""
    row = app.db.one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    if not row:
        raise UsageError(f"no photo {photo_id}")
    return _prep_row(app, dict(row), is_new=False, **then)


def _prep_row(
    app: App,
    row: dict[str, Any],
    *,
    is_new: bool,
    pipeline: str = "classical",
    audit_id: str | None = None,
    queue: bool = False,
    source: str = "cli",
    use_ocr: bool = True,
    force: bool = False,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    if pipeline == "tiles":
        from .tiles.pipeline import prep_row as prep_tiles

        return prep_tiles(app, row, audit_id=audit_id, source=source, force=force, tags=tags)
    out_dir = app.data_dir / "vision" / row["id"]
    manifest_path = out_dir / "manifest.json"
    if not is_new and manifest_path.exists() and not force:
        result = _result(app, row, json.loads(manifest_path.read_text()), out_dir)
        result["reused"] = True
        if queue:
            result["task_id"] = _queue(app, row, result, audit_id, source, tags)
        return result
    # read the photo before deleting anything, so a failure keeps the old outputs
    image = cv2.imread(str(app.root / row["path"]), cv2.IMREAD_COLOR)
    if image is None:
        raise UsageError(f"could not decode {row['path']}")
    regions = analyse(app, image, use_ocr=use_ocr)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "crops").mkdir(parents=True)

    entries = []
    for n, r in enumerate(regions, 1):
        crop_rel = f"crops/{n:03d}.jpg"
        if r.crop is not None:
            cv2.imwrite(str(out_dir / crop_rel), r.crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
        entries.append(
            {
                "index": n,
                "kind": r.kind,
                "row": r.row if r.row < 10_000 else None,
                "bbox": r.bbox,
                "quad": [[round(float(x), 1), round(float(y), 1)] for x, y in r.quad],
                "rotation": r.rotation,
                "crop": crop_rel,
                "ocr_text": r.ocr_text or None,
                "ocr_confidence": r.ocr_confidence,
                "barcode": r.barcode,
                **({"stack": True} if r.extra.get("stack") else {}),
            }
        )
    render_overview(image, regions, out_dir / "overview.jpg")
    sheets = render_sheets(
        regions, out_dir / "sheets", int(app.config.get("vision.sheet_size", 10))
    )
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "photo_id": row["id"],
        "sha256": row["sha256"],
        "width": row["width"],
        "height": row["height"],
        "taken_at": row["taken_at"],
        "location": locations.path_of(app, row.get("location_id")),
        "segmenter": _segmenter(app).name,
        "ocr": _reader(app, use_ocr).name,
        "overview": "overview.jpg",
        "sheets": [str(p.relative_to(out_dir)) for p in sheets],
        "regions": entries,
    }
    tmp = manifest_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    tmp.replace(manifest_path)
    with app.write() as db:
        db.conn.execute("DELETE FROM photo_regions WHERE photo_id = ?", (row["id"],))
        for e in entries:
            db.insert(
                "photo_regions",
                {
                    "id": uuid7(),
                    "photo_id": row["id"],
                    "idx": e["index"],
                    "kind": e["kind"],
                    "bbox": e["bbox"],
                    "quad": e["quad"],
                    "rotation": e["rotation"],
                    "crop_path": str((out_dir / e["crop"]).relative_to(app.root)),
                    "ocr_text": e["ocr_text"],
                    "ocr_confidence": e["ocr_confidence"],
                    "barcode": e["barcode"],
                },
            )
        db.update("photos", {"id": row["id"]}, {"prep_dir": str(out_dir.relative_to(app.root))})
        app.log("vision.prep", "photo", row["id"], {"regions": len(entries)})
    result = _result(app, row, manifest, out_dir)
    if queue:
        result["task_id"] = _queue(app, row, result, audit_id, source, tags)
    return result


def _result(
    app: App, row: dict[str, Any], manifest: dict[str, Any], out_dir: Path
) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for e in manifest["regions"]:
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1
    return {
        "photo_id": row["id"],
        "dir": str(out_dir),
        "overview": str(out_dir / manifest["overview"]),
        "sheets": [str(out_dir / s) for s in manifest["sheets"]],
        "manifest": str(out_dir / "manifest.json"),
        "location": manifest.get("location"),
        "counts": counts,
        "regions": manifest["regions"],
    }


def _queue(
    app: App,
    row: dict[str, Any],
    result: dict[str, Any],
    audit_id: str | None,
    source: str,
    tags: list[str] | None,
) -> str:
    payload = {
        "photo_id": row["id"],
        "location": result["location"],
        "audit_id": audit_id,
        "source": source,
        "tags": tags or [],
        "overview": result["overview"],
        "sheets": result["sheets"],
        "manifest": result["manifest"],
        "regions": [
            {k: e[k] for k in ("index", "kind", "ocr_text", "barcode")} for e in result["regions"]
        ],
        "context": {"instance": app.instance.get("slug"), "house_rules": app.config.profile_md},
        "instructions": resources.files("bookshop_bandit_core.vision")
        .joinpath("read_regions.md")
        .read_text("utf-8"),
    }
    return tasks.enqueue(
        app, "read_regions", payload, dedupe_key=f"read_regions:{row['id']}:{audit_id or ''}"
    )
