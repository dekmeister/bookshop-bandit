"""Publishing: snapshot -> publishers -> preview (always) -> targets (opt-in)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .. import schemas
from ..app import App
from ..errors import UsageError
from ..plugins import load
from . import publishers as _p  # noqa: F401 - registers built-ins
from . import snapshot as snap
from . import targets as _t  # noqa: F401 - registers built-ins
from .targets import parse


def outputs(app: App) -> list[dict[str, Any]]:
    outs = app.config.get("publish.outputs") or []
    if not outs:
        return [{"name": "default", "format": "json", "target": None}]
    named = []
    for i, o in enumerate(outs):
        if "format" not in o:
            raise UsageError("each [[publish.outputs]] needs a format")
        named.append({"name": o.get("name") or f"{o['format']}-{i + 1}", **o})
    return named


def _publish_dir(app: App) -> Path:
    d = app.data_dir / "publish"
    d.mkdir(exist_ok=True)
    return d


def build_preview(
    app: App, snapshot: dict[str, Any], out: dict[str, Any]
) -> tuple[Path, list[Path]]:
    preview = _publish_dir(app) / "preview" / out["name"]
    if preview.exists():
        shutil.rmtree(preview)
    pub = load("bookshop_bandit.publishers", out["format"])(app, out)
    files = pub.render(snapshot, preview)
    return preview, files


def diff(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """Works added, removed and changed versus the last published snapshot."""

    def index(s):
        return {w["id"]: w for w in (s or {}).get("works", [])}

    a, b = index(old), index(new)
    changed = []
    for wid in sorted(set(a) & set(b)):
        fields = sorted(k for k in set(a[wid]) | set(b[wid]) if a[wid].get(k) != b[wid].get(k))
        if fields:
            changed.append({"id": wid, "title": b[wid].get("title"), "fields": fields})
    return {
        "added": [{"id": k, "title": b[k].get("title")} for k in sorted(set(b) - set(a))],
        "removed": [{"id": k, "title": a[k].get("title")} for k in sorted(set(a) - set(b))],
        "changed": changed,
    }


def publish(app: App, *, output: str | None = None, push: bool = True) -> dict[str, Any]:
    snapshot = snap.build(app)
    schemas.validate("public/public.schema", snapshot)
    results = []
    for out in outputs(app):
        if output and out["name"] != output:
            continue
        preview, files = build_preview(app, snapshot, out)
        last_path = _publish_dir(app) / "last" / out["name"] / "snapshot.json"
        last = json.loads(last_path.read_text()) if last_path.exists() else None
        entry: dict[str, Any] = {
            "name": out["name"],
            "format": out["format"],
            "preview": str(preview),
            "files": [str(f.relative_to(preview)) for f in files],
            "diff": diff(last, snapshot),
            "pushed": False,
        }
        if push and out.get("target"):
            kind, dest = parse(out["target"])
            target = load("bookshop_bandit.targets", kind)(dest, out)
            entry["push"] = target.push(files, preview)
            entry["pushed"] = True
            last_path.parent.mkdir(parents=True, exist_ok=True)
            last_path.write_text(json.dumps(snapshot, sort_keys=True))
            with app.write():
                app.log(
                    "publish.push",
                    "instance",
                    app.instance["id"],
                    {
                        "output": out["name"],
                        "target": out["target"],
                        "works": snapshot["counts"]["works"],
                    },
                )
        elif push:
            entry["note"] = "no target configured: preview only"
        results.append(entry)
    if output and not results:
        raise UsageError(f"no publish output named '{output}'")
    return {
        "counts": snapshot["counts"],
        "outputs": results,
        "auto": bool(app.config.get("publish.auto")),
    }
