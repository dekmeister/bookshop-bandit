"""Location areas: polygons drawn on a shelf photo. A book whose outline is centred inside
one is at that location.

Where a copy is follows the latest photo it was seen in (by when the photo was taken). A
location a person gave after that (``move``, or typed while resolving) outranks the photo.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from . import locations, timeutil
from .app import App
from .errors import NotFound, UsageError
from .ids import uuid7

# the regions (r) a copy was seen in; takes its ID three times
SEEN_IN = (
    "r.copy_id = ?"
    " OR r.ingest_item_id IN (SELECT id FROM ingest_items WHERE copy_id = ?)"
    " OR r.id IN (SELECT source_ref FROM ingest_items WHERE copy_id = ?)"
)
# events that record a location a person gave
BY_HAND = ("copy.move", "copy.locate_by_hand")


# -- geometry ----------------------------------------------------------------------------
def _size(polygon: list[list[float]]) -> float:
    pairs = zip(polygon, polygon[1:] + polygon[:1])
    return abs(sum(ax * by - bx * ay for (ax, ay), (bx, by) in pairs)) / 2


def _contains(polygon: list[list[float]], x: float, y: float) -> bool:
    inside = False
    for (ax, ay), (bx, by) in zip(polygon, polygon[1:] + polygon[:1]):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def _check(polygon: list[list[float]], width: int, height: int) -> list[list[float]]:
    if len(polygon) < 3 or any(len(p) != 2 for p in polygon):
        raise UsageError("an area needs at least three x,y corners")
    pts = [[round(float(x), 1), round(float(y), 1)] for x, y in polygon]
    if any(not (0 <= x <= width and 0 <= y <= height) for x, y in pts):
        raise UsageError(f"the corners must be inside the {width}x{height} photo")
    if not _size(pts):
        raise UsageError("the corners enclose no area")
    return pts


# -- areas -------------------------------------------------------------------------------
def of_photo(app: App, photo_id: str) -> list[dict[str, Any]]:
    return [
        {
            "number": r["idx"],
            "location_id": r["location_id"],
            "location": locations.path_of(app, r["location_id"]),
            "polygon": json.loads(r["polygon"]),
        }
        for r in app.db.all(
            "SELECT * FROM photo_areas WHERE photo_id = ? ORDER BY idx", (photo_id,)
        )
    ]


def location_at(app: App, photo_id: str, region: int) -> str | None:
    """The location of the area a region is in: the smallest one, where areas overlap."""
    rows = app.db.all(
        "SELECT idx, location_id, polygon FROM photo_areas WHERE photo_id = ?", (photo_id,)
    )
    if not rows:
        return None
    r = app.db.one(
        "SELECT bbox, quad FROM photo_regions WHERE photo_id = ? AND idx = ?", (photo_id, region)
    )
    if not r:
        return None
    if r["quad"]:
        quad = json.loads(r["quad"])
        x, y = (sum(p[n] for p in quad) / len(quad) for n in (0, 1))
    else:
        left, top, width, height = json.loads(r["bbox"])
        x, y = left + width / 2, top + height / 2
    hits = [
        (_size(polygon), -a["idx"], a["location_id"])
        for a in rows
        if _contains(polygon := json.loads(a["polygon"]), x, y)
    ]
    return min(hits)[2] if hits else None


def insert(app: App, photo_id: str, location: str, polygon: list[list[float]]) -> int:
    photo = app.db.one("SELECT width, height FROM photos WHERE id = ?", (photo_id,))
    if not photo:
        raise NotFound(f"no photo {photo_id}", data={"id": photo_id})
    loc_id = locations.resolve(app, location)
    pts = _check(polygon, photo["width"], photo["height"])
    with app.write() as db:
        number = 1 + db.scalar(
            "SELECT coalesce(max(idx), 0) FROM photo_areas WHERE photo_id = ?", (photo_id,)
        )
        db.insert(
            "photo_areas",
            {
                "id": uuid7(),
                "photo_id": photo_id,
                "idx": number,
                "location_id": loc_id,
                "polygon": pts,
                "created": timeutil.now(),
            },
        )
        app.log(
            "photo.area_add",
            "photo",
            photo_id,
            {"area": number, "location": locations.path_of(app, loc_id), "polygon": pts},
        )
    return number


def delete(app: App, photo_id: str, number: int) -> None:
    with app.write() as db:
        row = db.one("SELECT * FROM photo_areas WHERE photo_id = ? AND idx = ?", (photo_id, number))
        if not row:
            raise NotFound(f"photo {photo_id} has no area {number}")
        db.conn.execute("DELETE FROM photo_areas WHERE id = ?", (row["id"],))
        app.log(
            "photo.area_remove",
            "photo",
            photo_id,
            {
                "area": number,
                "location": locations.path_of(app, row["location_id"]),
                "polygon": json.loads(row["polygon"]),
            },
        )


# -- where a copy is ---------------------------------------------------------------------
def _when(photo: Any) -> str:
    """When a photo was taken, comparable with event times. EXIF times are local."""
    if photo["taken_at"]:
        try:
            return timeutil.fmt(datetime.fromisoformat(photo["taken_at"]).astimezone())
        except ValueError:
            pass
    return photo["created"]


def sightings(app: App, copy_id: str) -> list[dict[str, Any]]:
    """Every region a copy was seen in, oldest photo first."""
    rows = app.db.all(
        "SELECT r.photo_id, r.idx, p.taken_at, p.created, p.location_id FROM photo_regions r"
        f" JOIN photos p ON p.id = r.photo_id WHERE {SEEN_IN}",
        (copy_id, copy_id, copy_id),
    )
    return sorted(
        ({**dict(r), "when": _when(r)} for r in rows),
        key=lambda s: (s["when"], s["created"], s["photo_id"], s["idx"]),
    )


def place(app: App, copy_id: str, *, seen_again: bool = False) -> str | None:
    """Put a held copy where its sightings say it is. Returns the new location id if it moved.

    Only copies that areas have a say in are touched: one seen inside an area, one an area
    placed before, or (``seen_again``) one just linked to a sighting.
    """
    from .catalogue import ACTIVE_COPY

    copy = app.db.one(
        f"SELECT location_id FROM copies WHERE id = ? AND status IN {ACTIVE_COPY}", (copy_id,)
    )
    if not copy:
        return None
    hand = app.db.one(
        "SELECT rowid AS n, ts FROM events WHERE entity_id = ? AND action IN (?, ?)"
        " ORDER BY rowid DESC LIMIT 1",
        (copy_id, *BY_HAND),
    )
    placed = app.db.all(
        "SELECT data FROM events WHERE entity_id = ? AND action = 'copy.place' AND rowid > ?"
        " ORDER BY rowid",
        (copy_id, hand["n"] if hand else 0),
    )
    seen = [
        (s, location_at(app, s["photo_id"], s["idx"]))
        for s in sightings(app, copy_id)
        if not hand or s["when"] > hand["ts"]
    ]
    if not (placed or seen_again or any(area for _s, area in seen)):
        return None
    # start from where it was before any area placed it, so that removing an area undoes it
    current = json.loads(placed[0]["data"])["from_id"] if placed else copy["location_id"]
    for sighting, area in seen:
        found = area or sighting["location_id"]
        if not found:
            continue
        if not area and current and current in locations.descendants(app, found):
            continue  # "somewhere in the attic" does not undo "on this shelf of it"
        current = found
    if current == copy["location_id"]:
        return None
    with app.write() as db:
        db.update("copies", {"id": copy_id}, {"location_id": current, "updated": timeutil.now()})
        app.log(
            "copy.place",
            "copy",
            copy_id,
            {
                "from": locations.path_of(app, copy["location_id"]),
                "from_id": copy["location_id"],
                "to": locations.path_of(app, current),
            },
        )
    return current
