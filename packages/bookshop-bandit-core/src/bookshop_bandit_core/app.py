"""The application object: one open instance plus its config and event log."""

from __future__ import annotations

import getpass
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import timeutil
from .config import Config, default_instance_dir
from .db import DB_NAME, Database
from .errors import NotFound, UsageError
from .ids import uuid7


class App:
    def __init__(self, root: Path, db: Database, *, actor: str | None = None, source: str = "cli"):
        self.root = Path(root)
        self.db = db
        self.config = Config(self.root)
        self.actor = actor or os.environ.get("BOOKSHOP_BANDIT_ACTOR") or _user()
        self.source = source
        self._providers = None
        self._overrides: dict[str, Any] = {}

    # -- lifecycle -----------------------------------------------------------------
    @classmethod
    def open(cls, root: Path | str | None = None, **kw: Any) -> "App":
        root = Path(root) if root else default_instance_dir()
        path = root / DB_NAME
        if not path.exists():
            raise NotFound(
                f"no instance at {root} (run `bookshop-bandit init --slug NAME` or pass --instance)",
                data={"path": str(root)},
            )
        db = Database(path)
        applied = db.migrate()
        app = cls(root, db, **kw)
        if not db.one("SELECT id FROM instance"):
            raise UsageError(f"{root} has a database but no instance row; re-run init")
        if 6 in applied:  # the outlines were only in the manifests until now
            from .photos import backfill_outlines

            backfill_outlines(app)
        return app

    @classmethod
    def create(cls, root: Path | str, **kw: Any) -> "App":
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        path = root / DB_NAME
        if path.exists():
            raise UsageError(f"an instance already exists at {root}")
        db = Database(path)
        db.migrate()
        return cls(root, db, **kw)

    def close(self) -> None:
        self.db.close()

    @property
    def data_dir(self) -> Path:
        d = self.root / "data"
        d.mkdir(exist_ok=True)
        return d

    # -- writes and events -----------------------------------------------------------
    @contextmanager
    def write(self) -> Iterator[Database]:
        with self.db.write():
            yield self.db

    def log(
        self,
        action: str,
        entity: str | None = None,
        entity_id: str | None = None,
        data: dict[str, Any] | None = None,
        *,
        source: str | None = None,
    ) -> str:
        """Append to the event log. Must be called inside ``write()``."""
        eid = uuid7()
        self.db.conn.execute(
            "INSERT INTO events (id, ts, actor, source, action, entity, entity_id, data)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                eid,
                timeutil.now(),
                self.actor,
                source or self.source,
                action,
                entity,
                entity_id,
                json.dumps(data or {}, sort_keys=True, ensure_ascii=False, default=str),
            ),
        )
        return eid

    def events_high_water(self) -> str | None:
        return self.db.scalar("SELECT max(id) FROM events")

    def events_position(self) -> int:
        """Append position of the event log: grows with every change, whichever process made it.

        Cheap enough to poll. Event ids are only ordered within one process, so a
        poller compares positions instead.
        """
        return self.db.scalar("SELECT max(rowid) FROM events") or 0

    # -- instance ------------------------------------------------------------------
    @property
    def instance(self) -> dict[str, Any]:
        row = self.db.one("SELECT id, slug, display_name, created, schema_version FROM instance")
        return dict(row) if row else {}

    # -- plugins ---------------------------------------------------------------------
    @property
    def providers(self):
        if self._providers is None:
            from .providers import build_providers

            self._providers = build_providers(self)
        return self._providers

    @providers.setter
    def providers(self, value) -> None:
        self._providers = value

    def override(self, name: str, value: Any) -> None:
        """Inject a plugin instance (tests, embedding)."""
        self._overrides[name] = value

    def overridden(self, name: str) -> Any:
        return self._overrides.get(name)


def _user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return "unknown"
