"""Catalogue widgets: a searchable list on the left; on the right, the selected book all at
once (its work, an edition and a copy, each switchable to the others), or another record."""

from __future__ import annotations

from typing import Iterable

from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from ..presenters.catalogue import Node, Record, Section, keep_typed
from .widgets import (
    ID,
    PhotoLevels,
    PlaceCombo,
    Screen,
    SortableItem,
    filling,
    icon_column,
    keep_scroll,
    make_sortable,
    selected_ids,
    set_icon,
    shortcut,
    walk,
)

KINDS = (("work", "Works"), ("author", "Authors"), ("publisher", "Publishers"))
VISIBILITIES = ("default", "public", "private")
LOCKED = "Managed by its ISBN: these details come from the book providers."


class RecordBox(QGroupBox):
    """One record's form and settings. The screen's presenter gets the record's id."""

    def __init__(self, screen: "CatalogueScreen"):
        super().__init__()
        self.screen = screen
        self.record: Record | None = None
        self.edits: dict[str, QLineEdit | QPlainTextEdit | QComboBox] = {}

        def presenter():
            return screen.presenter

        def rid() -> str:
            return self.record.id if self.record else ""

        self.switch = QComboBox()
        self.switch.activated.connect(self._switched)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.note = QLabel(LOCKED)
        self.note.setWordWrap(True)
        self.note.setEnabled(False)  # greyed, like the fields it explains
        self.form = QFormLayout()
        self.place = PlaceCombo()
        self.place.chosen.connect(lambda i: presenter().on_move(rid(), i))
        self.place_label = QLabel("Location")
        self.visibility = QComboBox()
        self.visibility.addItems(VISIBILITIES)
        self.visibility.textActivated.connect(lambda v: presenter().on_visibility(rid(), v))
        self.tags = QListWidget()
        self.tags.setMaximumHeight(48)
        self.tag = QComboBox()
        self.tag.setEditable(True)
        self.tag.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.tag.lineEdit().setPlaceholderText("group:value")
        add_tag, drop_tag = QPushButton("Add tag"), QPushButton("Remove tag")
        add_tag.clicked.connect(lambda: presenter().on_tag(rid(), self.tag.currentText()))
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
        self.photos = PhotoLevels()
        self.remove = QPushButton("Remove…")
        self.remove.clicked.connect(lambda: presenter().on_remove(rid()))

        col = QVBoxLayout(self)
        col.addWidget(self.switch)
        col.addWidget(self.detail)
        col.addWidget(self.note)
        col.addWidget(self.photos)  # first: to check the record against the book itself
        col.addLayout(self.form)
        settings = QFormLayout()
        settings.addRow(self.place_label, self.place)
        settings.addRow("Visibility", self.visibility)
        col.addLayout(settings)
        col.addWidget(self.tag_box)
        col.addWidget(self.remove, 0, Qt.AlignmentFlag.AlignRight)

    def _switched(self, n: int) -> None:
        chosen = self.switch.itemData(n)
        if self.record and chosen != self.record.id:
            if self.record.entity == "edition":
                self.screen.presenter.on_choose_edition(chosen)
            else:
                self.screen.presenter.on_choose_copy(chosen)

    def _untag(self) -> None:
        if self.record and self.tags.currentItem():
            self.screen.presenter.on_untag(self.record.id, self.tags.currentItem().text())

    def typed(self) -> dict[str, str]:
        def text(widget) -> str:
            if isinstance(widget, QComboBox):
                return widget.currentText()
            return widget.toPlainText() if isinstance(widget, QPlainTextEdit) else widget.text()

        return {name: text(widget).strip() for name, widget in self.edits.items()}

    def has_unsaved_edits(self) -> bool:
        if not self.record:
            return False
        typed = self.typed()
        return any(typed[f.name] != f.value for f in self.record.fields)

    def show_section(self, section: Section, *, fresh: bool, title: str) -> None:
        record = section.record
        same = self.record is not None and self.record.id == record.id
        tag_typed = self.tag.currentText() if same else ""
        tag_marked = self.tags.currentItem().text() if same and self.tags.currentItem() else None
        values = keep_typed(None if fresh else self.record, self.typed(), record)
        self.record = record
        self.setTitle(title)
        with QSignalBlocker(self.switch):
            self.switch.clear()
            for choice_id, label in section.choices:
                self.switch.addItem(label, choice_id)
            self.switch.setCurrentIndex(self.switch.findData(record.id))
        self.switch.setVisible(len(section.choices) > 1)
        self.detail.setText(record.detail)
        self.detail.setVisible(bool(record.detail))
        self.note.setVisible(record.managed)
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
        shown = self.typed()
        for name, widget in self.edits.items():
            widget.setEnabled(not record.managed)
            if shown[name] == values[name]:
                continue
            if isinstance(widget, QComboBox):
                widget.setCurrentText(values[name])
            elif isinstance(widget, QPlainTextEdit):
                widget.setPlainText(values[name])
            else:
                widget.setText(values[name])
                widget.setCursorPosition(0)
        movable = record.locations is not None
        self.place.setVisible(movable)
        self.place_label.setVisible(movable)
        if movable:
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
        self.photos.setVisible(bool(record.photos))
        self.photos.show_shots(record.photos)
        self.remove.setVisible(record.removable)
        many = len(record.copy_ids)
        self.remove.setText(f"Remove {many} copies…" if many > 1 else "Remove copy…")


class CatalogueScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self.boxes: list[RecordBox] = []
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
        self.list.setHeaderLabels(["Name", "Details", ""])
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setColumnWidth(0, 340)
        icon_column(self.list, 2, 1)
        make_sortable(self.list)
        # queued: redrawing the tree from inside its own selection signal is not safe
        self.list.itemSelectionChanged.connect(self._selected, Qt.ConnectionType.QueuedConnection)
        self.merge = QPushButton("Merge the two selected…")
        self.merge.clicked.connect(self._merge)

        self.heading = QLabel()
        self.heading.setWordWrap(True)
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        font = self.heading.font()
        font.setPointSizeF(font.pointSizeF() * 1.3)
        font.setBold(True)
        self.heading.setFont(font)
        self.box_column = QVBoxLayout()
        self.save = QPushButton("Save changes")
        self.save.clicked.connect(self._save)
        self.unlock = QPushButton("Edit by hand…")
        self.unlock.setToolTip(
            "Unlock this book's details, which come from the book providers for its ISBN,"
            " and keep them by hand from now on"
        )
        self.unlock.clicked.connect(lambda: self.presenter.on_unlock())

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
        col.addLayout(self.box_column)
        buttons = QHBoxLayout()
        buttons.addWidget(self.unlock)
        buttons.addStretch(1)
        buttons.addWidget(self.save)
        col.addLayout(buttons)
        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.panel)
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(scroll)
        split.setSizes([560, 540])
        QVBoxLayout(self).addWidget(split)
        shortcut(self, QKeySequence("Ctrl+S"), self._save, Qt.ShortcutContext.WindowShortcut)
        # on the list only: in a text field, Delete edits the text
        shortcut(self.list, QKeySequence("Delete"), lambda: self.presenter.on_remove())

    def box(self, entity: str) -> RecordBox | None:
        return next((b for b in self.boxes if b.record and b.record.entity == entity), None)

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
            self.presenter.on_save({b.record.id: b.typed() for b in self.boxes if b.edits})

    def focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def _merge(self) -> None:
        ids = selected_ids(self.list)
        if self.kind.currentData() == "author":
            self.presenter.on_merge_authors(ids)
        else:
            self.presenter.on_merge_publishers(ids)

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
            set_icon(item, 2, node.has_isbn)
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

    def has_unsaved_edits(self) -> bool:
        return any(b.has_unsaved_edits() for b in self.boxes)

    def show_sections(self, sections: list[Section], *, fresh: Iterable[str] = ()) -> None:
        self.panel.setVisible(bool(sections))
        fresh = set(fresh)
        while len(self.boxes) > len(sections):
            self.boxes.pop().deleteLater()
        while len(self.boxes) < len(sections):
            box = RecordBox(self)
            self.boxes.append(box)
            self.box_column.addWidget(box)
            box.show()  # at once, rather than when the layout gets round to it
        if not sections:
            return
        first = sections[0].record
        book = first.entity == "work" and len(first.ids) == 1
        several = len(first.ids) > 1
        if several or book:
            self.heading.setText(first.heading)
        else:
            self.heading.setText(f"{first.entity.capitalize()}: {first.heading}")
        for box, section in zip(self.boxes, sections):
            record = section.record
            if len(record.ids) > 1:
                title = "All of them"
            elif not book:
                title = ""
            else:
                title = record.entity.capitalize()
                if section.choices:
                    n = [i for i, _label in section.choices].index(record.id) + 1
                    title += f" ({n} of {len(section.choices)})"
            box.show_section(section, fresh=record.id in fresh, title=title)
        records = [s.record for s in sections]
        self.save.setVisible(any(r.fields and not r.managed for r in records))
        self.unlock.setVisible(any(r.managed and len(r.ids) == 1 for r in records))
