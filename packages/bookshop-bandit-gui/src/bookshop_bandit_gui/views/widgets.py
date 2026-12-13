"""Pieces shared by the screens."""

from __future__ import annotations

from typing import Any, Callable, Iterable

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap
from PySide6.QtWidgets import (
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
        self.setPixmap(
            self._pixmap.scaled(
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )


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


def fill_list(
    widget: QListWidget, rows: Iterable[tuple[str, str, str]], selected: str | None
) -> None:
    """Rows of (id, title, detail), redrawn without telling the presenter about it."""
    with QSignalBlocker(widget):
        widget.clear()
        for row_id, title, detail in rows:
            item = QListWidgetItem(f"{title}\n{detail}" if detail else title)
            item.setData(ID, row_id)
            widget.addItem(item)
            if row_id == selected:
                widget.setCurrentItem(item)
    if widget.currentItem():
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
