"""Conversion of core render results into Qt images."""

from __future__ import annotations

from PySide6.QtGui import QImage, QPixmap

from palimpsest.core.session import DocumentSession


def render_pixmap(session: DocumentSession, index: int, scale: float) -> QPixmap:
    """Render page ``index`` at ``scale`` pixels per point as a QPixmap."""
    page = session.render_page(index, scale)
    image = QImage(page.samples, page.width, page.height, page.stride,
                   QImage.Format.Format_RGB888)
    # QImage doesn't own the buffer; QPixmap.fromImage copies it.
    return QPixmap.fromImage(image)
