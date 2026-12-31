"""Phase 11 UI: the Text tool (Insert ▸ Text), its editor, adding the text."""

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from conftest import process_until, settle
from helpers import copy_fixture
from palimpsest.core import objects as O
from palimpsest.core.formatting import Format
from palimpsest.ui.main_window import NewText
from palimpsest.ui.text_overlay import NewTextOverlay

NONE = Qt.KeyboardModifier.NoModifier
CTRL = Qt.KeyboardModifier.ControlModifier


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


def click(win, x, y, page=0):
    QTest.mouseClick(win.page_view.viewport(), Qt.MouseButton.LeftButton, NONE,
                     vp(win, x, y, page))


def drag(win, a, b, steps=6):
    pv = win.page_view
    a, b = vp(win, *a), vp(win, *b)
    QTest.mousePress(pv.viewport(), Qt.MouseButton.LeftButton, NONE, a)
    for k in range(1, steps + 1):
        QTest.mouseMove(pv.viewport(), a + (b - a) * k / steps)
    QTest.mouseRelease(pv.viewport(), Qt.MouseButton.LeftButton, NONE, b)


def editor(win) -> NewTextOverlay:
    overlay = win.page_view.text_overlay
    assert isinstance(overlay, NewTextOverlay)
    return overlay


def type_text(win, text):
    ed = editor(win).editor
    for line_number, part in enumerate(text.split("\n")):
        if line_number:
            QTest.keyClick(ed, Qt.Key.Key_Return)
        for ch in part:
            if ch.isascii():
                QTest.keyClicks(ed, ch)
            else:
                ed.insertPlainText(ch)   # (QTest can only type Latin-1)


def add(win, qapp):
    QTest.keyClick(editor(win).editor, Qt.Key.Key_Return, CTRL)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    settle(qapp)


def texts(win, page=0):
    return [o.text for o in O.text_objects(win.session, page)]


def test_the_action_menu_and_shortcut(open_win):
    win = open_win()
    action = win.text_tool_action
    assert action.isCheckable() and action in win.tool_actions.values()
    assert action.shortcut().toString() == "Ctrl+Shift+T"
    insert = next(a.menu() for a in win.menuBar().actions() if a.text() == "&Insert")
    assert insert.actions()[0] is action
    assert action not in win.shape_menu.actions()
    assert win.shapes_toolbar.widgetForAction(action) is not None
    action.trigger()
    assert win.page_view.tool == "text"
    assert win.page_view.viewport().cursor().shape() == Qt.CursorShape.IBeamCursor


def test_click_adds_a_line_where_clicked(open_win, qapp):
    win = open_win()
    win.text_tool_action.trigger()
    click(win, 100, 500)
    overlay = editor(win)
    assert overlay.width is None
    assert win.page_view.tool == ""                 # the tool went back to Select
    assert isinstance(win._editing[1], NewText)
    type_text(win, "Hello ΑΒΓ ✓")
    add(win, qapp)
    assert "Hello ΑΒΓ ✓" in texts(win)
    [obj] = win.page_view.selection
    assert obj.text == "Hello ΑΒΓ ✓"
    assert obj.display_bbox[:2] == pytest.approx((100, 500), abs=1.0)
    assert win.session.undo_label == "Add text"
    assert win.select_tool_action.isChecked()
    assert not win.errors


def test_drag_makes_a_box_that_wraps(open_win, qapp):
    win = open_win()
    win.text_tool_action.trigger()
    drag(win, (100, 500), (250, 520))
    overlay = editor(win)
    assert overlay.width == pytest.approx(150, abs=1)
    type_text(win, "The quick brown fox jumps over the lazy dog again and again")
    add(win, qapp)
    added = win.page_view.selection
    assert len(added) >= 2
    assert all(o.display_bbox[2] <= 100 + overlay.width + 0.5 for o in added)
    assert " ".join(o.text for o in added) == \
        "The quick brown fox jumps over the lazy dog again and again"


def test_enter_starts_a_new_line(open_win, qapp):
    win = open_win()
    win.text_tool_action.trigger()
    click(win, 100, 500)
    type_text(win, "First\nSecond")
    assert editor(win).text == "First\nSecond"
    add(win, qapp)
    assert [o.text for o in win.page_view.selection] == ["First", "Second"]


def test_escape_cancels_and_empty_text_adds_nothing(open_win, qapp):
    win = open_win()
    before = texts(win)
    win.text_tool_action.trigger()
    click(win, 100, 500)
    type_text(win, "Never mind")
    QTest.keyClick(editor(win).editor, Qt.Key.Key_Escape)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    assert texts(win) == before and not win.session.can_undo
    win.text_tool_action.trigger()
    click(win, 100, 500)
    type_text(win, "   ")
    add(win, qapp)
    assert texts(win) == before and not win.session.can_undo


def test_click_elsewhere_adds_the_text(open_win, qapp):
    win = open_win()
    win.text_tool_action.trigger()
    click(win, 100, 500)
    type_text(win, "Clicked away")
    click(win, 400, 700)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    settle(qapp)
    assert "Clicked away" in texts(win)


def test_format_bar_and_keys_format_the_new_text(open_win, qapp):
    win = open_win()
    win.text_tool_action.trigger()
    click(win, 100, 500)
    overlay = editor(win)
    assert overlay.bar is not None
    overlay.apply(size=20.0, color=0xCC0000)
    QTest.keyClick(overlay.editor, Qt.Key.Key_B, CTRL)
    type_text(win, "Big")
    assert overlay.text_formats[0] == Format(family="Helvetica", bold=True, size=20.0,
                                             color=0xCC0000)
    add(win, qapp)
    [obj] = win.page_view.selection
    assert obj.font_size == pytest.approx(20) and obj.color == 0xCC0000
    # The next new text starts in the style used last.
    win.text_tool_action.trigger()
    click(win, 100, 600)
    nxt = editor(win).format_at_cursor()
    assert (nxt.size, nxt.bold, nxt.color) == (pytest.approx(20), True, 0xCC0000)


def test_the_info_shows_fallback_fonts(open_win, qapp):
    win = open_win()
    win.text_tool_action.trigger()
    click(win, 100, 500)
    type_text(win, "ΑΒΓ")
    win._update_edit_plan()
    info = editor(win).info
    assert info.isVisibleTo(win) and "Font substituted" in info.text()
    assert "Ctrl+Enter to add" in info.text()


def test_double_click_keeps_the_text_tool(open_win, qapp):
    win = open_win()
    win.set_tool("text", sticky=True)
    click(win, 100, 500)
    type_text(win, "One")
    add(win, qapp)
    assert win.page_view.tool == "text"
    click(win, 100, 560)
    type_text(win, "Two")
    add(win, qapp)
    assert {"One", "Two"} <= set(texts(win))
    QTest.keyClick(win.page_view, Qt.Key.Key_Escape)
    assert win.page_view.tool == ""


def test_undo_removes_the_added_text(open_win, qapp):
    win = open_win()
    before = texts(win)
    win.text_tool_action.trigger()
    click(win, 100, 500)
    type_text(win, "Undo me")
    add(win, qapp)
    win.undo_action.trigger()
    settle(qapp)
    assert texts(win) == before
