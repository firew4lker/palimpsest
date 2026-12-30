"""Phase 8 UI: the format bar over the text editors, the Format menu and its shortcuts."""

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtTest import QTest

from conftest import process_until
from fixtures.make_fixtures import LINES, PARA_LEFT
from helpers import copy_fixture
from palimpsest.core import formatting as F
from palimpsest.core import objects as O
from palimpsest.core import paragraph as P
from palimpsest.core import text_edit as T


@pytest.fixture
def open_win(window, pdfs, tmp_path, qapp):
    def opener(name="plain_text"):
        window.infos, window.errors = [], []
        window._show_info = lambda title, msg: window.infos.append((title, msg))
        window._show_error = lambda title, msg: window.errors.append((title, msg))
        assert window.open_file(copy_fixture(pdfs[name], tmp_path))
        window.page_view.set_zoom(1.5)
        process_until(qapp, lambda: window.page_view.cached_pages)
        return window
    return opener


def line_obj(win, text):
    return next(o for o in O.text_objects(win.session, 0) if o.text == text)


def select(overlay, word):
    start = overlay.text.index(word)
    cursor = overlay.editor.textCursor()
    cursor.setPosition(start)
    cursor.setPosition(start + len(word), QTextCursor.MoveMode.KeepAnchor)
    overlay.editor.setTextCursor(cursor)


def saved_formats(win, text):
    return F.line_formats(T.read_line(win.session, line_obj(win, text)))


def test_the_bar_shows_the_format_at_the_cursor(open_win, qapp):
    win = open_win()
    qapp.processEvents()
    assert not any(a.isEnabled() for a in win.format_actions)
    assert win.edit_text(line_obj(win, "Bold line in Helvetica-Bold."))
    overlay = win.page_view.text_overlay
    assert overlay.bar.isVisible() or overlay._bar_proxy.isVisible()
    assert all(a.isEnabled() for a in win.format_actions)
    assert overlay.bar.buttons["bold"].isChecked()
    assert overlay.bar.family.currentText() == "Helvetica"
    assert overlay.bar.size.value() == pytest.approx(14.0)
    QTest.keyClick(overlay.editor, Qt.Key.Key_Escape)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    assert not any(a.isEnabled() for a in win.format_actions)


def test_ctrl_b_makes_the_selection_bold(open_win, qapp):
    win = open_win()
    assert win.edit_text(line_obj(win, LINES[0]))
    overlay = win.page_view.text_overlay
    select(overlay, "brown")
    QTest.keyClick(overlay.editor, Qt.Key.Key_B, Qt.KeyboardModifier.ControlModifier)
    assert overlay.formats_changed
    assert overlay.bar.buttons["bold"].isChecked()
    QTest.keyClick(overlay.editor, Qt.Key.Key_Return)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    fmts = saved_formats(win, LINES[0])
    i = LINES[0].index("brown")
    assert [f.bold for f in fmts[i - 1:i + 6]] == [False] + [True] * 5 + [False]
    assert win.statusBar().currentMessage().startswith("Text formatted")
    win.undo_action.trigger()
    assert not any(f.bold for f in saved_formats(win, LINES[0]))


def test_bar_buttons_size_font_and_colour(open_win, qapp):
    win = open_win()
    assert win.edit_text(line_obj(win, LINES[0]))
    overlay = win.page_view.text_overlay
    select(overlay, "fox")
    overlay.bar.buttons["underline"].click()
    overlay.bar.buttons["strike"].click()
    overlay.bar.size.setValue(16.0)
    overlay.bar.familyChosen.emit("Times")
    overlay.ask_color = lambda initial: QColor(0x11, 0x88, 0x33)
    win.text_color_action.trigger()
    assert overlay.editor.hasFocus() or not overlay.finished
    QTest.keyClick(overlay.editor, Qt.Key.Key_Return)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    f = saved_formats(win, LINES[0])[LINES[0].index("fox")]
    assert (f.underline, f.strike, f.size, f.family, f.color) == (
        True, True, pytest.approx(16.0), "Times", 0x118833)
    assert not saved_formats(win, LINES[0])[0].underline


def test_clicking_the_bar_does_not_end_the_edit(open_win, qapp):
    win = open_win()
    assert win.edit_text(line_obj(win, LINES[0]))
    overlay = win.page_view.text_overlay
    select(overlay, "quick")
    overlay.bar.buttons["italic"].click()
    qapp.processEvents()
    qapp.processEvents()
    assert win.page_view.text_overlay is overlay and not overlay.finished
    QTest.keyClick(overlay.editor, Qt.Key.Key_Escape)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    assert not any(f.italic for f in saved_formats(win, LINES[0]))   # Esc: nothing


def test_typing_continues_the_format_before_the_cursor(open_win, qapp):
    win = open_win()
    assert win.edit_text(line_obj(win, LINES[0]))
    overlay = win.page_view.text_overlay
    select(overlay, "lazy")
    overlay.toggle("bold")
    cursor = overlay.editor.textCursor()
    cursor.setPosition(LINES[0].index("lazy") + 4)
    overlay.editor.setTextCursor(cursor)
    QTest.keyClicks(overlay.editor, "ish")
    QTest.keyClick(overlay.editor, Qt.Key.Key_Return)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    text = LINES[0].replace("lazy", "lazyish")
    fmts = saved_formats(win, text)
    i = text.index("lazyish")
    assert all(f.bold for f in fmts[i:i + 7]) and not fmts[i + 7].bold


def test_formatting_in_the_paragraph_editor(open_win, qapp):
    win = open_win("paragraphs")
    obj = next(o for o in O.text_objects(win.session, 0)
               if o.text.startswith("Paragraph editing"))
    assert win.edit_paragraph(obj)
    overlay = win.page_view.text_overlay
    assert overlay.bar is not None
    select(overlay, "whole block")
    QTest.keyClick(overlay.editor, Qt.Key.Key_I, Qt.KeyboardModifier.ControlModifier)
    select(overlay, "Paragraph")
    win.underline_action.trigger()                   # the Format menu
    QTest.keyClick(overlay.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    para = P.read_paragraph(win.session, next(o for o in O.text_objects(win.session, 0)
                                              if o.text.startswith("Paragraph editing")))
    assert para.text == PARA_LEFT
    fmts = F.paragraph_formats(para)
    i = para.text.index("whole block")
    assert all(f.italic for f in fmts[i:i + 11]) and not fmts[i - 1].italic
    assert all(f.underline for f in fmts[:9]) and not fmts[9].underline


def test_format_keys_follow_the_shortcuts_the_user_chose(open_win, qapp):
    win = open_win()
    win.bold_action.setShortcut("Ctrl+Shift+K")
    win.strike_action.setShortcut("Ctrl+Shift+X")
    try:
        assert win.edit_text(line_obj(win, LINES[0]))
        overlay = win.page_view.text_overlay
        select(overlay, "brown")
        QTest.keyClick(overlay.editor, Qt.Key.Key_B, Qt.KeyboardModifier.ControlModifier)
        assert not overlay.formats_changed                 # Ctrl+B isn't Bold any more
        mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        QTest.keyClick(overlay.editor, Qt.Key.Key_K, mods)
        QTest.keyClick(overlay.editor, Qt.Key.Key_X, mods)
        QTest.keyClick(overlay.editor, Qt.Key.Key_Return)
        process_until(qapp, lambda: win.page_view.text_overlay is None)
        f = saved_formats(win, LINES[0])[LINES[0].index("brown")]
        assert f.bold and f.strike
    finally:
        win.bold_action.setShortcut("Ctrl+B")
        win.strike_action.setShortcut("")


def click_bar(win, overlay, button, qapp):
    """A real mouse click on a bar button, in an active window (where focus moves)."""
    pv = win.page_view
    pos = overlay._bar_proxy.deviceTransform(pv.viewportTransform()).map(
        QPointF(button.mapTo(overlay.bar, button.rect().center()))).toPoint()
    QTest.mousePress(pv.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    for _ in range(3):
        qapp.processEvents()
    QTest.mouseRelease(pv.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    for _ in range(3):
        qapp.processEvents()


@pytest.fixture
def active(qapp):
    def activate(win):
        win.show()
        win.activateWindow()
        assert QTest.qWaitForWindowActive(win, 2000)
    return activate


def test_clicking_the_bar_buttons_formats_the_selection(open_win, active, qapp):
    win = open_win()
    active(win)
    assert win.edit_text(line_obj(win, LINES[0]))
    overlay = win.page_view.text_overlay
    select(overlay, "brown")
    for kind in ("bold", "italic", "underline", "strike"):
        click_bar(win, overlay, overlay.bar.buttons[kind], qapp)
        assert win.page_view.text_overlay is overlay, kind     # the edit goes on
        assert overlay.bar.buttons[kind].isChecked(), kind
        assert overlay.editor.hasFocus(), kind                 # typing still goes there
    overlay.ask_color = lambda initial: QColor(0xAA, 0x00, 0x00)
    click_bar(win, overlay, overlay.bar.color, qapp)
    assert win.page_view.text_overlay is overlay
    QTest.keyClick(overlay.editor, Qt.Key.Key_Return)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    f = saved_formats(win, LINES[0])[LINES[0].index("brown")]
    assert (f.bold, f.italic, f.underline, f.strike, f.color) == (True, True, True, True,
                                                                  0xAA0000)


def test_a_click_beside_the_bar_still_finishes_the_edit(open_win, active, qapp):
    win = open_win()
    active(win)
    assert win.edit_text(line_obj(win, LINES[0]))
    overlay = win.page_view.text_overlay
    select(overlay, "brown")
    click_bar(win, overlay, overlay.bar.buttons["bold"], qapp)
    pv = win.page_view
    far = pv.mapFromScene(pv._items[0].mapToScene(300, 500))
    QTest.mouseClick(pv.viewport(), Qt.MouseButton.LeftButton, pos=far)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    assert saved_formats(win, LINES[0])[LINES[0].index("brown")].bold


def test_clicking_the_bar_in_the_paragraph_editor(open_win, active, qapp):
    win = open_win("paragraphs")
    active(win)
    obj = next(o for o in O.text_objects(win.session, 0)
               if o.text.startswith("Paragraph editing"))
    assert win.edit_paragraph(obj)
    overlay = win.page_view.text_overlay
    select(overlay, "whole block")
    click_bar(win, overlay, overlay.bar.buttons["bold"], qapp)
    assert win.page_view.text_overlay is overlay and overlay.editor.hasFocus()
    QTest.keyClick(overlay.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
    para = P.read_paragraph(win.session, next(o for o in O.text_objects(win.session, 0)
                                              if o.text.startswith("Paragraph editing")))
    fmts = F.paragraph_formats(para)
    i = para.text.index("whole block")
    assert all(f.bold for f in fmts[i:i + 11])


def _on_screen(view, proxy):
    """A proxy's bounds in viewport pixels."""
    return proxy.deviceTransform(view.viewportTransform()).mapRect(proxy.boundingRect())


@pytest.mark.parametrize("fixture, text, paragraph", [
    ("plain_text", "Bold line in Helvetica-Bold.", False),
    ("text_layout", "Diagonal line of text", False),        # rotated 45°
    ("text_layout", "Diagonal line of text", True),
    ("rotated_pages", "Rotation 90", False),                # pages shown rotated
    ("rotated_pages", "Rotation 180", False),
    ("rotated_pages", "Rotation 270", False),
])
def test_the_bar_sits_above_the_editor_on_screen(open_win, qapp, fixture, text, paragraph):
    """The bar is never rotated: on a slanted or upside-down line it must still go
    above the editor and its note as shown, not across the text."""
    win = open_win(fixture)
    obj = next(o for p in range(win.session.page_count)
               for o in O.text_objects(win.session, p) if o.text == text)
    assert (win.edit_paragraph if paragraph else win.edit_text)(obj)
    qapp.processEvents()
    overlay, view = win.page_view.text_overlay, win.page_view
    bar = _on_screen(view, overlay._bar_proxy)
    editor = _on_screen(view, overlay.proxy)
    assert bar.bottom() <= editor.top() + 0.5, (bar, editor)
    if overlay.info.isVisible():
        assert bar.bottom() <= _on_screen(view, overlay.info_proxy).top() + 0.5
    # Close to it, too: left-aligned with the editor's box and just above it.
    assert bar.left() == pytest.approx(min(editor.left(), _on_screen(
        view, overlay.info_proxy).left() if overlay.info.isVisible() else editor.left()), abs=1)
    QTest.keyClick(overlay.editor, Qt.Key.Key_Escape)
    process_until(qapp, lambda: win.page_view.text_overlay is None)
