"""Publisher plugins (entry-point group ``bookshop_bandit.publishers``): render a PublicSnapshot.

A publisher receives only the snapshot, never the database, so a new format
cannot leak a private field.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Protocol

from ..plugins import register_builtin

register_builtin(
    "bookshop_bandit.publishers", "json", "bookshop_bandit_core.publish.publishers:JsonPublisher"
)


class Publisher(Protocol):
    name: str

    def render(self, snapshot: dict[str, Any], out_dir: Path) -> list[Path]: ...


def dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1) + "\n"


class JsonPublisher:
    """catalogue.json (the viewer contract) plus manifest.json (identity, file hashes)."""

    name = "json"

    def __init__(self, app=None, options: dict[str, Any] | None = None):
        self.options = options or {}

    def render(self, snapshot: dict[str, Any], out_dir: Path) -> list[Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        cat = out_dir / "catalogue.json"
        cat.write_text(dumps(snapshot), encoding="utf-8")
        data = cat.read_bytes()
        manifest = {
            "schema_version": snapshot["schema_version"],
            "instance": snapshot["instance"],
            "counts": snapshot["counts"],
            "files": [
                {
                    "path": "catalogue.json",
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data),
                    "format": "json",
                }
            ],
        }
        man = out_dir / "manifest.json"
        man.write_text(dumps(manifest), encoding="utf-8")
        return [cat, man]  # manifest last: written after what it describes
