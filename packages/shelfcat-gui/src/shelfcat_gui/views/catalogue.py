"""Catalogue widgets: a searchable list on the left, the selected record's form on the right."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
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
from .widgets import ID, PlaceCombo, Screen, selected_ids, walk

KINDS = (("work", "Works"), ("author", "Authors"), ("publisher", "Publishers"))
VISIBILITIES = ("default", "public", "private")


class CatalogueScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self.record: Record | None = None
        self.edits: dict[str, QLineEdit | QPlainTextEdit | QComboBox] = {}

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

    # -- events ----------------------------------------------------------------------------
    def _selected(self) -> None:
        ids = selected_ids(self.list)
        if len(ids) == 1:  # two or more are being chosen for a merge
            self.presenter.on_select(ids[0])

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
    def show_list(self, kind: str, query: str, nodes: list[Node], selected: str | None) -> None:
        self.kind.setCurrentIndex(self.kind.findData(kind))
        if not self.typing.isActive():  # never overwrite text still being typed
            if self.search.text() != query:
                self.search.setText(query)
        self.merge.setVisible(kind != "work")
        mode = QAbstractItemView.SelectionMode
        open_ids = {i.data(0, ID) for i in walk(self.list) if i.isExpanded()}
        marked = set(selected_ids(self.list)) | {selected}
        if kind == "work" or len(marked - {None}) < 2:
            marked = {selected}

        def add(parent, node: Node) -> None:
            item = QTreeWidgetItem(parent, [node.text, node.detail])
            item.setData(0, ID, node.id)
            for child in node.children:
                add(item, child)
            if node.id in marked:
                chosen.append(item)
            item.setExpanded(node.id in open_ids)

        chosen: list[QTreeWidgetItem] = []
        with QSignalBlocker(self.list):
            self.list.setSelectionMode(
                mode.SingleSelection if kind == "work" else mode.ExtendedSelection
            )
            self.list.clear()
            for node in nodes:
                add(self.list, node)
            for item in chosen:
                if item.data(0, ID) == selected:
                    self.list.setCurrentItem(item)
            for item in chosen:
                item.setSelected(True)
        if self.list.currentItem():
            self.list.scrollToItem(self.list.currentItem())
        self.list.setColumnWidth(0, 340)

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
        values = keep_typed(None if fresh else self.record, self._typed(), record)
        self.record = record
        self.heading.setText(f"{record.entity.capitalize()}: {record.heading}")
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
        is_copy = record.locations is not None
        self.place.setVisible(is_copy)
        self.place_label.setVisible(is_copy)
        if is_copy:
            self.place.show_places(record.locations, record.location)
        self.visibility.setCurrentText(record.visibility)
        self.tag_box.setVisible(record.taggable)
        self.tags.clear()
        self.tags.addItems(record.tags)
        self.tag.clear()
        self.tag.addItems(record.tag_choices)
        self.tag.setCurrentIndex(-1)
        self.tag.clearEditText()
        self.remove.setVisible(record.removable)
