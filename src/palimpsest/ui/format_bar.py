"""The formatting bar shown above the text editors: font, size, bold, italic, underline,
strikethrough and colour of the selected text (or of the text typed next).

It lives in the page scene (a child of the editor overlay) but ignores the view's zoom
and rotation, so it keeps its size on screen. Its buttons never take the keyboard
focus, so the editor keeps its selection while they are used.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPixmap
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

    def __init__(self, document_families: list[str], installed: list[str],
                 parent: QWidget | None = None) -> None:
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
        self.family.setToolTip("Font (fonts of this page first, then installed fonts)")
        self._fill_families(document_families, installed)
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
        self.adjustSize()

    def _fill_families(self, document: list[str], installed: list[str]) -> None:
        for name in document:
            self.family.addItem(name)
        if document and installed:
            self.family.insertSeparator(self.family.count())
        for name in installed:
            if name not in document:
                self.family.addItem(name)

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


def _swatch(rgb: int) -> QIcon:
    pixmap = QPixmap(16, 16)
    pixmap.fill(QColor((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255))
    return QIcon(pixmap)
