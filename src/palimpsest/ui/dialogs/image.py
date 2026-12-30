"""Dialogs for images and other objects: Image Size and Opacity."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

# Points per unit.
UNITS = {"pt": 1.0, "mm": 72 / 25.4, "in": 72.0}
PREVIEW_DELAY_MS = 120          # the opacity preview follows the slider this soon


class ImageSizeDialog(QDialog):
    """Width and height in pt, mm or inches, with the aspect ratio locked by default.
    ``size`` is the result in points."""

    def __init__(self, width: float, height: float, unit: str = "mm",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Image Size")
        self._ratio = width / height if height > 0 else 1.0
        self._unit = unit if unit in UNITS else "mm"
        self._updating = False

        self.width_box = self._spin()
        self.height_box = self._spin()
        self.unit_box = QComboBox()
        self.unit_box.addItems(list(UNITS))
        self.unit_box.setCurrentText(self._unit)
        self.lock = QCheckBox("Keep proportions")
        self.lock.setChecked(True)
        self._set_points(width, height)

        form = QFormLayout()
        form.addRow("Width:", self.width_box)
        form.addRow("Height:", self.height_box)
        form.addRow("Unit:", self.unit_box)
        form.addRow("", self.lock)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self.width_box.valueChanged.connect(lambda _v: self._follow(self.width_box))
        self.height_box.valueChanged.connect(lambda _v: self._follow(self.height_box))
        self.unit_box.currentTextChanged.connect(self._change_unit)

    @staticmethod
    def _spin() -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setDecimals(2)
        box.setRange(0.01, 100000.0)
        box.setKeyboardTracking(False)
        return box

    def _set_points(self, width: float, height: float) -> None:
        k = UNITS[self._unit]
        self._updating = True
        self.width_box.setValue(width / k)
        self.height_box.setValue(height / k)
        self._updating = False

    def _follow(self, changed: QDoubleSpinBox) -> None:
        """With the proportions locked, the other side follows."""
        if self._updating or not self.lock.isChecked():
            return
        self._updating = True
        if changed is self.width_box:
            self.height_box.setValue(self.width_box.value() / self._ratio)
        else:
            self.width_box.setValue(self.height_box.value() * self._ratio)
        self._updating = False

    def _change_unit(self, unit: str) -> None:
        width, height = self.size
        self._unit = unit
        self._set_points(width, height)

    @property
    def unit(self) -> str:
        return self._unit

    @property
    def size(self) -> tuple[float, float]:
        """(width, height) in points."""
        k = UNITS[self._unit]
        return self.width_box.value() * k, self.height_box.value() * k


class OpacityDialog(QDialog):
    """A 0–100% slider and spin box. ``preview(opacity)`` is called (shortly after the
    value settles) while it changes; ``opacity`` is the result, 0–1."""

    def __init__(self, opacity: float, preview: Callable[[float], None] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Opacity")
        self._preview = preview
        percent = round(opacity * 100)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(percent)
        self.slider.setMinimumWidth(240)
        self.spin = QSpinBox()
        self.spin.setRange(0, 100)
        self.spin.setSuffix(" %")
        self.spin.setValue(percent)
        row = QHBoxLayout()
        row.addWidget(self.slider)
        row.addWidget(self.spin)
        note = QLabel("100% is fully opaque, 0% invisible. Transparency the objects "
                      "already have is kept.")
        note.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(row)
        layout.addWidget(note)
        layout.addWidget(buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(PREVIEW_DELAY_MS)
        self._timer.timeout.connect(self._show_preview)
        self.slider.valueChanged.connect(self.spin.setValue)
        self.spin.valueChanged.connect(self.slider.setValue)
        self.spin.valueChanged.connect(lambda _v: self._timer.start())

    def _show_preview(self) -> None:
        if self._preview is not None:
            self._preview(self.opacity)

    @property
    def opacity(self) -> float:
        return self.spin.value() / 100
