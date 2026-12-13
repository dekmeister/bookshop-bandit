"""Notifications: the reports, newest first, with a way to each open question."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from bookshop_bandit_core import reports

from .base import Presenter, ScreenView, navigation


@dataclass
class ReportRow:
    id: str
    title: str
    detail: str


@dataclass
class QuestionRow:
    item_id: str
    text: str
    open: bool


@dataclass
class ReportPage:
    body: str
    questions: list[QuestionRow]


class NotificationsView(ScreenView, Protocol):
    def show_reports(self, rows: list[ReportRow], selected: str | None) -> None: ...

    def show_report(self, page: ReportPage | None) -> None: ...


def _when(sent: str | None) -> str:
    return sent[:16].replace("T", " ") + " UTC" if sent else "not sent"


class NotificationsPresenter(Presenter):
    reads = ("reports list", "reports show")

    def __init__(self, *args: Any):
        super().__init__(*args)
        self.selected: str | None = None
        self._newest: str | None = None

    def refresh(self) -> None:
        rows = reports.list_reports(self.app)
        ids = [r["id"] for r in rows]
        newest = ids[0] if ids else None
        # a new report comes to the front; otherwise the reader keeps their place
        if newest != self._newest or self.selected not in ids:
            self.selected = newest
        self._newest = newest
        self.view.show_reports(
            [ReportRow(r["id"], r["subject"], _when(r["sent"])) for r in rows], self.selected
        )
        self._show()

    def _show(self) -> None:
        if self.selected is None:
            self.view.show_report(None)
            return
        report = reports.show(self.app, self.selected)
        self.view.show_report(
            ReportPage(
                body=report["body"],
                questions=[
                    QuestionRow(
                        q["item_id"],
                        f"{q['number']}. {q['question']}" + ("" if q["open"] else " (answered)"),
                        q["open"],
                    )
                    for q in report["questions"]
                ],
            )
        )

    @navigation
    def on_select(self, report_id: str) -> None:
        self.selected = report_id
        self._show()

    @navigation
    def on_open_question(self, item_id: str) -> None:
        self.shell.open_item(item_id)
