"""Phase 9 UI: Insert Image, resize handles, Image Size, Opacity, Arrange."""

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QDropEvent, QImage
from PySide6.QtTest import QTest

from conftest import process_until
from fixtures.make_fixtures import _square_png
from helpers import copy_fixture
from palimpsest.core import objects as O
from palimpsest.core import placement as PL
from palimpsest.core.objects import Kind
from palimpsest.ui.dialogs.image import ImageSizeDialog, OpacityDialog
from palimpsest.ui.page_view import resized_box

RED = (300, 200, 360, 260)


@pytest.fixture
def open_win(window, pdfs, tmp_path, qapp):
    def opener(name="layers"):
        window.infos, window.errors = [], []
        window._show_info = lambda title, msg: window.infos.append((title, msg))
        window._show_error = lambda title, msg: window.errors.append((title, msg))
        assert window.open_file(copy_fixture(pdfs[name], tmp_path))
        window.page_view.set_zoom(1.5)
        process_until(qapp, lambda: window.page_view.cached_pages)
        return window
    return opener


@pytest.fixture
def png_file(tmp_path):
    path = tmp_path / "square.png"
    path.write_bytes(_square_png((40, 200, 40), size=80))
    return path


def image_at(win, box, page=0):
    return next(o for o in O.page_objects(win.session, page) if o.kind is Kind.IMAGE
                and max(abs(a - b) for a, b in zip(o.display_bbox, box)) < 1)


def handle_pos(win, where):
    pv = win.page_view
    item = next(i for i, w in pv._handles if w == where)
    return pv.mapFromScene(item.scenePos())


def view_point(win, x, y, page=0):
    pv = win.page_view
    return pv.mapFromScene(pv._items[page].mapToScene(QPointF(x, y)))


# ------------------------------------------------------------------ insert image

def test_insert_image_from_the_menu(open_win, png_file):
    win = open_win()
    win._ask_image_path = lambda: str(png_file)
    win.insert_image_action.trigger()
    [img] = win.page_view.selection
    assert img.kind is Kind.IMAGE
    assert img.display_bbox == pytest.approx((170, 120, 230, 180), abs=0.01)
    assert win.session.undo_label == "Insert image"
    assert "Inserted square.png" in win.statusBar().currentMessage()
    assert len(win.page_view._handles) == 8


def test_insert_image_where_right_clicked(open_win, png_file):
    win = open_win()
    win.page_view.context_point = (0, QPointF(100, 50))
    try:
        assert win.insert_image(png_file)
    finally:
        win.page_view.context_point = None
    [img] = win.page_view.selection
    assert img.display_bbox == pytest.approx((70, 20, 130, 80), abs=0.01)


def test_formats_mupdf_lacks_are_converted(open_win, tmp_path):
    win = open_win()
    path = tmp_path / "picture.webp"
    image = QImage(30, 20, QImage.Format.Format_ARGB32)
    image.fill(QColor(10, 20, 200, 255))
    if not image.save(str(path), "WEBP"):
        pytest.skip("Qt can't write WebP here")
    assert win.insert_image(path)
    [img] = win.page_view.selection
    assert img.display_bbox[2] - img.display_bbox[0] == pytest.approx(22.5)


def test_an_unreadable_file_is_explained(open_win, tmp_path):
    win = open_win()
    path = tmp_path / "broken.png"
    path.write_bytes(b"nope")
    assert not win.insert_image(path)
    assert win.errors and "broken.png" in win.errors[-1][1]
    assert not win.session.can_undo


def test_dropping_image_files_on_the_page(open_win, png_file, tmp_path, qapp):
    win = open_win()
    second = tmp_path / "second.png"
    second.write_bytes(_square_png((200, 200, 0), size=40))
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(png_file)), QUrl.fromLocalFile(str(second))])
    target = view_point(win, 100, 100)
    pos = win.page_view.viewport().mapTo(win, target)
    event = QDropEvent(QPointF(pos), Qt.DropAction.CopyAction, mime,
                       Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    win.dropEvent(event)
    images = [o for o in O.page_objects(win.session, 0) if o.kind is Kind.IMAGE]
    assert len(images) == 4
    centres = {(round((o.display_bbox[0] + o.display_bbox[2]) / 2),
                round((o.display_bbox[1] + o.display_bbox[3]) / 2)) for o in images}
    # On the drop point, the second one stepped 16 pt along; the fixture's two stay.
    assert centres == {(100, 100), (116, 116), (330, 230), (50, 250)}


# ------------------------------------------------------------------------ resize

def test_handles_only_for_a_single_image(open_win):
    win = open_win()
    pv = win.page_view
    pv.set_selection([image_at(win, RED)])
    assert len(pv._handles) == 8 and pv.resizable is not None
    assert win.image_size_action.isEnabled()
    text = next(o for o in O.page_objects(win.session, 0) if o.kind is Kind.TEXT)
    pv.set_selection([text])
    assert not pv._handles and not win.image_size_action.isEnabled()
    pv.set_selection([image_at(win, RED), text])
    assert not pv._handles


def test_dragging_a_corner_keeps_the_proportions(open_win, qapp):
    win = open_win()
    pv = win.page_view
    pv.set_selection([image_at(win, RED)])
    start = handle_pos(win, (1, 1))
    QTest.mousePress(pv.viewport(), Qt.MouseButton.LeftButton, pos=start)
    for k in range(1, 5):
        QTest.mouseMove(pv.viewport(), start + QPoint(k * 9, k * 3))
    assert pv.is_resizing and "Size:" in win.statusBar().currentMessage()
    QTest.mouseRelease(pv.viewport(), Qt.MouseButton.LeftButton,
                       pos=start + QPoint(36, 12))
    [img] = pv.selection
    x0, y0, x1, y1 = img.display_bbox
    assert (x0, y0) == pytest.approx((300, 200), abs=0.01)
    assert x1 - x0 == pytest.approx(y1 - y0, abs=0.01)            # still square
    assert x1 - x0 == pytest.approx(60 + 36 / 1.5 / (96 / 72), abs=0.5)
    assert win.session.undo_label == "Resize image"
    win.undo_action.trigger()
    assert image_at(win, RED)


def test_escape_cancels_a_resize(open_win, qapp):
    win = open_win()
    pv = win.page_view
    pv.set_selection([image_at(win, RED)])
    start = handle_pos(win, (0.5, 1))
    QTest.mousePress(pv.viewport(), Qt.MouseButton.LeftButton, pos=start)
    for k in range(1, 4):
        QTest.mouseMove(pv.viewport(), start + QPoint(0, k * 10))
    QTest.keyClick(pv, Qt.Key.Key_Escape)
    QTest.mouseRelease(pv.viewport(), Qt.MouseButton.LeftButton, pos=start + QPoint(0, 30))
    assert not win.session.can_undo and not pv.is_resizing
    assert handle_pos(win, (0.5, 1)) == start                     # handles back


def test_resized_box_rules():
    box = QRectF(QPointF(0, 0), QPointF(100, 50))
    corner = resized_box(box, (1, 1), QPointF(200, 60))
    assert (corner.width(), corner.height()) == (200, 100)        # proportions kept
    free = resized_box(box, (1, 1), QPointF(200, 60), free=True)
    assert (free.width(), free.height()) == (200, 60)
    edge = resized_box(box, (0, 0.5), QPointF(-20, 999))
    assert (edge.left(), edge.right(), edge.height()) == (-20, 100, 50)
    centred = resized_box(box, (1, 0.5), QPointF(110, 0), centred=True)
    assert (centred.left(), centred.right()) == (-10, 110)
    tiny = resized_box(box, (1, 1), QPointF(-500, -500))
    assert tiny.left() == 0 and tiny.width() >= 1 and tiny.height() >= 1  # no flip


def test_image_size_dialog_command(open_win):
    win = open_win()
    win.page_view.set_selection([image_at(win, RED)])
    asked = []
    win._ask_image_size = lambda w, h: asked.append((w, h)) or (120.0, 30.0)
    assert win.image_size()
    assert asked == [pytest.approx((60, 60))]
    [img] = win.page_view.selection
    assert img.display_bbox == pytest.approx((300, 200, 420, 230), abs=0.01)


def test_image_size_dialog(qapp):
    dialog = ImageSizeDialog(72.0, 36.0, "mm")
    assert dialog.width_box.value() == pytest.approx(25.4)
    dialog.width_box.setValue(50.8)                               # height follows
    assert dialog.height_box.value() == pytest.approx(25.4)
    dialog.unit_box.setCurrentText("in")
    assert dialog.width_box.value() == pytest.approx(2.0)
    dialog.lock.setChecked(False)
    dialog.height_box.setValue(0.5)
    assert dialog.size == pytest.approx((144.0, 36.0))
    dialog.deleteLater()


# ----------------------------------------------------------------------- opacity

def test_opacity_command_previews_then_applies(open_win, qapp):
    win = open_win()
    pv = win.page_view
    pv.set_selection([image_at(win, RED)])
    seen = []

    def ask(current, preview):
        seen.append(current)
        preview(0.4)
        seen.append(pv._preview_item is not None)
        return 0.4

    win._ask_opacity = ask
    assert win.change_opacity()
    assert seen == [1.0, True]
    assert pv._preview_item is None                               # preview removed
    assert PL.opacity_of(win.session, pv.selection) == 0.4
    assert win.session.undo_label == "Change opacity"
    win._ask_opacity = lambda current, preview: seen.append(current) or None
    win.change_opacity()                                          # cancelled
    assert seen[-1] == 0.4 and win.session.undo_label == "Change opacity"


def test_opacity_dialog(qapp):
    calls = []
    dialog = OpacityDialog(0.75, calls.append)
    assert dialog.slider.value() == 75 and dialog.spin.value() == 75
    dialog.slider.setValue(30)
    assert dialog.spin.value() == 30 and dialog.opacity == 0.3
    QTest.qWait(300)
    assert calls and calls[-1] == 0.3
    dialog.deleteLater()


# ---------------------------------------------------------------------- arrange

def test_arrange_shortcuts_and_menu_state(open_win, qapp):
    win = open_win()
    pv = win.page_view
    [img] = PL.move_objects(win.session, [image_at(win, RED)], -220, -110)
    win._after_edit(None)
    pv.set_selection([img])
    win._update_arrange_actions()
    assert not win.bring_to_front_action.isEnabled()              # already on top
    assert win.send_to_back_action.isEnabled()
    pv.setFocus()
    QTest.keyClick(pv, Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.ControlModifier)
    assert win.session.undo_label == "Send backward"
    win._update_arrange_actions()
    assert win.bring_to_front_action.isEnabled()
    win.send_to_back_action.trigger()
    assert win.session.undo_label == "Send to back"
    win.bring_to_front_action.trigger()
    assert win.session.undo_label == "Bring to front"
    assert pv.selection and pv.selection[0].kind is Kind.IMAGE


def test_arrange_with_nothing_in_the_way_says_so(open_win):
    win = open_win()
    win.page_view.set_selection([image_at(win, RED)])
    assert not win.arrange("front")
    assert "Nothing overlapping" in win.statusBar().currentMessage()
    assert not win.session.can_undo


def test_object_commands_wait_while_editing_text(open_win):
    win = open_win()
    text = next(o for o in O.page_objects(win.session, 0) if o.kind is Kind.TEXT)
    assert win.edit_text(text)
    assert not win.opacity_action.isEnabled()
    assert not any(a.isEnabled() for a in win.arrange_actions.values())
    assert not win.insert_image_action.isEnabled()
