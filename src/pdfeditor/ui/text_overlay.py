"""Inline editor placed exactly over a line of PDF text.

A borderless QLineEdit inside a QGraphicsProxyWidget, a child of the page item, so
it scrolls and zooms with the page. It is rotated to the line's direction and uses
the closest Qt font at the line's size, colour, spacing and horizontal scale. Its
background is slightly see-through, so the original text shows faintly beneath.

Enter or clicking elsewhere commits; Escape cancels. A small label above the editor
tells which font the edit will use and whether the line got longer.
"""

from __future__ import annotations

import math

import pymupdf
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QKeyEvent
from PySide6.QtWidgets import (
    QGraphicsItem, QGraphicsObject, QGraphicsProxyWidget, QLabel, QLineEdit,
)

from pdfeditor.core import fonts
from pdfeditor.core.text_edit import Line, Plan

EDITOR_BACKGROUND = QColor(255, 255, 255, 215)
FRAME = QColor(30, 120, 255)
INFO_SIZE = 8.0           # points


class _LineEdit(QLineEdit):
    cancelled = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        super().keyPressEvent(event)


def qt_font(line: Line, style_index: int, logical_dpi: float) -> QFont:
    st = line.styles[style_index]
    look = fonts.style_of(st.font_name, st.flags)
    font = QFont(fonts.family_of(st.font_name))
    if look.mono:
        font.setStyleHint(QFont.StyleHint.Monospace)
    elif look.serif and "sans" not in st.font_name.lower():
        font.setStyleHint(QFont.StyleHint.Serif)
    else:
        font.setStyleHint(QFont.StyleHint.SansSerif)
    font.setBold(look.bold)
    font.setItalic(look.italic)
    # The widget is drawn 1 px = 1 point; Qt turns points into pixels with the DPI.
    font.setPointSizeF(max(1.0, st.size) * 72 / logical_dpi)
    if abs(st.hscale - 1) > 0.01:
        font.setStretch(max(1, min(4000, round(st.hscale * 100))))
    if st.spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, st.spacing)
    if st.word_spacing:
        font.setWordSpacing(st.word_spacing)
    font.setKerning(False)
    return font


class TextOverlay(QGraphicsObject):
    """The editor and its info label, placed along the line (a child of the page item)."""

    committed = Signal(str)
    cancelled = Signal()
    textChanged = Signal(str)

    def __init__(self, line: Line, page: pymupdf.Page, parent: QGraphicsItem,
                 cursor: int | None = None) -> None:
        super().__init__(parent)
        self.line = line
        self._done = False
        self.setZValue(20)

        # Place our coordinate system on the baseline, x along the text.
        to_display = page.rotation_matrix
        origin = line.origin * to_display
        tip = (line.origin + line.direction) * to_display
        self.setPos(origin.x, origin.y)
        self.setRotation(math.degrees(math.atan2(tip.y - origin.y, tip.x - origin.x)))

        style = line.styles[line.glyphs[0].style]
        self._size = style.size
        self.editor = _LineEdit()
        self.editor.setFrame(False)
        self.editor.setTextMargins(0, 0, 0, 0)
        self.editor.setContentsMargins(0, 0, 0, 0)
        dpi = self.editor.logicalDpiY() or 96
        self.editor.setFont(qt_font(line, line.glyphs[0].style, dpi))
        color = QColor((style.color >> 16) & 255, (style.color >> 8) & 255, style.color & 255)
        self.editor.setStyleSheet(
            "QLineEdit { border: none; padding: 0px; margin: 0px;"
            f" background: rgba({EDITOR_BACKGROUND.red()}, {EDITOR_BACKGROUND.green()},"
            f" {EDITOR_BACKGROUND.blue()}, {EDITOR_BACKGROUND.alpha()});"
            f" color: {color.name()}; selection-background-color: #9cc3ff; }}")
        self.editor.setText(line.text)
        self.editor.setCursorPosition(len(line.text) if cursor is None else cursor)

        self.proxy = QGraphicsProxyWidget(self)
        self.proxy.setWidget(self.editor)
        metrics = QFontMetricsF(self.editor.font())
        self._height = max(metrics.height(), (line.ascent + line.descent) * style.size)
        # Put the editor's baseline on the PDF baseline.
        widget_ascent = (self._height - metrics.height()) / 2 + metrics.ascent()
        self.proxy.setPos(0, -widget_ascent)
        self._old_width = line.end()
        self._fit_width()

        self.info = QLabel()
        self.info.setStyleSheet("QLabel { background: #fffbe6; color: #333;"
                                " border: 1px solid #d0b44c; padding: 0px 2px; }")
        info_font = QFont(self.info.font())
        info_font.setPointSizeF(INFO_SIZE * 72 / dpi)
        self.info.setFont(info_font)
        self.info_proxy = QGraphicsProxyWidget(self)
        self.info_proxy.setWidget(self.info)
        self._place_info()

        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.editingFinished.connect(self._commit)
        self.editor.cancelled.connect(self._cancel)

    # ------------------------------------------------------------- geometry

    def boundingRect(self) -> QRectF:
        return QRectF()

    def paint(self, painter, option, widget=None) -> None:  # the proxies draw everything
        pass

    def _fit_width(self) -> None:
        metrics = QFontMetricsF(self.editor.font())
        width = max(self._old_width, metrics.horizontalAdvance(self.editor.text())) + \
            self._size * 0.6
        self.editor.setFixedSize(math.ceil(width), math.ceil(self._height))

    def _place_info(self) -> None:
        self.info.adjustSize()
        top = self.proxy.pos().y()
        self.info_proxy.setPos(0, top - self.info.height() - 1)

    # ---------------------------------------------------------------- state

    @property
    def text(self) -> str:
        return self.editor.text()

    def focus(self) -> None:
        self.proxy.setFocus(Qt.FocusReason.OtherFocusReason)
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    show_info = True  # False: only problems are shown above the editor

    def show_plan(self, plan: Plan | None, problem: str = "") -> None:
        if problem:
            message = "⚠ " + problem
        elif plan is None or not self.show_info:
            message = ""
        else:
            parts = []
            if plan.substitutes:
                parts.append("⚠ Font substituted: " + ", ".join(plan.substitutes))
            else:
                parts.append("Original font")
            if plan.overflow > 0.5:
                parts.append(f"{plan.overflow:.0f} pt longer than before")
            elif plan.fit_factor < 0.999:
                parts.append(f"fitted to {plan.fit_factor:.0%}")
            message = " · ".join(parts)
        self.info.setText(message)
        self.info.setVisible(bool(message))
        self._place_info()

    def _on_text_changed(self, text: str) -> None:
        self._fit_width()
        self.textChanged.emit(text)

    def _commit(self) -> None:
        if self._done:
            return
        self._done = True
        self.committed.emit(self.editor.text())

    def _cancel(self) -> None:
        if self._done:
            return
        self._done = True
        self.cancelled.emit()

    @property
    def finished(self) -> bool:
        return self._done

