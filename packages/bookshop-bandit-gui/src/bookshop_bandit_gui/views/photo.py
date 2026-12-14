"""Photo widgets: the shelf photo with clickable numbered outlines."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QLabel,
    QListWidget,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..presenters.photo import PhotoPage, PhotoRow
from .widgets import Screen, fill_list, load_image, selected_ids

COLOURS = {"unread": "#4c9be8", "open": "#f5a623", "accepted": "#3fb950", "rejected": "#9aa0a6"}
NAMES = {
    "unread": "not read yet",
    "open": "to review",
    "accepted": "catalogued",
    "rejected": "rejected",
}


class PhotoCanvas(QGraphicsView):
    """Wheel zooms, dragging pans, and a click that does not move opens a region."""

    region_clicked = Signal(int)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setBackgroundBrush(QColor("#202124"))
        self._photo_id: str | None = None
        self._pressed = None
        self._fitted = True
        self._shapes: list[QGraphicsPolygonItem] = []
        # a click waits to see whether it is the first half of a double-click
        self._clicked = 0
        self._click = QTimer(self, singleShot=True, interval=QApplication.doubleClickInterval())
        self._click.timeout.connect(lambda: self.region_clicked.emit(self._clicked))

    def show_page(self, page: PhotoPage | None) -> None:
        if page is None or page.id != self._photo_id:
            self._click.stop()
            self.scene().clear()
            self._shapes = []
            self._photo_id = page.id if page else None
            if page:
                image = load_image(page.path)
                if image:
                    item = self.scene().addPixmap(QPixmap.fromImage(image))
                    item.setScale(page.width / image.width())  # scene units are photo pixels
                self.scene().setSceneRect(0, 0, page.width, page.height)
                self.fit()
        for shape in self._shapes:
            self.scene().removeItem(shape)
        self._shapes = [self._shape(r) for r in page.regions] if page else []

    def _shape(self, region) -> QGraphicsPolygonItem:
        colour = QColor(COLOURS[region.state])
        polygon = QPolygonF([QPointF(x, y) for x, y in region.quad])
        pen = QPen(colour, 2)
        pen.setCosmetic(True)
        wash = QColor(colour)
        wash.setAlpha(50)
        shape = self.scene().addPolygon(polygon, pen, QBrush(wash))
        shape.setData(0, region.index)
        shape.setToolTip(region.tip)
        # Numbers keep their size on screen. Neighbours sit at different heights, so that
        # they stay readable on thin spines before zooming in.
        label = QGraphicsSimpleTextItem(str(region.index), shape)
        label.setFlag(QGraphicsSimpleTextItem.GraphicsItemFlag.ItemIgnoresTransformations)
        label.setBrush(QColor("white"))
        font = label.font()
        font.setPointSizeF(9)
        font.setBold(True)
        label.setFont(font)
        size = label.boundingRect()
        label.setTransform(QTransform.fromTranslate(-size.width() / 2, -size.height() / 2))
        plate = QGraphicsRectItem(size.adjusted(-2, 0, 2, 0), label)
        plate.setFlag(QGraphicsRectItem.GraphicsItemFlag.ItemStacksBehindParent)
        plate.setBrush(QColor(0, 0, 0, 190))
        plate.setPen(QPen(Qt.PenStyle.NoPen))
        box = polygon.boundingRect()
        height = box.height() * (0.82 + 0.07 * (region.index % 3))
        label.setPos(box.center().x(), box.top() + height)
        return shape

    def fit(self) -> None:
        self._fitted = True
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fitted:
            self.fit()

    def wheelEvent(self, event) -> None:
        self._fitted = False
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self.scale(factor, factor)

    def mouseDoubleClickEvent(self, event) -> None:
        self._click.stop()
        self.fit()

    def mousePressEvent(self, event) -> None:
        self._pressed = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        here = event.position().toPoint()
        pressed, self._pressed = self._pressed, None
        if (
            pressed is None
            or (here - pressed).manhattanLength() >= QApplication.startDragDistance()
        ):
            return
        for item in self.items(here):
            # A number belongs to its outline. Not parentItem(): where it returns None, on the
            # photo itself, PySide takes ownership of the item and then deletes it.
            item = item.topLevelItem()
            if item.data(0) is not None:
                self._clicked = item.data(0)
                self._click.start()
                return


class PhotoScreen(Screen):
    def __init__(self, *args):
        super().__init__(*args)
        self.photos = QListWidget()
        self.photos.itemSelectionChanged.connect(self._selected, Qt.ConnectionType.QueuedConnection)
        self.canvas = PhotoCanvas()
        # queued: the click may redraw the outlines it came from
        self.canvas.region_clicked.connect(self._region, Qt.ConnectionType.QueuedConnection)
        legend = QLabel(
            "  ".join(f'<span style="color:{COLOURS[s]}">■</span> {NAMES[s]}' for s in COLOURS)
            + " — click a region to open it, scroll to zoom, double-click to fit"
        )
        right = QWidget()
        col = QVBoxLayout(right)
        col.addWidget(self.canvas, 1)
        col.addWidget(legend)
        split = QSplitter()
        split.addWidget(self.photos)
        split.addWidget(right)
        split.setStretchFactor(1, 3)
        split.setSizes([260, 840])
        QVBoxLayout(self).addWidget(split)

    def _selected(self) -> None:
        ids = selected_ids(self.photos)
        if ids:
            self.presenter.on_select(ids[0])

    def _region(self, index: int) -> None:
        self.presenter.on_region(index)

    def show_photos(self, rows: list[PhotoRow], selected: str | None) -> None:
        fill_list(self.photos, [(r.id, r.title, r.detail) for r in rows], selected)

    def show_photo(self, page: PhotoPage | None) -> None:
        self.canvas.show_page(page)
