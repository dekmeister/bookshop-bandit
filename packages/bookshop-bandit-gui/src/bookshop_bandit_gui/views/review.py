"""Review queue widgets. Keys: 1-5 pick, s skip, r or Delete reject, e edit, m by hand, i ISBN.

Ctrl-click, shift-click and Ctrl+A select several books, to add or reject together.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..presenters.review import CandidateRow, ItemView, QueueRow
from .widgets import (
    ID,
    ContextPane,
    ImagePane,
    PlaceCombo,
    Screen,
    fill_list,
    selected_ids,
    shortcut,
)


class ReviewScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self._count = 1  # how many books are selected
        self._item_id: str | None = None
        self._candidates: tuple | None = None  # what the candidate list was drawn from
        self._selecting = False
        self.queue = QListWidget()
        self.queue.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.queue.setAlternatingRowColors(True)
        # queued: redrawing a list from inside its own selection signal is not safe
        self.queue.itemSelectionChanged.connect(self._selected, Qt.ConnectionType.QueuedConnection)
        self.heading = QLabel()
        self.heading.setWordWrap(True)
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        font = self.heading.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        self.heading.setFont(font)
        self.position = QLabel()
        self.reasons = QLabel()
        self.reasons.setWordWrap(True)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        self.notes.setTextFormat(Qt.TextFormat.PlainText)
        self.crop = ImagePane("No photo of this item")
        self.context = ContextPane("No shelf photo to show around it")
        self.candidates = QListWidget()
        self.candidates.setWordWrap(True)
        self.candidates.itemActivated.connect(lambda i: self.presenter.on_pick(i.data(ID)))
        self.place = PlaceCombo()
        self.place.chosen.connect(self._place_chosen)

        self.buttons: dict[str, QPushButton] = {}
        bar = QHBoxLayout()
        for key, text, handler in (
            ("pick", "Add selected", self._add),
            ("e", "Edit (e)", self._edit),
            ("m", "By hand (m)", lambda: self.presenter.on_manual()),
            ("i", "ISBN (i)", lambda: self.presenter.on_isbn()),
            ("s", "Skip (s)", lambda: self.presenter.on_skip()),
            ("r", "Reject (r)", lambda: self.presenter.on_reject()),
            ("photo", "Show in photo", lambda: self.presenter.on_open_photo()),
            ("retry", "Retry lookup", lambda: self.presenter.on_retry()),
        ):
            button = QPushButton(text)
            button.clicked.connect(handler)
            bar.addWidget(button)
            self.buttons[key] = button
            if len(key) == 1:
                self._shortcut(key, handler)
        for n in range(1, 6):
            self._shortcut(str(n), lambda n=n: self.presenter.on_pick(n))

        for widget in (self.queue, self.candidates):
            shortcut(widget, QKeySequence("Delete"), lambda: self.presenter.on_reject())

        place_row = QHBoxLayout()
        place_row.addWidget(QLabel("Goes to"))
        place_row.addWidget(self.place, 1)

        right = QWidget()
        col = QVBoxLayout(right)
        col.addWidget(self.position)
        col.addWidget(self.heading)
        col.addWidget(self.reasons)
        col.addWidget(self.notes)
        pictures = QSplitter(Qt.Orientation.Vertical)
        pictures.addWidget(self.crop)
        pictures.addWidget(self.context)
        pictures.addWidget(self.candidates)
        pictures.setChildrenCollapsible(False)
        pictures.setSizes([140, 320, 160])
        col.addWidget(pictures, 1)
        col.addLayout(place_row)
        col.addLayout(bar)
        split = QSplitter()
        split.addWidget(self.queue)
        split.addWidget(right)
        split.setStretchFactor(1, 3)
        split.setSizes([300, 800])
        QVBoxLayout(self).addWidget(split)

    def _shortcut(self, key: str, handler) -> None:
        shortcut = QShortcut(QKeySequence(key), self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.setAutoRepeat(False)  # a held key must not run through the queue
        shortcut.activated.connect(handler)

    # -- events ----------------------------------------------------------------------------
    def _selected(self) -> None:
        ids = selected_ids(self.queue)
        if not ids:
            return
        item = self.queue.currentItem()
        current = item.data(ID) if item else None
        if current is None or (len(ids) == 1 and current != ids[0]):
            current = ids[0]
        self._selecting = True  # the user's own click: the list stays where it is
        try:
            self.presenter.on_select(current, ids)
        finally:
            self._selecting = False

    def _selected_candidate(self) -> int:
        item = self.candidates.currentItem()
        return item.data(ID) if item else 1

    def _add(self) -> None:
        if self._count > 1:
            self.presenter.on_accept_all()
        else:
            self.presenter.on_pick(self._selected_candidate())

    def _edit(self) -> None:
        self.presenter.on_edit(self._selected_candidate())

    def _place_chosen(self, place_id: str) -> None:
        self.presenter.on_location(place_id)
        # so the keys work again
        (self.candidates if self._count == 1 else self.queue).setFocus()

    # -- drawing ---------------------------------------------------------------------------
    def show_queue(
        self, rows: list[QueueRow], current: str | None, *, selected: list[str] = ()
    ) -> None:
        fill_list(
            self.queue,
            [(r.id, r.title, r.detail) for r in rows],
            current,
            selected,
            scroll=not self._selecting,
        )

    def show_item(self, item: ItemView | None) -> None:
        self._count = item.count if item else 1
        self._item_id = item.id if item else None
        many = self._count > 1
        self.heading.setText(item.heading if item else "Nothing to review")
        self.position.setText(item.position if item else "")
        self.reasons.setText(" · ".join(item.reasons) if item else "")
        self.notes.setText("\n".join(item.notes) if item else "")
        self.notes.setVisible(bool(item and item.notes))
        for widget in (self.crop, self.context, self.candidates):
            widget.setVisible(not many)
        self.crop.show_path((item.crop or item.overview) if item else None)
        context = item.context if item else None
        if context:
            self.context.show_region(context.path, context.quad)
        else:
            self.context.show_region(None)
        self.place.lineEdit().setPlaceholderText(
            "Each keeps its own location" if many else "Choose a location…"
        )
        for button in self.buttons.values():
            button.setEnabled(item is not None and not many)
        self.buttons["pick"].setText(
            f"Add top matches ({self._count})…" if many else "Add selected"
        )
        self.buttons["r"].setText(f"Reject {self._count} (r)" if many else "Reject (r)")
        self.buttons["r"].setEnabled(item is not None)
        self.buttons["photo"].setEnabled(bool(item and item.overview))
        self.buttons["retry"].setVisible(bool(item and item.can_retry))

    def show_candidates(self, rows: list[CandidateRow]) -> None:
        shown = (self._item_id, list(rows))
        if shown != self._candidates:  # a redraw must not move the highlight back to the first
            self._candidates = shown
            self.candidates.clear()
            for row in rows:
                entry = QListWidgetItem(f"{row.number}.  {row.text}")
                entry.setData(ID, row.number)
                self.candidates.addItem(entry)
            if rows:
                self.candidates.setCurrentRow(0)
        self.buttons["pick"].setEnabled(bool(rows) or self._count > 1)

    def show_locations(self, rows: list[tuple[str, str]], selected: str | None) -> None:
        self.place.show_places(rows, selected)

    def focus_location(self) -> None:
        self.place.setFocus()
