"""Location widgets: drag copies from the table onto the tree to move them."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QMimeData, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..presenters.locations import CopyRow
from .widgets import (
    ID,
    Screen,
    SortableItem,
    filling,
    keep_scroll,
    make_sortable,
    selected_ids,
    walk,
)

MIME = "application/x-bookshop-bandit-copies"


class CopyTable(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setHeaderLabels(["Title", "Author", "Edition", "Location", "Status"])
        self.setRootIsDecorated(False)
        make_sortable(self)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)

    def mimeTypes(self) -> list[str]:
        return [MIME]

    def mimeData(self, items) -> QMimeData:
        data = QMimeData()
        data.setData(MIME, "\n".join(i.data(0, ID) for i in items).encode())
        return data


class LocationTree(QTreeWidget):
    copies_dropped = Signal(list, str)  # copy ids, location id

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setAcceptDrops(True)

    def _target(self, event) -> str | None:
        item = self.itemAt(event.position().toPoint())
        return item.data(0, ID) if item else None

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        super().dragMoveEvent(event)  # scrolls near the edges
        if event.mimeData().hasFormat(MIME) and self._target(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        target = self._target(event)
        if target and event.mimeData().hasFormat(MIME):
            event.acceptProposedAction()
            ids = bytes(event.mimeData().data(MIME)).decode().split("\n")
            self.copies_dropped.emit(ids, target)


class LocationsScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self._shown_place: str | None = None  # the location whose copies are listed
        queued = Qt.ConnectionType.QueuedConnection
        self.tree = LocationTree()
        self.tree.itemSelectionChanged.connect(self._selected, queued)
        self.tree.copies_dropped.connect(self._dropped, queued)
        self.copies = CopyTable()
        self.copies.itemActivated.connect(self._open, queued)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.PlainText)

        bar = QHBoxLayout()
        for text, handler in (
            ("New site", lambda: self.presenter.on_add(None)),
            ("Add inside", lambda: self._with_location(self.presenter.on_add)),
            ("Rename", lambda: self._with_location(self.presenter.on_rename)),
            ("Alias", lambda: self._with_location(self.presenter.on_alias)),
        ):
            button = QPushButton(text)
            button.clicked.connect(handler)
            bar.addWidget(button)
        left, right = QWidget(), QWidget()
        col = QVBoxLayout(left)
        col.addWidget(self.tree)
        col.addLayout(bar)
        col = QVBoxLayout(right)
        col.addWidget(self.heading)
        col.addWidget(self.copies)
        col.addWidget(QLabel("Drag copies onto a location to move them."))
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 2)
        split.setSizes([360, 740])
        QVBoxLayout(self).addWidget(split)

    # -- events ----------------------------------------------------------------------------
    def _selected(self) -> None:
        ids = selected_ids(self.tree)
        if ids:
            self.presenter.on_select(ids[0])

    def _with_location(self, handler) -> None:
        ids = selected_ids(self.tree)
        if ids and ids[0]:
            handler(ids[0])
        else:
            self.show_message("Select a location first.", error=True)

    def _dropped(self, copy_ids: list[str], location_id: str) -> None:
        self.presenter.on_move(copy_ids, location_id)

    def _open(self, *_args: Any) -> None:
        ids = selected_ids(self.copies)
        if ids:
            self.presenter.on_open_copy(ids[0])

    # -- drawing ---------------------------------------------------------------------------
    def show_tree(self, nodes: list[dict[str, Any]], selected: str | None) -> None:
        def add(parent, node: dict[str, Any]) -> None:
            item = QTreeWidgetItem(parent, [node["name"]])
            item.setData(0, ID, node["id"])
            aliases = f" — also {', '.join(node['aliases'])}" if node["aliases"] else ""
            item.setToolTip(0, f"{node['kind']}{aliases}")
            for child in node["children"]:
                add(item, child)
            if node["id"] == selected:
                self.tree.setCurrentItem(item)

        closed = {i.data(0, ID) for i in walk(self.tree) if i.childCount() and not i.isExpanded()}
        with QSignalBlocker(self.tree), keep_scroll(self.tree):
            self.tree.clear()
            for node in nodes:
                add(self.tree, node)
            unplaced = QTreeWidgetItem(self.tree, ["No location"])
            if selected is None:
                self.tree.setCurrentItem(unplaced)
            self.tree.expandAll()
            for item in walk(self.tree):
                if item.data(0, ID) in closed:
                    item.setExpanded(False)

    def show_copies(self, heading: str, rows: list[CopyRow]) -> None:
        self.heading.setText(heading)
        place = heading.rsplit(" · ", 1)[0]
        if place == self._shown_place:  # redrawn: keep the selection and the scroll
            marked = set(selected_ids(self.copies))
            with keep_scroll(self.copies):
                self._fill_copies(rows, marked)
            return
        self._shown_place = place
        self._fill_copies(rows, set())
        for column in range(self.copies.columnCount()):
            self.copies.resizeColumnToContents(column)

    def _fill_copies(self, rows: list[CopyRow], marked: set[str]) -> None:
        with filling(self.copies):
            self.copies.clear()
            for r in rows:
                item = SortableItem(
                    self.copies, [r.title, r.author, r.edition, r.location, r.status]
                )
                item.setData(0, ID, r.id)
                item.setSelected(r.id in marked)
