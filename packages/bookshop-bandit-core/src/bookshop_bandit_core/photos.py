"""Read models for shelf photos: what was seen where, and what became of each region."""

from __future__ import annotations

import json
from typing import Any

from . import areas, locations
from .app import App
from .errors import NotFound, UsageError
from .ids import uuid7


def list_photos(app: App) -> list[dict[str, Any]]:
    """Photos, newest first, with region and open-question counts."""
    rows = app.db.all(
        "SELECT p.id, p.taken_at, p.created, p.source, p.location_id,"
        " (SELECT count(*) FROM photo_regions r WHERE r.photo_id = p.id) AS regions,"
        " (SELECT count(*) FROM ingest_items i WHERE i.status IN ('pending', 'needs_input')"
        "   AND json_extract(i.raw, '$.photo_id') = p.id) AS open"
        " FROM photos p ORDER BY p.created DESC, p.id DESC"
    )
    out = []
    for n, r in enumerate(rows, 1):
        d = dict(r)
        d["location"] = locations.path_of(app, d.pop("location_id"))
        out.append({"number": n, **d})
    return out


def _quads(app: App, photo: Any) -> dict[int, list[list[float]]]:
    """Exact outlines from the manifest, for regions stored before the database kept them."""
    if not photo["prep_dir"]:
        return {}
    try:
        manifest = json.loads((app.root / photo["prep_dir"] / "manifest.json").read_text())
        return {r["index"]: r["quad"] for r in manifest["regions"] if r.get("quad")}
    except (OSError, ValueError, KeyError):
        return {}


def _region_state(items: list[dict[str, Any]], copy_id: str | None) -> str:
    states = {i["state"] for i in items}
    if states & {"pending", "needs_input", "linked"}:  # linked: waits on the item it was seen as
        return "open"
    if copy_id or "accepted" in states:
        return "accepted"
    return "rejected" if "rejected" in states else "unread"


def show_photo(app: App, photo_id: str) -> dict[str, Any]:
    """One photo with its numbered regions. Region state: unread, open, accepted or rejected."""
    p = app.db.one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    if not p:
        raise NotFound(f"no photo {photo_id}", data={"id": photo_id})
    quads = _quads(app, p)
    regions = []
    for r in app.db.all("SELECT * FROM photo_regions WHERE photo_id = ? ORDER BY idx", (photo_id,)):
        # one region can hold several books (a split), so follow source_ref as well as the link
        items = [
            {"id": i["id"], "state": i["status"], "copy_id": i["copy_id"]}
            for i in app.db.all(
                "SELECT id, status, copy_id FROM ingest_items WHERE id = ? OR source_ref = ?"
                " ORDER BY created, id",
                (r["ingest_item_id"], r["id"]),
            )
        ]
        x, y, w, h = json.loads(r["bbox"])
        regions.append(
            {
                "index": r["idx"],
                "kind": r["kind"],
                "quad": (
                    json.loads(r["quad"])
                    if r["quad"]
                    else quads.get(r["idx"]) or [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]
                ),
                "crop": str(app.root / r["crop_path"]) if r["crop_path"] else None,
                "ocr_text": r["ocr_text"],
                "barcode": r["barcode"],
                "state": _region_state(items, r["copy_id"]),
                "items": items,
                "copy_id": r["copy_id"],
            }
        )
    return {
        "id": p["id"],
        "path": str(app.root / p["path"]),
        "overview": str(app.root / p["prep_dir"] / "overview.jpg") if p["prep_dir"] else None,
        "width": p["width"],
        "height": p["height"],
        "taken_at": p["taken_at"],
        "location": locations.path_of(app, p["location_id"]),
        "regions": regions,
        "areas": areas.of_photo(app, photo_id),
        "redaction": _redaction(p),
    }


def _redaction(photo: Any) -> dict[str, Any] | None:
    """The privacy screen: status, and how many items of each kind were blacked out."""
    raw = photo["redaction"]
    if not raw:
        return None
    rec = json.loads(raw)
    kinds: dict[str, int] = {}
    for i in rec.get("items", []):
        kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
    return {"status": rec.get("status"), "items": len(rec.get("items", [])), "kinds": kinds}


def of_copy(app: App, copy_id: str) -> list[dict[str, Any]]:
    """Every shelf photo a copy was seen in, newest first: the whole photo, where the book is
    on it (``quad``, in photo pixels) and the book's own crop."""
    rows = app.db.all(
        "SELECT r.photo_id, r.idx, p.created FROM photo_regions r JOIN photos p ON p.id = r.photo_id"
        f" WHERE {areas.SEEN_IN}"
        " ORDER BY coalesce(p.taken_at, p.created) DESC, p.id DESC, r.idx",
        (copy_id, copy_id, copy_id),
    )
    out = []
    for r in rows:
        shown = show_photo(app, r["photo_id"])
        region = next(x for x in shown["regions"] if x["index"] == r["idx"])
        out.append(
            {
                "photo_id": shown["id"],
                "region": region["index"],
                "path": shown["path"],
                "taken_at": shown["taken_at"] or r["created"],
                "location": shown["location"],
                "quad": region["quad"],
                "crop": region["crop"],
            }
        )
    return out


def backfill_outlines(app: App) -> int:
    """Copy each region's corners from its prep manifest into the database."""
    count = 0
    with app.write() as db:
        for p in db.all("SELECT id, prep_dir FROM photos WHERE prep_dir IS NOT NULL"):
            for idx, quad in _quads(app, p).items():
                count += db.conn.execute(
                    "UPDATE photo_regions SET quad = ?"
                    " WHERE photo_id = ? AND idx = ? AND quad IS NULL",
                    (json.dumps(quad), p["id"], idx),
                ).rowcount
        if count:
            app.log("photo.outlines_backfill", "photo", None, {"regions": count})
    return count


def set_outline(app: App, photo_id: str, region: int, quad: list[list[float]]) -> dict[str, Any]:
    """Replace a region's four corners (top-left, top-right, bottom-right, bottom-left, in
    photo pixels) and cut its crop again. The old corners stay in the event log."""
    shown = show_photo(app, photo_id)
    old = next((r for r in shown["regions"] if r["index"] == region), None)
    if old is None:
        raise NotFound(f"photo {photo_id} has no region {region}")
    quad = _check_quad(quad, shown["width"], shown["height"])
    xs, ys = [x for x, _ in quad], [y for _, y in quad]
    values = {
        "quad": quad,
        "bbox": [int(min(xs)), int(min(ys)), round(max(xs) - min(xs)), round(max(ys) - min(ys))],
    }
    crop = _recrop(app, photo_id, region, quad)  # the slow part, outside the write lock
    if crop:
        values["crop_path"] = crop
    from . import staging  # it imports the catalogue, which imports this module

    with app.write() as db:
        if not db.update("photo_regions", {"photo_id": photo_id, "idx": region}, values):
            raise NotFound(f"photo {photo_id} has no region {region}")
        app.log(
            "photo.outline",
            "photo",
            photo_id,
            {"region": region, "quad": quad, "was": old["quad"]},
        )
        staging.apply_areas(app, photo_id)  # it may have crossed an area's edge
    return next(r for r in show_photo(app, photo_id)["regions"] if r["index"] == region)


def _check_quad(quad: list[list[float]], width: int, height: int) -> list[list[float]]:
    if len(quad) != 4 or any(len(p) != 2 for p in quad):
        raise UsageError("an outline is four x,y corners")
    pts = [(round(float(x), 1), round(float(y), 1)) for x, y in quad]
    if any(not (0 <= x <= width and 0 <= y <= height) for x, y in pts):
        raise UsageError(f"the corners must be inside the {width}x{height} photo")
    for n in range(4):  # clockwise on screen and convex: every turn goes the same way
        (ax, ay), (bx, by), (cx, cy) = pts[n], pts[(n + 1) % 4], pts[(n + 2) % 4]
        if (bx - ax) * (cy - by) - (by - ay) * (cx - bx) <= 0:
            raise UsageError(
                "the corners must go round top-left, top-right, bottom-right, bottom-left "
                "without crossing"
            )
    return [list(p) for p in pts]


def _recrop(app: App, photo_id: str, region: int, quad: list[list[float]]) -> str | None:
    """A new crop file for the outline, under a new name so that nothing shows the old one."""
    row = app.db.one(
        "SELECT p.path, p.prep_dir, r.rotation, r.crop_path FROM photos p"
        " JOIN photo_regions r ON r.photo_id = p.id WHERE p.id = ? AND r.idx = ?",
        (photo_id, region),
    )
    if not row or not row["crop_path"] or not row["prep_dir"]:
        return None
    import cv2  # the vision extras, only needed here
    import numpy as np

    from .vision.pipeline import _crop, _orient

    image = cv2.imread(str(app.root / row["path"]), cv2.IMREAD_COLOR)
    if image is None:
        return None
    crop = _orient(_crop(image, np.float32(quad)), row["rotation"])
    name = f"{row['prep_dir']}/crops/{region:03d}-{uuid7()[-8:]}.jpg"
    (app.root / name).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(app.root / name), crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return name
