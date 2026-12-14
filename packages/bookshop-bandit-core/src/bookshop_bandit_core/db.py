"""SQLite storage: connection, numbered migrations, writer file lock."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sqlite3
import time
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import Any

from .errors import LockHeld

DB_NAME = "catalogue.sqlite"
LOCK_NAME = "bookshop-bandit.lock"


# first line of a migration that rebuilds a table other tables refer to by foreign key
REBUILD_MARK = "-- rebuild"


def migrations() -> list[tuple[int, str, str]]:
    out = []
    for entry in resources.files("bookshop_bandit_core.migrations").iterdir():
        m = re.match(r"^(\d{4})_(.+)\.sql$", entry.name)
        if m:
            out.append((int(m.group(1)), m.group(2), entry.read_text(encoding="utf-8")))
    out.sort()
    return out


def latest_version() -> int:
    ms = migrations()
    return ms[-1][0] if ms else 0


class Database:
    def __init__(
        self, path: Path, *, lock_path: Path | None = None, lock_timeout: float | None = None
    ):
        self.path = Path(path)
        self.lock_path = lock_path or self.path.with_name(LOCK_NAME)
        self.lock_timeout = float(
            lock_timeout
            if lock_timeout is not None
            else os.environ.get("BOOKSHOP_BANDIT_LOCK_TIMEOUT", 5.0)
        )
        self.conn = sqlite3.connect(self.path, isolation_level=None, timeout=self.lock_timeout)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self._depth = 0
        self._lock_fh = None

    def close(self) -> None:
        self.conn.close()

    # -- locking and transactions -------------------------------------------------
    def _acquire(self) -> None:
        fh = open(self.lock_path, "a+")
        deadline = time.monotonic() + self.lock_timeout
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._lock_fh = fh
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    fh.close()
                    raise LockHeld(f"another writer holds {self.lock_path}")
                time.sleep(0.05)

    def _release(self) -> None:
        if self._lock_fh:
            fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_UN)
            self._lock_fh.close()
            self._lock_fh = None

    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """Serialised write transaction (file lock + BEGIN IMMEDIATE); re-entrant."""
        if self._depth:
            self._depth += 1
            try:
                yield self.conn
            finally:
                self._depth -= 1
            return
        self._acquire()
        self._depth = 1
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")
        finally:
            self._depth = 0
            self._release()

    # -- helpers -------------------------------------------------------------------
    def one(self, sql: str, params: Any = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def scalar(self, sql: str, params: Any = ()) -> Any:
        row = self.conn.execute(sql, params).fetchone()
        return row[0] if row else None

    def insert(self, table: str, row: dict[str, Any]) -> None:
        cols = list(row)
        self.conn.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            [_encode(row[c]) for c in cols],
        )

    def update(self, table: str, key: dict[str, Any], values: dict[str, Any]) -> int:
        sets = ", ".join(f"{c} = ?" for c in values)
        where = " AND ".join(f"{c} = ?" for c in key)
        cur = self.conn.execute(
            f"UPDATE {table} SET {sets} WHERE {where}",
            [_encode(v) for v in values.values()] + list(key.values()),
        )
        return cur.rowcount

    def table_exists(self, name: str) -> bool:
        return bool(
            self.scalar("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,))
        )

    # -- migrations ----------------------------------------------------------------
    @property
    def user_version(self) -> int:
        return int(self.scalar("PRAGMA user_version"))

    def migrate(self, target: int | None = None) -> list[int]:
        applied = []
        current = self.user_version
        for version, _name, sql in migrations():
            if version <= current or (target is not None and version > target):
                continue
            # A migration that rebuilds a table other tables refer to turns foreign keys off
            # (SQLite's own procedure: this pragma is ignored inside a transaction) and checks
            # them before it commits.
            rebuild = sql.lstrip().startswith(REBUILD_MARK)
            if rebuild:
                self.conn.execute("PRAGMA foreign_keys = OFF")
            try:
                with self.write() as conn:
                    for stmt in _split_sql(sql):
                        conn.execute(stmt)
                    if rebuild and conn.execute("PRAGMA foreign_key_check").fetchall():
                        raise sqlite3.IntegrityError(f"migration {version} broke foreign keys")
                    conn.execute(f"PRAGMA user_version = {version}")
                    if self.table_exists("instance"):
                        conn.execute("UPDATE instance SET schema_version = ?", (version,))
            finally:
                if rebuild:
                    self.conn.execute("PRAGMA foreign_keys = ON")
            applied.append(version)
        return applied


def _encode(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return value


def _split_sql(sql: str) -> list[str]:
    """Split a migration into statements, keeping trigger bodies intact."""
    stmts, buf = [], []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        buf.append(line)
        joined = "\n".join(buf)
        if stripped.endswith(";") and sqlite3.complete_statement(joined):
            stmts.append(joined)
            buf = []
    if buf:
        stmts.append("\n".join(buf))
    return stmts


def loads(value: str | None, default: Any = None) -> Any:
    if value is None:
        return default
    return json.loads(value)
