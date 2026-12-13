"""Deterministic JSON export of the full catalogue, and rebuild from it (SC-02).

Raw column values are exported unchanged, so export -> import -> export is
byte-identical. ``api_cache`` is excluded: it is a cache, rebuilt on demand.
Import is a rebuild, not a change, so it writes no events of its own.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .db import DB_NAME, Database
from .errors import UsageError

FORMAT = "bookshop-bandit-export"
FORMAT_VERSION = 1
EXCLUDED = {"api_cache", "sqlite_sequence"}


def _tables(db: Database) -> list[str]:
    return [
        r["name"]
        for r in db.all(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        if r["name"] not in EXCLUDED
    ]


def _order(db: Database, table: str) -> str:
    info = db.all(f"PRAGMA table_info({table})")
    pk = [r["name"] for r in sorted(info, key=lambda r: r["pk"]) if r["pk"]]
    return ", ".join(pk or [r["name"] for r in info])


def export_data(db: Database) -> dict[str, Any]:
    tables = {}
    for t in _tables(db):
        rows = db.all(f"SELECT * FROM {t} ORDER BY {_order(db, t)}")
        tables[t] = [dict(r) for r in rows]
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "schema_version": db.user_version,
        "tables": tables,
    }


def dumps(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, indent=1) + "\n"


def export_json(app, path: Path | str | None = None) -> str:
    text = dumps(export_data(app.db))
    if path:
        p = Path(path)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(p)
    return text


def import_json(src: Path | str, root: Path | str, *, force: bool = False) -> dict[str, Any]:
    data = json.loads(Path(src).read_text(encoding="utf-8"))
    if data.get("format") != FORMAT or data.get("format_version") != FORMAT_VERSION:
        raise UsageError("not a bookshop-bandit export (or an unsupported format version)")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    target = root / DB_NAME
    if target.exists():
        if not force:
            raise UsageError(f"{target} exists; pass --force to replace it")
        for suffix in ("", "-wal", "-shm"):
            Path(str(target) + suffix).unlink(missing_ok=True)
    db = Database(target)
    db.migrate(target=data["schema_version"])
    if db.user_version != data["schema_version"]:
        raise UsageError(
            f"export schema {data['schema_version']} is newer than this bookshop-bandit"
        )
    counts = {}
    db.conn.execute("PRAGMA foreign_keys = OFF")
    with db.write() as conn:
        for table, rows in data["tables"].items():
            if not db.table_exists(table):
                raise UsageError(f"unknown table in export: {table}")
            for row in rows:
                cols = list(row)
                conn.execute(
                    f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                    [row[c] for c in cols],
                )
            counts[table] = len(rows)
        problems = conn.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise UsageError(f"export has {len(problems)} dangling references")
    db.conn.execute("PRAGMA foreign_keys = ON")
    db.migrate()
    db.close()
    return {"path": str(target), "rows": counts}
