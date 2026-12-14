"""Photo widgets: the shelf photo with clickable numbered outlines and its location areas.

With *Draw area* on, clicks place corners; a double-click, Enter or a click on the first
corner closes the area, Backspace takes a corner back and Esc gives up. Right-click in an
area removes it.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsPathItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMenu,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..presenters.photo import PhotoPage, PhotoRow
from .widgets import Screen, fill_list, load_image, selected_ids

COLOURS = {"unread": "#4c9be8", "open": "#f5a623", "accepted": "#3fb950", "rejected": "#9aa0a6"}
AREA = "#ff3df0"
CLOSE = 14  # screen pixels from the first corner that close an area
NAMES = {
    "unread": "not read yet",
    "open": "to review",
    "accepted": "catalogued",
    "rejected": "rejected",
}


class PhotoCanvas(QGraphicsView):
    """Wheel zooms, dragging pans, and a click that does not move opens a region."""

    region_clicked = Signal(int)
    area_drawn = Signal(list)  # its corners, in photo pixels
    area_removal = Signal(int)
    drawing_ended = Signal()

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
        self._areas: list[QGraphicsPolygonItem] = []
        self._drawing = False
        self._points: list[QPointF] = []  # the area being drawn
        self._preview: QGraphicsPathItem | None = None
        # a click waits to see whether it is the first half of a double-click
        self._clicked = 0
        self._click = QTimer(self, singleShot=True, interval=QApplication.doubleClickInterval())
        self._click.timeout.connect(lambda: self.region_clicked.emit(self._clicked))

    def show_page(self, page: PhotoPage | None) -> None:
        if page is None or page.id != self._photo_id:
            self._click.stop()
            self.set_drawing(False)
            self.scene().clear()
            self._shapes, self._areas, self._preview = [], [], None
            self._photo_id = page.id if page else None
            if page:
                image = load_image(page.path)
                if image:
                    item = self.scene().addPixmap(QPixmap.fromImage(image))
                    item.setScale(page.width / image.width())  # scene units are photo pixels
                self.scene().setSceneRect(0, 0, page.width, page.height)
                self.fit()
        for shape in self._shapes + self._areas:
            self.scene().removeItem(shape)
        self._areas = [self._area(a) for a in page.areas] if page else []
        self._shapes = [self._shape(r) for r in page.regions] if page else []

    def _area(self, area) -> QGraphicsPolygonItem:
        polygon = QPolygonF([QPointF(x, y) for x, y in area.polygon])
        pen = QPen(QColor(AREA), 2, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        shape = self.scene().addPolygon(polygon, pen)
        shape.setData(1, area.number)
        shape.setToolTip(area.location)
        label = QGraphicsSimpleTextItem(area.location, shape)
        label.setFlag(QGraphicsSimpleTextItem.GraphicsItemFlag.ItemIgnoresTransformations)
        label.setBrush(QColor("white"))
        plate = QGraphicsRectItem(label.boundingRect().adjusted(-3, -1, 3, 1), label)
        plate.setFlag(QGraphicsRectItem.GraphicsItemFlag.ItemStacksBehindParent)
        plate.setBrush(QColor(0, 0, 0, 190))
        plate.setPen(QPen(QColor(AREA)))
        label.setPos(polygon.boundingRect().topLeft())
        return shape

    def set_drawing(self, on: bool) -> None:
        was, self._drawing = self._drawing, on
        self._points = []
        self._draw_preview()
        self.setDragMode(
            QGraphicsView.DragMode.NoDrag if on else QGraphicsView.DragMode.ScrollHandDrag
        )
        if on:
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
            self.setFocus()
        else:
            self.viewport().unsetCursor()
            if was:
                self.drawing_ended.emit()

    def _draw_preview(self) -> None:
        if self._preview:
            self.scene().removeItem(self._preview)
            self._preview = None
        if not self._points:
            return
        path = QPainterPath(self._points[0])
        for point in self._points[1:]:
            path.lineTo(point)
        for point in self._points:  # a mark on each corner, the first one larger
            radius = (6 if point is self._points[0] else 3) / self.transform().m11()
            path.addEllipse(point, radius, radius)
        pen = QPen(QColor(AREA), 2)
        pen.setCosmetic(True)
        self._preview = self.scene().addPath(path, pen)
        self._preview.setZValue(1)

    def _add_corner(self, here) -> None:
        first = self.mapFromScene(self._points[0]) if self._points else None
        if first is not None and (here - first).manhattanLength() < CLOSE:
            self._close_area()
            return
        point = self.mapToScene(here)
        frame = self.sceneRect()  # a click beside the photo means its edge
        self._points.append(
            QPointF(min(max(point.x(), 0), frame.width()), min(max(point.y(), 0), frame.height()))
        )
        self._draw_preview()

    def _close_area(self) -> None:
        if len(self._points) < 3:
            return
        corners = [(p.x(), p.y()) for p in self._points]
        self.set_drawing(False)
        self.area_drawn.emit(corners)

    def keyPressEvent(self, event) -> None:
        if not self._drawing:
            super().keyPressEvent(event)
        elif event.key() == Qt.Key.Key_Escape:
            self.set_drawing(False)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._close_area()
        elif event.key() == Qt.Key.Key_Backspace:
            del self._points[-1:]
            self._draw_preview()

    def contextMenuEvent(self, event) -> None:
        number = self.area_at(event.pos())
        if number is None or self._drawing:
            return
        menu = QMenu(self)
        remove = menu.addAction("Remove this area")
        if menu.exec(event.globalPos()) is remove:
            self.area_removal.emit(number)

    def area_at(self, here) -> int | None:
        """The smallest area under a point of the view."""
        point = self.mapToScene(here)
        hits = [a for a in self._areas if a.polygon().containsPoint(point, Qt.FillRule.OddEvenFill)]
        if not hits:
            return None
        size = lambda a: a.boundingRect().width() * a.boundingRect().height()
        return min(hits, key=size).data(1)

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
        if self._drawing:
            self._close_area()
            return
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
        if self._drawing:
            if event.button() == Qt.MouseButton.LeftButton:
                self._add_corner(here)
            return
        if event.button() != Qt.MouseButton.LeftButton:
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
        self.canvas.area_drawn.connect(self._area_drawn, Qt.ConnectionType.QueuedConnection)
        self.canvas.area_removal.connect(self._area_removal, Qt.ConnectionType.QueuedConnection)
        self.draw = QPushButton("Draw area")
        self.draw.setCheckable(True)
        self.draw.setToolTip(
            "Click each corner, then double-click to close. Right-click an area to remove it."
        )
        self.draw.toggled.connect(self.canvas.set_drawing)
        self.canvas.drawing_ended.connect(lambda: self.draw.setChecked(False))
        legend = QLabel(
            "  ".join(f'<span style="color:{COLOURS[s]}">■</span> {NAMES[s]}' for s in COLOURS)
            + " — click a region to open it, scroll to zoom, double-click to fit"
        )
        right = QWidget()
        col = QVBoxLayout(right)
        col.addWidget(self.canvas, 1)
        foot = QHBoxLayout()
        legend.setWordWrap(True)
        foot.addWidget(legend, 1)
        foot.addWidget(self.draw)
        col.addLayout(foot)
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

    def _area_drawn(self, corners: list) -> None:
        self.presenter.on_area(corners)

    def _area_removal(self, number: int) -> None:
        self.presenter.on_remove_area(number)

    def show_photos(self, rows: list[PhotoRow], selected: str | None) -> None:
        fill_list(self.photos, [(r.id, r.title, r.detail) for r in rows], selected)

    def show_photo(self, page: PhotoPage | None) -> None:
        self.canvas.show_page(page)
        self.draw.setEnabled(page is not None)
