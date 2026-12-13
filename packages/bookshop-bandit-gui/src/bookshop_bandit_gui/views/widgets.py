"""Pieces shared by the screens."""

from __future__ import annotations

import re
from contextlib import contextmanager
from math import dist
from typing import Any, Callable, Iterable, Iterator

from PySide6.QtCore import QItemSelectionModel, QPointF, QRect, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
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
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from ..presenters.base import field_label

ID = Qt.ItemDataRole.UserRole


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
    """One region of a photo with its surroundings, and its edges drawn on them."""

    def __init__(self, empty: str):
        super().__init__(empty)
        self._key: tuple | None = None
        self.outline = QPolygonF()  # in the pixels of the loaded piece

    def show_region(self, path: str | None, quad: tuple[tuple[float, float], ...] = ()) -> None:
        key = (path, quad)
        if key == self._key:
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
                self._pixmap = QPixmap.fromImage(image)
        self._fit()

    def _decorate(self, pixmap: QPixmap, scale: float) -> None:
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(scale, scale)
        for colour, width in (("black", 5), ("#ff3df0", 2.5)):  # visible on light and dark
            pen = QPen(QColor(colour), width)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPolygon(self.outline)
        painter.end()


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


def selected_ids(widget: QListWidget | QTreeWidget) -> list[Any]:
    tree = isinstance(widget, QTreeWidget)
    return [i.data(0, ID) if tree else i.data(ID) for i in widget.selectedItems()]


def walk(tree: QTreeWidget) -> Iterable[QTreeWidgetItem]:
    stack = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
    while stack:
        item = stack.pop()
        yield item
        stack.extend(item.child(i) for i in range(item.childCount()))
