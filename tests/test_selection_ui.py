"""Phase 3 UI: hover, click/rubber-band selection, deleting objects."""

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest

from conftest import settle
from fixtures.make_fixtures import WATERMARK_PAGES
from helpers import copy_fixture
from palimpsest.core.objects import Kind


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
    """Viewport position of a point in page (display) coordinates."""
    view = win.page_view
    view.go_to_page(page)
    scene = view._items[page].mapToScene(QPointF(x, y))
    return view.mapFromScene(scene)


def click(win, page, x, y, modifier=Qt.KeyboardModifier.NoModifier):
    QTest.mouseClick(win.page_view.viewport(), Qt.MouseButton.LeftButton, modifier,
                     view_pos(win, page, x, y))


def center(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def test_click_selects_image(open_win):
    win = open_win("images")
    click(win, 0, 100, 120)
    sel = win.page_view.selection
    assert len(sel) == 1 and sel[0].kind is Kind.IMAGE
    assert win.statusBar().currentMessage() == "Image 300×200 px"
    assert win.delete_selection_action.isEnabled()
    assert len(win.page_view._selection_items) == 1


def test_click_empty_space_clears(open_win):
    win = open_win("images")
    click(win, 0, 100, 120)
    click(win, 0, 550, 800)
    assert win.page_view.selection == []
    assert not win.delete_selection_action.isEnabled()


def test_repeated_click_cycles_overlapping_objects(open_win):
    win = open_win("images")
    line = [o for o in win.page_view.objects_on_page(0) if "Text drawn" in o.text][0]
    x, y = center(line.hit_boxes[3])
    click(win, 0, x, y)
    first = win.page_view.selection[0]
    QTest.qWait(450)  # not a double-click
    click(win, 0, x, y)
    second = win.page_view.selection[0]
    assert first.kind is Kind.TEXT and second.kind is Kind.IMAGE


def test_ctrl_click_adds_and_removes(open_win):
    win = open_win("images")
    click(win, 0, 100, 120)
    click(win, 0, 100, 400, Qt.KeyboardModifier.ControlModifier)
    assert {o.kind for o in win.page_view.selection} == {Kind.IMAGE}
    assert len(win.page_view.selection) == 2
    assert win.statusBar().currentMessage() == "2 objects selected"
    click(win, 0, 100, 400, Qt.KeyboardModifier.ControlModifier)
    assert len(win.page_view.selection) == 1


def test_rubber_band_selects_objects_inside(open_win):
    win = open_win("images")
    viewport = win.page_view.viewport()
    start, end = view_pos(win, 0, 60, 330), view_pos(win, 0, 520, 460)
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    for t in (0.25, 0.5, 1.0):
        QTest.mouseMove(viewport, start + (end - start) * t)
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
    kinds = sorted(o.kind.value for o in win.page_view.selection)
    assert kinds == ["drawing", "image"]


def test_hover_outline(open_win, qapp):
    win = open_win("images")
    QTest.mouseMove(win.page_view.viewport(), view_pos(win, 0, 100, 120))
    qapp.processEvents()
    assert win.page_view._hover_obj is not None
    assert win.page_view._hover_obj.kind is Kind.IMAGE


def test_delete_key_deletes_selection(open_win):
    win = open_win("images")
    click(win, 0, 100, 120)
    win.page_view.setFocus()
    QTest.keyClick(win.page_view, Qt.Key.Key_Delete)
    assert len(win.session.doc[0].get_image_info()) == 1
    assert win.session.page_count == 1  # the page itself was not deleted
    assert win.isWindowModified()
    assert win.undo_action.text() == "&Undo Delete image"
    assert win.page_view.selection == []


def test_delete_key_in_thumbnails_deletes_pages(open_win):
    win = open_win("ten_pages")
    win.thumbnails.select_pages([2], current=2)
    win.thumbnails.setFocus()
    QTest.keyClick(win.thumbnails, Qt.Key.Key_Delete)
    assert win.session.page_count == 9


def test_escape_deselects(open_win):
    win = open_win("images")
    click(win, 0, 100, 120)
    QTest.keyClick(win.page_view, Qt.Key.Key_Escape)
    assert win.page_view.selection == []


def test_select_all_on_page(open_win):
    win = open_win("images")
    win.page_view.setFocus()
    win.select_all_action.trigger()
    assert len(win.page_view.selection) == 10


def test_delete_everywhere_action(open_win):
    win = open_win("shared_logo")
    logo = [o for o in win.page_view.objects_on_page(0) if o.kind is Kind.IMAGE][0]
    click(win, 0, *center(logo.display_bbox))
    assert "appears on 5 pages" in win.statusBar().currentMessage()
    win.delete_everywhere_action.trigger()
    assert all(not win.session.doc[i].get_image_info() for i in range(5))
    assert win.undo_action.text() == "&Undo Delete image on 5 pages"
    win.undo_action.trigger()
    assert all(win.session.doc[i].get_image_info() for i in range(5))


def test_delete_everywhere_repeated_text(open_win):
    win = open_win("wm_repeated_text")
    mark = [o for o in win.page_view.objects_on_page(0) if o.text == "CONFIDENTIAL"][0]
    win.page_view.set_selection([mark])
    win.delete_everywhere_action.trigger()
    assert all("CONFIDENTIAL" not in win.session.doc[i].get_text()
               for i in range(WATERMARK_PAGES))


def test_selection_on_rotated_page(open_win):
    win = open_win("rotated_pages")
    line = [o for o in win.page_view.objects_on_page(1) if "Rotation 90" in o.text][0]
    click(win, 1, *center(line.hit_boxes[0]))
    assert win.page_view.selection and win.page_view.selection[0] is line


def test_selection_cleared_after_undo(open_win):
    win = open_win("images")
    click(win, 0, 100, 120)
    win.delete_selection_action.trigger()
    click(win, 0, 100, 400)
    assert win.page_view.selection
    win.undo_action.trigger()
    assert win.page_view.selection == []
