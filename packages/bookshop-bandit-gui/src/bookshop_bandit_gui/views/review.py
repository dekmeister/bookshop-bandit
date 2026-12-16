"""Review queue widgets. Keys: 1-5 pick, c same copy seen again, s skip, r or Delete reject, e edit, m by hand, i ISBN.

Ctrl-click, shift-click and Ctrl+A select several books, to add or reject together.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..presenters.review import CandidateRow, Comparison, ItemView, QueueRow
from .widgets import (
    CHIP,
    ID,
    ChipDelegate,
    ContextPane,
    ImagePane,
    OverviewPane,
    PlaceCombo,
    Screen,
    fill_tree,
    icon_column,
    selected_ids,
    set_icon,
    shortcut,
)

SORTS = ("book", "match")  # the queue's sortable columns, in order


def _percent(score: float | None) -> str:
    return "" if score is None else f"{score:.0%}"


def _links(row: CandidateRow) -> QLabel | None:
    """The row's ISBNs, each opening its page; right-click offers either site."""
    if not row.isbns:
        return None
    text = "<br>".join(f'<a href="{x.url}">{x.isbn}</a>' for x in row.isbns)
    if row.any_edition:
        text = f"<small>editions include</small><br>{text}"
    label = QLabel(text)
    label.setContentsMargins(4, 2, 4, 2)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
    label.linkActivated.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
    label.linkHovered.connect(label.setToolTip)

    def menu(position) -> None:
        choices = QMenu(label)
        for x in row.isbns:
            for site, url in (("Open Library", x.openlibrary_url), ("Google Books", x.google_url)):
                entry = choices.addAction(f"{x.isbn} on {site}")
                entry.triggered.connect(lambda _on, u=url: QDesktopServices.openUrl(QUrl(u)))
        choices.exec(label.mapToGlobal(position))

    label.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    label.customContextMenuRequested.connect(menu)
    return label


class ReviewScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self._count = 1  # how many books are selected
        self._can_be_held = False
        self._item_id: str | None = None
        self._candidates: tuple | None = None  # what the candidate list was drawn from
        self._selecting = False
        self.queue = QTreeWidget()
        self.queue.setHeaderLabels(["Book", "Match", ""])
        self.queue.setRootIsDecorated(False)
        self.queue.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.queue.setAlternatingRowColors(True)
        icon_column(self.queue, 2, 0)
        header = self.queue.header()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.queue.setItemDelegateForColumn(1, ChipDelegate(self.queue))
        header.setSectionsClickable(True)
        header.sectionClicked.connect(
            lambda n: self.presenter.on_sort(SORTS[n]) if n < len(SORTS) else None,
            Qt.ConnectionType.QueuedConnection,
        )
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
        self.whole = OverviewPane("No shelf photo")  # where the photo was taken: a coarse check
        self.whole.setMaximumWidth(260)
        self.context = ContextPane("No shelf photo to show around it")
        self.context.outline_changed.connect(
            lambda quad: self.presenter.on_outline(quad), Qt.ConnectionType.QueuedConnection
        )
        self.candidates = QTreeWidget()
        self.candidates.setHeaderLabels(["Candidate", "Match", "ISBN", ""])
        self.candidates.setRootIsDecorated(False)
        self.candidates.setWordWrap(True)
        icon_column(self.candidates, 3, 0)
        for column in (1, 2):
            self.candidates.header().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.candidates.setItemDelegateForColumn(1, ChipDelegate(self.candidates))
        self.candidates.itemActivated.connect(lambda i, _c: self.presenter.on_pick(i.data(0, ID)))
        self.place = PlaceCombo()
        self.place.chosen.connect(self._place_chosen)

        self.buttons: dict[str, QPushButton] = {}
        bar = QHBoxLayout()
        for key, text, handler in (
            ("pick", "Add selected", self._add),
            ("e", "Edit (e)", self._edit),
            ("c", "Same copy (c)", self._same_copy),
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
        # three levels: the whole photo (small), the book's surroundings, the book alone
        levels = QSplitter()
        levels.addWidget(self.whole)
        levels.addWidget(self.crop)
        levels.setChildrenCollapsible(False)
        levels.setStretchFactor(1, 1)
        levels.setSizes([200, 580])
        pictures = QSplitter(Qt.Orientation.Vertical)
        pictures.addWidget(levels)
        pictures.addWidget(self.context)
        pictures.addWidget(self.candidates)
        pictures.setChildrenCollapsible(False)
        pictures.setSizes([170, 300, 160])
        col.addWidget(pictures, 1)
        col.addLayout(place_row)
        col.addLayout(bar)
        split = QSplitter()
        split.addWidget(self.queue)
        split.addWidget(right)
        split.setStretchFactor(1, 3)
        split.setSizes([420, 780])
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
        current = item.data(0, ID) if item else None
        if current is None or (len(ids) == 1 and current != ids[0]):
            current = ids[0]
        self._selecting = True  # the user's own click: the list stays where it is
        try:
            self.presenter.on_select(current, ids)
        finally:
            self._selecting = False

    def _selected_candidate(self) -> int:
        item = self.candidates.currentItem()
        return item.data(0, ID) if item else 1

    def _add(self) -> None:
        if self._count > 1:
            self.presenter.on_accept_all()
        else:
            self.presenter.on_pick(self._selected_candidate())

    def _edit(self) -> None:
        self.presenter.on_edit(self._selected_candidate())

    def _same_copy(self) -> None:
        if self._can_be_held:  # the key works even while the button is off
            self.presenter.on_same_copy(self._selected_candidate())

    def _place_chosen(self, place_id: str) -> None:
        self.presenter.on_location(place_id)
        # so the keys work again
        (self.candidates if self._count == 1 else self.queue).setFocus()

    # -- drawing ---------------------------------------------------------------------------
    def show_queue(
        self, rows: list[QueueRow], current: str | None, *, selected: list[str] = ()
    ) -> None:
        def dress(item: QTreeWidgetItem, n: int) -> None:
            item.setData(1, CHIP, rows[n].confidence)
            set_icon(item, 2, rows[n].has_isbn)
            item.setText(2, "")

        fill_tree(
            self.queue,
            [
                (r.id, [f"{r.title}\n{r.detail}" if r.detail else r.title, _percent(r.match)])
                for r in rows
            ],
            current,
            selected,
            scroll=not self._selecting,
            dress=dress,
        )

    def show_order(self, column: str | None, descending: bool) -> None:
        header = self.queue.header()
        header.setSortIndicatorShown(column is not None)
        if column:
            order = Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder
            header.setSortIndicator(SORTS.index(column), order)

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
        context = item.context if item else None
        self.whole.setVisible(not many and context is not None)
        self.crop.show_path((item.crop or item.overview) if item else None)
        if context:
            self.context.show_region(context.path, context.quad)
            self.whole.show_region(context.path, context.quad)
        else:
            self.context.show_region(None)
            self.whole.show_region(None)
        self.place.lineEdit().setPlaceholderText(
            "Each keeps its own location" if many else "Choose a location…"
        )
        for button in self.buttons.values():
            button.setEnabled(item is not None and not many)
        self._can_be_held = bool(item and not many and item.can_be_held)
        self.buttons["c"].setEnabled(self._can_be_held)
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
                text = f"{row.number}.  {row.text}"
                if row.detail:
                    text += f"\n     {row.detail}"
                entry = QTreeWidgetItem(self.candidates, [text, _percent(row.match)])
                entry.setData(0, ID, row.number)
                entry.setData(1, CHIP, row.confidence)
                set_icon(entry, 3, bool(row.isbns))
                entry.setText(3, "")
                links = _links(row)
                if links:
                    self.candidates.setItemWidget(entry, 2, links)
            if rows:
                self.candidates.setCurrentItem(self.candidates.topLevelItem(0))
        self.buttons["pick"].setEnabled(bool(rows) or self._count > 1)

    def show_locations(self, rows: list[tuple[str, str]], selected: str | None) -> None:
        self.place.show_places(rows, selected)

    def focus_location(self) -> None:
        self.place.setFocus()

    def compare(self, ask: Comparison) -> int | None:
        dialog = comparison_dialog(self, ask)
        code = dialog.exec()
        return None if code == QDialog.DialogCode.Rejected else code - 2


def comparison_dialog(parent: QWidget | None, ask: Comparison) -> QDialog:
    """The book and the copies it may be, side by side, each in its surroundings on its shelf
    photo. Finishes with 2 + the number of the copy picked, 1 for another copy, 0 to cancel."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("Same copy or another?")
    col = QVBoxLayout(dialog)
    question = QLabel(ask.question)
    question.setWordWrap(True)
    col.addWidget(question)
    row = QHBoxLayout()
    dialog.panes = []  # for tests

    def column(shot, answer: str | None = None, code: int = 0) -> None:
        box = QVBoxLayout()
        label = QLabel(shot.label if shot else "This book was not seen on a photo")
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        pane = ContextPane("No shelf photo of it")
        pane.editable = False
        pane.setMinimumSize(240, 320)
        pane.show_region((shot.path or None) if shot else None, shot.quad if shot else ())
        dialog.panes.append(pane)
        box.addWidget(label)
        box.addWidget(pane, 1)
        if answer:
            button = QPushButton(answer)
            button.clicked.connect(lambda: dialog.done(code))
            box.addWidget(button)
        else:
            box.addSpacing(QPushButton().sizeHint().height())  # keep the pictures level
        row.addLayout(box, 1)

    column(ask.this)
    for n, (shot, same) in enumerate(zip(ask.others, ask.same)):
        column(shot, "Same copy, seen again" if same else None, n + 2)
    col.addLayout(row, 1)
    bar = QHBoxLayout()
    bar.addStretch(1)
    if ask.another:
        another = QPushButton(ask.another)
        another.clicked.connect(lambda: dialog.done(1))
        bar.addWidget(another)
    cancel = QPushButton("Decide later")
    cancel.clicked.connect(dialog.reject)
    bar.addWidget(cancel)
    col.addLayout(bar)
    dialog.resize(min(320 * (len(ask.others) + 1), 1400), 640)
    return dialog
