"""Thumbnail sidebar.

Thumbnails are rendered lazily: the view only asks the model for the
decoration of rows it actually paints, so the model queues those rows and
renders them one per event-loop turn.

The sidebar supports multi-selection and drag & drop: dragging thumbnails
reorders pages, dropping PDF files inserts their pages at the drop position.
The model never changes the document itself; it emits requests that the main
window carries out as undoable edits.
"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel, QByteArray, QItemSelection, QItemSelectionModel, QMimeData,
    QModelIndex, QPoint, QRect, QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QListView, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
)

from palimpsest.core.session import DocumentSession
from palimpsest.ui.imaging import render_pixmap

THUMB_SIZE = QSize(120, 160)   # logical pixels; a page is fitted inside this box
CELL_PADDING = 8
LABEL_HEIGHT = 20
PAGES_MIME = "application/x-palimpsest-pages"
CELL_SIZE = QSize(THUMB_SIZE.width() + 2 * CELL_PADDING,
                  THUMB_SIZE.height() + 2 * CELL_PADDING + LABEL_HEIGHT)


class ThumbnailModel(QAbstractListModel):
    movePagesRequested = Signal(list, int)   # rows, insertion point
    filesDropped = Signal(list, int)         # [Path], insertion point

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._session: DocumentSession | None = None
        self._thumbs: dict[int, QPixmap] = {}
        self._queue: list[int] = []
        self.device_pixel_ratio = 1.0
        self.render_count = 0

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._render_next)

    def set_session(self, session: DocumentSession | None) -> None:
        self.beginResetModel()
        self._session = session
        self._thumbs.clear()
        self._queue.clear()
        self.endResetModel()

    def reload(self) -> None:
        """The document changed: forget all thumbnails."""
        self.set_session(self._session)

    # ------------------------------------------------------------------ model

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or self._session is None:
            return 0
        return self._session.page_count

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self._session is None:
            return None
        row = index.row()
        if role == Qt.ItemDataRole.DisplayRole:
            return str(row + 1)
        if role == Qt.ItemDataRole.DecorationRole:
            thumb = self._thumbs.get(row)
            if thumb is None:
                self._request(row)
                return self._placeholder(row)
            return thumb
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"Page {row + 1}"
        return None

    # ------------------------------------------------------------ drag & drop

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            # Drops land *between* items (on the root), never onto one.
            return Qt.ItemFlag.ItemIsDropEnabled
        return (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled)

    def supportedDropActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction | Qt.DropAction.CopyAction

    def supportedDragActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:
        return [PAGES_MIME, "text/uri-list"]

    def mimeData(self, indexes) -> QMimeData:
        mime = QMimeData()
        rows = sorted({i.row() for i in indexes if i.isValid()})
        mime.setData(PAGES_MIME, QByteArray(json.dumps(rows).encode()))
        return mime

    def canDropMimeData(self, mime: QMimeData, action, row, column, parent) -> bool:
        return mime.hasFormat(PAGES_MIME) or bool(_dropped_pdfs(mime))

    def dropMimeData(self, mime: QMimeData, action, row: int, column: int,
                     parent: QModelIndex) -> bool:
        if self._session is None:
            return False
        target = row if row >= 0 else (parent.row() if parent.isValid() else self.rowCount())
        if mime.hasFormat(PAGES_MIME):
            rows = json.loads(bytes(mime.data(PAGES_MIME)).decode())
            if rows:
                self.movePagesRequested.emit(rows, target)
        elif paths := _dropped_pdfs(mime):
            self.filesDropped.emit(paths, target)
        # Always False: the document edit (followed by a model reload) does the
        # work, so the view must not remove the dragged rows itself.
        return False

    # -------------------------------------------------------------- rendering

    def _fit_scale(self, row: int) -> float:
        w, h = self._session.page_size(row)
        return min(THUMB_SIZE.width() / w, THUMB_SIZE.height() / h)

    def _placeholder(self, row: int) -> QPixmap:
        scale = self._fit_scale(row)
        w, h = self._session.page_size(row)
        pixmap = QPixmap(max(1, round(w * scale)), max(1, round(h * scale)))
        pixmap.fill(QColor("#f0f0f0"))
        return pixmap

    def _request(self, row: int) -> None:
        if row not in self._queue:
            self._queue.append(row)
        if not self._timer.isActive():
            self._timer.start()

    def _render_next(self) -> None:
        if self._session is None or not self._queue:
            return
        # Most recently requested first: those are what the user scrolled to.
        row = self._queue.pop()
        if row not in self._thumbs and row < self._session.page_count:
            dpr = self.device_pixel_ratio
            pixmap = render_pixmap(self._session, row, self._fit_scale(row) * dpr)
            pixmap.setDevicePixelRatio(dpr)
            self._thumbs[row] = pixmap
            self.render_count += 1
            idx = self.index(row)
            self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])
        if self._queue:
            self._timer.start()

    def forget_queue(self) -> None:
        """Drop pending renders (rows scrolled out of view get re-requested)."""
        self._queue.clear()

    @property
    def rendered_rows(self) -> list[int]:
        return sorted(self._thumbs)


def _dropped_pdfs(mime: QMimeData) -> list[Path]:
    if not mime.hasUrls():
        return []
    return [Path(url.toLocalFile()) for url in mime.urls()
            if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf")]


class ThumbnailDelegate(QStyledItemDelegate):
    """Draws a page thumbnail with a border, centred above its page number."""

    def sizeHint(self, option, index) -> QSize:
        return CELL_SIZE

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        painter.save()
        cell = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        palette = option.palette
        if selected:
            highlight = QColor(palette.highlight().color())
            highlight.setAlpha(70)
            painter.fillRect(cell.adjusted(2, 2, -2, -2), highlight)

        pixmap: QPixmap | None = index.data(Qt.ItemDataRole.DecorationRole)
        if pixmap is not None:
            size = pixmap.deviceIndependentSize().toSize()
            box = QRect(0, 0, THUMB_SIZE.width(), THUMB_SIZE.height())
            box.moveCenter(QPoint(cell.center().x(),
                                  cell.y() + CELL_PADDING + THUMB_SIZE.height() // 2))
            target = QRect(0, 0, size.width(), size.height())
            target.moveCenter(box.center())
            painter.drawPixmap(target, pixmap)
            border = palette.highlight().color() if selected else QColor(0, 0, 0, 90)
            painter.setPen(QPen(border, 2 if selected else 1))
            painter.drawRect(target.adjusted(0, 0, -1, -1))

        label = QRect(cell.x(), cell.bottom() - LABEL_HEIGHT - CELL_PADDING // 2,
                      cell.width(), LABEL_HEIGHT)
        painter.setPen(palette.text().color())
        painter.drawText(label, Qt.AlignmentFlag.AlignCenter,
                         index.data(Qt.ItemDataRole.DisplayRole) or "")
        painter.restore()


class ThumbnailPanel(QListView):
    pageActivated = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._model = ThumbnailModel(self)
        self.setModel(self._model)
        self.setItemDelegate(ThumbnailDelegate(self))
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMinimumWidth(CELL_SIZE.width() + 24)
        self.verticalScrollBar().valueChanged.connect(self._model.forget_queue)
        self.selectionModel().currentChanged.connect(self._on_current_changed)
        self._syncing = False

    @property
    def thumbnail_model(self) -> ThumbnailModel:
        return self._model

    def set_session(self, session: DocumentSession | None) -> None:
        self._model.device_pixel_ratio = self.devicePixelRatioF()
        self._model.set_session(session)

    def reload(self) -> None:
        self._model.reload()

    def set_current_page(self, index: int) -> None:
        """Highlight ``index`` without emitting pageActivated.

        If the page is already part of a multi-selection, the selection is kept.
        """
        if not 0 <= index < self._model.rowCount():
            return
        model_index = self._model.index(index)
        selection = self.selectionModel()
        flags = (QItemSelectionModel.SelectionFlag.NoUpdate if selection.isSelected(model_index)
                 else QItemSelectionModel.SelectionFlag.ClearAndSelect)
        self._syncing = True
        try:
            selection.setCurrentIndex(model_index, flags)
            self.scrollTo(model_index)
        finally:
            self._syncing = False

    def selected_pages(self) -> list[int]:
        return sorted(i.row() for i in self.selectionModel().selectedIndexes())

    def select_pages(self, rows: list[int], current: int | None = None) -> None:
        """Select ``rows`` (and make ``current`` the current one) without signals."""
        count = self._model.rowCount()
        rows = [r for r in rows if 0 <= r < count]
        selection = QItemSelection()
        for row in rows:
            idx = self._model.index(row)
            selection.select(idx, idx)
        model = self.selectionModel()
        self._syncing = True
        try:
            model.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            if current is not None and 0 <= current < count:
                model.setCurrentIndex(self._model.index(current),
                                      QItemSelectionModel.SelectionFlag.NoUpdate)
                self.scrollTo(self._model.index(current))
        finally:
            self._syncing = False

    def _on_current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        if current.isValid() and not self._syncing:
            self.pageActivated.emit(current.row())
