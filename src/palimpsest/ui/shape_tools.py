"""Widgets for drawing shapes: tool icons, the live preview drawn while dragging, colour
buttons with a palette, and the style controls used by the Shapes toolbar and the
Shape Style dialog."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QGraphicsItem, QGridLayout, QHBoxLayout, QLabel, QMenu, QToolButton, QVBoxLayout,
    QWidget, QWidgetAction,
)

from palimpsest.core import shapes as S

TOOLS = {   # tool name: (shape kind, label)
    "line": (S.LINE, "&Line"),
    "arrow": (S.LINE, "&Arrow"),
    "rect": (S.RECT, "&Rectangle"),
    "rounded": (S.ROUNDED, "R&ounded Rectangle"),
    "ellipse": (S.ELLIPSE, "&Ellipse"),
}
PALETTE = [
    "#000000", "#404040", "#808080", "#c0c0c0", "#ffffff",
    "#c00000", "#ff0000", "#ff8000", "#ffc000", "#ffff00",
    "#00a000", "#00c0a0", "#00b0f0", "#0060c0", "#002060",
    "#7030a0", "#ff00ff", "#ff99cc", "#996633", "#ccffcc",
]
MAX_RECENT = 10
DASH_LABELS = {"solid": "Solid", "dash": "Dashed", "dot": "Dotted"}
HEAD_LABELS = {"none": "No arrowheads", "end": "Arrowhead at end",
               "start": "Arrowhead at start", "both": "Arrowheads at both ends"}


def to_qcolor(color: S.Color | None) -> QColor | None:
    if color is None:
        return None
    return QColor.fromRgbF(*color)


def from_qcolor(color: QColor) -> S.Color:
    return (round(color.redF(), 4), round(color.greenF(), 4), round(color.blueF(), 4))


# ----------------------------------------------------------------- Qt drawing

def painter_paths(shape: S.Shape) -> list[tuple[QPainterPath, S.Path]]:
    result = []
    for path in S.paths(shape):
        qp = QPainterPath()
        for seg in path.segments:
            op = seg[0]
            if op == "m":
                qp.moveTo(seg[1], seg[2])
            elif op == "l":
                qp.lineTo(seg[1], seg[2])
            elif op == "c":
                qp.cubicTo(*seg[1:])
            elif op == "re":
                qp.addRect(QRectF(*seg[1:]))
            elif op == "h":
                qp.closeSubpath()
        result.append((qp, path))
    return result


def paint_shape(painter: QPainter, shape: S.Shape) -> None:
    """Draw ``shape`` with ``painter`` in its own (displayed page) coordinates."""
    style = shape.style
    stroke = to_qcolor(style.stroke)
    fill = to_qcolor(style.fill)
    for qp, path in painter_paths(shape):
        if path.head:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(stroke))
            painter.drawPath(qp)
            continue
        if fill is not None and path.paint in ("f", "B"):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(fill))
            painter.drawPath(qp)
        if stroke is not None and path.paint in ("S", "B"):
            pen = QPen(stroke, style.width)
            dashes, cap = S.dash_pattern(style)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap if cap else Qt.PenCapStyle.FlatCap)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin if path.segments[0][0] == "re"
                             else Qt.PenJoinStyle.RoundJoin)
            if dashes:
                # Qt counts dashes in line widths, and needs them longer than zero.
                pen.setDashPattern([max(v / style.width, 0.01) for v in dashes])
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(qp)


class ShapePreviewItem(QGraphicsItem):
    """A shape drawn live over a page while it is drawn or reshaped."""

    def __init__(self, shape: S.Shape, parent: QGraphicsItem) -> None:
        super().__init__(parent)
        self.shape_ = shape
        self.setZValue(4)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def set_shape(self, shape: S.Shape) -> None:
        self.prepareGeometryChange()
        self.shape_ = shape
        self.update()

    def boundingRect(self) -> QRectF:   # noqa: N802 (Qt naming)
        box = S.outer_box(self.shape_)
        return QRectF(box.x0 - 2, box.y0 - 2, box.width + 4, box.height + 4)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_shape(painter, self.shape_)


def tool_icon(tool: str, size: int = 22) -> QIcon:
    """Icons for the tools (select, text, shapes), drawn here so they look the same
    everywhere."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    ink = QColor("#303030")
    m = size * 0.18
    a, b = m, size - m
    if tool == "select":
        path = QPainterPath()
        path.moveTo(size * 0.3, size * 0.15)
        path.lineTo(size * 0.3, size * 0.8)
        path.lineTo(size * 0.45, size * 0.65)
        path.lineTo(size * 0.58, size * 0.88)
        path.lineTo(size * 0.68, size * 0.83)
        path.lineTo(size * 0.55, size * 0.6)
        path.lineTo(size * 0.75, size * 0.6)
        path.closeSubpath()
        painter.setPen(QPen(ink, 1.2))
        painter.setBrush(QBrush(QColor("#ffffff")))
        painter.drawPath(path)
    elif tool == "text":
        font = QFont("serif")
        font.setStyleHint(QFont.StyleHint.Serif)
        font.setPixelSize(round(size * 0.8))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QPen(ink))
        painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, "T")
    else:
        kind = TOOLS[tool][0]
        if kind == S.LINE:
            heads = "end" if tool == "arrow" else "none"
            shape = S.Shape(S.LINE, (a, b), (b, a),
                            S.Style(stroke=(0.19, 0.19, 0.19), width=1.6, heads=heads))
        else:
            shape = S.Shape(kind, (a, a + size * 0.1), (b, b - size * 0.1),
                            S.Style(stroke=(0.19, 0.19, 0.19), fill=(0.75, 0.85, 1.0),
                                    width=1.4, radius=size * 0.15))
        if tool == "arrow":
            # The real head is too big for an icon: draw it smaller.
            painter.setPen(QPen(ink, 1.6))
            painter.drawLine(QPointF(a, b), QPointF(b - 2, a + 2))
            head = QPainterPath()
            head.moveTo(b, a)
            head.lineTo(b - 7, a + 2.5)
            head.lineTo(b - 2.5, a + 7)
            head.closeSubpath()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(ink))
            painter.drawPath(head)
        else:
            paint_shape(painter, shape)
    painter.end()
    return QIcon(pixmap)


# --------------------------------------------------------------- colour buttons

def _swatch(color: QColor | None, size: int = 16) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#707070"), 1))
    if color is None:
        painter.setBrush(QBrush(QColor("#ffffff")))
        painter.drawRect(QRectF(0.5, 0.5, size - 1, size - 1))
        painter.setPen(QPen(QColor("#d00000"), 1.5))
        painter.drawLine(QPointF(2, size - 2), QPointF(size - 2, 2))
    else:
        painter.setBrush(QBrush(color))
        painter.drawRect(QRectF(0.5, 0.5, size - 1, size - 1))
    painter.end()
    return QIcon(pixmap)


class ColorButton(QToolButton):
    """A button showing a colour; its menu offers a palette, recent colours, "None"
    (if allowed) and "More…" (the colour picker). Emits ``colorChosen`` with an RGB
    tuple (0..1) or None."""

    colorChosen = Signal(object)

    def __init__(self, label: str, allow_none: bool, recent: list[str] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = label
        self.allow_none = allow_none
        self.recent = recent if recent is not None else []   # shared, most recent first
        self._color: S.Color | None = (0.0, 0.0, 0.0)
        self.setText(label)
        self.setToolTip(label)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMenu(QMenu(self))
        self.menu().aboutToShow.connect(self._fill_menu)
        self._show()

    @property
    def color(self) -> S.Color | None:
        return self._color

    def set_color(self, color: S.Color | None) -> None:
        self._color = color
        self._show()

    def _show(self) -> None:
        self.setIcon(_swatch(to_qcolor(self._color)))
        name = "none" if self._color is None else to_qcolor(self._color).name()
        self.setToolTip(f"{self.label}: {name}")

    def _fill_menu(self) -> None:
        menu = self.menu()
        menu.clear()
        grid = QWidget()
        layout = QGridLayout(grid)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(3)
        for k, name in enumerate(PALETTE):
            layout.addWidget(self._swatch_button(name), k // 5, k % 5)
        if self.recent:
            row = len(PALETTE) // 5
            layout.addWidget(QLabel("Recent:"), row, 0, 1, 5)
            for k, name in enumerate(self.recent[:MAX_RECENT]):
                layout.addWidget(self._swatch_button(name), row + 1 + k // 5, k % 5)
        action = QWidgetAction(menu)
        action.setDefaultWidget(grid)
        menu.addAction(action)
        menu.addSeparator()
        if self.allow_none:
            none = menu.addAction(_swatch(None), "None")
            none.triggered.connect(lambda: self.choose(None))
        more = menu.addAction("More…")
        more.triggered.connect(self._more)

    def _swatch_button(self, name: str) -> QToolButton:
        button = QToolButton()
        button.setIcon(_swatch(QColor(name), 18))
        button.setIconSize(QSize(18, 18))
        button.setAutoRaise(True)
        button.setToolTip(name)
        button.setObjectName(f"swatch-{name}")
        button.clicked.connect(lambda _c=False, n=name: self._picked(n))
        return button

    def _picked(self, name: str) -> None:
        self.menu().hide()
        self.choose(from_qcolor(QColor(name)))

    def _more(self) -> None:
        start = to_qcolor(self._color) or QColor("#000000")
        color = self._ask_color(start)
        if color is not None:
            self.choose(from_qcolor(color))

    def _ask_color(self, start: QColor) -> QColor | None:   # tests replace this
        color = QColorDialog.getColor(start, self, self.label)
        return color if color.isValid() else None

    def choose(self, color: S.Color | None) -> None:
        if color is not None:
            name = to_qcolor(color).name()
            if name in self.recent:
                self.recent.remove(name)
            self.recent.insert(0, name)
            del self.recent[MAX_RECENT:]
        self.set_color(color)
        self.colorChosen.emit(color)


# --------------------------------------------------------------- style controls

class StyleControls(QWidget):
    """Outline, fill, width, dash style, corner radius and arrowheads. ``edited`` gives
    the Style field changed and its new value. ``set_context`` enables what applies."""

    edited = Signal(str, object)

    def __init__(self, recent: list[str] | None = None, *, form: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.stroke = ColorButton("Outline", allow_none=True, recent=recent)
        self.fill = ColorButton("Fill", allow_none=True, recent=recent)
        self.width = QDoubleSpinBox()
        self.width.setRange(S.MIN_WIDTH, S.MAX_WIDTH)
        self.width.setDecimals(2)
        self.width.setSingleStep(0.5)
        self.width.setSuffix(" pt")
        self.width.setKeyboardTracking(False)
        self.width.setToolTip("Line width")
        self.dash = QComboBox()
        for key, label in DASH_LABELS.items():
            self.dash.addItem(label, key)
        self.dash.setToolTip("Line style")
        self.radius = QDoubleSpinBox()
        self.radius.setRange(0.0, S.MAX_RADIUS)
        self.radius.setDecimals(1)
        self.radius.setSingleStep(1.0)
        self.radius.setSuffix(" pt")
        self.radius.setKeyboardTracking(False)
        self.radius.setToolTip("Corner radius (rounded rectangles)")
        self.heads = QComboBox()
        for key, label in HEAD_LABELS.items():
            self.heads.addItem(label, key)
        self.heads.setToolTip("Arrowheads (lines and arrows)")
        for combo in (self.dash, self.heads):
            combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        if form:
            layout = QFormLayout(self)
            layout.addRow("Outline:", self.stroke)
            layout.addRow("Fill:", self.fill)
            layout.addRow("Line width:", self.width)
            layout.addRow("Line style:", self.dash)
            layout.addRow("Corner radius:", self.radius)
            layout.addRow("Arrowheads:", self.heads)
        else:
            layout = QHBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(4)
            for widget in (self.stroke, self.fill, self.width, self.dash, self.radius,
                           self.heads):
                layout.addWidget(widget)
            self.radius.setPrefix("Radius ")

        self.stroke.colorChosen.connect(lambda c: self.edited.emit("stroke", c))
        self.fill.colorChosen.connect(lambda c: self.edited.emit("fill", c))
        self.width.valueChanged.connect(lambda v: self.edited.emit("width", float(v)))
        self.radius.valueChanged.connect(lambda v: self.edited.emit("radius", float(v)))
        self.dash.activated.connect(
            lambda _i: self.edited.emit("dash", self.dash.currentData()))
        self.heads.activated.connect(
            lambda _i: self.edited.emit("heads", self.heads.currentData()))

    def set_style(self, style: S.Style) -> None:
        """Show ``style`` (without emitting ``edited``)."""
        for widget in (self.width, self.radius, self.dash, self.heads):
            widget.blockSignals(True)
        self.stroke.set_color(style.stroke)
        self.fill.set_color(style.fill)
        self.width.setValue(style.width)
        self.radius.setValue(style.radius)
        self.dash.setCurrentIndex(max(0, self.dash.findData(style.dash)))
        self.heads.setCurrentIndex(max(0, self.heads.findData(style.heads)))
        for widget in (self.width, self.radius, self.dash, self.heads):
            widget.blockSignals(False)

    def set_context(self, kinds: set[str]) -> None:
        """Enable the controls that apply to these shape kinds (empty: all of them)."""
        closed = not kinds or any(k in S.CLOSED for k in kinds)
        lines = not kinds or S.LINE in kinds
        self.fill.setEnabled(closed)
        self.radius.setEnabled(not kinds or S.ROUNDED in kinds)
        self.heads.setEnabled(lines)
        self.stroke.allow_none = not (kinds and kinds <= {S.LINE})


class ShapeStyleDialog(QDialog):
    """Format ▸ Shape Style: the style controls, applied on OK. ``changes`` holds only
    the fields the user changed (so several shapes keep their other differences)."""

    def __init__(self, style: S.Style, kinds: set[str], recent: list[str] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Shape Style")
        self.style_ = style
        self.changes: dict = {}
        self.controls = StyleControls(recent, form=True)
        self.controls.set_style(style)
        self.controls.set_context(kinds)
        self.controls.edited.connect(self._edited)
        intro = QLabel("Changes the selected shapes." if kinds
                       else "The style of the next shape you draw.")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.controls)
        layout.addWidget(buttons)

    def _edited(self, name: str, value) -> None:
        self.changes[name] = value
