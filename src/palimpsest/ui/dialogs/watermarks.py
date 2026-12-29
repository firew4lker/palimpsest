"""Review dialog for detected watermarks: tick what to remove, with before/after previews."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QSplitter, QVBoxLayout, QWidget,
)

from palimpsest.core import watermarks
from palimpsest.core.session import DocumentSession, RenderedPage
from palimpsest.core.watermarks import Candidate

PREVIEW_SIZE = QSize(300, 400)
HIGHLIGHT = QColor(255, 80, 0)


def _to_pixmap(page: RenderedPage) -> QPixmap:
    image = QImage(page.samples, page.width, page.height, page.stride,
                   QImage.Format.Format_RGB888)
    return QPixmap.fromImage(image)


class WatermarkDialog(QDialog):
    def __init__(self, session: DocumentSession, candidates: list[Candidate],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Remove Watermarks")
        self.resize(980, 620)
        self._session = session
        self._candidates = candidates
        self._previews: dict[int, tuple[QPixmap, QPixmap]] = {}

        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setSpacing(2)
        for cand in candidates:
            item = QListWidgetItem(f"{cand.title}\n{cand.detail(session.page_count)}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if cand.confident
                               else Qt.CheckState.Unchecked)
            item.setToolTip("Looks like a watermark" if cand.confident else
                            "Might be an ordinary header, footer or logo — check the preview")
            self.list.addItem(item)

        self.before = QLabel()
        self.after = QLabel()
        for label in (self.before, self.after):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(PREVIEW_SIZE)
        previews = QWidget()
        grid = QHBoxLayout(previews)
        for title, label in (("Before", self.before), ("After", self.after)):
            column = QVBoxLayout()
            heading = QLabel(f"<b>{title}</b>")
            heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
            column.addWidget(heading)
            column.addWidget(label, 1)
            grid.addLayout(column)
        self.preview_caption = QLabel()
        self.preview_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(previews, 1)
        right_layout.addWidget(self.preview_caption)

        splitter = QSplitter()
        splitter.addWidget(self.list)
        splitter.addWidget(right)
        splitter.setSizes([340, 640])

        note = QLabel("Ticked items look like watermarks. Unticked items might be ordinary "
                      "headers, footers or logos. Removal can be undone with Ctrl+Z.")
        note.setWordWrap(True)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.remove_button = self.buttons.addButton("Remove",
                                                    QDialogButtonBox.ButtonRole.AcceptRole)
        select_all = QPushButton("Select All")
        select_none = QPushButton("Select None")
        self.buttons.addButton(select_all, QDialogButtonBox.ButtonRole.ActionRole)
        self.buttons.addButton(select_none, QDialogButtonBox.ButtonRole.ActionRole)
        select_all.clicked.connect(lambda: self._check_all(True))
        select_none.clicked.connect(lambda: self._check_all(False))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addWidget(note)
        layout.addWidget(self.buttons)

        self.list.currentRowChanged.connect(self._show_preview)
        self.list.itemChanged.connect(lambda _item: self._update_button())
        if candidates:
            self.list.setCurrentRow(0)
        self._update_button()

    # ----------------------------------------------------------------- state

    def chosen(self) -> list[Candidate]:
        return [cand for row, cand in enumerate(self._candidates)
                if self.list.item(row).checkState() == Qt.CheckState.Checked]

    def _check_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.list.count()):
            self.list.item(row).setCheckState(state)

    def _update_button(self) -> None:
        count = len(self.chosen())
        self.remove_button.setText(f"Remove {count}" if count else "Remove")
        self.remove_button.setEnabled(count > 0)

    # --------------------------------------------------------------- preview

    def _show_preview(self, row: int) -> None:
        if not 0 <= row < len(self._candidates):
            return
        cand = self._candidates[row]
        if row not in self._previews:
            w, h = self._session.page_size(cand.pages[0])
            scale = min(PREVIEW_SIZE.width() / w, PREVIEW_SIZE.height() / h)
            scale *= self.devicePixelRatioF()
            before, after = watermarks.preview(self._session, cand, scale)
            before_pm, after_pm = _to_pixmap(before), _to_pixmap(after)
            if cand.preview_box is not None:
                self._highlight(before_pm, cand.preview_box, scale)
            for pm in (before_pm, after_pm):
                pm.setDevicePixelRatio(self.devicePixelRatioF())
            self._previews[row] = (before_pm, after_pm)
        before_pm, after_pm = self._previews[row]
        self.before.setPixmap(before_pm)
        self.after.setPixmap(after_pm)
        self.preview_caption.setText(f"Page {cand.pages[0] + 1}")

    @staticmethod
    def _highlight(pixmap: QPixmap, box, scale: float) -> None:
        painter = QPainter(pixmap)
        pen = QPen(HIGHLIGHT, max(2.0, scale))
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        x0, y0, x1, y1 = (v * scale for v in box)
        painter.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0).adjusted(-3, -3, 3, 3))
        painter.end()
