"""Moving objects with the mouse and arrow keys; cut, copy and paste."""

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from conftest import settle
from helpers import copy_fixture
from palimpsest.core import objects as O
from palimpsest.core import placement
from palimpsest.core.objects import Kind


@pytest.fixture(autouse=True)
def clean_clipboard(qapp):
    """Qt's offscreen clipboard crashes at exit if it still holds our data."""
    yield
    QApplication.clipboard().clear()
    qapp.processEvents()


@pytest.fixture
def open_win(window, pdfs, tmp_path, qapp):
    def opener(name):
        errors = []
        window._show_error = lambda title, msg: errors.append((title, msg))
        window.errors = errors
        assert window.open_file(copy_fixture(pdfs[name], tmp_path))
        window.page_view.set_zoom(1.0)
        settle(qapp, 0.1)
        return window
    return opener


def view_pos(win, page, x, y) -> QPoint:
    view = win.page_view
    scene = view._items[page].mapToScene(QPointF(x, y))
    return view.mapFromScene(scene)


def center(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def mouse(win, kind, pos, buttons=Qt.MouseButton.LeftButton,
          modifiers=Qt.KeyboardModifier.NoModifier):
    viewport = win.page_view.viewport()
    button = Qt.MouseButton.NoButton if kind == "move" else Qt.MouseButton.LeftButton
    types = {"press": QMouseEvent.Type.MouseButtonPress,
             "move": QMouseEvent.Type.MouseMove,
             "release": QMouseEvent.Type.MouseButtonRelease}
    held = Qt.MouseButton.NoButton if kind == "release" else buttons
    event = QMouseEvent(types[kind], QPointF(pos), QPointF(viewport.mapToGlobal(pos)),
                        button, held, modifiers)
    QApplication.sendEvent(viewport, event)


def drag(win, page, start, end, steps=5, modifiers=Qt.KeyboardModifier.NoModifier):
    a, b = view_pos(win, page, *start), view_pos(win, page, *end)
    mouse(win, "press", a)
    for i in range(1, steps + 1):
        mouse(win, "move", a + (b - a) * i / steps, modifiers=modifiers)
    mouse(win, "release", b, modifiers=modifiers)


def image_box(win):
    return O.image_objects(win.session, 0)[0].display_bbox


def on_image(box):
    """A point on the large image away from the text drawn over it."""
    return box[0] + 200, box[1] + 30


def test_drag_moves_an_object(open_win):
    win = open_win("images")
    box = image_box(win)
    x, y = on_image(box)
    drag(win, 0, (x, y), (x + 40, y + 25))
    new = image_box(win)
    assert new[0] == pytest.approx(box[0] + 40, abs=1) and \
        new[1] == pytest.approx(box[1] + 25, abs=1)
    assert win.undo_action.text().startswith("&Undo Move")
    sel = win.page_view.selection
    assert len(sel) == 1 and sel[0].kind is Kind.IMAGE   # still selected after it
    assert not win.page_view.is_moving
    win.undo()
    assert image_box(win) == pytest.approx(box)


def test_short_drag_is_just_a_click(open_win):
    win = open_win("images")
    box = image_box(win)
    x, y = center(box)
    drag(win, 0, (x, y), (x + 1, y), steps=1)
    assert image_box(win) == pytest.approx(box)
    assert not win.session.can_undo
    assert len(win.page_view.selection) == 1


def test_drag_shows_the_objects_moving_before_release(open_win):
    win = open_win("images")
    x, y = center(image_box(win))
    a, b = view_pos(win, 0, x, y), view_pos(win, 0, x + 30, y)
    mouse(win, "press", a)
    mouse(win, "move", a + QPoint(10, 0))
    mouse(win, "move", b)
    view = win.page_view
    assert view.is_moving
    assert view.move_offset[0] == pytest.approx(30, abs=1)
    assert not win.session.can_undo                  # nothing changed yet
    QTest.keyClick(view, Qt.Key.Key_Escape)          # cancel
    assert not view.is_moving
    mouse(win, "release", b)
    assert not win.session.can_undo


def test_shift_drag_keeps_the_move_straight(open_win):
    win = open_win("images")
    box = image_box(win)
    x, y = on_image(box)
    drag(win, 0, (x, y), (x + 50, y + 8), modifiers=Qt.KeyboardModifier.ShiftModifier)
    new = image_box(win)
    assert new[0] == pytest.approx(box[0] + 50, abs=1)
    assert new[1] == pytest.approx(box[1], abs=0.01)


def test_dragging_a_selection_moves_all_of_it(open_win):
    win = open_win("images")
    view = win.page_view
    view.select_all_on_page(0)
    before = {o.description: o.display_bbox for o in view.selection}
    x, y = center(image_box(win))
    drag(win, 0, (x, y), (x - 20, y + 30))
    after = {o.description: o.display_bbox for o in O.page_objects(win.session, 0)}
    for name, box in before.items():
        assert after[name][0] == pytest.approx(box[0] - 20, abs=1), name
        assert after[name][1] == pytest.approx(box[1] + 30, abs=1), name
    assert len(view.selection) == len(before)


def test_arrow_keys_nudge_and_apply_after_a_pause(open_win, qapp):
    win = open_win("images")
    view = win.page_view
    box = image_box(win)
    view.set_selection(O.image_objects(win.session, 0)[:1])
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Right)
    QTest.keyClick(view, Qt.Key.Key_Right)
    QTest.keyClick(view, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert view.is_moving and not win.session.can_undo
    assert view.move_offset == pytest.approx((10.0, 0.5))
    settle(qapp, 1.0)                                  # the pause applies it
    assert not view.is_moving
    new = image_box(win)
    assert new[0] == pytest.approx(box[0] + 10, abs=0.01)
    assert new[1] == pytest.approx(box[1] + 0.5, abs=0.01)
    assert win.session.undo_label.startswith("Move")
    win.undo()
    assert image_box(win) == pytest.approx(box)        # one undo step for all three


def test_a_command_applies_pending_nudges_first(open_win):
    win = open_win("images")
    view = win.page_view
    box = image_box(win)
    view.set_selection(O.image_objects(win.session, 0)[:1])
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Left)
    assert win.undo_action.isEnabled()
    win.undo_action.trigger()       # applies the nudge, then undoes it
    assert image_box(win) == pytest.approx(box)
    assert win.session.can_redo


def test_nudge_steps_follow_the_preferences(open_win):
    win = open_win("images")
    prefs = win.prefs
    prefs.edit_nudge, prefs.edit_fineNudge = 2.0, 0.25
    win.apply_preferences(prefs)
    view = win.page_view
    view.set_selection(O.image_objects(win.session, 0)[:1])
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Up)
    QTest.keyClick(view, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    assert view.move_offset == pytest.approx((-0.25, -2.0))
    view.cancel_move()


def test_arrow_keys_without_selection_dont_move(open_win):
    win = open_win("images")
    win.page_view.setFocus()
    QTest.keyClick(win.page_view, Qt.Key.Key_Right)
    assert not win.page_view.is_moving


def test_copy_paste_in_the_same_document(open_win):
    win = open_win("images")
    view = win.page_view
    view.set_selection(O.image_objects(win.session, 0)[:1])
    assert win.copy_action.isEnabled()
    win.copy_action.trigger()
    mime = QApplication.clipboard().mimeData()
    assert mime.hasFormat(placement.MIME_TYPE) and mime.hasFormat("image/png")
    assert win.paste_action.isEnabled()
    win.paste_action.trigger()
    assert len(win.session.doc[0].get_image_info()) == 3
    sel = view.selection
    assert len(sel) == 1 and sel[0].kind is Kind.IMAGE
    assert sel[0].display_bbox[0] > image_box(win)[0]     # stepped aside
    assert win.session.undo_label == "Paste"


def test_cut_and_paste_into_another_window(open_win, pdfs, tmp_path, settings):
    from palimpsest.ui.main_window import MainWindow
    win = open_win("images")
    text = [o for o in O.text_objects(win.session, 0)][0]
    win.page_view.set_selection([text])
    win.cut_action.trigger()
    assert text.text not in win.session.doc[0].get_text()
    assert QApplication.clipboard().text() == text.text
    other = MainWindow(settings)
    other._ask_save_changes = lambda name: "discard"
    try:
        other._show_error = lambda title, msg: pytest.fail(msg)
        assert other.open_file(copy_fixture(pdfs["plain_text"], tmp_path))
        other.paste()
        assert text.text in other.session.doc[0].get_text()
    finally:
        other.close()
        other.deleteLater()


def test_paste_an_image_from_another_application(open_win):
    win = open_win("plain_text")
    image = QImage(40, 20, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.red)
    mime = QMimeData()
    mime.setImageData(image)
    QApplication.clipboard().setMimeData(mime)
    assert win.paste_action.isEnabled()
    assert win.paste()
    infos = win.session.doc[0].get_image_info()
    assert len(infos) == 1
    sel = win.page_view.selection
    assert len(sel) == 1 and sel[0].kind is Kind.IMAGE


def test_paste_with_nothing_usable(open_win):
    win = open_win("plain_text")
    mime = QMimeData()
    mime.setData("application/x-something-else", b"not for us")   # (text pastes: G13)
    QApplication.clipboard().setMimeData(mime)
    assert not win.paste_action.isEnabled()
    assert not win.paste()
    assert not win.session.can_undo
