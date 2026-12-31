"""The formatting bar shown above the text editors: font, size, bold, italic, underline,
strikethrough and colour of the selected text (or of the text typed next), and for new
text the alignment.

It lives in the page scene (a child of the editor overlay) but ignores the view's zoom
and rotation, so it keeps its size on screen. Its buttons never take the keyboard
focus, so the editor keeps its selection while they are used.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout, QToolButton, QWidget,
)

from palimpsest.core.formatting import Format

TOGGLES = (("bold", "B", "Bold (Ctrl+B)"), ("italic", "I", "Italic (Ctrl+I)"),
           ("underline", "U", "Underline (Ctrl+U)"), ("strike", "S", "Strikethrough"))


class FormatBar(QFrame):
    toggled = Signal(str, bool)          # "bold", "italic", "underline", "strike"
    familyChosen = Signal(str)
    sizeChosen = Signal(float)
    colorRequested = Signal()
    alignChosen = Signal(str)            # "left", "center", "right", "justify"

    def __init__(self, *groups: list[str], alignment: bool = False,
                 parent: QWidget | None = None) -> None:
        """``groups``: font families, in groups shown in this order with a separator
        between them (a family is listed once, in its first group). ``alignment``: show
        the alignment buttons (new text)."""
        super().__init__(parent)
        self.setObjectName("formatBar")
        self.setStyleSheet("#formatBar { background: #f7f7f7; border: 1px solid #b9b9b9;"
                           " border-radius: 3px; }")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 2, 3, 2)
        layout.setSpacing(2)

        self.family = QComboBox()
        self.family.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.family.setMaxVisibleItems(20)
        self.family.setMinimumContentsLength(14)
        self.family.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.family.setToolTip("Font (fonts of this page first, then standard fonts, then "
                               "installed fonts)" if len(groups) > 2 else
                               "Font (fonts of this page first, then installed fonts)")
        self._fill_families(groups)
        self.family.activated.connect(self._on_family)
        layout.addWidget(self.family)

        self.size = QDoubleSpinBox()
        self.size.setRange(1.0, 999.0)
        self.size.setDecimals(1)
        self.size.setSingleStep(0.5)
        self.size.setSuffix(" pt")
        self.size.setKeyboardTracking(False)
        self.size.setToolTip("Font size")
        self.size.valueChanged.connect(lambda v: self.sizeChosen.emit(float(v)))
        layout.addWidget(self.size)

        self.buttons: dict[str, QToolButton] = {}
        for kind, label, tip in TOGGLES:
            button = QToolButton()
            button.setText(label)
            font = QFont(button.font())
            font.setBold(kind == "bold")
            font.setItalic(kind == "italic")
            font.setUnderline(kind == "underline")
            font.setStrikeOut(kind == "strike")
            button.setFont(font)
            button.setCheckable(True)
            button.setAutoRaise(True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip(tip)
            button.clicked.connect(lambda checked, kind=kind: self.toggled.emit(kind, checked))
            self.buttons[kind] = button
            layout.addWidget(button)

        self.color = QToolButton()
        self.color.setAutoRaise(True)
        self.color.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.color.setToolTip("Text colour…")
        self.color.clicked.connect(self.colorRequested)
        layout.addWidget(self.color)

        self.align_buttons: dict[str, QToolButton] = {}
        if alignment:
            separator = QFrame()
            separator.setFrameShape(QFrame.Shape.VLine)
            separator.setFrameShadow(QFrame.Shadow.Sunken)
            layout.addWidget(separator)
            for value, tip in ALIGNMENTS:
                button = QToolButton()
                button.setIcon(_align_icon(value))
                button.setCheckable(True)
                button.setAutoExclusive(True)
                button.setAutoRaise(True)
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.setToolTip(tip)
                button.clicked.connect(lambda _c=False, v=value: self.alignChosen.emit(v))
                self.align_buttons[value] = button
                layout.addWidget(button)
        self.adjustSize()

    def _fill_families(self, groups) -> None:
        seen: set[str] = set()
        for group in groups:
            names = [n for n in group if n not in seen]
            if not names:
                continue
            if self.family.count():
                self.family.insertSeparator(self.family.count())
            for name in names:
                self.family.addItem(name)
                seen.add(name)

    def show_alignment(self, value: str) -> None:
        button = self.align_buttons.get(value)
        if button is not None:
            button.setChecked(True)

    def _on_family(self, index: int) -> None:
        name = self.family.itemText(index)
        if name:
            self.familyChosen.emit(name)

    def show_format(self, fmt: Format | None) -> None:
        """Show the format at the editor's cursor (without emitting anything)."""
        widgets = [self.family, self.size, *self.buttons.values()]
        for w in widgets:
            w.blockSignals(True)
        try:
            if fmt is None:
                return
            index = self.family.findText(fmt.family)
            if index < 0:
                self.family.addItem(fmt.family)
                index = self.family.count() - 1
            self.family.setCurrentIndex(index)
            self.size.setValue(fmt.size)
            for kind, button in self.buttons.items():
                button.setChecked(bool(getattr(fmt, kind)))
            self.color.setIcon(_swatch(fmt.color))
        finally:
            for w in widgets:
                w.blockSignals(False)


ALIGNMENTS = (("left", "Align left"), ("center", "Centre"), ("right", "Align right"),
              ("justify", "Justify"))


def _align_icon(value: str, size: int = 16) -> QIcon:
    """Four lines set as ``value`` aligns them."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setPen(QPen(QColor("#303030"), 1.5))
    full, short = size - 4, round((size - 4) * 0.6)
    for k in range(4):
        y = 3.5 + k * (size - 6) / 3
        width = full if value == "justify" or k % 2 == 0 else short
        x = {"left": 2, "center": (size - width) / 2, "right": size - 2 - width,
             "justify": 2}[value]
        painter.drawLine(QPointF(x, y), QPointF(x + width, y))
    painter.end()
    return QIcon(pixmap)


def _swatch(rgb: int) -> QIcon:
    pixmap = QPixmap(16, 16)
    pixmap.fill(QColor((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255))
    return QIcon(pixmap)
