"""The continuous-scroll page canvas.

Scene coordinates are PDF points (of the displayed, rotated page), so later
phases can place selection overlays directly in page space. Zoom is a view
transform; pages are re-rendered at the matching resolution so they stay sharp.
Only pages in or next to the viewport are rendered, and rendered pages are kept
in a size-limited LRU cache.
"""

from __future__ import annotations

import bisect
from collections import OrderedDict
from enum import Enum

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPen, QPixmap, QTransform, QWheelEvent
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView

from pdfeditor.core.session import DocumentSession
from pdfeditor.ui.imaging import render_pixmap

PAGE_GAP = 12.0                 # points between and around pages
BASE_SCALE = 96 / 72            # screen pixels per point at 100% zoom
MIN_ZOOM, MAX_ZOOM = 0.1, 4.0
CACHE_BUDGET_BYTES = 256 * 1024 * 1024
PREFETCH_PAGES = 1              # extra pages rendered above/below the viewport
BACKGROUND = QColor("#525659")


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


class PageView(QGraphicsView):
    currentPageChanged = Signal(int)
    zoomChanged = Signal(float)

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
        self.render_count = 0  # number of page renders done (for tests/diagnostics)

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(0)
        self._render_timer.timeout.connect(self._render_next)

        self.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.horizontalScrollBar().valueChanged.connect(self._on_scrolled)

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
        key = event.key()
        if key == Qt.Key.Key_Home:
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
        while self._cache_bytes > CACHE_BUDGET_BYTES and len(self._cache) > 1:
            evicted, (_s, evicted_pixmap) = self._cache.popitem(last=False)
            self._cache_bytes -= _pixmap_bytes(evicted_pixmap)
            self._items[evicted].pixmap = None
            self._items[evicted].update()

    @property
    def cached_pages(self) -> list[int]:
        return list(self._cache)


def _pixmap_bytes(pixmap: QPixmap) -> int:
    return pixmap.width() * pixmap.height() * max(pixmap.depth(), 8) // 8
