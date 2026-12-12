"""Instance identity: init, show, fork."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from . import timeutil
from .app import App
from .db import DB_NAME, Database
from .errors import UsageError
from .ids import uuid7

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


def check_slug(slug: str) -> str:
    if not SLUG_RE.match(slug or ""):
        raise UsageError("slug must be lowercase letters, digits and hyphens, e.g. 'attic'")
    return slug


def init(root: Path | str, slug: str, display_name: str | None = None, **kw: Any) -> App:
    check_slug(slug)
    app = App.create(root, **kw)
    iid = uuid7()
    with app.write() as db:
        db.insert(
            "instance",
            {
                "id": iid,
                "slug": slug,
                "display_name": display_name or slug.title(),
                "created": timeutil.now(),
                "schema_version": db.user_version,
            },
        )
        app.log("instance.init", "instance", iid, {"slug": slug})
    return app


def show(app: App) -> dict[str, Any]:
    from .normalise import NORMALISER_VERSION
    from . import __version__

    return {
        **app.instance,
        "path": str(app.root),
        "generator_version": __version__,
        "normaliser_version": NORMALISER_VERSION,
    }


def rename(app: App, slug: str | None = None, display_name: str | None = None) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    if slug:
        vals["slug"] = check_slug(slug)
    if display_name:
        vals["display_name"] = display_name
    if not vals:
        raise UsageError("nothing to change")
    with app.write() as db:
        db.update("instance", {"singleton": 1}, vals)
        app.log("instance.rename", "instance", app.instance["id"], vals)
    return show(app)


def fork(app: App, dest: Path | str, slug: str, display_name: str | None = None) -> dict[str, Any]:
    """Copy this instance's database to ``dest`` and give the copy a new identity."""
    check_slug(slug)
    dest = Path(dest)
    if (dest / DB_NAME).exists():
        raise UsageError(f"an instance already exists at {dest}")
    dest.mkdir(parents=True, exist_ok=True)
    with app.write():
        app.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    # sqlite backup API gives a consistent copy even with WAL
    target = Database(dest / DB_NAME)
    app.db.conn.backup(target.conn)
    old = app.instance
    new_id = uuid7()
    forked = App(dest, target, actor=app.actor, source=app.source)
    with forked.write() as db:
        db.conn.execute(
            "UPDATE instance SET id = ?, slug = ?, display_name = ?, created = ?",
            (new_id, slug, display_name or slug.title(), timeutil.now()),
        )
        forked.log(
            "instance.fork", "instance", new_id, {"from_id": old["id"], "from_slug": old["slug"]}
        )
    for name in ("config.toml", "policy.toml", "profile.toml", "profile.md"):
        src = app.root / name
        if src.is_file():
            shutil.copy2(src, dest / name)
    result = show(forked)
    forked.close()
    return result
