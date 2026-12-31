"""Phase 5 UI: double-click / F2 opens an inline editor; Enter, Esc, click-away."""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from conftest import process_until
from fixtures.make_fixtures import LAYOUT_LINES, LINES
from helpers import SANS, copy_fixture
from palimpsest.core import objects as O
from palimpsest.core import text_edit as T


@pytest.fixture
def open_win(window, pdfs, tmp_path, qapp):
    def opener(name):
        window.infos, window.errors = [], []
        window._show_info = lambda title, msg: window.infos.append((title, msg))
        window._show_error = lambda title, msg: window.errors.append((title, msg))
        assert window.open_file(copy_fixture(pdfs[name], tmp_path))
        window.page_view.set_zoom(1.5)
        process_until(qapp, lambda: window.page_view.cached_pages)
        return window
    return opener


def text_obj(win, text, page=0):
    return next(o for o in O.text_objects(win.session, page) if o.text == text)


def view_pos(win, obj, frac=0.5) -> QPoint:
    pv = win.page_view
    x0, y0, x1, y1 = obj.display_bbox
    item = pv._items[obj.page]
    return pv.mapFromScene(item.mapToScene(x0 + (x1 - x0) * frac, (y0 + y1) / 2))


def texts(win, page=0):
    return [o.text for o in O.text_objects(win.session, page)]


def test_double_click_opens_editor_at_the_clicked_character(open_win):
    win = open_win("plain_text")
    obj = text_obj(win, LINES[0])
    pv = win.page_view
    pv.ensureVisible(pv._items[0].mapRectToScene(*obj.display_bbox[:2], 10, 10))
    QTest.mouseDClick(pv.viewport(), Qt.MouseButton.LeftButton, pos=view_pos(win, obj, 0.0))
    overlay = pv.text_overlay
    assert overlay is not None and win.is_editing_text
    assert overlay.text == LINES[0]
    assert overlay.editor.cursorPosition() <= 1


def test_type_and_enter_applies(open_win, qapp):
    win = open_win("plain_text")
    assert win.edit_text(text_obj(win, LINES[0]))
    editor = win.page_view.text_overlay.editor
    editor.selectAll()
    QTest.keyClicks(editor, "A brand new line")
    QTest.keyClick(editor, Qt.Key.Key_Return)
    process_until(qapp, lambda: not win.is_editing_text)
    assert "A brand new line" in texts(win)
    assert win.undo_action.text() == "&Undo Edit text"
    assert win.isWindowModified()
    assert [o.text for o in win.page_view.selection] == ["A brand new line"]


def test_escape_cancels(open_win, qapp):
    win = open_win("plain_text")
    win.edit_text(text_obj(win, LINES[0]))
    editor = win.page_view.text_overlay.editor
    QTest.keyClicks(editor, "xyz")
    QTest.keyClick(editor, Qt.Key.Key_Escape)
    process_until(qapp, lambda: not win.is_editing_text)
    assert LINES[0] in texts(win) and not win.session.can_undo


def test_click_elsewhere_applies(open_win, qapp):
    win = open_win("plain_text")
    win.edit_text(text_obj(win, LINES[1]))
    win.page_view.text_overlay.editor.setText("Pack my box.")
    QTest.mouseClick(win.page_view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(3, 3))
    process_until(qapp, lambda: not win.is_editing_text)
    assert "Pack my box." in texts(win)


def test_f2_edits_the_selected_line(open_win):
    win = open_win("plain_text")
    win.page_view.set_selection([text_obj(win, LINES[2])])
    assert win.edit_text_action.isEnabled()
    win.edit_text_action.trigger()
    assert win.page_view.text_overlay.text == LINES[2]


def test_edit_action_needs_one_text_line(open_win):
    win = open_win("images")
    win.page_view.set_selection([O.image_objects(win.session, 0)[0]])
    assert not win.edit_text_action.isEnabled()


def test_keys_go_to_the_editor_not_the_page(open_win):
    win = open_win("plain_text")
    win.edit_text(text_obj(win, LINES[0]))
    assert not win.delete_selection_action.isEnabled()
    assert not win.select_all_action.isEnabled()
    assert not win.undo_action.isEnabled()
    editor = win.page_view.text_overlay.editor
    editor.setCursorPosition(0)
    QTest.keyClick(editor, Qt.Key.Key_Delete)
    assert editor.text() == LINES[0][1:]
    assert len(O.text_objects(win.session, 0)) == len(texts(win))  # nothing deleted


def test_info_shows_font_substitution_and_overflow(open_win):
    win = open_win("subset_font")
    win.edit_text(text_obj(win, LINES[0]))
    overlay = win.page_view.text_overlay
    overlay.editor.setText(LINES[0] + " Ωμέγα")
    win._update_edit_plan()
    assert "substituted" in overlay.info.text() and SANS in overlay.info.text()
    assert "longer" in overlay.info.text()
    overlay.editor.setText("Short")
    win._update_edit_plan()
    assert overlay.info.text() == "Original font"


def test_fit_setting_is_used_and_remembered(open_win, settings):
    win = open_win("plain_text")
    win.fit_actions[T.Fit.SHRINK].trigger()
    assert settings.value("edit/fit") == "shrink"
    old_end = text_obj(win, LINES[2]).bbox[2]
    win.edit_text(text_obj(win, LINES[2]))
    win.page_view.text_overlay.editor.setText(LINES[2] + " And more.")
    assert win.commit_text_edit()
    assert text_obj(win, LINES[2] + " And more.").bbox[2] <= old_end + 1


def test_uneditable_text_explains_why(open_win):
    win = open_win("text_type3")
    obj = O.text_objects(win.session, 0)[0]
    assert not win.edit_text(obj)
    assert win.infos and "Type3" in win.infos[0][1]
    assert not win.is_editing_text


def test_saving_applies_an_open_edit(open_win):
    win = open_win("text_layout")
    win.edit_text(text_obj(win, LAYOUT_LINES[3]))
    win.page_view.text_overlay.editor.setText("Total due: 0 EUR")
    assert win.save()
    assert not win.is_editing_text
    assert "Total due: 0 EUR" in texts(win)
    assert not win.isWindowModified()


def test_undo_after_edit(open_win):
    win = open_win("plain_text")
    win.edit_text(text_obj(win, LINES[0]))
    win.page_view.text_overlay.editor.setText("Gone")
    win.commit_text_edit()
    win.undo_action.trigger()
    assert LINES[0] in texts(win)


def test_failed_edit_reports_and_keeps_document(open_win, monkeypatch):
    win = open_win("plain_text")
    win.edit_text(text_obj(win, LINES[0]))
    win.page_view.text_overlay.editor.setText("Different")

    def fail(*args, **kwargs):
        raise T.TextEditError("nope")

    monkeypatch.setattr(T, "replace_text", fail)
    assert not win.commit_text_edit()
    assert win.errors == [("Could not edit text", "nope")]
    assert LINES[0] in texts(win)
