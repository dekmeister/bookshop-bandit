"""GUI notifier: the report is read in `bookshop-bandit-gui`, so there is nothing to deliver.

Every report is saved in the database before a notifier sees it; the GUI's
Notifications screen reads it from there. No network or token is needed.
"""

from __future__ import annotations

from .base import Report


class GuiNotifier:
    name = "gui"

    def __init__(self, app, name: str, cfg: dict):
        self.name = name

    def send(self, report: Report, reply_to: str | None = None) -> str:
        return report.message_id
