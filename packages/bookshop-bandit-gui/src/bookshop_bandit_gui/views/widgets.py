"""Pieces shared by the screens."""

from __future__ import annotations

import re
from contextlib import contextmanager
from math import dist
from typing import Any, Callable, Iterable, Iterator

from PySide6.QtCore import (
    QItemSelectionModel,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..presenters.base import field_label

ID = Qt.ItemDataRole.UserRole
CHIP = ID + 1  # a match cell's confidence
ISBN = ID + 2  # an icon cell: True has an ISBN, False kept by hand, None no icon

CHIPS = {"sure": "#3fb950", "unsure": "#f5a623", "unlikely": "#f26d65", "none": "#ffffff"}
ICON_SIZE = 18


def isbn_icon(has_isbn: bool) -> QPixmap:
    """A black barcode, or a pencil for a book we keep by hand. Both sit on a white tile,
    so that they show in light and dark themes alike."""
    pixmap = QPixmap(ICON_SIZE * 4, ICON_SIZE * 4)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(4, 4)
    painter.setPen(QPen(QColor("#777777"), 0.5))
    painter.setBrush(QColor("white" if has_isbn else "#ffe08a"))
    painter.drawRoundedRect(0, 0, ICON_SIZE - 1, ICON_SIZE - 1, 3, 3)
    painter.setPen(Qt.PenStyle.NoPen)
    if has_isbn:
        x = 2.5
        for bar, gap in ((1.6, 0.8), (0.7, 0.8), (0.7, 1.2), (1.8, 0.8), (0.7, 0.8), (1.4, 0)):
            painter.fillRect(QRectF(x, 3.5, bar, 11), QColor("black"))
            x += bar + gap
    else:
        painter.translate(9, 9)
        painter.rotate(45)
        painter.fillRect(QRectF(-2, -7, 4, 10), QColor("#1f1f1f"))
        painter.setBrush(QColor("#1f1f1f"))
        painter.drawPolygon(QPolygonF([QPointF(-2, 4), QPointF(2, 4), QPointF(0, 7.5)]))
    painter.end()
    pixmap.setDevicePixelRatio(4)
    return pixmap


ISBN_TIP = {True: "Has an ISBN", False: "No ISBN: kept by hand"}


def _background(delegate, painter, option, index) -> QStyleOptionViewItem:
    """The row's own background and selection, without its text."""
    opt = QStyleOptionViewItem(option)
    delegate.initStyleOption(opt, index)
    opt.text = ""
    style = opt.widget.style()
    style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
    return opt


class IconDelegate(QStyledItemDelegate):
    """The ISBN icon, in the upper right of its row."""

    def paint(self, painter, option, index) -> None:
        _background(self, painter, option, index)
        has_isbn = index.data(ISBN)
        if has_isbn is not None:
            side = min(ICON_SIZE, option.rect.height())  # one-line rows are lower than the icon
            x = option.rect.right() - side - 2
            painter.drawPixmap(QRect(x, option.rect.top(), side, side), isbn_icon(has_isbn))

    def sizeHint(self, option, index) -> QSize:
        return QSize(ICON_SIZE + 6, super().sizeHint(option, index).height())


class ChipDelegate(QStyledItemDelegate):
    """A match score on its colour, which stays visible while the row is selected."""

    def paint(self, painter, option, index) -> None:
        opt = _background(self, painter, option, index)
        level = index.data(CHIP)
        if level is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRect(opt.rect.adjusted(3, 3, -3, -3))
        painter.setPen(QPen(opt.palette.color(QPalette.ColorRole.Mid), 1))
        painter.setBrush(QColor(CHIPS[level]))
        painter.drawRoundedRect(area, 4, 4)
        painter.setPen(QColor("black"))
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter, index.data() or "—")
        painter.restore()

    def sizeHint(self, option, index) -> QSize:
        return QSize(62, super().sizeHint(option, index).height())


def icon_column(tree: QTreeWidget, column: int, stretch: int) -> None:
    """Make ``column`` the narrow icon column; ``stretch`` takes the spare width."""
    header = tree.header()
    header.setStretchLastSection(False)
    header.setMinimumSectionSize(ICON_SIZE + 6)
    header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
    header.resizeSection(column, ICON_SIZE + 8)
    tree.setItemDelegateForColumn(column, IconDelegate(tree))


def set_icon(item: QTreeWidgetItem, column: int, has_isbn: bool | None) -> None:
    item.setData(column, ISBN, has_isbn)
    if has_isbn is not None:
        item.setText(column, "1" if has_isbn else "0")  # what a header click sorts by
        item.setToolTip(column, ISBN_TIP[has_isbn])


class Screen(QWidget):
    """Base of every screen view; the window supplies the status line."""

    def __init__(self, status: Callable[[str, bool], None], busy: Callable[[bool], None]):
        super().__init__()
        self.presenter: Any = None
        self._status = status
        self._busy = busy

    def show_message(self, text: str, *, error: bool = False) -> None:
        self._status(text, error)

    def set_busy(self, busy: bool) -> None:
        self._busy(busy)

    def confirm(self, question: str) -> bool:
        yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
        return QMessageBox.question(self, "bookshop-bandit", question, yes | no, no) == yes

    def ask_text(self, question: str, initial: str = "") -> str | None:
        text, ok = QInputDialog.getText(
            self, "bookshop-bandit", question, QLineEdit.EchoMode.Normal, initial
        )
        return text.strip() if ok else None

    def choose(self, question: str, options: list[str]) -> int | None:
        # numbered, because two records to merge can have identical names
        rows = [f"{n}. {o}" for n, o in enumerate(options, 1)]
        text, ok = QInputDialog.getItem(self, "bookshop-bandit", question, rows, 0, False)
        return rows.index(text) if ok else None

    def edit_form(self, title: str, values: dict[str, str]) -> dict[str, str] | None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setMinimumWidth(460)
        form = QFormLayout(dialog)
        edits = {name: QLineEdit(value) for name, value in values.items()}
        for name, edit in edits.items():
            form.addRow(field_label(name), edit)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return {name: edit.text().strip() for name, edit in edits.items()}


def shortcut(
    widget: QWidget,
    keys: QKeySequence,
    handler: Callable[[], None],
    context: Qt.ShortcutContext = Qt.ShortcutContext.WidgetShortcut,
) -> None:
    """A key that acts once per press, by default only while ``widget`` has the focus."""
    made = QShortcut(keys, widget)
    made.setContext(context)
    made.setAutoRepeat(False)
    made.activated.connect(handler)


def natural_key(text: str) -> list[str | int]:
    """Sorts "9" before "12", and ignores case."""
    parts = re.split(r"(\d+)", text)  # the digit runs are the odd-numbered parts
    return [int(part) if n % 2 else part.casefold() for n, part in enumerate(parts)]


class SortableItem(QTreeWidgetItem):
    def __lt__(self, other: QTreeWidgetItem) -> bool:
        column = self.treeWidget().sortColumn()
        return natural_key(self.text(column)) < natural_key(other.text(column))


def make_sortable(tree: QTreeWidget) -> None:
    """Click a header to sort by it. Until then rows stay in the order they were given."""
    tree.header().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
    tree.setSortingEnabled(True)


@contextmanager
def filling(tree: QTreeWidget) -> Iterator[None]:
    """Add rows first, then sort them once by the column the user chose."""
    tree.setSortingEnabled(False)
    yield
    tree.setSortingEnabled(True)


def load_image(path: str | None, longest: int = 2600) -> QImage | None:
    """Decode at a bounded size: a phone photo is far larger than any screen."""
    if not path:
        return None
    reader = QImageReader(path)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > longest:
        reader.setScaledSize(
            size.scaled(QSize(longest, longest), Qt.AspectRatioMode.KeepAspectRatio)
        )
    image = reader.read()
    return None if image.isNull() else image


class ImagePane(QLabel):
    """Shows an image as large as fits, never enlarged past its own pixels."""

    def __init__(self, empty: str):
        super().__init__(empty)
        self._empty = empty
        self._path: str | None = None
        self._pixmap: QPixmap | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(200, 120)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def show_path(self, path: str | None) -> None:
        if path == self._path and self._pixmap:
            return
        self._path = path
        image = load_image(path)
        self._pixmap = QPixmap.fromImage(image) if image else None
        self._fit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        if not self._pixmap:
            self.setText(self._empty)
            return
        size = self._pixmap.size().boundedTo(self.size())
        scaled = self._pixmap.scaled(
            size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._decorate(scaled, scaled.width() / self._pixmap.width())
        self.setPixmap(scaled)

    def _decorate(self, pixmap: QPixmap, scale: float) -> None:
        """Draw over the image at the size it is shown."""


class ContextPane(ImagePane):
    """One region of a photo with its surroundings, and its edges drawn on them.
    Its corners can be dragged."""

    outline_changed = Signal(list)  # the four corners, in photo pixels
    GRAB = 14  # how near a corner, in screen pixels, a press must be

    def __init__(self, empty: str):
        super().__init__(empty)
        self._key: tuple | None = None
        self.outline = QPolygonF()  # in the pixels of the loaded piece
        self._origin = QPointF()  # the piece's top-left on the photo
        self._zoom = 1.0  # loaded pixels per photo pixel
        self._bounds = QSize()  # the whole photo
        self._scale = 1.0  # shown pixels per loaded pixel
        self._dragged: int | None = None
        self.editable = True  # False: the outline is only shown
        self.setMouseTracking(True)

    def show_region(self, path: str | None, quad: tuple[tuple[float, float], ...] = ()) -> None:
        key = (path, quad)
        if key == self._key or self._dragged is not None:  # a redraw must not undo a drag
            return
        self._key = key
        self._pixmap = None
        size = QImageReader(path).size() if path else QSize()
        if size.isValid() and quad:
            sides = dist(quad[0], quad[1]), dist(quad[0], quad[3])
            pad = max(2 * min(sides), 0.25 * max(sides))
            xs, ys = [x for x, _ in quad], [y for _, y in quad]
            area = QRect(
                int(min(xs) - pad),
                int(min(ys) - pad),
                int(max(xs) - min(xs) + 2 * pad),
                int(max(ys) - min(ys) + 2 * pad),
            ).intersected(QRect(0, 0, size.width(), size.height()))
            reader = QImageReader(path)
            reader.setClipRect(area)  # full detail: only this piece is kept
            if max(area.width(), area.height()) > 2000:
                reader.setScaledSize(
                    area.size().scaled(QSize(2000, 2000), Qt.AspectRatioMode.KeepAspectRatio)
                )
            image = reader.read()
            if not image.isNull():
                scale = image.width() / area.width()
                self.outline = QPolygonF(
                    [QPointF((x - area.x()) * scale, (y - area.y()) * scale) for x, y in quad]
                )
                self._origin = QPointF(area.x(), area.y())
                self._zoom, self._bounds = scale, size
                self._pixmap = QPixmap.fromImage(image)
        self._fit()

    def corner_at(self, n: int) -> QPointF:
        """Where corner ``n`` is drawn, in this widget's coordinates."""
        shown = self.pixmap().deviceIndependentSize()
        margin = QPointF((self.width() - shown.width()) / 2, (self.height() - shown.height()) / 2)
        return self.outline[n] * self._scale + margin

    def _near(self, point: QPointF) -> int | None:
        if not self.editable or not self._pixmap or self.outline.size() != 4:
            return None
        away = [(self.corner_at(n) - point).manhattanLength() for n in range(4)]
        n = away.index(min(away))
        return n if away[n] <= self.GRAB * 1.5 else None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragged = self._near(event.position())

    def mouseMoveEvent(self, event) -> None:
        if self._dragged is None:
            if self._near(event.position()) is None:
                self.unsetCursor()
            else:
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            return
        n = self._dragged
        moved = self.outline[n] + (event.position() - self.corner_at(n)) / self._scale
        low = -self._origin * self._zoom  # the photo's own edges, but no further than shown
        high = (QPointF(self._bounds.width(), self._bounds.height()) - self._origin) * self._zoom
        self.outline[n] = QPointF(
            min(max(moved.x(), low.x(), 0), high.x(), self._pixmap.width()),
            min(max(moved.y(), low.y(), 0), high.y(), self._pixmap.height()),
        )
        self._fit()

    def mouseReleaseEvent(self, event) -> None:
        if self._dragged is None or event.button() != Qt.MouseButton.LeftButton:
            return
        self._dragged = None
        photo = [p / self._zoom + self._origin for p in self.outline]
        self._key = None  # redraw from what gets stored, whether or not it is accepted
        self.outline_changed.emit([(p.x(), p.y()) for p in photo])

    def _decorate(self, pixmap: QPixmap, scale: float) -> None:
        self._scale = scale
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(scale, scale)
        for colour, width in (("black", 5), ("#ff3df0", 2.5)):  # visible on light and dark
            pen = QPen(QColor(colour), width)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPolygon(self.outline)
        painter.resetTransform()
        if self.editable:  # the handles
            painter.setPen(QPen(QColor("black"), 1.5))
            painter.setBrush(QColor("#ff3df0"))
            for point in self.outline:
                painter.drawEllipse(point * scale, 5.5, 5.5)
        painter.end()


class OverviewPane(ImagePane):
    """The whole photo, small, with one region marked: enough for a person to find it."""

    LONGEST = 1200  # a coarse check needs no more detail

    def __init__(self, empty: str):
        super().__init__(empty)
        self.setMinimumSize(120, 90)
        self._key: tuple | None = None
        self.outline = QPolygonF()  # in the pixels of the loaded image

    def show_region(self, path: str | None, quad: tuple[tuple[float, float], ...] = ()) -> None:
        key = (path, quad)
        if key == self._key:
            return
        self._key = key
        self._path, self.outline = path, QPolygonF()
        image = load_image(path, self.LONGEST)
        self._pixmap = QPixmap.fromImage(image) if image else None
        full = QImageReader(path).size() if path else QSize()
        if image and full.isValid() and quad:
            scale = image.width() / full.width()
            self.outline = QPolygonF([QPointF(x * scale, y * scale) for x, y in quad])
        self._fit()

    def _decorate(self, pixmap: QPixmap, scale: float) -> None:
        if self.outline.isEmpty():
            return
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        shown = QPolygonF([p * scale for p in self.outline])
        painter.setPen(QPen(QColor("black"), 3))
        painter.setBrush(QColor(255, 61, 240, 110))
        painter.drawPolygon(shown)
        painter.setPen(QPen(QColor("#ff3df0"), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(shown)
        # a spine can be a few pixels wide at this size: ring it so that it can be found
        centre = shown.boundingRect().center()
        radius = max(10.0, max(shown.boundingRect().width(), shown.boundingRect().height()) / 2 + 6)
        for colour, width in (("black", 3), ("#ff3df0", 1.5)):
            painter.setPen(QPen(QColor(colour), width))
            painter.drawEllipse(centre, radius, radius)
        painter.end()


class PhotoLevels(QWidget):
    """A book in its shelf photos at three levels: where the photo was taken (the whole photo,
    small), the book's surroundings, and the book alone. Shows one photo; a choice picks
    another when the book was photographed more than once."""

    def __init__(self, *, editable: bool = False):
        super().__init__()
        self._shots: list[Any] = []
        self.choice = QComboBox()
        self.choice.currentIndexChanged.connect(self._show)
        self.whole = OverviewPane("No photo")
        self.context = ContextPane("No photo")
        self.context.editable = editable
        self.crop = ImagePane("No crop")
        self.crop.setMinimumSize(120, 60)
        self.whole.setMinimumHeight(160)
        self.context.setMinimumHeight(160)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self.choice)
        row = QHBoxLayout()
        row.addWidget(self.whole, 2)
        row.addWidget(self.context, 3)
        col.addLayout(row)
        col.addWidget(self.crop)

    def show_shots(self, shots: list[Any]) -> None:
        """``shots``: objects with ``label``, ``path``, ``quad`` and ``crop``."""
        if [(s.path, s.quad, s.crop) for s in shots] == [
            (s.path, s.quad, s.crop) for s in self._shots
        ]:
            return
        self._shots = list(shots)
        with QSignalBlocker(self.choice):
            self.choice.clear()
            self.choice.addItems([s.label for s in shots])
        self.choice.setVisible(len(shots) > 1)
        self._show(0)

    def _show(self, n: int) -> None:
        shot = self._shots[n] if 0 <= n < len(self._shots) else None
        self.whole.show_region(shot.path if shot else None, shot.quad if shot else ())
        self.context.show_region(shot.path if shot else None, shot.quad if shot else ())
        self.crop.show_path(shot.crop if shot else None)


class PlaceCombo(QComboBox):
    """A location picker: type any part of a path to find it."""

    chosen = Signal(str)  # location id

    def __init__(self):
        super().__init__()
        self._rows: list[tuple[str, str]] | None = None
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.lineEdit().setPlaceholderText("Choose a location…")
        self.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.activated.connect(lambda i: self.chosen.emit(self.itemData(i)))
        self.lineEdit().editingFinished.connect(self._settle)

    def show_places(self, rows: list[tuple[str, str]], selected: str | None) -> None:
        with QSignalBlocker(self):
            if rows != self._rows:
                self._rows = list(rows)
                self.clear()
                for place_id, path in rows:
                    self.addItem(path, place_id)
            self.setCurrentIndex(self.findData(selected) if selected else -1)
            self._settle()

    def _settle(self) -> None:
        """Half-typed text is not a location: show the one actually chosen."""
        self.setEditText(self.itemText(self.currentIndex()) if self.currentIndex() >= 0 else "")


@contextmanager
def keep_scroll(widget: QAbstractItemView) -> Iterator[None]:
    """Redraw a list or tree without moving it."""
    bar = widget.verticalScrollBar()
    value = bar.value()
    yield
    widget.doItemsLayout()  # the scroll range is otherwise not known yet
    bar.setValue(value)


def fill_list(
    widget: QListWidget,
    rows: Iterable[tuple[str, str, str]],
    current: str | None,
    selected: Iterable[str] = (),
    *,
    scroll: bool = True,
) -> None:
    """Rows of (id, title, detail), redrawn without telling the presenter about it.

    The list stays where it is scrolled to. It moves only when ``scroll`` is set and the
    current row changed: the user's own clicks must not move it.
    """
    wanted = [(i, f"{title}\n{detail}" if detail else title) for i, title, detail in rows]
    marked = set(selected) or {current}
    before = widget.currentItem().data(ID) if widget.currentItem() else None
    same = [widget.item(n).data(ID) for n in range(widget.count())] == [i for i, _ in wanted]
    auto = widget.hasAutoScroll()
    widget.setAutoScroll(False)
    with QSignalBlocker(widget), keep_scroll(widget):
        if not same:  # rows kept in place keep Qt's anchor for shift-selection
            widget.clear()
            for row_id, _text in wanted:
                item = QListWidgetItem()
                item.setData(ID, row_id)
                widget.addItem(item)
        for n, (row_id, text) in enumerate(wanted):
            item = widget.item(n)
            item.setText(text)
            if row_id == current and (not same or before != current):
                widget.setCurrentItem(item, QItemSelectionModel.SelectionFlag.NoUpdate)
            if item.isSelected() != (row_id in marked):
                item.setSelected(row_id in marked)
    widget.setAutoScroll(auto)
    if scroll and before != current and widget.currentItem():
        widget.scrollToItem(widget.currentItem())


def fill_tree(
    tree: QTreeWidget,
    rows: list[tuple[str, list[str]]],
    current: str | None,
    selected: Iterable[str] = (),
    *,
    scroll: bool = True,
    dress: Callable[[QTreeWidgetItem, int], None],
) -> None:
    """``fill_list`` for a flat table: rows of (id, column texts), and ``dress`` for the rest."""
    wanted = [row_id for row_id, _texts in rows]
    marked = set(selected) or {current}
    before = tree.currentItem().data(0, ID) if tree.currentItem() else None
    held = [tree.topLevelItem(n).data(0, ID) for n in range(tree.topLevelItemCount())]
    same = held == wanted
    auto = tree.hasAutoScroll()
    tree.setAutoScroll(False)
    with QSignalBlocker(tree), keep_scroll(tree):
        if not same:  # rows kept in place keep Qt's anchor for shift-selection
            tree.clear()
            for row_id in wanted:
                QTreeWidgetItem(tree).setData(0, ID, row_id)
        for n, (row_id, texts) in enumerate(rows):
            item = tree.topLevelItem(n)
            for column, text in enumerate(texts):
                item.setText(column, text)
            dress(item, n)
            if row_id == current and (not same or before != current):
                tree.setCurrentItem(item, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
            if item.isSelected() != (row_id in marked):
                item.setSelected(row_id in marked)
    tree.setAutoScroll(auto)
    if scroll and before != current and tree.currentItem():
        tree.scrollToItem(tree.currentItem())


def selected_ids(widget: QListWidget | QTreeWidget) -> list[Any]:
    tree = isinstance(widget, QTreeWidget)
    return [i.data(0, ID) if tree else i.data(ID) for i in widget.selectedItems()]


def walk(tree: QTreeWidget) -> Iterable[QTreeWidgetItem]:
    stack = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
    while stack:
        item = stack.pop()
        yield item
        stack.extend(item.child(i) for i in range(item.childCount()))
