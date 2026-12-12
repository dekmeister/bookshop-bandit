"""Read models for shelf photos: what was seen where, and what became of each region."""

from __future__ import annotations

import json
from typing import Any

from . import locations
from .app import App
from .errors import NotFound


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
    """Exact outlines from the manifest; the database keeps only bounding boxes."""
    if not photo["prep_dir"]:
        return {}
    try:
        manifest = json.loads((app.root / photo["prep_dir"] / "manifest.json").read_text())
        return {r["index"]: r["quad"] for r in manifest["regions"] if r.get("quad")}
    except (OSError, ValueError, KeyError):
        return {}


def _region_state(items: list[dict[str, Any]], copy_id: str | None) -> str:
    states = {i["state"] for i in items}
    if states & {"pending", "needs_input"}:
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
                "quad": quads.get(r["idx"]) or [[x, y], [x + w, y], [x + w, y + h], [x, y + h]],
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
    }
