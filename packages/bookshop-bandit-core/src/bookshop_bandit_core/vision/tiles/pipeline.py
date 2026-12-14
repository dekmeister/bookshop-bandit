"""The tiled LLM pipeline: `vision prep --pipeline tiles`.

1. ``prep``: normalise the photo (shared with the classical pipeline), cut it into
   overlapping ruler-framed tiles, and queue one ``read_tile`` task per tile.
2. Each task is done by an LLM provider (an agent session's subagents, or an API provider):
   it outlines and reads every book in its tile, in full-photo coordinates.
3. When the last tile of a run is submitted, ``finalise`` merges the tiles' books, cuts
   crops, writes manifest.json, overview.jpg and photo_regions, and stages the readings
   exactly as a read_regions output would be.

The classical pipeline (vision/pipeline.py) is untouched; config ``vision.pipeline`` picks.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from ... import locations, tasks
from ...app import App
from ...errors import UsageError, ValidationError
from ...ids import uuid7
from ..barcodes import scan_crop
from ..pipeline import MANIFEST_VERSION, _crop, _orient, normalise_photo, render_overview
from ..ports import RegionGeom
from . import merge as tmerge
from . import review
from .tiling import MAX_SIDE, OVERLAP, PAD, TILE, Tile, layout, render, render_layout

NAME = "llm-tiles"
REVIEW_KIND = "review_tiles"
SURE = 0.5  # box_confidence at which one tile's word is enough
GUESS_FLOOR = 0.35  # below this a view is a guess and confirms nothing
KIND = "read_tile"


def instructions() -> str:
    return (
        resources.files("bookshop_bandit_core.vision.tiles")
        .joinpath("instructions.md")
        .read_text("utf-8")
    )


def _settings(app: App) -> dict[str, Any]:
    g = app.config.get
    return {
        "tile": int(g("vision.tiles.size", TILE)),
        "overlap": int(g("vision.tiles.overlap", OVERLAP)),
        "max_side": int(g("vision.tiles.max_side", MAX_SIDE)),
        "pad": int(g("vision.tiles.ruler", PAD)),
    }


# -- 1. prep ------------------------------------------------------------------------------
def prep(
    app: App,
    photo: Path | str,
    *,
    location: str | None = None,
    audit_id: str | None = None,
    source: str = "cli",
    force: bool = False,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Tile a photo and queue its read_tile tasks. Tiles are always queued: nothing else
    reads them. Re-running returns the same run and tasks unless ``force``."""
    loc_id = locations.resolve(app, location) if location else None
    row, _ = normalise_photo(app, Path(photo), source=source, location_id=loc_id)
    if loc_id and loc_id != row.get("location_id"):
        with app.write() as db:
            db.update("photos", {"id": row["id"]}, {"location_id": loc_id})
        row["location_id"] = loc_id
    out_dir = app.data_dir / "vision" / row["id"]
    tiles_dir = out_dir / "tiles"
    meta_path = tiles_dir / "tiles.json"
    if meta_path.exists() and not force:
        meta = json.loads(meta_path.read_text())
        reused = True
    else:
        s = _settings(app)
        # read the photo before deleting anything, so a failure keeps the old tiles
        try:
            with Image.open(app.root / row["path"]) as stored:
                im = stored.convert("RGB")
        except OSError as e:
            raise UsageError(f"could not decode {row['path']}") from e
        with im:
            if tiles_dir.exists():
                shutil.rmtree(tiles_dir)
            tiles_dir.mkdir(parents=True)
            tiles, scale = layout(
                im.width, im.height, tile=s["tile"], overlap=s["overlap"], max_side=s["max_side"]
            )
            for t in tiles:
                render(im, t, scale, s["pad"]).save(tiles_dir / f"{t.name}.jpg", quality=92)
            render_layout(im, tiles, tiles_dir / "layout.jpg")
        meta = {
            "run": uuid7(),
            "photo_id": row["id"],
            "width": row["width"],
            "height": row["height"],
            "scale": scale,
            "settings": s,
            "tiles": [{"name": t.name, **t.bounds()} for t in tiles],
        }
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, indent=1))
        tmp.replace(meta_path)
        reused = False
    task_ids = _queue(app, row, meta, tiles_dir, audit_id, source, tags)
    return {
        "photo_id": row["id"],
        "pipeline": "tiles",
        "dir": str(out_dir),
        "layout": str(tiles_dir / "layout.jpg"),
        "location": locations.path_of(app, row.get("location_id")),
        "run": meta["run"],
        "tiles": [
            {**t, "image": str(tiles_dir / f"{t['name']}.jpg"), "task_id": tid}
            for t, tid in zip(meta["tiles"], task_ids)
        ],
        "task_ids": task_ids,
        "reused": reused,
        # the classical pipeline's fields, empty until the tiles are read and merged
        "overview": None,
        "sheets": [],
        "manifest": None,
        "counts": {},
        "regions": [],
    }


def _queue(
    app: App,
    row: dict[str, Any],
    meta: dict[str, Any],
    tiles_dir: Path,
    audit_id: str | None,
    source: str,
    tags: list[str] | None,
) -> list[str]:
    common = {
        "photo_id": row["id"],
        "run": meta["run"],
        "photo_size": {"width": meta["width"], "height": meta["height"]},
        "tiles_total": len(meta["tiles"]),
        "location": locations.path_of(app, row.get("location_id")),
        "audit_id": audit_id,
        "source": source,
        "tags": tags or [],
        "context": {"instance": app.instance.get("slug"), "house_rules": app.config.profile_md},
        "instructions": instructions(),
    }
    ids = []
    for t in meta["tiles"]:
        payload = {
            **common,
            "tile": t["name"],
            "image": str(tiles_dir / f"{t['name']}.jpg"),
            "bounds": {k: t[k] for k in ("x0", "y0", "x1", "y1")},
        }
        ids.append(
            tasks.enqueue(
                app,
                KIND,
                payload,
                dedupe_key=f"{KIND}:{row['id']}:{meta['run']}:{t['name']}:{audit_id or ''}",
            )
        )
    return ids


# -- 3. merge, review, finalise ---------------------------------------------------------------
@dataclass
class Finalised:
    photo_id: str
    run: str
    out_dir: Path
    entries: list[dict[str, Any]]  # manifest regions
    batch: dict[str, Any]  # a read_regions-style batch for staging
    summary: dict[str, Any]


def _run_tasks(app: App, payload: dict[str, Any]) -> list[Any]:
    return app.db.all(
        "SELECT id, status, input, output FROM llm_tasks WHERE kind = ?"
        " AND json_extract(input, '$.run') = ? AND json_extract(input, '$.photo_id') = ?"
        " AND coalesce(json_extract(input, '$.audit_id'), '') = ?",
        (KIND, payload["run"], payload["photo_id"], payload.get("audit_id") or ""),
    )


def _outputs(
    app: App, payload: dict[str, Any], current: dict[str, Any] | None = None
) -> dict[str, dict[str, Any]] | None:
    """Every tile's output for this run, or None while any is still outstanding. ``current``
    is the output being submitted (not yet stored)."""
    rows = _run_tasks(app, payload)
    out = {}
    for r in rows:
        tile = json.loads(r["input"])["tile"]
        if tile == payload["tile"] and current is not None:
            out[tile] = current
        elif r["status"] == "done" and r["output"]:
            out[tile] = json.loads(r["output"])
        else:
            return None
    return out if len(out) >= payload["tiles_total"] else None


def merge_outputs(
    meta: dict[str, Any], outputs: dict[str, dict[str, Any]]
) -> tuple[list[tmerge.MergedBook], list[tmerge.MergedBook], list[str]]:
    """(kept, dropped, problems). A book is dropped when its outline is a guess
    (box_confidence below 0.5) that no second tile confirmed with some confidence: two
    readers both marking a pile as one doubtful stretch confirm nothing."""
    tiles = [Tile(t["name"], t["x0"], t["y0"], t["x1"], t["y1"]) for t in meta["tiles"]]
    W, H = meta["width"], meta["height"]
    boxes, problems = [], []
    for t in tiles:
        b, p = tmerge.boxes_from_output(t, outputs.get(t.name, {"books": []}), W, H)
        boxes += b
        problems += p
    merged = tmerge.merge(tiles, boxes, W, H)
    kept, dropped = [], []
    for m in merged:
        confirmed = len({b.tile for b in m.members if b.box_confidence >= GUESS_FLOOR}) > 1
        (kept if m.box_confidence >= SURE or confirmed else dropped).append(m)
    return kept, dropped, problems


def _q(quad: Any) -> list[list[float]]:
    return [[round(float(x), 1), round(float(y), 1)] for x, y in np.asarray(quad, float)]


def _record(m: tmerge.MergedBook) -> dict[str, Any]:
    """A merged book as plain data: what is saved between the merge and the review."""
    return {
        "quad": _q(m.quad),
        "pose": m.pose,
        "reading": m.reading,
        "box_confidence": m.box_confidence,
        "seen_in": m.seen_in,
        "support": round(m.support, 2),
        "complete": m.complete,
        "disagree": m.readings_disagree,
    }


def _paths(app: App, photo_id: str) -> tuple[Any, Path]:
    photo = app.db.one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    return photo, app.data_dir / "vision" / photo_id


def merge_state(
    app: App, payload: dict[str, Any], outputs: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Merge the tiles, and save the result (tiles/merged.json) for the review."""
    photo, out_dir = _paths(app, payload["photo_id"])
    meta = json.loads((out_dir / "tiles" / "tiles.json").read_text())
    if meta["run"] != payload["run"]:
        raise UsageError("the photo was tiled again since these tasks were queued")
    kept, dropped, problems = merge_outputs(meta, outputs)
    W, H = meta["width"], meta["height"]
    skipped = []
    for name, o in sorted(outputs.items()):
        for sk in o.get("skipped", []):
            q = np.asarray(sk["quad"], float).reshape(4, 2)
            q[:, 0], q[:, 1] = q[:, 0].clip(0, W), q[:, 1].clip(0, H)
            skipped.append({"quad": _q(q), "reason": sk["reason"], "tile": name})
    state = {
        "run": meta["run"],
        "width": W,
        "height": H,
        "records": [_record(m) for m in kept],
        "dropped": [_record(m) for m in dropped],
        "skipped": skipped,
        "problems": problems,
        "summary": {
            "books": len(kept),
            "dropped": len(dropped),
            "tile_boxes": sum(len(o.get("books", [])) for o in outputs.values()),
            "skipped_areas": len(skipped),
            "problems": problems[:10],
        },
    }
    tmp = out_dir / "tiles" / "merged.tmp"
    tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
    tmp.replace(out_dir / "tiles" / "merged.json")
    return state


def _read_floor(app: App) -> float:
    return float(app.config.threshold("match.read_confidence", 0.6))


def needs_review(app: App, state: dict[str, Any]) -> bool:
    """Config ``vision.tiles.review``: ``auto`` (when anything is flagged), ``always`` or
    ``never``."""
    mode = app.config.get("vision.tiles.review", "auto")
    if mode not in ("auto", "always", "never"):
        raise UsageError(f"vision.tiles.review is {mode!r}: use auto, always or never")
    if mode != "auto":
        return mode == "always"
    return bool(review.spots(state, _read_floor(app)))


def _reading_entry(rec: dict[str, Any], index: int) -> dict[str, Any]:
    """A book as a read_regions entry. Unreviewed readings are capped where the views
    disagree or most readers missed the book, so such books are never accepted unasked."""
    r = dict(rec["reading"])
    if "title" not in r:
        return {"index": index, "unreadable": r.get("unreadable", "no title legible")}
    r.pop("unreadable", None)
    if not rec.get("reviewed"):
        cap = 1.0
        if rec.get("disagree"):
            cap = min(cap, 0.6)
        if rec["support"] < 0.5:
            cap = min(cap, 0.8)
        if "confidence" in r:
            r["confidence"] = min(float(r["confidence"]), cap)
        elif cap < 1:
            r["confidence"] = cap
        if not rec["complete"]:
            r["partial"] = True  # only ever seen cut off: the reading may be of part of a spine
    return {"index": index, **r}


def write_outputs(app: App, payload: dict[str, Any], state: dict[str, Any]) -> Finalised:
    """Crops, overview, manifest and the staging batch for a photo's final books (no
    database writes)."""
    photo, out_dir = _paths(app, payload["photo_id"])
    image = cv2.imread(str(app.root / photo["path"]), cv2.IMREAD_COLOR)
    if image is None:
        raise UsageError(f"could not decode {photo['path']}")
    crops = out_dir / "crops"
    if crops.exists():
        shutil.rmtree(crops)
    crops.mkdir(parents=True)
    use_barcode = app.config.get("vision.barcode", True)
    entries, regions, batch_regions = [], [], []
    for n, rec in enumerate(state["records"], 1):
        quad = np.asarray(rec["quad"], np.float32)
        kind = "cover" if rec["pose"] == "face_out" else "spine"
        rotation = 0 if rec["pose"] in ("flat", "face_out") else 90
        raw = _crop(image, quad)
        rel = f"crops/{n:03d}.jpg"
        cv2.imwrite(str(out_dir / rel), _orient(raw, rotation), [cv2.IMWRITE_JPEG_QUALITY, 92])
        code = scan_crop(raw) if use_barcode else None
        geom = RegionGeom(kind=kind, quad=quad, row=0, rotation=rotation)
        regions.append(geom)
        entries.append(
            {
                "index": n,
                "kind": kind,
                "row": None,
                "bbox": geom.bbox,
                "quad": rec["quad"],
                "rotation": rotation,
                "crop": rel,
                "ocr_text": None,
                "ocr_confidence": None,
                "barcode": code,
                "pose": rec["pose"],
                "seen_in": rec["seen_in"],
                "support": rec["support"],
                "box_confidence": rec["box_confidence"],
                "reviewed": bool(rec.get("reviewed")),
                "reading": rec["reading"],
            }
        )
        batch_regions.append({**_reading_entry(rec, n), **({"barcode": code} if code else {})})
    render_overview(image, regions, out_dir / "overview.jpg")
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "photo_id": photo["id"],
        "sha256": photo["sha256"],
        "width": photo["width"],
        "height": photo["height"],
        "taken_at": photo["taken_at"],
        "location": locations.path_of(app, photo["location_id"]),
        "segmenter": NAME,
        "ocr": None,
        "run": state["run"],
        "overview": "overview.jpg",
        "sheets": [],
        "regions": entries,
        "dropped": state["dropped"],
        "skipped": state["skipped"],
        "review": state.get("review"),
        "problems": state["problems"],
    }
    tmp = out_dir / "manifest.tmp"
    tmp.write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    tmp.replace(out_dir / "manifest.json")
    summary = {
        **state["summary"],
        "books": len(entries),
        "overview": str(out_dir / "overview.jpg"),
        **({"review": state["review"]} if state.get("review") else {}),
    }
    batch = {
        "photo_id": photo["id"],
        "location": payload.get("location"),
        "regions": batch_regions,
        "missed": [],
        "source": payload.get("source", "vision"),
        "tags": payload.get("tags", []),
    }
    return Finalised(photo["id"], state["run"], out_dir, entries, batch, summary)


def _write_regions(app: App, fin: Finalised) -> dict[int, str]:
    """photo_regions rows for a finalised run, inside the caller's write. Returns idx -> id."""
    ids = {}
    with app.write() as db:
        db.conn.execute("DELETE FROM photo_regions WHERE photo_id = ?", (fin.photo_id,))
        for e in fin.entries:
            rid = uuid7()
            ids[e["index"]] = rid
            db.insert(
                "photo_regions",
                {
                    "id": rid,
                    "photo_id": fin.photo_id,
                    "idx": e["index"],
                    "kind": e["kind"],
                    "bbox": e["bbox"],
                    "quad": e["quad"],
                    "rotation": e["rotation"],
                    "crop_path": str((fin.out_dir / e["crop"]).relative_to(app.root)),
                    "ocr_text": None,
                    "ocr_confidence": None,
                    "barcode": e["barcode"],
                },
            )
        db.update(
            "photos", {"id": fin.photo_id}, {"prep_dir": str(fin.out_dir.relative_to(app.root))}
        )
        app.log("vision.merge", "photo", fin.photo_id, {"run": fin.run, **fin.summary})
    return ids


def _final(app: App, payload: dict[str, Any], state: dict[str, Any]) -> tuple[Finalised, Any]:
    """Outputs, then the book lookups (outside the write lock when called from a preparer)."""
    from ... import staging

    fin = write_outputs(app, payload, state)
    looked = None if payload.get("audit_id") else staging.prepare_batch(app, fin.batch)
    return fin, looked


def _stage(app: App, payload: dict[str, Any], fin: Finalised, looked: Any) -> dict[str, Any]:
    from ... import staging

    ids = _write_regions(app, fin)
    result: dict[str, Any] = {"photo_id": fin.photo_id, "merged": fin.summary}
    if looked is None:
        result["audit_id"] = payload.get("audit_id")
        return result
    for item, _ in looked:  # the regions did not exist when the batch was prepared
        if item.region is not None:
            item.source_ref = ids.get(item.region)
    result.update(staging.stage_prepared(app, looked))
    return result


# -- the review -----------------------------------------------------------------------------
def review_instructions() -> str:
    return (
        resources.files("bookshop_bandit_core.vision.tiles")
        .joinpath("review.md")
        .read_text("utf-8")
    )


def review_payload(app: App, payload: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Render the overview and patches for a review and build its task input."""
    photo, out_dir = _paths(app, payload["photo_id"])
    floor = _read_floor(app)
    found = review.spots(state, floor)
    g = app.config.get
    size = int(g("vision.tiles.review_patch", review.PATCH))
    patches, left_out = review.plan_patches(
        found,
        state["width"],
        state["height"],
        size=size,
        max_patches=int(g("vision.tiles.review_patches", review.MAX_PATCHES)),
    )
    rdir = out_dir / "review"
    if rdir.exists():
        shutil.rmtree(rdir)
    rdir.mkdir(parents=True)
    flagged = {s["label"] for s in found if s["kind"] == "book"}
    with Image.open(app.root / photo["path"]) as im:
        pics = review.render_review(
            im.convert("RGB"), state, patches, flagged, rdir, patch_size=size
        )
    flags_of = {s["label"]: s["flags"] for s in found if s["kind"] == "book"}

    def brief(n: int, rec: dict[str, Any]) -> dict[str, Any]:
        r = rec["reading"]
        b: dict[str, Any] = {"n": n, "pose": rec["pose"]}
        b.update({k: r[k] for k in ("title", "authors", "confidence", "unreadable") if k in r})
        if str(n) in flags_of:
            b["flags"] = flags_of[str(n)]
        return b

    return {
        "photo_id": payload["photo_id"],
        "run": state["run"],
        "photo_size": {"width": state["width"], "height": state["height"]},
        "location": payload.get("location"),
        "audit_id": payload.get("audit_id"),
        "source": payload.get("source", "vision"),
        "tags": payload.get("tags", []),
        "context": payload.get("context"),
        "overview": pics["overview"],
        "patches": [
            {
                "name": p["name"],
                "image": pics["patches"][p["name"]],
                "bounds": {k: p[k] for k in ("x0", "y0", "x1", "y1")},
                "shows": p["spots"],
            }
            for p in patches
        ],
        "not_in_a_patch": left_out,
        "books": [brief(n, rec) for n, rec in enumerate(state["records"], 1)],
        "dropped": [
            {"label": f"D{n}", "quad": d["quad"], "pose": d["pose"], **d["reading"]}
            for n, d in enumerate(state["dropped"], 1)
        ],
        "skipped": [
            {"label": f"S{n}", "quad": sk["quad"], "reason": sk["reason"]}
            for n, sk in enumerate(state["skipped"], 1)
        ],
        "flag_meanings": review.FLAG_TEXT,
        "instructions": review_instructions(),
    }


# -- task hooks ---------------------------------------------------------------------------
def _after_tiles(app: App, payload: dict[str, Any], outputs: dict[str, Any], *, lookups: bool):
    state = merge_state(app, payload, outputs)
    if needs_review(app, state):
        return ("review", state, review_payload(app, payload, state))
    if lookups:
        return ("final", *_final(app, payload, state))
    return ("final", write_outputs(app, payload, state), None)


@tasks.preparer(KIND)
def _prepare(app: App, payload: dict[str, Any], output: dict[str, Any]) -> Any:
    """If this is the run's last tile: merge, then either set up the review or do the
    book lookups, all before the write lock."""
    outputs = _outputs(app, payload, current=output)
    return None if outputs is None else _after_tiles(app, payload, outputs, lookups=True)


@tasks.applier(KIND)
def _apply(
    app: App, payload: dict[str, Any], output: dict[str, Any], prepared: Any = None
) -> dict[str, Any]:
    from ... import staging

    outputs = _outputs(app, payload)  # this task is already marked done
    if outputs is None:
        rows = _run_tasks(app, payload)
        return {
            "tile": payload["tile"],
            "tiles_done": sum(r["status"] == "done" for r in rows),
            "tiles": payload["tiles_total"],
        }
    if prepared is None:  # another tile finished between this one's prepare and apply
        prepared = _after_tiles(app, payload, outputs, lookups=False)
    if prepared[0] == "review":
        _, state, rp = prepared
        tid = tasks.enqueue(
            app,
            REVIEW_KIND,
            rp,
            dedupe_key=f"{REVIEW_KIND}:{payload['photo_id']}:{state['run']}:"
            f"{payload.get('audit_id') or ''}",
        )
        app.log("vision.merge", "photo", payload["photo_id"], {"run": state["run"], "review": tid})
        return {
            "photo_id": payload["photo_id"],
            "merged": state["summary"],
            "review_task": tid,
            "review": {"patches": len(rp["patches"]), "overview": rp["overview"]},
        }
    _, fin, looked = prepared
    if looked is None and not payload.get("audit_id"):
        looked = staging.prepare_batch(app, fin.batch)
    return _stage(app, payload, fin, looked)


def _reviewed_state(app: App, payload: dict[str, Any], output: dict[str, Any]) -> dict[str, Any]:
    _, out_dir = _paths(app, payload["photo_id"])
    state = json.loads((out_dir / "tiles" / "merged.json").read_text())
    if state["run"] != payload["run"]:
        raise UsageError("the photo was tiled again since this review was queued")
    try:
        records, counts = review.apply_changes(state["records"], output["changes"], state["height"])
    except ValueError as e:
        raise ValidationError(str(e), data={"task_kind": REVIEW_KIND}) from e
    return {**state, "records": records, "review": counts}


@tasks.preparer(REVIEW_KIND)
def _prepare_review(app: App, payload: dict[str, Any], output: dict[str, Any]) -> Any:
    return _final(app, payload, _reviewed_state(app, payload, output))


@tasks.applier(REVIEW_KIND)
def _apply_review(
    app: App, payload: dict[str, Any], output: dict[str, Any], prepared: Any = None
) -> dict[str, Any]:
    fin, looked = prepared or _final(app, payload, _reviewed_state(app, payload, output))
    return _stage(app, payload, fin, looked)


# -- training labels ------------------------------------------------------------------------
def _labels(app: App, photo: Any, filename: str) -> dict[str, Any]:
    manifest = json.loads((app.root / photo["prep_dir"] / "manifest.json").read_text())
    stored = {  # outlines a person corrected since the run
        r["idx"]: (json.loads(r["bbox"]), json.loads(r["quad"]))
        for r in app.db.all(
            "SELECT idx, bbox, quad FROM photo_regions WHERE photo_id = ? AND quad IS NOT NULL",
            (photo["id"],),
        )
    }
    regions = []
    for e in manifest["regions"]:
        r = e.get("reading") or {}
        bbox, quad = stored.get(e["index"], (e["bbox"], e["quad"]))
        entry = {"kind": e["kind"], "bbox": bbox, "quad": quad}
        if r.get("title"):
            entry["title"] = r["title"]
        regions.append(entry)
    return {
        "photo": filename,
        "location": manifest.get("location"),
        "source": manifest.get("segmenter"),
        "reviewed": False,
        "regions": regions,
    }


def export_labels(app: App, photo_ids: list[str], out_dir: Path) -> dict[str, Any]:
    """Add photos and their merged regions to an eval/training set (docs/vision-eval.md):
    the photo is copied in and its entry in labels.json replaced. Entries are marked
    ``reviewed: false``: correct them before trusting them as ground truth."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "labels.json"
    existing = json.loads(path.read_text()) if path.exists() else []
    added = []
    for pid in photo_ids:
        photo = app.db.one("SELECT * FROM photos WHERE id = ?", (pid,))
        if not photo:
            raise UsageError(f"no photo {pid}")
        if not photo["prep_dir"] or not (app.root / photo["prep_dir"] / "manifest.json").exists():
            raise UsageError(f"photo {pid} has no regions yet")
        filename = f"{photo['sha256'][:16]}.jpg"
        shutil.copyfile(app.root / photo["path"], out_dir / filename)
        entry = _labels(app, photo, filename)
        existing = [e for e in existing if e.get("photo") != filename] + [entry]
        added.append({"photo": filename, "regions": len(entry["regions"])})
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(existing, indent=1, ensure_ascii=False))
    tmp.replace(path)
    return {"dataset": str(out_dir), "labels": str(path), "photos": added}
