"""Phase 7 UI: the paragraph editor (Shift+F2, Ctrl+double-click)."""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from conftest import process_until
from fixtures.make_fixtures import PARA_JUSTIFIED, PARA_LEFT
from helpers import copy_fixture
from palimpsest.core import objects as O
from palimpsest.ui.text_overlay import ParagraphOverlay


@pytest.fixture
def open_win(window, pdfs, tmp_path, qapp):
    def opener(name="paragraphs"):
        window.infos, window.errors = [], []
        window._show_info = lambda title, msg: window.infos.append((title, msg))
        window._show_error = lambda title, msg: window.errors.append((title, msg))
        assert window.open_file(copy_fixture(pdfs[name], tmp_path))
        window.page_view.set_zoom(1.5)
        process_until(qapp, lambda: window.page_view.cached_pages)
        return window
    return opener


def line_starting(win, prefix):
    return next(o for o in O.text_objects(win.session, 0) if o.text.startswith(prefix))


def view_pos(win, obj, frac=0.5) -> QPoint:
    pv = win.page_view
    x0, y0, x1, y1 = obj.display_bbox
    item = pv._items[obj.page]
    return pv.mapFromScene(item.mapToScene(x0 + (x1 - x0) * frac, (y0 + y1) / 2))


def page_text(win):
    return " ".join(win.session.doc[0].get_text().split())


def test_shortcut_opens_the_paragraph_editor(open_win):
    win = open_win()
    obj = line_starting(win, "once.")              # a middle line of the paragraph
    win.page_view.set_selection([obj])
    win.page_view.setFocus()
    QTest.keyClick(win.page_view, Qt.Key.Key_F2, Qt.KeyboardModifier.ShiftModifier)
    overlay = win.page_view.text_overlay
    assert isinstance(overlay, ParagraphOverlay) and win.is_editing_text
    assert overlay.text == PARA_LEFT
    assert "4 lines" in win.statusBar().currentMessage()


def test_ctrl_double_click_puts_the_cursor_where_clicked(open_win):
    win = open_win()
    obj = line_starting(win, "once.")
    pv = win.page_view
    QTest.mouseDClick(pv.viewport(), Qt.MouseButton.LeftButton,
                      Qt.KeyboardModifier.ControlModifier, view_pos(win, obj, 0.0))
    overlay = pv.text_overlay
    assert isinstance(overlay, ParagraphOverlay)
    position = overlay.editor.textCursor().position()
    assert PARA_LEFT[position:].startswith("once") or \
        PARA_LEFT[position - 1:].startswith("once")


def test_typing_and_ctrl_enter_applies(open_win, qapp):
    win = open_win()
    win.edit_paragraph(line_starting(win, PARA_LEFT[:20]))
    editor = win.page_view.text_overlay.editor
    cursor = editor.textCursor()
    cursor.setPosition(PARA_LEFT.index("whole"))
    editor.setTextCursor(cursor)
    QTest.keyClicks(editor, "really ")
    QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    process_until(qapp, lambda: not win.is_editing_text)
    assert not win.is_editing_text
    assert PARA_LEFT.replace("whole", "really whole") in page_text(win)
    assert win.session.undo_label == "Edit paragraph"
    assert len(win.page_view.selection) == 4            # the paragraph's lines
    assert not win.errors


def test_enter_starts_a_new_paragraph_instead_of_applying(open_win):
    win = open_win()
    win.edit_paragraph(line_starting(win, PARA_JUSTIFIED[:20]))
    overlay = win.page_view.text_overlay
    editor = overlay.editor
    cursor = editor.textCursor()
    cursor.setPosition(PARA_JUSTIFIED.index(" The first line"))
    cursor.deleteChar()
    editor.setTextCursor(cursor)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert win.is_editing_text
    assert "\n" in overlay.text
    assert win.commit_text_edit()
    lines = win.session.doc[0].get_text().splitlines()
    assert any(line.startswith("The first line") for line in lines)


def test_escape_cancels(open_win, qapp):
    win = open_win()
    win.edit_paragraph(line_starting(win, PARA_LEFT[:20]))
    editor = win.page_view.text_overlay.editor
    QTest.keyClicks(editor, " More words.")
    QTest.keyClick(editor, Qt.Key.Key_Escape)
    process_until(qapp, lambda: not win.is_editing_text)
    assert not win.session.can_undo
    assert page_text(win).count(PARA_LEFT) == 1


def test_click_elsewhere_applies(open_win, qapp):
    win = open_win()
    win.edit_paragraph(line_starting(win, PARA_LEFT[:20]))
    win.page_view.text_overlay.editor.setPlainText("Replaced by a short paragraph.")
    far = line_starting(win, "The second")
    QTest.mouseClick(win.page_view.viewport(), Qt.MouseButton.LeftButton,
                     pos=view_pos(win, far))
    process_until(qapp, lambda: not win.is_editing_text)
    assert "Replaced by a short paragraph." in page_text(win)
    assert "bold word" not in page_text(win)


def test_info_shows_the_line_count_change(open_win):
    win = open_win()
    win.edit_paragraph(line_starting(win, PARA_LEFT[:20]))
    overlay = win.page_view.text_overlay
    assert overlay.info.text().startswith("Original font")
    overlay.editor.setPlainText(PARA_LEFT + " Then a lot more words, enough to need at "
                                "least one more line of text, and an Ω too.")
    win._update_edit_plan()
    text = overlay.info.text()
    assert "5 lines (was 4)" in text and "substituted" in text


def test_editor_wraps_like_the_paragraph(open_win):
    win = open_win()
    win.edit_paragraph(line_starting(win, PARA_LEFT[:20]))
    overlay = win.page_view.text_overlay
    lines = 0
    block = overlay.editor.document().begin()
    while block.isValid():
        lines += block.layout().lineCount()
        block = block.next()
    assert lines in (4, 5)    # Qt's font is close to, not exactly, the PDF font
    assert overlay.editor.height() >= 4 * overlay.paragraph.pitch


def test_keys_go_to_the_editor(open_win):
    win = open_win()
    win.edit_paragraph(line_starting(win, PARA_LEFT[:20]))
    for action in (win.delete_selection_action, win.select_all_action, win.undo_action,
                   win.paste_action, win.edit_paragraph_action, win.cut_action):
        assert not action.isEnabled()


def test_saving_applies_an_open_paragraph_edit(open_win):
    win = open_win()
    win.edit_paragraph(line_starting(win, PARA_LEFT[:20]))
    win.page_view.text_overlay.editor.setPlainText("Saved paragraph text.")
    assert win.save()
    assert not win.is_editing_text
    assert "Saved paragraph text." in page_text(win)
    assert not win.isWindowModified()


def test_uneditable_paragraph_explains_why(open_win):
    win = open_win("text_type3")
    assert not win.edit_paragraph(O.text_objects(win.session, 0)[0])
    assert win.infos and "Type3" in win.infos[0][1]
