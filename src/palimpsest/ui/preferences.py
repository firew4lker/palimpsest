"""User preferences: stored in QSettings, edited in the Preferences dialog."""

from __future__ import annotations

from dataclasses import dataclass, fields

from PySide6.QtCore import QSettings, QSize, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QDoubleSpinBox, QLabel, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from palimpsest.core import session as core_session
from palimpsest.core import text_edit

DEFAULT_BACKGROUND = "#525659"
ZOOM_CHOICES = {"width": "Fit Width", "page": "Fit Page", "actual": "Actual Size (100%)"}
FIT_CHOICES = {text_edit.Fit.KEEP.value: "Keep length (may run over)",
               text_edit.Fit.SHRINK.value: "Shrink font to fit",
               text_edit.Fit.CONDENSE.value: "Condense to fit"}
MB = 1024 * 1024


@dataclass
class Preferences:
    """Every preference, with its default. Field ``a_b`` is stored as key ``a/b``."""

    # View
    view_zoom: str = "width"                 # a key of ZOOM_CHOICES, used on open
    view_thumbnails: bool = True             # thumbnail panel shown at start
    view_background: str = DEFAULT_BACKGROUND
    # Editing
    edit_fit: str = text_edit.Fit.KEEP.value
    edit_showInfo: bool = True               # font/length label above the text editor
    edit_nudge: float = 5.0                  # points moved per arrow key press
    edit_fineNudge: float = 0.5              # ... per Shift+arrow key press
    # Memory
    memory_undoSteps: int = core_session.MAX_UNDO_STEPS
    memory_undoMB: int = core_session.UNDO_BUDGET_BYTES // MB
    memory_cacheMB: int = 256                # rendered pages kept in memory
    # Saving
    save_backup: bool = False                # keep <file>.pdf.bak when overwriting
    save_compact: bool = True                # merge duplicates and compress streams

    LIMITS = {"memory_undoSteps": (1, 1000), "memory_undoMB": (16, 16384),
              "memory_cacheMB": (16, 4096), "edit_nudge": (0.1, 100.0),
              "edit_fineNudge": (0.01, 10.0)}

    @staticmethod
    def key(name: str) -> str:
        return name.replace("_", "/", 1)

    @classmethod
    def load(cls, settings: QSettings) -> Preferences:
        prefs = cls()
        for f in fields(cls):
            default = getattr(prefs, f.name)
            raw = settings.value(cls.key(f.name), default)
            setattr(prefs, f.name, _convert(raw, default))
        prefs._validate()
        return prefs

    def save(self, settings: QSettings) -> None:
        for f in fields(self):
            settings.setValue(self.key(f.name), getattr(self, f.name))
        settings.sync()

    def _validate(self) -> None:
        defaults = Preferences()
        if self.view_zoom not in ZOOM_CHOICES:
            self.view_zoom = defaults.view_zoom
        if self.edit_fit not in FIT_CHOICES:
            self.edit_fit = defaults.edit_fit
        if not QColor(self.view_background).isValid():
            self.view_background = defaults.view_background
        for name, (low, high) in self.LIMITS.items():
            setattr(self, name, min(high, max(low, getattr(self, name))))


def _convert(raw, default):
    """QSettings returns strings from INI files: convert to the default's type."""
    if isinstance(default, bool):
        if isinstance(raw, str):
            return raw.strip().lower() in ("true", "1", "yes", "on")
        return bool(raw)
    if isinstance(default, float):
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default
    if isinstance(default, int):
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default
    return str(raw) if raw is not None else default


class ColorButton(QPushButton):
    """A button showing a colour; click to pick another."""

    colorChanged = Signal(str)

    def __init__(self, color: str, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(80)
        self.clicked.connect(self._pick)
        self.set_color(color)

    @property
    def color(self) -> str:
        return self._color

    def set_color(self, color: str) -> None:
        self._color = QColor(color).name()
        self.setText(self._color)
        text = "#000000" if QColor(self._color).lightness() > 128 else "#ffffff"
        self.setStyleSheet(f"background: {self._color}; color: {text};")
        self.colorChanged.emit(self._color)

    def _pick(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._color), self, "Page Background")
        if chosen.isValid():
            self.set_color(chosen.name())


class PreferencesDialog(QDialog):
    """Edits a copy of the preferences; read :attr:`preferences` after it's accepted."""

    def __init__(self, prefs: Preferences, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Preferences")
        self.tabs = QTabWidget()

        # View
        self.zoom = QComboBox()
        for key, label in ZOOM_CHOICES.items():
            self.zoom.addItem(label, key)
        self.thumbnails = QCheckBox("Show the page thumbnails")
        self.background = ColorButton(prefs.view_background)
        reset_bg = QPushButton("Default")
        reset_bg.clicked.connect(lambda: self.background.set_color(DEFAULT_BACKGROUND))
        bg_row = QHBoxLayout()
        bg_row.addWidget(self.background)
        bg_row.addWidget(reset_bg)
        bg_row.addStretch()
        view = QFormLayout()
        view.addRow("Zoom when opening a file:", self.zoom)
        view.addRow("At start:", self.thumbnails)
        view.addRow("Background around pages:", bg_row)
        self.tabs.addTab(_page(view), "View")

        # Editing
        self.fit = QComboBox()
        for key, label in FIT_CHOICES.items():
            self.fit.addItem(label, key)
        self.show_info = QCheckBox("Show font and length information above the text editor")
        editing = QFormLayout()
        editing.addRow("When edited text is longer:", self.fit)
        editing.addRow(self.show_info)
        self.nudge = _double_spin(*Preferences.LIMITS["edit_nudge"], 1)
        self.fine_nudge = _double_spin(*Preferences.LIMITS["edit_fineNudge"], 2)
        editing.addRow("Arrow keys move objects by:", self.nudge)
        editing.addRow("Shift+arrow keys move them by:", self.fine_nudge)
        self.tabs.addTab(_page(editing), "Editing")

        # Memory
        self.undo_steps = _spin(*Preferences.LIMITS["memory_undoSteps"], " steps")
        self.undo_mb = _spin(*Preferences.LIMITS["memory_undoMB"], " MB", step=64)
        self.cache_mb = _spin(*Preferences.LIMITS["memory_cacheMB"], " MB", step=32)
        # Same width for all three, wide enough for the largest value and its unit.
        boxes = (self.undo_steps, self.undo_mb, self.cache_mb)
        width = max(b.sizeHint().width() for b in boxes)
        for box in boxes:
            box.setFixedWidth(width)
        memory = QFormLayout()
        memory.addRow("Undo history, at most:", self.undo_steps)
        memory.addRow("Memory for undo history:", self.undo_mb)
        memory.addRow("Memory for rendered pages:", self.cache_mb)
        # Explicit line breaks, not word wrap: a wrapped label's height depends on its
        # width, which QTabWidget ignores when sizing, so the dialog opened too small.
        note = QLabel("Each undo step keeps a copy of the document.\n"
                      "When either limit is reached, the oldest steps are forgotten.")
        note.setEnabled(False)
        memory.addRow(note)
        self.tabs.addTab(_page(memory), "Memory")

        # Saving
        self.backup = QCheckBox("Keep the previous version as “name.pdf.bak” when saving "
                                "over a file")
        self.compact = QCheckBox("Compress and remove duplicate objects (smaller files, "
                                 "slower saving)")
        saving = QFormLayout()
        saving.addRow(self.backup)
        saving.addRow(self.compact)
        self.tabs.addTab(_page(saving), "Saving")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel
                                   | QDialogButtonBox.StandardButton.RestoreDefaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            lambda: self.set_preferences(Preferences()))
        self.buttons = buttons

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(buttons)
        self.set_preferences(prefs)
        # A little room beyond the exact fit: styles draw focus frames and spin box
        # arrows slightly outside the size they report.
        self.resize(self.sizeHint() + QSize(40, 24))

    def set_preferences(self, prefs: Preferences) -> None:
        self.zoom.setCurrentIndex(self.zoom.findData(prefs.view_zoom))
        self.thumbnails.setChecked(prefs.view_thumbnails)
        self.background.set_color(prefs.view_background)
        self.fit.setCurrentIndex(self.fit.findData(prefs.edit_fit))
        self.show_info.setChecked(prefs.edit_showInfo)
        self.nudge.setValue(prefs.edit_nudge)
        self.fine_nudge.setValue(prefs.edit_fineNudge)
        self.undo_steps.setValue(prefs.memory_undoSteps)
        self.undo_mb.setValue(prefs.memory_undoMB)
        self.cache_mb.setValue(prefs.memory_cacheMB)
        self.backup.setChecked(prefs.save_backup)
        self.compact.setChecked(prefs.save_compact)

    @property
    def preferences(self) -> Preferences:
        prefs = Preferences(
            view_zoom=self.zoom.currentData(),
            view_thumbnails=self.thumbnails.isChecked(),
            view_background=self.background.color,
            edit_fit=self.fit.currentData(),
            edit_showInfo=self.show_info.isChecked(),
            edit_nudge=self.nudge.value(),
            edit_fineNudge=self.fine_nudge.value(),
            memory_undoSteps=self.undo_steps.value(),
            memory_undoMB=self.undo_mb.value(),
            memory_cacheMB=self.cache_mb.value(),
            save_backup=self.backup.isChecked(),
            save_compact=self.compact.isChecked(),
        )
        prefs._validate()
        return prefs


def _page(layout) -> QWidget:
    page = QWidget()
    page.setLayout(layout)
    return page


def _spin(low: int, high: int, suffix: str, step: int = 1) -> QSpinBox:
    box = QSpinBox()
    box.setRange(low, high)
    box.setSuffix(suffix)
    box.setSingleStep(step)
    return box


def _double_spin(low: float, high: float, decimals: int) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(low, high)
    box.setDecimals(decimals)
    box.setSuffix(" pt")
    box.setSingleStep(10 ** -(decimals - 1) if decimals > 1 else 1.0)
    return box
