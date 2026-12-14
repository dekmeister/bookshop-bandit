"""Location widgets: drag copies from the table onto the tree to move them."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QMimeData, QPoint, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QDrag, QFont, QFontMetrics, QPainter, QPalette, QPixmap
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
    icon_column,
    keep_scroll,
    make_sortable,
    selected_ids,
    set_icon,
    walk,
)

MIME = "application/x-bookshop-bandit-copies"


class CopyTable(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setHeaderLabels(["Title", "Author", "Edition", "Location", "Status", ""])
        self.setRootIsDecorated(False)
        make_sortable(self)
        icon_column(self, 5, 0)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)

    def mimeTypes(self) -> list[str]:
        return [MIME]

    def mimeData(self, items) -> QMimeData:
        data = QMimeData()
        data.setData(MIME, "\n".join(i.data(0, ID) for i in items).encode())
        return data

    def startDrag(self, actions) -> None:
        """Drag a small label naming what moves, not a picture of every row: that covers
        the tree it is dropped on."""
        items = self.selectedItems()
        if not items:
            return
        drag = QDrag(self)
        drag.setMimeData(self.mimeData(items))
        text = f"“{items[0].text(0)}”" if len(items) == 1 else f"{len(items)} copies"
        drag.setPixmap(drag_badge(text, self.font(), self.palette()))
        drag.setHotSpot(QPoint(-12, -12))  # below and right of the pointer, clear of the target
        drag.exec(Qt.DropAction.MoveAction)


def drag_badge(text: str, font: QFont, palette: QPalette) -> QPixmap:
    font = QFont(font)
    font.setBold(True)
    metrics = QFontMetrics(font)
    text = metrics.elidedText(f"Move {text}", Qt.TextElideMode.ElideMiddle, 320)
    width, height = metrics.horizontalAdvance(text) + 20, metrics.height() + 10
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(palette.color(QPalette.ColorRole.Dark))
    painter.setBrush(palette.color(QPalette.ColorRole.ToolTipBase))
    painter.drawRoundedRect(QRectF(0.5, 0.5, width - 1, height - 1), 6, 6)
    painter.setFont(font)
    painter.setPen(palette.color(QPalette.ColorRole.ToolTipText))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, text)
    painter.end()
    return pixmap


class LocationTree(QTreeWidget):
    copies_dropped = Signal(list, str)  # copy ids, location id

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setAcceptDrops(True)
        self.setAutoExpandDelay(700)  # hold a drag over a closed location to open it
        self.target: QTreeWidgetItem | None = None  # where a drop would go, highlighted

    def _item(self, event) -> QTreeWidgetItem | None:
        item = self.itemAt(event.position().toPoint())
        return item if item is not None and item.data(0, ID) else None

    def _mark(self, item: QTreeWidgetItem | None) -> None:
        """Highlight where the copies would go, so a drop never lands by surprise."""
        if item is self.target:
            return
        if self.target is not None:
            self.target.setBackground(0, QBrush())
            self.target.setFont(0, QFont())
        self.target = item
        if item is not None:
            colour = QColor(self.palette().color(QPalette.ColorRole.Highlight))
            colour.setAlpha(150)
            item.setBackground(0, colour)
            font = QFont(self.font())
            font.setBold(True)
            item.setFont(0, font)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        super().dragMoveEvent(event)  # scrolls near the edges and opens closed locations
        item = self._item(event) if event.mimeData().hasFormat(MIME) else None
        self._mark(item)
        if item is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._mark(None)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        item = self._item(event)
        self._mark(None)
        if item is not None and event.mimeData().hasFormat(MIME):
            event.acceptProposedAction()
            ids = bytes(event.mimeData().data(MIME)).decode().split("\n")
            self.copies_dropped.emit(ids, item.data(0, ID))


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
        for column in range(1, self.copies.columnCount() - 1):  # title stretches, icon is fixed
            self.copies.resizeColumnToContents(column)

    def _fill_copies(self, rows: list[CopyRow], marked: set[str]) -> None:
        with filling(self.copies):
            self.copies.clear()
            for r in rows:
                item = SortableItem(
                    self.copies, [r.title, r.author, r.edition, r.location, r.status]
                )
                item.setData(0, ID, r.id)
                set_icon(item, 5, r.has_isbn)
                item.setSelected(r.id in marked)
