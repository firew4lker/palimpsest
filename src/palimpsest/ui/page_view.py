"""The continuous-scroll page canvas.

Scene coordinates are PDF points (of the displayed, rotated page), so later
phases can place selection overlays directly in page space. Zoom is a view
transform; pages are re-rendered at the matching resolution so they stay sharp.
Only pages in or next to the viewport are rendered, and rendered pages are kept
in a size-limited LRU cache.

Object selection: hovering outlines the object under the cursor; clicking
selects it (clicking the same spot again cycles through overlapping objects);
Ctrl/Shift+click adds or removes; dragging on empty page space draws a
rubber band that selects everything inside it.

Moving: dragging selected objects (or an object, which selects it) moves them; the
arrow keys nudge the selection (Shift: fine steps). While moving, the page is shown
without the objects and the objects follow the mouse (``placement.preview``); on
release, or a moment after the last nudge, ``moveRequested`` asks the main window to
move them. Shift while dragging keeps the move horizontal or vertical; Esc cancels.

Resizing: a single selected image or shape gets eight handles. Dragging a corner scales
it keeping its proportions (Shift: freely), an edge stretches one side, Alt scales about
the centre. The preview scales the moving objects' picture (a shape is drawn again, so
its line width stays); on release ``resizeRequested`` asks the main window to resize
it. A line or arrow has a handle at each end instead (Shift: 15° steps), and
``shapeEndsRequested`` gives its new ends.

Drawing: with a shape tool chosen (``set_tool``), dragging on a page draws that shape,
previewed live in the style ``shape_for_tool`` gives (Shift: square, circle or 15°
steps; Alt: from the centre; Esc cancels); a click without a drag makes a default-sized
one. On release ``shapeDrawn`` asks the main window to draw it. The text tool ("text")
works the same way: a click gives a point, a drag a dashed box of that width, and
``textPlaced`` asks the main window to open an editor for new text there
(``start_new_text``).

Text editing: double-clicking text asks (``textEditRequested``) for an inline
editor, which the main window opens with ``start_text_edit`` (one line) or
``start_paragraph_edit`` (a paragraph; Ctrl+double-click). While it is open,
mouse and key events over it go to the editor; a click elsewhere commits it.
"""

from __future__ import annotations

import bisect
from collections import OrderedDict
from enum import Enum

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction, QBrush, QColor, QContextMenuEvent, QKeyEvent, QMouseEvent, QPainter, QPen,
    QImage, QPixmap, QTransform, QWheelEvent,
)
from PySide6.QtWidgets import (
    QGraphicsItem, QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView,
    QMenu,
)

import pymupdf

from palimpsest.core import objects, placement
from palimpsest.core import shapes as S
from palimpsest.core.objects import Kind, ObjectError, PageObject
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import Line
from palimpsest.ui.imaging import render_pixmap
from palimpsest.core.paragraph import Paragraph
from palimpsest.ui.shape_tools import ShapePreviewItem
from palimpsest.ui.text_overlay import NewTextOverlay, ParagraphOverlay, TextOverlay

PAGE_GAP = 12.0                 # points between and around pages
BASE_SCALE = 96 / 72            # screen pixels per point at 100% zoom
MIN_ZOOM, MAX_ZOOM = 0.1, 4.0
CACHE_BUDGET_BYTES = 256 * 1024 * 1024
PREFETCH_PAGES = 1              # extra pages rendered above/below the viewport
BACKGROUND = QColor("#525659")
SELECTION_COLOR = QColor(30, 120, 255)
DRAG_THRESHOLD = 4              # pixels before a press becomes a rubber-band drag
SAME_SPOT = 3                   # pixels: repeated clicks here cycle candidates
NUDGE_STEP = 5.0                # points per arrow key press
FINE_NUDGE_STEP = 0.5           # points per Shift+arrow key press
NUDGE_COMMIT_MS = 700           # nudges are applied this long after the last key press
HANDLE_SIZE = 8                 # pixels: resize handles on a selected image
HANDLE_GRAB = 6                 # pixels from a handle's centre that grab it
HANDLES = [(0, 0), (0.5, 0), (1, 0), (1, 0.5), (1, 1), (0.5, 1), (0, 1), (0, 0.5)]
LINE_ENDS = [("end", 0), ("end", 1)]   # a line's handles: its two ends


class MovePreview:
    """A move in progress: the page without the objects, the objects on top, shifted."""

    def __init__(self, view: PageView, index: int, targets: list[PageObject],
                 shown: placement.Preview) -> None:
        self.index = index
        self.targets = targets
        self.dx = self.dy = 0.0
        page_item = view._items[index]
        width = page_item.boundingRect().width()
        self.background = QGraphicsPixmapItem(_qpixmap(shown.background), page_item)
        self.background.setScale(width / shown.background.width)
        self.background.setZValue(1)
        self.background.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.objects = QGraphicsPixmapItem(_qpixmap(shown.objects), page_item)
        self.objects.setScale(shown.rect.width / shown.objects.width)
        self.objects.setZValue(2)
        self.objects.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.origin = QPointF(shown.rect.x0, shown.rect.y0)
        self.outlines = list(view._selection_items)
        for item in (self.background, self.objects):
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.set_offset(0.0, 0.0)

    def set_offset(self, dx: float, dy: float) -> None:
        self.dx, self.dy = dx, dy
        self.objects.setPos(self.origin + QPointF(dx, dy))
        for item in self.outlines:
            item.setPos(dx, dy)

    def set_box(self, old: QRectF, new: QRectF) -> None:
        """Show the objects scaled from ``old`` to ``new`` (page coordinates)."""
        sx, sy = new.width() / old.width(), new.height() / old.height()
        self.objects.setTransform(QTransform.fromScale(sx, sy))   # (on top of its scale)
        self.objects.setPos(new.left() + (self.origin.x() - old.left()) * sx,
                            new.top() + (self.origin.y() - old.top()) * sy)
        for item in self.outlines:
            item.setRect(new)

    def remove(self, scene) -> None:
        for item in (self.background, self.objects):
            if item.scene() is not None:
                scene.removeItem(item)
        for item in self.outlines:
            if item.scene() is not None:
                item.setPos(0, 0)


def _qpixmap(pix) -> QPixmap:
    fmt = QImage.Format.Format_RGBA8888 if pix.alpha else QImage.Format.Format_RGB888
    image = QImage(pix.samples, pix.width, pix.height, pix.stride, fmt)
    return QPixmap.fromImage(image)   # copies the buffer


class FitMode(Enum):
    NONE = "none"
    WIDTH = "width"
    PAGE = "page"


class PageItem(QGraphicsItem):
    """One page: white sheet plus its most recent rendering."""

    def __init__(self, index: int, width: float, height: float) -> None:
        super().__init__()
        self.index = index
        self._rect = QRectF(0, 0, width, height)
        self.pixmap: QPixmap | None = None

    def boundingRect(self) -> QRectF:
        return self._rect

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.fillRect(self._rect, Qt.GlobalColor.white)
        if self.pixmap is not None:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(self._rect, self.pixmap, QRectF(self.pixmap.rect()))
        painter.setPen(QPen(QColor(0, 0, 0, 90), 0))
        painter.drawRect(self._rect)


def _overlay(rect: QRectF, parent: QGraphicsItem, *, hover: bool) -> QGraphicsRectItem:
    item = QGraphicsRectItem(rect, parent)
    pen = QPen(SELECTION_COLOR, 1.5 if not hover else 1.0)
    pen.setCosmetic(True)  # constant on-screen width at any zoom
    if hover:
        pen.setStyle(Qt.PenStyle.DashLine)
        item.setBrush(Qt.BrushStyle.NoBrush)
    else:
        fill = QColor(SELECTION_COLOR)
        fill.setAlpha(45)
        item.setBrush(QBrush(fill))
    item.setPen(pen)
    item.setZValue(10 if not hover else 5)
    item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
    return item


def _qrect(box) -> QRectF:
    x0, y0, x1, y1 = box
    # Give zero-width lines a visible box.
    if x1 - x0 < 1:
        x0, x1 = x0 - 1, x1 + 1
    if y1 - y0 < 1:
        y0, y1 = y0 - 1, y1 + 1
    return QRectF(QPointF(x0, y0), QPointF(x1, y1))


class PageView(QGraphicsView):
    currentPageChanged = Signal(int)
    zoomChanged = Signal(float)
    selectionChanged = Signal()
    textEditRequested = Signal(object, object)  # PageObject, unrotated pymupdf.Point
    paragraphEditRequested = Signal(object, object)  # PageObject, unrotated point
    moveRequested = Signal(object, float, float)  # objects, displayed offset (points)
    moveFailed = Signal(str)
    resizeRequested = Signal(object, object)    # objects, new display box (x0, y0, x1, y1)
    resizing = Signal(float, float)             # width, height in points, while dragging
    movePendingChanged = Signal(bool)
    overlayClicked = Signal(str, object)   # kind (objects.overlay_at), global QPoint   # a move is being shown, not yet applied
    shapeDrawn = Signal(int, str, object, object)   # page, tool, two displayed points
    shapeEndsRequested = Signal(object, object, object)  # line object, new ends
    toolChanged = Signal(str)                       # "" (select), "text" or a shape tool
    textPlaced = Signal(int, object, object)  # page, displayed top-left, width or None

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setBackgroundBrush(BACKGROUND)
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        # Always-on scrollbar: otherwise fit-width can oscillate as the bar appears.
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        # File drops are handled by the main window.
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)

        self._session: DocumentSession | None = None
        self._items: list[PageItem] = []
        self._tops: list[float] = []
        self._zoom = 1.0
        self._fit_mode = FitMode.WIDTH
        self._current = -1
        # index -> (scale, pixmap); most recently used last.
        self._cache: OrderedDict[int, tuple[float, QPixmap]] = OrderedDict()
        self._cache_bytes = 0
        self.cache_budget = CACHE_BUDGET_BYTES
        self.show_edit_info = True  # font/length label above the text editor
        self.render_count = 0  # number of page renders done (for tests/diagnostics)

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(0)
        self._render_timer.timeout.connect(self._render_next)

        self.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.horizontalScrollBar().valueChanged.connect(self._on_scrolled)

        # Selection state.
        self.viewport().setMouseTracking(True)
        self._selection: list[PageObject] = []
        self._selection_items: list[QGraphicsRectItem] = []
        self._hover_item: QGraphicsRectItem | None = None
        self._hover_obj: PageObject | None = None
        self._press: tuple[int, QPointF, QPoint, bool] | None = None  # page, local, pos, additive
        self._rubber: QGraphicsRectItem | None = None
        self._last_click: tuple[int, QPoint, int] | None = None  # page, pos, candidate index
        self._context_actions: list[QAction | None] = []
        self._text_overlay: TextOverlay | None = None
        # Moving objects.
        self._drag: dict | None = None          # press on an object, maybe a drag
        self._move: MovePreview | None = None
        self.nudge_step = NUDGE_STEP
        self.fine_nudge_step = FINE_NUDGE_STEP
        self._nudge_timer = QTimer(self)
        self._nudge_timer.setSingleShot(True)
        self._nudge_timer.setInterval(NUDGE_COMMIT_MS)
        self._nudge_timer.timeout.connect(self.commit_pending_move)
        self.context_point: tuple[int, QPointF] | None = None   # last right-click
        # Resizing a single selected image.
        self._handles: list[tuple[QGraphicsRectItem, tuple[float, float]]] = []
        self._resize: dict | None = None
        # A rendered page shown over a page (e.g. while choosing an opacity).
        self._preview_item: QGraphicsPixmapItem | None = None
        # Set by the main window: things to do just before the right-click menu opens.
        self.before_context_menu = None
        # Drawing shapes: the tool ("" = select), and the shape it would draw between
        # two points (set by the main window: it knows the current style).
        self._tool = ""
        self.shape_for_tool = None
        self._drawing: dict | None = None

    # ---------------------------------------------------------------- document

    def set_session(self, session: DocumentSession | None) -> None:
        self._session = session
        self.reload(0)

    def reload(self, focus_page: int | None = None) -> None:
        """Rebuild after the document changed; keep zoom, show ``focus_page``.

        ``focus_page=None`` keeps the current scroll position.
        """
        session = self._session
        bar = self.verticalScrollBar()
        scroll = (bar.value(), self.horizontalScrollBar().value())
        # Overlays are deleted with the scene; selected objects are stale anyway.
        self._text_overlay = None
        self._move = None
        self._drag = None
        self._handles = []
        self._resize = None
        self._preview_item = None
        self._nudge_timer.stop()
        self._selection_items.clear()
        self._hover_item = None
        self._hover_obj = None
        self._rubber = None
        self._press = None
        self._last_click = None
        self._drawing = None
        had_selection = bool(self._selection)
        self._selection = []
        if had_selection:
            self.selectionChanged.emit()
        self.scene().clear()
        self._items.clear()
        self._tops.clear()
        self._cache.clear()
        self._cache_bytes = 0
        # Reset so the current page is re-announced: its content may have changed.
        self._current = -1
        if session is None or session.page_count == 0:
            self.scene().setSceneRect(QRectF())
            return

        max_w = session.max_page_width
        y = PAGE_GAP
        for index in range(session.page_count):
            w, h = session.page_size(index)
            item = PageItem(index, w, h)
            item.setPos(PAGE_GAP + (max_w - w) / 2, y)
            self.scene().addItem(item)
            self._items.append(item)
            self._tops.append(y)
            y += h + PAGE_GAP
        self.scene().setSceneRect(0, 0, max_w + 2 * PAGE_GAP, y)

        self._apply_fit()
        if focus_page is None:
            bar.setValue(scroll[0])
            self.horizontalScrollBar().setValue(scroll[1])
            self._update_current_page()
        else:
            self.go_to_page(focus_page)
        self._schedule_render()

    @property
    def page_count(self) -> int:
        return len(self._items)

    # -------------------------------------------------------------- navigation

    @property
    def current_page(self) -> int:
        return self._current

    def go_to_page(self, index: int) -> None:
        if not self._items:
            return
        index = max(0, min(index, len(self._items) - 1))
        top = self.mapFromScene(QPointF(0, self._tops[index] - PAGE_GAP / 2))
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + top.y())
        # Pages near the end can't scroll to the top: still report the request.
        self._set_current(index)

    def _visible_scene_rect(self) -> QRectF:
        return self.mapToScene(self.viewport().rect()).boundingRect()

    def _page_at_y(self, y: float) -> int:
        return max(0, bisect.bisect_right(self._tops, y) - 1)

    def _update_current_page(self) -> None:
        if not self._items:
            return
        visible = self._visible_scene_rect()
        bar = self.verticalScrollBar()
        if bar.value() >= bar.maximum() and bar.maximum() > 0:
            index = self._page_at_y(visible.bottom() - PAGE_GAP)
        else:
            index = self._page_at_y(visible.top() + visible.height() / 3)
        self._set_current(index)

    def _set_current(self, index: int) -> None:
        if index != self._current:
            self._current = index
            self.currentPageChanged.emit(index)

    def _on_scrolled(self) -> None:
        self._update_current_page()
        self._schedule_render()

    # -------------------------------------------------------------------- zoom

    @property
    def zoom(self) -> float:
        return self._zoom

    @property
    def fit_mode(self) -> FitMode:
        return self._fit_mode

    def set_zoom(self, zoom: float, *, under_mouse: bool = False) -> None:
        self._fit_mode = FitMode.NONE
        self._set_zoom(zoom, under_mouse=under_mouse)

    def zoom_by(self, factor: float, *, under_mouse: bool = False) -> None:
        self.set_zoom(self._zoom * factor, under_mouse=under_mouse)

    def set_fit_mode(self, mode: FitMode) -> None:
        self._fit_mode = mode
        self._apply_fit()

    def _apply_fit(self) -> None:
        if self._session is None or not self._items:
            return
        vw = self.viewport().width()
        vh = self.viewport().height()
        if self._fit_mode is FitMode.WIDTH:
            width = self._session.max_page_width + 2 * PAGE_GAP
            self._set_zoom(vw / (width * BASE_SCALE))
        elif self._fit_mode is FitMode.PAGE:
            w, h = self._session.page_size(max(self._current, 0))
            zoom = min(vw / (w + 2 * PAGE_GAP), vh / (h + 2 * PAGE_GAP)) / BASE_SCALE
            current = max(self._current, 0)
            self._set_zoom(zoom)
            self.go_to_page(current)

    def _set_zoom(self, zoom: float, *, under_mouse: bool = False) -> None:
        zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
        anchor = (QGraphicsView.ViewportAnchor.AnchorUnderMouse if under_mouse
                  else QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setTransformationAnchor(anchor)
        scale = zoom * BASE_SCALE
        self.setTransform(QTransform.fromScale(scale, scale))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        changed = abs(zoom - self._zoom) > 1e-9
        self._zoom = zoom
        if changed:
            self.zoomChanged.emit(zoom)
        self._update_current_page()
        self._schedule_render()

    # ----------------------------------------------------------------- events

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            steps = event.angleDelta().y() / 120
            if steps:
                self.zoom_by(1.15 ** steps, under_mouse=True)
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._text_overlay is not None:
            super().keyPressEvent(event)  # to the editor
            return
        key = event.key()
        arrows = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                  Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if key in arrows and self._selection and mods in (
                Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier):
            step = self.fine_nudge_step if mods else self.nudge_step
            self.nudge(arrows[key][0] * step, arrows[key][1] * step)
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self._resize is not None:
            self._finish_resize(apply=False)
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self._drawing is not None:
            self.cancel_drawing()
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self._tool:
            self.set_tool("")
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self._move is not None:
            self.cancel_move()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._move is not None:
            self.commit_pending_move()
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self._selection:
            self.clear_selection()
        elif key == Qt.Key.Key_Home:
            self.go_to_page(0)
        elif key == Qt.Key.Key_End:
            self.go_to_page(self.page_count - 1)
        else:
            super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fit_mode is FitMode.WIDTH:
            self._apply_fit()
        self._schedule_render()

    # -------------------------------------------------------------- selection

    @property
    def selection(self) -> list[PageObject]:
        return list(self._selection)

    def set_context_actions(self, actions: list[QAction | QMenu | None]) -> None:
        """Actions (or submenus) for the right-click menu (None = separator)."""
        self._context_actions = actions

    def clear_selection(self) -> None:
        self.set_selection([])

    def set_selection(self, selection: list[PageObject]) -> None:
        if self._move is not None:
            self.cancel_move()   # callers apply a pending move first if they want it
        self._selection = list(selection)
        for item in self._selection_items:
            self.scene().removeItem(item)
        self._selection_items = [
            _overlay(_qrect(obj.display_bbox), self._items[obj.page], hover=False)
            for obj in self._selection if obj.page < len(self._items)]
        self._make_handles()
        self.selectionChanged.emit()

    # --------------------------------------------------------------- resizing

    @property
    def resizable(self) -> PageObject | None:
        """The selected object that can be resized with handles (a single image or
        shape)."""
        if len(self._selection) == 1 and (self._selection[0].kind is Kind.IMAGE
                                          or self._selection[0].shape is not None):
            return self._selection[0]
        return None

    @staticmethod
    def _is_line(obj: PageObject | None) -> bool:
        return obj is not None and obj.shape is not None and obj.shape.kind == S.LINE

    def _make_handles(self) -> None:
        for item, _where in self._handles:
            if item.scene() is not None:
                self.scene().removeItem(item)
        self._handles = []
        obj = self.resizable
        if obj is None or obj.page >= len(self._items):
            return
        pen = QPen(SELECTION_COLOR, 1.0)
        pen.setCosmetic(True)
        half = HANDLE_SIZE / 2
        for where in (LINE_ENDS if self._is_line(obj) else HANDLES):
            item = QGraphicsRectItem(-half, -half, HANDLE_SIZE, HANDLE_SIZE,
                                     self._items[obj.page])
            item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            item.setPen(pen)
            item.setBrush(QBrush(Qt.GlobalColor.white))
            item.setZValue(11)
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self._handles.append((item, where))
        self._place_handles(_qrect(obj.display_bbox), obj.shape)

    def _place_handles(self, box: QRectF, shape: S.Shape | None = None) -> None:
        for item, where in self._handles:
            if where[0] == "end":
                if shape is not None:
                    item.setPos(QPointF(*(shape.p1 if where[1] else shape.p0)))
                continue
            fx, fy = where
            item.setPos(box.left() + fx * box.width(), box.top() + fy * box.height())

    def _show_handles(self, shown: bool) -> None:
        for item, _where in self._handles:
            item.setVisible(shown)

    def handle_at(self, pos: QPoint) -> tuple[float, float] | None:
        """The resize handle under a viewport position, as (x, y) fractions of the box."""
        for item, where in self._handles:
            if not item.isVisible():
                continue
            centre = self.mapFromScene(item.scenePos())
            if abs(centre.x() - pos.x()) <= HANDLE_GRAB and \
                    abs(centre.y() - pos.y()) <= HANDLE_GRAB:
                return where
        return None

    @staticmethod
    def _handle_cursor(where: tuple) -> Qt.CursorShape:
        if where[0] == "end":
            return Qt.CursorShape.CrossCursor
        fx, fy = where
        if fx == 0.5:
            return Qt.CursorShape.SizeVerCursor
        if fy == 0.5:
            return Qt.CursorShape.SizeHorCursor
        return Qt.CursorShape.SizeFDiagCursor if fx == fy else Qt.CursorShape.SizeBDiagCursor

    def _begin_resize(self, where: tuple, pos: QPoint) -> None:
        obj = self.resizable
        self._resize = {"where": where, "target": obj, "box": QRectF(_qrect(obj.display_bbox)),
                        "pos": QPoint(pos), "preview": None, "new": None, "shape": None,
                        "drawn": None}

    def _resize_to(self, pos: QPoint, modifiers) -> None:
        drag = self._resize
        if drag["preview"] is None:
            if (pos - drag["pos"]).manhattanLength() < DRAG_THRESHOLD:
                return
            try:
                shown = placement.preview(self._session, [drag["target"]],
                                          self._target_scale())
            except ObjectError as exc:
                self._resize = None
                self.moveFailed.emit(str(exc))
                return
            self._set_hover(None)
            drag["preview"] = MovePreview(self, drag["target"].page, [drag["target"]], shown)
            if drag["target"].shape is not None:
                # A shape is drawn again at its new size (its line width stays).
                drag["preview"].objects.setVisible(False)
                drag["drawn"] = ShapePreviewItem(drag["target"].shape,
                                                 self._items[drag["target"].page])
            self._show_handles(True)
        point = self._local_point(drag["target"].page, pos)
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        shape = drag["target"].shape
        if drag["where"][0] == "end":
            p0, p1 = shape.p0, shape.p1
            fixed = p0 if drag["where"][1] else p1
            _a, moved = S.constrained(S.LINE, fixed, (point.x(), point.y()), even=shift)
            new_shape = shape.moved(fixed, moved) if drag["where"][1] else \
                shape.moved(moved, fixed)
            drag["shape"] = new_shape
            drag["drawn"].set_shape(new_shape)
            outer = S.outer_box(new_shape)
            for item in drag["preview"].outlines:
                item.setRect(QRectF(outer.x0, outer.y0, outer.width, outer.height))
            self._place_handles(QRectF(), new_shape)
            self.resizing.emit(abs(moved[0] - fixed[0]), abs(moved[1] - fixed[1]))
            return
        new = resized_box(drag["box"], drag["where"], point, free=shift,
                          centred=bool(modifiers & Qt.KeyboardModifier.AltModifier))
        drag["new"] = new
        if shape is not None:
            drag["shape"] = S.fitted(shape, pymupdf.Rect(drag["target"].display_bbox),
                                     pymupdf.Rect(new.left(), new.top(), new.right(),
                                                  new.bottom()))
            drag["drawn"].set_shape(drag["shape"])
            for item in drag["preview"].outlines:
                item.setRect(new)
        else:
            drag["preview"].set_box(drag["box"], new)
        self._place_handles(new)
        self.resizing.emit(new.width(), new.height())

    def _finish_resize(self, apply: bool) -> None:
        drag, self._resize = self._resize, None
        if drag is None:
            return
        if drag["preview"] is not None:
            drag["preview"].remove(self.scene())
            for item in drag["preview"].outlines:
                item.setRect(_qrect(drag["target"].display_bbox))
        if drag["drawn"] is not None and drag["drawn"].scene() is not None:
            self.scene().removeItem(drag["drawn"])
        self._place_handles(drag["box"], drag["target"].shape)
        if drag["where"][0] == "end":
            moved = drag["shape"]
            if apply and moved is not None and (moved.p0, moved.p1) != (
                    drag["target"].shape.p0, drag["target"].shape.p1):
                self.shapeEndsRequested.emit(drag["target"], moved.p0, moved.p1)
            return
        new = drag["new"]
        if apply and new is not None and new != drag["box"]:
            self.resizeRequested.emit([drag["target"]],
                                      (new.left(), new.top(), new.right(), new.bottom()))

    @property
    def is_resizing(self) -> bool:
        return self._resize is not None

    # ---------------------------------------------------------------- drawing

    @property
    def tool(self) -> str:
        return self._tool

    def set_tool(self, tool: str) -> None:
        """Choose a shape tool ("" for selecting objects)."""
        if tool == self._tool:
            return
        self.cancel_drawing()
        self._tool = tool
        self._set_hover(None)
        if tool == "text":
            self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        elif tool:
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.viewport().unsetCursor()
        self.toolChanged.emit(tool)

    @property
    def is_drawing(self) -> bool:
        return self._drawing is not None

    def _drawn_shape(self, end: QPointF | None, modifiers) -> S.Shape | None:
        drawing = self._drawing
        start = (drawing["start"].x(), drawing["start"].y())
        kind = S.LINE if self._tool in ("line", "arrow") else self._tool
        if end is None:
            p0, p1 = S.default_points(kind, start)
        else:
            p0, p1 = S.constrained(
                kind, start, (end.x(), end.y()),
                even=bool(modifiers & Qt.KeyboardModifier.ShiftModifier),
                centred=bool(modifiers & Qt.KeyboardModifier.AltModifier))
        if self.shape_for_tool is None:
            return None
        return self.shape_for_tool(self._tool, p0, p1)

    def _draw_to(self, pos: QPoint, modifiers) -> None:
        drawing = self._drawing
        if drawing["item"] is None and \
                (pos - drawing["pos"]).manhattanLength() < DRAG_THRESHOLD:
            return
        if self._tool == "text":
            self._text_box_to(self._local_point(drawing["index"], pos))
            return
        shape = self._drawn_shape(self._local_point(drawing["index"], pos), modifiers)
        if shape is None:
            return
        drawing["shape"] = shape
        if drawing["item"] is None:
            drawing["item"] = ShapePreviewItem(shape, self._items[drawing["index"]])
        else:
            drawing["item"].set_shape(shape)
        box = shape.box
        self.resizing.emit(box.width, box.height)

    def _finish_drawing(self, apply: bool, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
        drawing, self._drawing = self._drawing, None
        if drawing is None:
            return
        if drawing["item"] is not None and drawing["item"].scene() is not None:
            self.scene().removeItem(drawing["item"])
        if not apply:
            return
        if self._tool == "text":
            start = drawing["start"]
            box = drawing["shape"]          # the dragged box, or None for a click
            if box is None:
                self.textPlaced.emit(drawing["index"], (start.x(), start.y()), None)
            else:
                self.textPlaced.emit(drawing["index"], (box.left(), box.top()), box.width())
            return
        if drawing["item"] is None:        # a click: a default-sized shape
            self._drawing = drawing
            shape = self._drawn_shape(None, modifiers)
            self._drawing = None
        else:
            shape = drawing["shape"]
        if shape is not None:
            self.shapeDrawn.emit(drawing["index"], self._tool, shape.p0, shape.p1)

    MIN_TEXT_WIDTH = 12.0     # points: a narrower drag places a line, like a click

    def _text_box_to(self, end: QPointF) -> None:
        """The text tool's dashed box from the press to ``end``."""
        drawing = self._drawing
        box = QRectF(drawing["start"], end).normalized()
        drawing["shape"] = box if box.width() >= self.MIN_TEXT_WIDTH else None
        if drawing["item"] is None:
            item = QGraphicsRectItem(box, self._items[drawing["index"]])
            pen = QPen(QColor(30, 120, 255), 0, Qt.PenStyle.DashLine)
            item.setPen(pen)
            drawing["item"] = item
        else:
            drawing["item"].setRect(box)
        self.resizing.emit(box.width(), box.height())

    def cancel_drawing(self) -> None:
        self._finish_drawing(apply=False)

    # ---------------------------------------------------------------- preview

    def show_page_preview(self, index: int, pixmap: QPixmap) -> None:
        """Show ``pixmap`` (the whole page, rendered) over page ``index``."""
        self.clear_page_preview()
        if not 0 <= index < len(self._items):
            return
        item = QGraphicsPixmapItem(pixmap, self._items[index])
        item.setScale(self._items[index].boundingRect().width() / pixmap.width())
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        item.setZValue(3)
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._preview_item = item

    def clear_page_preview(self) -> None:
        if self._preview_item is not None and self._preview_item.scene() is not None:
            self.scene().removeItem(self._preview_item)
        self._preview_item = None

    @property
    def render_scale(self) -> float:
        """Pixels per point the pages are rendered at now."""
        return self._target_scale()

    def select_all_on_page(self, index: int | None = None) -> None:
        self.commit_pending_move()
        index = self._current if index is None else index
        if self._session is not None and 0 <= index < len(self._items):
            self.set_selection(objects.page_objects(self._session, index))

    def objects_on_page(self, index: int) -> list[PageObject]:
        if self._session is None or not 0 <= index < len(self._items):
            return []
        return objects.page_objects(self._session, index)

    def page_at(self, pos: QPoint) -> tuple[int, QPointF] | None:
        """(page index, point in page coordinates) under a viewport position."""
        if not self._items:
            return None
        scene = self.mapToScene(pos)
        index = self._page_at_y(scene.y())
        item = self._items[index]
        local = item.mapFromScene(scene)
        if item.boundingRect().contains(local):
            return index, local
        return None

    def candidates_at(self, pos: QPoint) -> tuple[int, list[PageObject]] | None:
        hit = self.page_at(pos)
        if hit is None:
            return None
        index, local = hit
        return index, objects.objects_at(self.objects_on_page(index), local.x(), local.y())

    def click_select(self, pos: QPoint, *, additive: bool = False) -> PageObject | None:
        """Select the object under ``pos`` (cycling on repeated clicks). Returns it."""
        found = self.candidates_at(pos)
        if found is None or not found[1]:
            if not additive:
                self.clear_selection()
            self._last_click = None
            return None
        index, candidates = found
        choice = 0
        if self._last_click is not None:
            last_page, last_pos, last_choice = self._last_click
            if last_page == index and (last_pos - pos).manhattanLength() <= SAME_SPOT:
                choice = (last_choice + 1) % len(candidates)
        self._last_click = (index, QPoint(pos), choice)
        obj = candidates[choice]
        if additive:
            current = [o for o in self._selection if o is not obj]
            if len(current) == len(self._selection):
                current.append(obj)
            self.set_selection(current)
        else:
            self.set_selection([obj])
        return obj

    def _set_hover(self, obj: PageObject | None) -> None:
        if obj is self._hover_obj:
            return
        if self._hover_item is not None:
            self.scene().removeItem(self._hover_item)
            self._hover_item = None
        self._hover_obj = obj
        if obj is not None and obj.page < len(self._items):
            self._hover_item = _overlay(_qrect(obj.display_bbox), self._items[obj.page],
                                        hover=True)

    # ----------------------------------------------------------------- moving

    @property
    def is_moving(self) -> bool:
        return self._move is not None

    @property
    def move_offset(self) -> tuple[float, float]:
        return (self._move.dx, self._move.dy) if self._move is not None else (0.0, 0.0)

    def _begin_move(self) -> bool:
        """Start showing a move of the selection (all on one page). False if not possible."""
        if self._move is not None:
            return True
        targets = list(self._selection)
        if not targets or self._session is None or len({o.page for o in targets}) != 1:
            return False
        self._set_hover(None)
        try:
            shown = placement.preview(self._session, targets, self._target_scale())
        except ObjectError as exc:
            self.moveFailed.emit(str(exc))
            return False
        self._move = MovePreview(self, targets[0].page, targets, shown)
        self._show_handles(False)
        self.movePendingChanged.emit(True)
        return True

    def nudge(self, dx: float, dy: float) -> None:
        """Move the selection by (dx, dy) points; applied after a short pause."""
        if not self._begin_move():
            return
        self._move.set_offset(self._move.dx + dx, self._move.dy + dy)
        self._nudge_timer.start()

    def commit_pending_move(self) -> bool:
        """Apply the move being shown (if any). True if one was applied."""
        self._nudge_timer.stop()
        move, self._move = self._move, None
        if move is None:
            return False
        move.remove(self.scene())
        self.movePendingChanged.emit(False)
        if abs(move.dx) < 1e-6 and abs(move.dy) < 1e-6:
            return False
        self.moveRequested.emit(move.targets, move.dx, move.dy)
        return True

    def cancel_move(self) -> None:
        self._nudge_timer.stop()
        move, self._move = self._move, None
        if move is not None:
            move.remove(self.scene())
            self._show_handles(True)
            self.movePendingChanged.emit(False)

    def _local_point(self, index: int, pos: QPoint) -> QPointF:
        return self._items[index].mapFromScene(self.mapToScene(pos))

    # ------------------------------------------------------------ text editing

    @property
    def text_overlay(self) -> TextOverlay | ParagraphOverlay | None:
        return self._text_overlay

    def start_text_edit(self, obj: PageObject, line: Line,
                        cursor: int | None = None) -> TextOverlay:
        self.finish_text_edit()
        self._set_hover(None)
        page = self._session.doc[obj.page]
        overlay = TextOverlay(line, page, self._items[obj.page], cursor,
                              self._families(obj.page))
        overlay.show_info = self.show_edit_info
        overlay.editor.format_actions = self.format_actions
        self._text_overlay = overlay
        for item in self._selection_items:
            item.setVisible(False)  # the editor shows what is being edited
        self.ensureVisible(overlay.mapRectToScene(overlay.childrenBoundingRect()), 40, 40)
        overlay.focus()
        return overlay

    def start_paragraph_edit(self, obj: PageObject, para: Paragraph,
                             cursor: int | None = None) -> ParagraphOverlay:
        self.finish_text_edit()
        self._set_hover(None)
        page = self._session.doc[obj.page]
        overlay = ParagraphOverlay(para, page, self._items[obj.page], cursor,
                                   self._families(obj.page))
        overlay.show_info = self.show_edit_info
        overlay.editor.format_actions = self.format_actions
        self._text_overlay = overlay
        for item in self._selection_items:
            item.setVisible(False)
        self.ensureVisible(overlay.mapRectToScene(overlay.childrenBoundingRect()), 40, 40)
        overlay.focus()
        return overlay

    def start_new_text(self, index: int, at, width: float | None, fmt,
                       align: str = "left") -> NewTextOverlay:
        """An empty editor for new text on page ``index``, its top-left at ``at``
        (displayed points), wrapping at ``width`` points if given."""
        self.finish_text_edit()
        self._set_hover(None)
        overlay = NewTextOverlay(tuple(at), width, fmt, self._items[index],
                                 self._new_text_families(index), align)
        overlay.show_info = self.show_edit_info
        overlay.editor.format_actions = self.format_actions
        self._text_overlay = overlay
        self.ensureVisible(overlay.mapRectToScene(overlay.childrenBoundingRect()), 40, 40)
        overlay.focus()
        return overlay

    show_format_bar = True
    format_actions: list = []     # the window's Format actions, for keys in the editors

    def _families(self, index: int):
        """(fonts of the page, installed fonts) for the formatting bar; None: no bar."""
        if not self.show_format_bar:
            return None
        from palimpsest.core import fonts, formatting
        return (formatting.document_families(self._session, index),
                list(fonts.installed_families()))

    def _new_text_families(self, index: int):
        """(usable fonts of the page, standard fonts, installed fonts) for new text."""
        if not self.show_format_bar:
            return None
        from palimpsest.core import fonts, formatting
        return (formatting.new_text_families(self._session, index),
                formatting.NEW_TEXT_STANDARD, list(fonts.installed_families()))

    def finish_text_edit(self) -> None:
        """Remove the editor (the caller has taken its text)."""
        overlay = self._text_overlay
        self._text_overlay = None
        if overlay is not None:
            overlay._done = True
            if overlay.scene() is not None:
                self.scene().removeItem(overlay)
            overlay.deleteLater()
            for item in self._selection_items:
                item.setVisible(True)
            self.setFocus()

    def _over_editor(self, pos: QPoint) -> bool:
        if self._text_overlay is None:
            return False
        item = self.itemAt(pos)
        while item is not None:
            if item is self._text_overlay:
                return True
            item = item.parentItem()
        return False

    def visible_centre(self, index: int) -> tuple[float, float] | None:
        """The middle of what the view shows of page ``index`` (displayed points);
        None if none of it is shown."""
        item = self._items[index]
        page = item.boundingRect()
        shown = item.mapRectFromScene(self.mapToScene(self.viewport().rect()).boundingRect())
        part = shown & page
        if part.isEmpty():
            return None
        centre = part.center()
        return centre.x(), centre.y()

    def unrotated_point(self, index: int, local: QPointF) -> pymupdf.Point:
        page = self._session.doc[index]
        return pymupdf.Point(local.x(), local.y()) * page.derotation_matrix

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._text_overlay is not None:
            if self._over_editor(event.position().toPoint()):
                super().mousePressEvent(event)
            else:
                self._text_overlay._commit()  # a click elsewhere finishes the edit
                event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton or self._session is None:
            super().mousePressEvent(event)
            return
        self.setFocus()
        pos = event.position().toPoint()
        if self._tool:
            hit = self.page_at(pos)
            if hit is not None:
                self.commit_pending_move()
                self.clear_selection()
                self._drawing = {"index": hit[0], "start": QPointF(hit[1]),
                                 "pos": QPoint(pos), "item": None, "shape": None}
            event.accept()
            return
        where = self.handle_at(pos) if self._move is None else None
        if where is not None:
            self._begin_resize(where, pos)
            event.accept()
            return
        additive = bool(event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                             | Qt.KeyboardModifier.ShiftModifier))
        found = self.candidates_at(pos)
        if found is not None and found[1] and not additive:
            self.commit_pending_move()
            found = self.candidates_at(pos)
        if found is not None and found[1] and not additive:
            # Maybe the start of a drag that moves the selection. Pressing on an
            # object that isn't selected selects it; on a selected one, the click
            # (which may pick another of the overlapping objects) waits for release.
            index, candidates = found
            on_selected = any(o in self._selection for o in candidates)
            if not on_selected:
                self.click_select(pos)
            self._drag = {"index": index, "pos": QPoint(pos),
                          "start": self._local_point(index, pos),
                          "click_on_release": on_selected, "moving": False}
        elif found is not None and found[1]:
            self.click_select(pos, additive=additive)
        elif found is not None:
            # Empty page space: maybe the start of a rubber-band drag. If a signature
            # stamp, form field or annotation is drawn there, say why it can't be selected.
            index, local = self.page_at(pos)
            self._press = (found[0], local, pos, additive)
            if not additive:
                self.clear_selection()
            self._last_click = None
            kind = objects.overlay_at(self._session.doc[index],
                                      self.unrotated_point(index, local))
            if kind:   # (after clearing the selection, which clears the status bar)
                self.overlayClicked.emit(kind, event.globalPosition().toPoint())
        elif not additive:
            self.clear_selection()
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if self._text_overlay is not None:
            super().mouseMoveEvent(event)
            return
        if self._resize is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._resize_to(pos, event.modifiers())
            event.accept()
            return
        if self._drawing is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._draw_to(pos, event.modifiers())
            event.accept()
            return
        if self._tool:
            super().mouseMoveEvent(event)
            return
        if self._drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            drag = self._drag
            if not drag["moving"]:
                if (pos - drag["pos"]).manhattanLength() < DRAG_THRESHOLD:
                    event.accept()
                    return
                drag["moving"] = self._begin_move()
                if not drag["moving"]:
                    self._drag = None
                    event.accept()
                    return
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            now = self._local_point(drag["index"], pos)
            dx, dy = now.x() - drag["start"].x(), now.y() - drag["start"].y()
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                if abs(dx) >= abs(dy):
                    dy = 0.0        # keep the move horizontal...
                else:
                    dx = 0.0        # ...or vertical
            self._move.set_offset(dx, dy)
            event.accept()
            return
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            index, start, press_pos, _additive = self._press
            if self._rubber is None and (pos - press_pos).manhattanLength() < DRAG_THRESHOLD:
                return
            item = self._items[index]
            end = item.mapFromScene(self.mapToScene(pos))
            rect = QRectF(start, end).normalized().intersected(item.boundingRect())
            if self._rubber is None:
                self._rubber = _overlay(rect, item, hover=True)
            else:
                self._rubber.setRect(rect)
            event.accept()
            return
        if not event.buttons() and self._session is not None and self._move is None:
            where = self.handle_at(pos)
            if where is not None:
                self._set_hover(None)
                self.viewport().setCursor(self._handle_cursor(where))
                super().mouseMoveEvent(event)
                return
            found = self.candidates_at(pos)
            self._set_hover(found[1][0] if found and found[1] else None)
            over_selected = bool(found and any(o in self._selection for o in found[1]))
            if over_selected:
                self.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.viewport().unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._text_overlay is not None:
            super().mouseReleaseEvent(event)
            return
        if event.button() == Qt.MouseButton.LeftButton and self._resize is not None:
            if self._resize["preview"] is not None:    # where it was released, as held
                self._resize_to(event.position().toPoint(), event.modifiers())
            self._finish_resize(apply=True)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._drawing is not None:
            if self._drawing["item"] is not None:     # where it was released, as held
                self._draw_to(event.position().toPoint(), event.modifiers())
            self._finish_drawing(apply=True, modifiers=event.modifiers())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            drag, self._drag = self._drag, None
            if drag["moving"]:
                self.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
                self.commit_pending_move()
            elif drag["click_on_release"]:
                self.click_select(event.position().toPoint())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._press is not None:
            index, _start, _pos, additive = self._press
            self._press = None
            if self._rubber is not None:
                r = self._rubber.rect()
                self.scene().removeItem(self._rubber)
                self._rubber = None
                inside = objects.objects_in_rect(
                    self.objects_on_page(index), (r.left(), r.top(), r.right(), r.bottom()))
                if additive:
                    inside = self._selection + [o for o in inside if o not in self._selection]
                self.set_selection(inside)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._text_overlay is not None:
            if self._over_editor(event.position().toPoint()):
                super().mouseDoubleClickEvent(event)  # select a word in the editor
            event.accept()
            return
        if self._tool:
            event.accept()       # (the first click already drew the shape)
            return
        pos = event.position().toPoint()
        found = self.candidates_at(pos)
        if (event.button() == Qt.MouseButton.LeftButton and found and found[1]
                and found[1][0].kind is Kind.TEXT):
            obj = found[1][0]
            self.set_selection([obj])
            hit = self.page_at(pos)
            point = self.unrotated_point(hit[0], hit[1])
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.paragraphEditRequested.emit(obj, point)
            else:
                self.textEditRequested.emit(obj, point)
            event.accept()
            return
        self.mousePressEvent(event)

    def leaveEvent(self, event) -> None:
        self._set_hover(None)
        super().leaveEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if self._text_overlay is not None:
            super().contextMenuEvent(event)  # the editor's own menu
            return
        if self._session is None or not self._context_actions:
            return
        self.commit_pending_move()
        hit = self.page_at(event.pos())
        self.context_point = (hit[0], QPointF(hit[1])) if hit else None
        found = self.candidates_at(event.pos())
        if found and found[1] and not any(o in self._selection for o in found[1]):
            self.set_selection([found[1][0]])
        if self.before_context_menu is not None:
            self.before_context_menu()
        menu = QMenu(self)
        for action in self._context_actions:
            if action is None:
                menu.addSeparator()
            elif isinstance(action, QMenu):
                menu.addMenu(action)
            else:
                menu.addAction(action)
        menu.exec(event.globalPos())
        self.context_point = None

    # -------------------------------------------------------------- rendering

    def _target_scale(self) -> float:
        return self._zoom * BASE_SCALE * self.devicePixelRatioF()

    def _wanted_pages(self) -> list[int]:
        """Pages in the viewport (top to bottom), then the prefetch pages."""
        if not self._items:
            return []
        visible = self._visible_scene_rect()
        first = self._page_at_y(visible.top())
        last = self._page_at_y(visible.bottom())
        wanted = list(range(first, last + 1))
        for extra in range(1, PREFETCH_PAGES + 1):
            wanted += [i for i in (last + extra, first - extra) if 0 <= i < len(self._items)]
        return wanted

    def _schedule_render(self) -> None:
        if self._items and not self._render_timer.isActive():
            self._render_timer.start()

    def _render_next(self) -> None:
        """Render one out-of-date page, then yield to the event loop."""
        if self._session is None:
            return
        scale = self._target_scale()
        for index in self._wanted_pages():
            cached = self._cache.get(index)
            if cached is not None and abs(cached[0] - scale) < 1e-6:
                self._cache.move_to_end(index)
                continue
            pixmap = render_pixmap(self._session, index, scale)
            self.render_count += 1
            self._store(index, scale, pixmap)
            item = self._items[index]
            item.pixmap = pixmap
            item.update()
            self._render_timer.start()  # more may be pending
            return

    def _store(self, index: int, scale: float, pixmap: QPixmap) -> None:
        old = self._cache.pop(index, None)
        if old is not None:
            self._cache_bytes -= _pixmap_bytes(old[1])
        self._cache[index] = (scale, pixmap)
        self._cache_bytes += _pixmap_bytes(pixmap)
        self._trim_cache()

    def set_cache_budget(self, budget_bytes: int) -> None:
        """Memory for rendered pages; pages beyond it are dropped (oldest first)."""
        self.cache_budget = max(1, int(budget_bytes))
        self._trim_cache()

    def set_background(self, color: str | QColor) -> None:
        self.setBackgroundBrush(QColor(color))

    def _trim_cache(self) -> None:
        while self._cache_bytes > self.cache_budget and len(self._cache) > 1:
            evicted, (_s, evicted_pixmap) = self._cache.popitem(last=False)
            self._cache_bytes -= _pixmap_bytes(evicted_pixmap)
            self._items[evicted].pixmap = None
            self._items[evicted].update()

    @property
    def cached_pages(self) -> list[int]:
        return list(self._cache)


def _pixmap_bytes(pixmap: QPixmap) -> int:
    return pixmap.width() * pixmap.height() * max(pixmap.depth(), 8) // 8


def resized_box(box: QRectF, where: tuple[float, float], point: QPointF, *,
                free: bool = False, centred: bool = False,
                minimum: float = placement.MIN_SIZE) -> QRectF:
    """``box`` resized by dragging its handle ``where`` ((x, y) fractions: 0, 0.5, 1) to
    ``point``. A corner keeps the proportions unless ``free``; ``centred`` resizes about
    the centre. The box never flips and stays at least ``minimum`` points wide/high."""
    fx, fy = where
    left, top, right, bottom = box.left(), box.top(), box.right(), box.bottom()
    cx, cy = box.center().x(), box.center().y()
    w, h = box.width(), box.height()
    # The new half-extents (centred) or extents (from the opposite side).
    if fx != 0.5:
        anchor_x = cx if centred else (right if fx == 0 else left)
        span = (anchor_x - point.x()) if fx == 0 else (point.x() - anchor_x)
        new_w = max(minimum, span * (2 if centred else 1))
    else:
        new_w = w
    if fy != 0.5:
        anchor_y = cy if centred else (bottom if fy == 0 else top)
        span = (anchor_y - point.y()) if fy == 0 else (point.y() - anchor_y)
        new_h = max(minimum, span * (2 if centred else 1))
    else:
        new_h = h
    if fx != 0.5 and fy != 0.5 and not free and w > 0 and h > 0:
        k = max(new_w / w, new_h / h)
        k = max(k, minimum / w, minimum / h)
        new_w, new_h = w * k, h * k
    if centred:
        x0, x1 = cx - new_w / 2, cx + new_w / 2
        y0, y1 = cy - new_h / 2, cy + new_h / 2
    else:
        if fx == 0:
            x0, x1 = right - new_w, right
        elif fx == 1:
            x0, x1 = left, left + new_w
        else:
            x0, x1 = left, right
        if fy == 0:
            y0, y1 = bottom - new_h, bottom
        elif fy == 1:
            y0, y1 = top, top + new_h
        else:
            y0, y1 = top, bottom
    return QRectF(QPointF(x0, y0), QPointF(x1, y1))
