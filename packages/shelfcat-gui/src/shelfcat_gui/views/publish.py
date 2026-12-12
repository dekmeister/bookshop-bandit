"""Publish preview widgets."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..presenters.publish import OutputDiff
from .widgets import Screen


class PublishScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        build = QPushButton("Rebuild preview")
        build.clicked.connect(lambda: self.presenter.on_build())
        self.outputs = QTreeWidget()
        self.outputs.setHeaderHidden(True)
        top = QHBoxLayout()
        top.addWidget(self.summary, 1)
        top.addWidget(build)
        col = QVBoxLayout(self)
        col.addLayout(top)
        col.addWidget(self.outputs)

    def show_summary(self, text: str) -> None:
        self.summary.setText(text)

    def show_outputs(self, outputs: list[OutputDiff]) -> None:
        self.outputs.clear()
        for out in outputs:
            top = QTreeWidgetItem(self.outputs, [out.name])
            top.setToolTip(0, out.folder)
            top.setExpanded(True)
            for label, titles in (
                ("Added", out.added),
                ("Changed", out.changed),
                ("Removed", out.removed),
            ):
                group = QTreeWidgetItem(top, [f"{label}: {len(titles)}"])
                for title in titles:
                    QTreeWidgetItem(group, [title])
                group.setExpanded(True)
