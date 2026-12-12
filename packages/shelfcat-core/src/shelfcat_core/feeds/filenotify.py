"""File notifier: writes each report as a text file (local runs, testing, Syncthing folders)."""

from __future__ import annotations

import os
from pathlib import Path

from .base import Report


class FileNotifier:
    name = "file"

    def __init__(self, app, name: str, cfg: dict):
        self.dir = Path(os.path.expanduser(cfg.get("path") or (app.data_dir / "reports")))

    def send(self, report: Report, reply_to: str | None = None) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self.dir / f"{report.id}.txt"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(
            f"Subject: {report.subject}\nMessage-ID: <{report.message_id}>\n\n{report.body}",
            encoding="utf-8",
        )
        tmp.replace(p)
        return report.message_id
