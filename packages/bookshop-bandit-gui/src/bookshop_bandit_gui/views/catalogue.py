"""Catalogue widgets: a searchable list on the left, the selected record's form on the right."""

from __future__ import annotations

from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..presenters.catalogue import Node, Record, keep_typed
from .widgets import (
    ID,
    PlaceCombo,
    Screen,
    SortableItem,
    filling,
    keep_scroll,
    make_sortable,
    selected_ids,
    shortcut,
    walk,
)

KINDS = (("work", "Works"), ("author", "Authors"), ("publisher", "Publishers"))
VISIBILITIES = ("default", "public", "private")


class CatalogueScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self.record: Record | None = None
        self.edits: dict[str, QLineEdit | QPlainTextEdit | QComboBox] = {}
        self._listed: tuple[str, str] | None = None  # (kind, query) of the list on screen
        self._selecting = False

        self.kind = QComboBox()
        for value, text in KINDS:
            self.kind.addItem(text, value)
        self.kind.activated.connect(lambda i: self.presenter.on_kind(self.kind.itemData(i)))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search titles, authors, series or ISBN")
        self.search.setClearButtonEnabled(True)
        self.typing = QTimer(self, singleShot=True, interval=250)
        self.search.textEdited.connect(lambda _t: self.typing.start())
        self.typing.timeout.connect(lambda: self.presenter.on_search(self.search.text()))
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Name", "Details"])
        self.list.setAlternatingRowColors(True)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setColumnWidth(0, 340)
        make_sortable(self.list)
        # queued: redrawing the tree from inside its own selection signal is not safe
        self.list.itemSelectionChanged.connect(self._selected, Qt.ConnectionType.QueuedConnection)
        self.merge = QPushButton("Merge the two selected…")
        self.merge.clicked.connect(self._merge)

        self.heading = QLabel()
        self.heading.setWordWrap(True)
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.form = QFormLayout()
        self.save = QPushButton("Save changes")
        self.save.clicked.connect(lambda: self.presenter.on_save(self._typed()))
        self.place = PlaceCombo()
        self.place.chosen.connect(lambda i: self.presenter.on_move(i))
        self.place_label = QLabel("Location")
        self.visibility = QComboBox()
        self.visibility.addItems(VISIBILITIES)
        self.visibility.textActivated.connect(lambda v: self.presenter.on_visibility(v))
        self.tags = QListWidget()
        self.tags.setMaximumHeight(90)
        self.tag = QComboBox()
        self.tag.setEditable(True)
        self.tag.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.tag.lineEdit().setPlaceholderText("group:value")
        add_tag, drop_tag = QPushButton("Add tag"), QPushButton("Remove tag")
        add_tag.clicked.connect(lambda: self.presenter.on_tag(self.tag.currentText()))
        drop_tag.clicked.connect(self._untag)
        self.tag_box = QWidget()
        box = QVBoxLayout(self.tag_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(QLabel("Tags"))
        box.addWidget(self.tags)
        row = QHBoxLayout()
        row.addWidget(self.tag, 1)
        row.addWidget(add_tag)
        row.addWidget(drop_tag)
        box.addLayout(row)
        self.remove = QPushButton("Remove…")
        self.remove.clicked.connect(lambda: self.presenter.on_remove())

        left = QWidget()
        col = QVBoxLayout(left)
        top = QHBoxLayout()
        top.addWidget(self.kind)
        top.addWidget(self.search, 1)
        col.addLayout(top)
        col.addWidget(self.list)
        col.addWidget(self.merge)

        self.panel = QWidget()
        col = QVBoxLayout(self.panel)
        col.addWidget(self.heading)
        col.addLayout(self.form)
        col.addWidget(self.save)
        settings = QFormLayout()
        settings.addRow(self.place_label, self.place)
        settings.addRow("Visibility", self.visibility)
        col.addLayout(settings)
        col.addWidget(self.tag_box)
        col.addWidget(self.remove)
        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.panel)
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(scroll)
        split.setSizes([600, 500])
        QVBoxLayout(self).addWidget(split)
        shortcut(self, QKeySequence("Ctrl+S"), self._save, Qt.ShortcutContext.WindowShortcut)
        # on the list only: in a text field, Delete edits the text
        shortcut(self.list, QKeySequence("Delete"), lambda: self.presenter.on_remove())

    # -- events ----------------------------------------------------------------------------
    def _selected(self) -> None:
        ids = selected_ids(self.list)
        if not ids:
            return
        item = self.list.currentItem()
        current = item.data(0, ID) if item else ids[0]
        self._selecting = True  # the user's own click: the list stays where it is
        try:
            self.presenter.on_select(current, ids)
        finally:
            self._selecting = False

    def _save(self) -> None:
        if self.save.isVisible():
            self.presenter.on_save(self._typed())

    def focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def _merge(self) -> None:
        ids = selected_ids(self.list)
        if self.kind.currentData() == "author":
            self.presenter.on_merge_authors(ids)
        else:
            self.presenter.on_merge_publishers(ids)

    def _untag(self) -> None:
        if self.tags.currentItem():
            self.presenter.on_untag(self.tags.currentItem().text())

    # -- drawing ---------------------------------------------------------------------------
    def show_list(
        self,
        kind: str,
        query: str,
        nodes: list[Node],
        current: str | None,
        *,
        selected: list[str] = (),
    ) -> None:
        self.kind.setCurrentIndex(self.kind.findData(kind))
        if not self.typing.isActive():  # never overwrite text still being typed
            if self.search.text() != query:
                self.search.setText(query)
        self.merge.setVisible(kind != "work")
        open_ids = {i.data(0, ID) for i in walk(self.list) if i.isExpanded()}
        before = self.list.currentItem().data(0, ID) if self.list.currentItem() else None
        marked = set(selected) or {current}

        def add(parent, node: Node) -> None:
            item = SortableItem(parent, [node.text, node.detail])
            item.setData(0, ID, node.id)
            for child in node.children:
                add(item, child)
            item.setExpanded(node.id in open_ids)

        def draw() -> None:
            with filling(self.list):
                self.list.clear()
                for node in nodes:
                    add(self.list, node)
            for item in walk(self.list):
                if item.data(0, ID) == current:
                    self.list.setCurrentItem(item, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
                if item.data(0, ID) in marked:
                    item.setSelected(True)

        with QSignalBlocker(self.list):
            if self._listed == (kind, query):
                with keep_scroll(self.list):
                    draw()
            else:  # a different list starts at the top
                draw()
        fresh_list, self._listed = self._listed != (kind, query), (kind, query)
        if not self._selecting and (before != current or fresh_list) and self.list.currentItem():
            self.list.scrollToItem(self.list.currentItem())

    def _typed(self) -> dict[str, str]:
        def text(widget) -> str:
            if isinstance(widget, QComboBox):
                return widget.currentText()
            return widget.toPlainText() if isinstance(widget, QPlainTextEdit) else widget.text()

        return {name: text(widget).strip() for name, widget in self.edits.items()}

    def has_unsaved_edits(self) -> bool:
        if not self.record:
            return False
        typed = self._typed()
        return any(typed[f.name] != f.value for f in self.record.fields)

    def show_record(self, record: Record | None, *, fresh: bool = False) -> None:
        self.panel.setVisible(record is not None)
        if record is None:
            self.record, self.edits = None, {}
            return
        same = self.record is not None and self.record.id == record.id
        tag_typed = self.tag.currentText() if same else ""
        tag_marked = self.tags.currentItem().text() if same and self.tags.currentItem() else None
        values = keep_typed(None if fresh else self.record, self._typed(), record)
        self.record = record
        several = len(record.ids) > 1
        self.heading.setText(
            record.heading if several else f"{record.entity.capitalize()}: {record.heading}"
        )
        self.save.setVisible(bool(record.fields))
        if not same:  # the same record keeps its widgets, and so the cursor position
            while self.form.rowCount():
                self.form.removeRow(0)
            self.edits = {}
            for f in record.fields:
                if f.choices:
                    widget = QComboBox()
                    widget.addItems(f.choices)
                elif f.long:
                    widget = QPlainTextEdit()
                    widget.setTabChangesFocus(True)
                    widget.setMaximumHeight(80)
                else:
                    widget = QLineEdit()
                self.edits[f.name] = widget
                self.form.addRow(f.label, widget)
        shown = self._typed()
        for name, widget in self.edits.items():
            if shown[name] == values[name]:
                continue
            if isinstance(widget, QComboBox):
                widget.setCurrentText(values[name])
            elif isinstance(widget, QPlainTextEdit):
                widget.setPlainText(values[name])
            else:
                widget.setText(values[name])
                widget.setCursorPosition(0)
        is_copy = record.locations is not None  # only copies can be moved
        self.place.setVisible(is_copy)
        self.place_label.setVisible(is_copy)
        if is_copy:
            self.place.show_places(record.locations, record.location)
        self.visibility.setCurrentIndex(self.visibility.findText(record.visibility))  # -1: mixed
        self.tag_box.setVisible(record.taggable)
        self.tags.clear()
        self.tags.addItems(record.tags)
        if tag_marked in record.tags:
            self.tags.setCurrentRow(record.tags.index(tag_marked))
        self.tag.clear()
        self.tag.addItems(record.tag_choices)
        self.tag.setCurrentIndex(-1)
        self.tag.clearEditText()
        if tag_typed and tag_typed not in record.tags:  # half typed, not yet added
            self.tag.setEditText(tag_typed)
        self.remove.setVisible(record.removable)
