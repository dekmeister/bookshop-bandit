"""Notification widgets."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..presenters.notifications import ReportPage, ReportRow
from .widgets import ID, Screen, fill_list, selected_ids


class NotificationsScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self.reports = QListWidget()
        self.reports.itemSelectionChanged.connect(self._selected)
        self.body = QPlainTextEdit()
        self.body.setReadOnly(True)
        self.questions = QListWidget()
        self.questions.setWordWrap(True)
        # queued: opening a question switches screens under the list
        self.questions.itemActivated.connect(self._open, Qt.ConnectionType.QueuedConnection)
        right = QWidget()
        col = QVBoxLayout(right)
        col.addWidget(self.body, 2)
        col.addWidget(QLabel("Questions (double-click an open one to answer it in Review)"))
        col.addWidget(self.questions, 1)
        split = QSplitter()
        split.addWidget(self.reports)
        split.addWidget(right)
        split.setStretchFactor(1, 3)
        split.setSizes([320, 780])
        QVBoxLayout(self).addWidget(split)

    def _selected(self) -> None:
        ids = selected_ids(self.reports)
        if ids:
            self.presenter.on_select(ids[0])

    def _open(self, item: QListWidgetItem) -> None:
        if item.data(ID):
            self.presenter.on_open_question(item.data(ID))

    def show_reports(self, rows: list[ReportRow], selected: str | None) -> None:
        fill_list(self.reports, [(r.id, r.title, r.detail) for r in rows], selected)

    def show_report(self, page: ReportPage | None) -> None:
        self.body.setPlainText(page.body if page else "No reports yet.")
        self.questions.clear()
        for q in page.questions if page else []:
            item = QListWidgetItem(q.text)
            if q.open:
                item.setData(ID, q.item_id)
            else:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.questions.addItem(item)
