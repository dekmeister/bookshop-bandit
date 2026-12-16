"""The privacy screen: personal items are blacked out of a shelf photo before anything else
is made from it.

1. ``vision prep`` stores the photo, then (``vision.redact.mode = "llm"``, the default) renders
   a small preview framed by a ruler in full-photo pixels and queues one ``redact_photo``
   task. Nothing else is cut from the photo yet: no tiles, crops, overview or OCR.
2. **Find:** a model outlines, roughly, the personal items it sees on the preview (family
   photos, letters, cards, certificates, screens). Coordinates come off the ruler, so they
   are in full-photo pixels. Nothing found: the photo is marked screened and the prep
   carries on.
3. **Refine:** otherwise each item gets a close-up (the item and a little around it, with
   its own ruler) and one ``redact_refine`` task fixes every outline to the item's edges, or
   drops an item that is not personal after all.
4. Each final outline (grown by a small margin) is painted solid black into the stored
   photo, which is overwritten. The preview and close-ups are deleted. Then the prep carries
   on as it was asked to (classical or tiles) from the redacted photo.

The original pixels are not kept anywhere in the instance. The source file the photo came
from is not ours and is left alone. A photo stored again from its source (its file was lost)
gets the recorded outlines painted again before it is written.
"""

from __future__ import annotations

import json
import shutil
from importlib import resources
from typing import Any

import cv2
import numpy as np
from PIL import Image

from .. import locations, tasks, timeutil
from ..app import App
from ..errors import NotFound, UsageError, ValidationError
from .tiles.tiling import Tile, render

KIND = "redact_photo"
REFINE = "redact_refine"
PREVIEW = 768  # long side of the preview, ruler included: ~0.8k image tokens
CLOSEUP = 768  # long side of each item's close-up, ruler included
RULER = 32
MARGIN = 0.0025  # outlines grow by this fraction of the photo's long side (10 px at 4000)
# Made from the photo before the screen; deleted when it is applied (crops are of books only)
DERIVED = ("tiles", "review", "sheets", "overview.jpg")


def mode(app: App) -> str:
    m = app.config.get("vision.redact.mode", "llm")
    if m not in ("llm", "off"):
        raise UsageError(f"vision.redact.mode is {m!r}: use llm or off")
    return m


def record(row: Any) -> dict[str, Any] | None:
    raw = row["redaction"] if "redaction" in row.keys() else None
    return json.loads(raw) if raw else None


def is_done(row: Any) -> bool:
    r = record(row)
    return bool(r and r.get("status") == "done")


def instructions(name: str = "redact.md") -> str:
    return resources.files("bookshop_bandit_core.vision").joinpath(name).read_text("utf-8")


def _work_dir(app: App, photo_id: str):
    return app.data_dir / "redact" / photo_id


def _margin(app: App, width: int, height: int) -> int:
    return max(0, round(float(app.config.get("vision.redact.margin", MARGIN)) * max(width, height)))


def paint(image: np.ndarray, quads: list[list[list[float]]], margin: int) -> float:
    """Black out each outline, grown by ``margin`` px, in place. Returns the fraction covered."""
    h, w = image.shape[:2]
    if not quads:
        return 0.0
    mask = np.zeros((h, w), np.uint8)
    cv2.fillPoly(mask, [np.round(np.asarray(q, float)).astype(np.int32) for q in quads], 255)
    if margin:
        mask = cv2.dilate(mask, np.ones((2 * margin + 1, 2 * margin + 1), np.uint8))
    image[mask > 0] = 0
    return float((mask > 0).mean())


def paint_pil(im: Image.Image, rec: dict[str, Any]) -> Image.Image:
    """The recorded outlines painted into an RGB image (for a photo stored again)."""
    arr = np.array(im)
    paint(arr, [i["quad"] for i in rec.get("items", [])], int(rec.get("margin", 0)))
    return Image.fromarray(arr)


def _open(app: App, row: Any) -> Image.Image:
    try:
        with Image.open(app.root / row["path"]) as stored:
            return stored.convert("RGB")
    except OSError as e:
        raise UsageError(f"could not decode {row['path']}") from e


def _render_whole(im: Image.Image, x0: int, y0: int, x1: int, y1: int, side: int, path) -> None:
    scale = min(1.0, (side - 2 * RULER) / max(x1 - x0, y1 - y0))
    render(im, Tile("area", x0, y0, x1, y1), scale, RULER).save(path, quality=88)


def _set_record(app: App, photo_id: str, rec: dict[str, Any]) -> None:
    with app.write() as db:
        db.update("photos", {"id": photo_id}, {"redaction": rec})


# -- 1. request ------------------------------------------------------------------------------
def request(app: App, row: dict[str, Any], then: dict[str, Any]) -> dict[str, Any]:
    """Render the preview and queue the photo's redact_photo task (the same task while one is
    waiting). ``then`` is the prep to carry on with once the screen is applied."""
    work = _work_dir(app, row["id"])
    path = work / "preview.jpg"
    W, H = row["width"], row["height"]
    if not path.exists():
        im = _open(app, row)
        work.mkdir(parents=True, exist_ok=True)
        side = int(app.config.get("vision.redact.preview", PREVIEW))
        _render_whole(im, 0, 0, W, H, side, path)
    payload = {
        "photo_id": row["id"],
        "image": str(path),
        "photo_size": {"width": W, "height": H},
        "then": then,
        "instructions": instructions(),
    }
    tid = tasks.enqueue(app, KIND, payload, dedupe_key=f"{KIND}:{row['id']}")
    cur = app.db.one("SELECT redaction FROM photos WHERE id = ?", (row["id"],))
    if not cur["redaction"]:
        _set_record(app, row["id"], {"status": "pending", "task_id": tid})
    return {
        "photo_id": row["id"],
        "pipeline": "redact",
        "redact_task": tid,
        "task_id": tid,
        "preview": str(path),
        "dir": str(app.data_dir / "vision" / row["id"]),
        "location": locations.path_of(app, row.get("location_id")),
        # the prep's own fields, filled in once the screen is applied and the prep carries on
        "overview": None,
        "sheets": [],
        "manifest": None,
        "counts": {},
        "regions": [],
    }


# -- 2. find: close-ups for the refine ----------------------------------------------------------
def _clamp(quad: list[list[float]], W: int, H: int) -> list[list[float]]:
    return [
        [round(min(max(float(x), 0), W), 1), round(min(max(float(y), 0), H), 1)] for x, y in quad
    ]


def _closeup_bounds(quad: list[list[float]], W: int, H: int) -> tuple[int, int, int, int]:
    """The item's box, grown by a quarter of its size (at least 3% of the photo's long side)
    so that its edges and what is around them show."""
    xs, ys = [p[0] for p in quad], [p[1] for p in quad]
    pad = max(0.25 * max(max(xs) - min(xs), max(ys) - min(ys)), 0.03 * max(W, H))
    return (
        int(max(0, min(xs) - pad)),
        int(max(0, min(ys) - pad)),
        int(min(W, max(xs) + pad)),
        int(min(H, max(ys) + pad)),
    )


def closeups(app: App, payload: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    """Render a close-up of each found item and build the redact_refine task's input."""
    row = app.db.one("SELECT * FROM photos WHERE id = ?", (payload["photo_id"],))
    W, H = row["width"], row["height"]
    work = _work_dir(app, row["id"])
    work.mkdir(parents=True, exist_ok=True)
    im = _open(app, row)
    side = int(app.config.get("vision.redact.closeup", CLOSEUP))
    out = []
    for n, item in enumerate(items, 1):
        quad = _clamp(item["quad"], W, H)
        x0, y0, x1, y1 = _closeup_bounds(quad, W, H)
        path = work / f"item-{n:02d}.jpg"
        _render_whole(im, x0, y0, x1, y1, side, path)
        out.append(
            {
                "n": n,
                "kind": item["kind"],
                "rough_quad": quad,
                "image": str(path),
                "bounds": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
            }
        )
    return {
        "photo_id": row["id"],
        "photo_size": {"width": W, "height": H},
        "closeups": out,
        "then": payload.get("then", {}),
        "instructions": instructions("redact_refine.md"),
    }


# -- 3. apply ----------------------------------------------------------------------------------
def apply(
    app: App, photo_id: str, items: list[dict[str, Any]], *, by: str, keep_derived: bool = False
) -> dict[str, Any]:
    """Paint ``items`` (``quad`` in photo pixels, ``kind``) into the stored photo for good,
    and delete the preview, close-ups and anything made from the photo before (unless
    ``keep_derived``: the caller redraws them). Painting is idempotent, so applying again (a
    retried submit) changes nothing more."""
    row = app.db.one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    if not row:
        raise NotFound(f"no photo {photo_id}")
    W, H = row["width"], row["height"]
    prev = record(row) or {}
    kept = prev.get("items", []) if prev.get("status") == "done" else []
    new = [{"quad": _clamp(i["quad"], W, H), "kind": i["kind"]} for i in items]
    new = [i for i in new if i not in kept]
    all_items = kept + new
    margin = _margin(app, W, H)
    dest = app.root / row["path"]
    image = cv2.imread(str(dest), cv2.IMREAD_COLOR)
    if image is None:
        raise UsageError(f"could not decode {row['path']}")
    covered = paint(image, [i["quad"] for i in all_items], margin)
    if new:
        tmp = dest.with_name(dest.stem + ".redact.jpg")
        if not cv2.imwrite(str(tmp), image, [cv2.IMWRITE_JPEG_QUALITY, 95]):
            raise UsageError(f"could not write {tmp}")
        tmp.replace(dest)  # one step: never a moment with neither or a half-written photo
    shutil.rmtree(_work_dir(app, photo_id), ignore_errors=True)
    out_dir = app.data_dir / "vision" / photo_id
    for name in () if keep_derived else DERIVED:
        p = out_dir / name
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    kinds: dict[str, int] = {}
    for i in all_items:
        kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
    rec = {
        **{k: prev[k] for k in ("task_id", "refine_task", "found") if k in prev},
        "status": "done",
        "items": all_items,
        "margin": margin,
        "covered": round(covered, 4),
        "at": timeutil.now(),
        "by": by,
    }
    with app.write():
        _set_record(app, photo_id, rec)
        app.log(
            "photo.redact",
            "photo",
            photo_id,
            {"items": len(all_items), "added": len(new), "kinds": kinds, "covered": rec["covered"]},
        )
    return {
        "photo_id": photo_id,
        "redacted": len(all_items),
        "kinds": kinds,
        "covered": rec["covered"],
    }


def _carry_on(app: App, payload: dict[str, Any]) -> dict[str, Any]:
    """The prep the photo was waiting for, from the redacted photo. Only what the caller
    needs next: the regions and tiles are in ``vision prep`` or ``photos show``. A photo
    prepared before it was screened (``then.redraw``) is not prepared again: its images are
    redrawn from the screened photo instead."""
    from .pipeline import prep_stored

    if payload.get("then", {}).get("redraw"):
        return redraw(app, payload["photo_id"])
    res = prep_stored(app, payload["photo_id"], **payload.get("then", {}))
    keys = ("pipeline", "task_id", "task_ids", "counts", "overview", "reused")
    return {k: res[k] for k in keys if k in res}


def _finish(app: App, payload: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    keep = bool(payload.get("then", {}).get("redraw"))
    done = apply(app, payload["photo_id"], items, by=app.actor or "agent", keep_derived=keep)
    return {**done, "prep": _carry_on(app, payload)}


# -- photos prepared before the screen existed ------------------------------------------------
OPEN_KINDS = ("read_regions", "read_tile", "review_tiles")


def screen_existing(app: App, photo_ids: list[str] | None = None) -> dict[str, Any]:
    """Queue a screen for photos already prepared (all of them when ``photo_ids`` is None).
    Their books are not read again: once the screen is applied, the overview, tiles, sheets
    and crops are redrawn from the screened photo, with the same outlines and file names.
    A photo whose reading is still under way is skipped until it is done."""
    if photo_ids is None:
        rows = app.db.all("SELECT * FROM photos ORDER BY created, id")
    else:
        rows = []
        for pid in photo_ids:
            r = app.db.one("SELECT * FROM photos WHERE id = ?", (pid,))
            if not r:
                raise NotFound(f"no photo {pid}", data={"id": pid})
            rows.append(r)
    queued, skipped = [], []
    for r in rows:
        rec = record(r) or {}
        if rec.get("status") == "done":
            skipped.append({"photo_id": r["id"], "reason": "already screened"})
            continue
        if rec.get("status") == "pending":
            queued.append(
                {"photo_id": r["id"], "task_id": rec.get("refine_task") or rec["task_id"]}
            )
            continue
        busy = app.db.scalar(
            f"SELECT count(*) FROM llm_tasks WHERE kind IN ({', '.join('?' * len(OPEN_KINDS))})"
            " AND status != 'done' AND json_extract(input, '$.photo_id') = ?",
            (*OPEN_KINDS, r["id"]),
        )
        if busy:
            skipped.append({"photo_id": r["id"], "reason": "its books are still being read"})
            continue
        res = request(app, dict(r), {"redraw": True})
        queued.append({"photo_id": r["id"], "task_id": res["redact_task"]})
    return {"queued": queued, "skipped": skipped}


def redraw(app: App, photo_id: str) -> dict[str, Any]:
    """Redraw a prepared photo's images from its screened photo, in place: overview, tiles
    and layout, contact sheets and every region's crop. Review images (only ever for the
    reviewer) and crops no region uses any more are deleted."""
    from .pipeline import _crop, _orient, render_overview, render_sheets
    from .ports import RegionGeom
    from .tiles.tiling import render_layout

    row = app.db.one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    out_dir = app.root / row["prep_dir"] if row["prep_dir"] else app.data_dir / "vision" / photo_id
    image = cv2.imread(str(app.root / row["path"]), cv2.IMREAD_COLOR)
    if image is None:
        raise UsageError(f"could not decode {row['path']}")
    n = 0
    regions, used = [], set()
    for r in app.db.all("SELECT * FROM photo_regions WHERE photo_id = ? ORDER BY idx", (photo_id,)):
        if r["quad"]:
            quad = np.float32(json.loads(r["quad"]))
        else:
            x, y, w, h = json.loads(r["bbox"])
            quad = np.float32([[x, y], [x + w, y], [x + w, y + h], [x, y + h]])
        crop = _orient(_crop(image, quad), r["rotation"] or 0)
        regions.append(
            RegionGeom(kind=r["kind"], quad=quad, row=0, rotation=r["rotation"] or 0, crop=crop)
        )
        if r["crop_path"]:
            path = app.root / r["crop_path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(path), crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
            used.add(path.resolve())
            n += 1
    if (out_dir / "crops").is_dir():
        for f in (out_dir / "crops").iterdir():
            if f.resolve() not in used:
                f.unlink()
    if (out_dir / "overview.jpg").exists():
        render_overview(image, regions, out_dir / "overview.jpg")
        n += 1
    if (out_dir / "sheets").is_dir():
        shutil.rmtree(out_dir / "sheets")
        n += len(
            render_sheets(regions, out_dir / "sheets", int(app.config.get("vision.sheet_size", 10)))
        )
    meta_path = out_dir / "tiles" / "tiles.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text())
        im = _open(app, row)
        tiles = [Tile(t["name"], t["x0"], t["y0"], t["x1"], t["y1"]) for t in meta["tiles"]]
        for t in tiles:
            render(im, t, meta["scale"], meta["settings"]["pad"]).save(
                out_dir / "tiles" / f"{t.name}.jpg", quality=92
            )
        render_layout(im, tiles, out_dir / "tiles" / "layout.jpg")
        n += len(tiles) + 1
    if (out_dir / "review").is_dir():
        shutil.rmtree(out_dir / "review")
    with app.write():
        app.log("photo.redraw", "photo", photo_id, {"images": n})
    return {"redrawn": n}


# -- task hooks: all the work before the write lock (painting, then OCR or tiling is slow).
# If the prep fails the photo stays redacted and the task claimed; a second submit paints
# nothing new and carries on.
@tasks.preparer(KIND)
def _prepare(app: App, payload: dict[str, Any], output: dict[str, Any]) -> Any:
    if not output["items"]:
        return ("done", _finish(app, payload, []))
    return ("refine", closeups(app, payload, output["items"]))


@tasks.applier(KIND)
def _apply(
    app: App, payload: dict[str, Any], output: dict[str, Any], prepared: Any = None
) -> dict[str, Any]:
    stage, result = prepared or _prepare(app, payload, output)
    if stage == "done":
        return result
    pid = payload["photo_id"]
    raw = app.db.scalar("SELECT redaction FROM photos WHERE id = ?", (pid,))
    find = (json.loads(raw) if raw else {}).get("task_id")
    tid = tasks.enqueue(app, REFINE, result, dedupe_key=f"{REFINE}:{pid}:{find or ''}")
    _set_record(
        app,
        pid,
        {"status": "pending", "task_id": find, "refine_task": tid, "found": len(output["items"])},
    )
    return {"photo_id": pid, "found": len(output["items"]), "refine_task": tid}


def _final_items(payload: dict[str, Any], output: dict[str, Any]) -> list[dict[str, Any]]:
    """The refine's answer for every close-up, checked: each item answered once."""
    by_n = {c["n"]: c for c in payload["closeups"]}
    seen, items, errors = set(), [], []
    for a in output["items"]:
        n = a["n"]
        if n not in by_n:
            errors.append(f"there is no item {n}")
        elif n in seen:
            errors.append(f"item {n} is answered twice")
        elif not a.get("drop") and "quad" not in a:
            errors.append(f"item {n} needs a quad, or drop: true")
        seen.add(n)
        if n in by_n and not a.get("drop") and "quad" in a:
            items.append({"quad": a["quad"], "kind": a.get("kind") or by_n[n]["kind"]})
    missing = sorted(set(by_n) - seen)
    if missing:
        errors.append(f"items not answered: {missing}")
    if errors:
        raise ValidationError("; ".join(errors), data={"task_kind": REFINE, "errors": errors})
    return items


@tasks.preparer(REFINE)
def _prepare_refine(app: App, payload: dict[str, Any], output: dict[str, Any]) -> Any:
    items = _final_items(payload, output)
    return {**_finish(app, payload, items), "dropped": len(payload["closeups"]) - len(items)}


@tasks.applier(REFINE)
def _apply_refine(
    app: App, payload: dict[str, Any], output: dict[str, Any], prepared: Any = None
) -> dict[str, Any]:
    return prepared or _prepare_refine(app, payload, output)
