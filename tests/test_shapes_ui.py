"""Phase 10 UI: shape tools, drawing by dragging, the style controls and dialog, shape
handles."""

import math

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtTest import QTest

from conftest import process_until
from helpers import copy_fixture
from palimpsest.core import objects as O
from palimpsest.core import shapes as S
from palimpsest.ui.main_window import MainWindow
from PySide6.QtWidgets import QToolButton, QWidgetAction

from palimpsest.ui.shape_tools import ColorButton, ShapeStyleDialog, StyleControls

NONE = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
ALT = Qt.KeyboardModifier.AltModifier


@pytest.fixture
def open_win(window, pdfs, tmp_path, qapp):
    def opener(name="plain_text"):
        window.errors = []
        window._show_error = lambda title, msg: window.errors.append((title, msg))
        assert window.open_file(copy_fixture(pdfs[name], tmp_path))
        window.page_view.set_zoom(1.0)
        process_until(qapp, lambda: window.page_view.cached_pages)
        return window
    return opener


def vp(win, x, y, page=0):
    pv = win.page_view
    return pv.mapFromScene(pv._items[page].mapToScene(QPointF(x, y)))


def drag(win, a, b, mods=NONE, steps=6):
    pv = win.page_view
    QTest.mousePress(pv.viewport(), Qt.MouseButton.LeftButton, mods, a)
    for k in range(1, steps + 1):
        QTest.mouseMove(pv.viewport(), a + (b - a) * k / steps)
    QTest.mouseRelease(pv.viewport(), Qt.MouseButton.LeftButton, mods, b)


def draw(win, tool, p0, p1, mods=NONE):
    win.tool_actions[tool].trigger()
    drag(win, vp(win, *p0), vp(win, *p1), mods)
    return win.page_view.selection


def shapes_on(win, page=0):
    return [o for o in O.page_objects(win.session, page) if o.shape is not None]


def handle_pos(win, where):
    pv = win.page_view
    item = next(i for i, w in pv._handles if w == where)
    return pv.mapFromScene(item.scenePos())


# ----------------------------------------------------------------- drawing

@pytest.mark.parametrize("tool,label,kind", [
    ("line", "Line", S.LINE), ("arrow", "Arrow", S.LINE), ("rect", "Rectangle", S.RECT),
    ("rounded", "Rounded rectangle", S.ROUNDED), ("ellipse", "Ellipse", S.ELLIPSE)])
def test_drawing_each_shape_by_dragging(open_win, tool, label, kind):
    win = open_win()
    [obj] = draw(win, tool, (100, 500), (220, 580))
    assert obj.description == label and obj.shape.kind == kind
    assert (*obj.shape.p0, *obj.shape.p1) == pytest.approx((100, 500, 220, 580), abs=1)
    assert win.session.undo_label == f"Draw {label.lower()}"
    assert win.page_view.tool == "" and win.select_tool_action.isChecked()


def test_shift_and_alt_while_drawing(open_win):
    win = open_win()
    [square] = draw(win, "rect", (100, 500), (220, 540), SHIFT)
    box = square.shape.box
    assert box.width == pytest.approx(box.height, abs=1)
    [centred] = draw(win, "ellipse", (300, 600), (340, 620), ALT)
    assert tuple(centred.shape.box) == pytest.approx((260, 580, 340, 620), abs=1)
    [line] = draw(win, "line", (100, 700), (200, 712), SHIFT)
    assert line.shape.p1[1] == pytest.approx(line.shape.p0[1], abs=1)   # 0°, not 7°


def test_a_click_draws_a_default_sized_shape(open_win):
    win = open_win()
    win.tool_actions["rect"].trigger()
    QTest.mouseClick(win.page_view.viewport(), Qt.MouseButton.LeftButton, NONE,
                     vp(win, 300, 600))
    [obj] = win.page_view.selection
    assert tuple(obj.shape.box) == pytest.approx((264, 564, 336, 636), abs=1)


def test_escape_cancels_drawing_then_leaves_the_tool(open_win):
    win = open_win()
    pv = win.page_view
    win.tool_actions["ellipse"].trigger()
    QTest.mousePress(pv.viewport(), Qt.MouseButton.LeftButton, NONE, vp(win, 100, 500))
    QTest.mouseMove(pv.viewport(), vp(win, 200, 600))
    assert pv.is_drawing
    QTest.keyClick(pv.viewport(), Qt.Key.Key_Escape)
    QTest.mouseRelease(pv.viewport(), Qt.MouseButton.LeftButton, NONE, vp(win, 200, 600))
    assert not shapes_on(win) and not win.session.can_undo
    assert pv.tool == "ellipse"
    QTest.keyClick(pv.viewport(), Qt.Key.Key_Escape)
    assert pv.tool == "" and win.select_tool_action.isChecked()


def test_double_clicking_a_tool_keeps_it(open_win, qapp):
    win = open_win()
    button = win.shapes_toolbar.widgetForAction(win.rect_tool_action)
    QTest.mouseDClick(button, Qt.MouseButton.LeftButton)
    assert win.page_view.tool == "rect" and win._sticky_tool
    for y in (450, 550):
        drag(win, vp(win, 100, y), vp(win, 200, y + 60))
    assert len(shapes_on(win)) == 2 and win.page_view.tool == "rect"
    win.select_tool_action.trigger()
    assert win.page_view.tool == "" and not win._sticky_tool


def test_tools_are_in_the_insert_menu(open_win):
    win = open_win()
    insert = next(a.menu() for a in win.menuBar().actions() if a.text() == "&Insert")
    assert win.insert_image_action in insert.actions()
    assert [a.text() for a in win.shape_menu.actions()] == [
        "&Line", "&Arrow", "&Rectangle", "R&ounded Rectangle", "&Ellipse"]
    assert win.shortcuts.commands["rect_tool"].label == "Insert ▸ Shape ▸ Rectangle"


def test_tools_are_off_while_editing_text(open_win, qapp):
    win = open_win()
    win.tool_actions["rect"].trigger()
    text = next(o for o in O.page_objects(win.session, 0) if o.kind is O.Kind.TEXT)
    assert win.edit_text(text)
    assert win.page_view.tool == ""
    assert not win.rect_tool_action.isEnabled() and not win.style_controls.isEnabled()
    win.cancel_text_edit()
    assert win.rect_tool_action.isEnabled()


# ------------------------------------------------------------------- style

def test_style_controls_set_the_next_shape_and_are_remembered(open_win, settings):
    win = open_win()
    win.style_controls.width.setValue(4.5)
    win.style_controls.stroke.choose((0.0, 0.5, 0.0))
    win.style_controls.dash.setCurrentIndex(win.style_controls.dash.findData("dash"))
    win.style_controls.dash.activated.emit(win.style_controls.dash.currentIndex())
    assert not win.session.can_undo              # nothing selected: no change
    [obj] = draw(win, "rect", (100, 500), (200, 560))
    assert obj.shape.style.width == 4.5 and obj.shape.style.dash == "dash"
    assert obj.shape.style.stroke == (0.0, 0.5, 0.0)
    again = MainWindow(settings)
    try:
        assert again._shape_style.width == 4.5
        assert again.style_controls.width.value() == 4.5
    finally:
        again.close()


def test_style_controls_restyle_the_selection(open_win):
    win = open_win()
    [obj] = draw(win, "ellipse", (100, 500), (200, 560))
    assert win.style_controls.stroke.color == obj.shape.style.stroke
    win.style_controls.fill.choose((1.0, 0.8, 0.0))
    [obj] = win.page_view.selection
    assert obj.shape.style.fill == (1.0, 0.8, 0.0)
    assert win.session.undo_label == "Change shape style"
    assert win._shape_style.fill is None           # the next shape's style is unchanged


def test_controls_that_dont_apply_are_off(open_win):
    win = open_win()
    draw(win, "line", (100, 500), (200, 560))
    assert not win.style_controls.fill.isEnabled()
    assert win.style_controls.heads.isEnabled()
    assert not win.style_controls.radius.isEnabled()
    draw(win, "rounded", (300, 500), (400, 560))
    assert win.style_controls.radius.isEnabled() and not win.style_controls.heads.isEnabled()


def test_shape_style_dialog_changes_only_what_was_edited(open_win):
    win = open_win()
    [a] = draw(win, "rect", (100, 500), (200, 560))
    [b] = draw(win, "ellipse", (300, 500), (400, 560))
    win.style_controls.width.setValue(3)          # b only
    both = [o for o in shapes_on(win)]
    win.page_view.set_selection(both)
    win._ask_shape_style = lambda style, kinds: {"stroke": (0.0, 0.0, 1.0)}
    assert win.shape_style_dialog()
    widths = sorted(o.shape.style.width for o in shapes_on(win))
    assert widths == [1.0, 3.0]
    assert all(o.shape.style.stroke == (0.0, 0.0, 1.0) for o in shapes_on(win))
    assert win.session.undo_label == "Change shape styles"


def test_shape_style_dialog_records_changes(qapp):
    dialog = ShapeStyleDialog(S.Style(), {S.RECT})
    dialog.controls.width.setValue(6)
    dialog.controls.fill.choose((0.5, 0.5, 0.5))
    assert dialog.changes == {"width": 6.0, "fill": (0.5, 0.5, 0.5)}
    assert not dialog.controls.heads.isEnabled()


def test_color_button_palette_more_and_recent(qapp):
    recent: list[str] = []
    button = ColorButton("Outline", allow_none=False, recent=recent)
    seen = []
    button.colorChosen.connect(seen.append)
    button.menu().aboutToShow.emit()
    grid = next(a for a in button.menu().actions() if isinstance(a, QWidgetAction))
    swatch = grid.defaultWidget().findChild(QToolButton, "swatch-#ff0000")
    swatch.click()
    assert seen[-1] == (1.0, 0.0, 0.0) and recent == ["#ff0000"]
    button._ask_color = lambda start: QColor("#123456")
    more = next(a for a in button.menu().actions() if a.text() == "More…")
    more.trigger()
    assert recent[0] == "#123456" and button.color == pytest.approx(
        (0x12 / 255, 0x34 / 255, 0x56 / 255), abs=0.001)
    assert "None" not in [a.text() for a in button.menu().actions()]


def test_style_controls_show_without_signalling(qapp):
    controls = StyleControls()
    seen = []
    controls.edited.connect(lambda name, value: seen.append(name))
    controls.set_style(S.Style(width=7, dash="dot", heads="both", radius=3))
    assert not seen and controls.width.value() == 7
    assert controls.dash.currentData() == "dot" and controls.heads.currentData() == "both"


# ------------------------------------------------------------------ handles

def test_resizing_a_shape_with_a_handle_keeps_its_width(open_win):
    win = open_win()
    win.style_controls.width.setValue(3)
    [rect] = draw(win, "rect", (100, 500), (200, 560))
    drag(win, handle_pos(win, (1, 1)), handle_pos(win, (1, 1)) + (vp(win, 300, 620)
                                                                   - vp(win, 200, 560)),
         SHIFT)
    [big] = win.page_view.selection
    assert tuple(big.shape.box) == pytest.approx((100, 500, 300, 620), abs=1.5)
    assert big.shape.style.width == 3
    assert win.session.undo_label == "Resize rectangle"


def test_a_line_has_handles_at_its_ends(open_win):
    win = open_win()
    [line] = draw(win, "arrow", (100, 500), (200, 500))
    assert [w for _i, w in win.page_view._handles] == [("end", 0), ("end", 1)]
    end = handle_pos(win, ("end", 1))
    drag(win, end, end + (vp(win, 180, 590) - vp(win, 200, 500)), SHIFT)
    [moved] = win.page_view.selection
    (x0, y0), (x1, y1) = moved.shape.p0, moved.shape.p1
    assert (x0, y0) == pytest.approx((100, 500), abs=0.5)
    angle = math.degrees(math.atan2(y1 - y0, x1 - x0))
    assert angle % 15 == pytest.approx(0, abs=0.01) or angle % 15 == pytest.approx(15,
                                                                                  abs=0.01)
    assert moved.shape.is_arrow and win.session.undo_label == "Resize arrow"


def test_escape_cancels_a_shape_resize(open_win):
    win = open_win()
    [rect] = draw(win, "rect", (100, 500), (200, 560))
    pv = win.page_view
    start = handle_pos(win, (1, 1))
    QTest.mousePress(pv.viewport(), Qt.MouseButton.LeftButton, NONE, start)
    QTest.mouseMove(pv.viewport(), start + (vp(win, 260, 600) - vp(win, 200, 560)))
    assert pv.is_resizing
    QTest.keyClick(pv.viewport(), Qt.Key.Key_Escape)
    QTest.mouseRelease(pv.viewport(), Qt.MouseButton.LeftButton, NONE, start)
    assert win.session.undo_label == "Draw rectangle"


def test_size_dialog_works_on_shapes(open_win):
    win = open_win()
    [rect] = draw(win, "rect", (100, 500), (200, 560))
    assert win.image_size_action.isEnabled()
    box = rect.shape.box
    win._ask_image_size = lambda w, h: (w * 2, h)
    assert win.image_size()
    [wide] = win.page_view.selection
    assert tuple(wide.shape.box) == pytest.approx(
        (box.x0, box.y0, box.x0 + 2 * box.width, box.y1), abs=0.01)


def test_double_click_with_a_tool_draws_once(open_win):
    win = open_win()
    pv = win.page_view
    win.tool_actions["rect"].trigger()
    win._sticky_tool = True
    point = vp(win, 300, 600)
    QTest.mouseDClick(pv.viewport(), Qt.MouseButton.LeftButton, NONE, point)
    assert len(shapes_on(win)) <= 1
    event = QMouseEvent(QEvent.Type.MouseButtonDblClick, QPointF(point), QPointF(point),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, NONE)
    pv.mouseDoubleClickEvent(event)
    assert not pv.is_drawing
