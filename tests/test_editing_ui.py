"""Phase 2 UI: page operations, undo/redo, save, unsaved-changes prompts."""

import json

import pytest
from PySide6.QtCore import QByteArray, QMimeData, QUrl

from fixtures.make_fixtures import TEN_PAGES_COUNT
from helpers import copy_fixture, labels_of, numbered, page_labels
from palimpsest.ui.thumbnails import PAGES_MIME

ALL = list(range(1, TEN_PAGES_COUNT + 1))


@pytest.fixture
def ten_path(pdfs, tmp_path):
    return copy_fixture(pdfs["ten_pages"], tmp_path)


@pytest.fixture
def win(window, ten_path):
    """Main window with a copy of the ten-page fixture open."""
    errors = []
    window._show_error = lambda title, msg: errors.append((title, msg))
    window.errors = errors
    assert window.open_file(ten_path)
    return window


def labels(win):
    return page_labels(win.session.doc)


def test_delete_selected_pages(win):
    win.thumbnails.select_pages([1, 2, 5], current=1)
    win.delete_pages_action.trigger()
    assert labels(win) == numbered(1, 4, 5, 7, 8, 9, 10)
    assert win.page_view.page_count == 7
    assert win.thumbnails.model().rowCount() == 7
    assert win.page_box.maximum() == 7
    assert win.page_view.current_page == 1
    assert win.isWindowModified()
    assert win.save_action.isEnabled()
    assert win.undo_action.text() == "&Undo Delete 3 pages"


def test_delete_current_page_without_selection(win):
    win.page_view.go_to_page(4)
    win.thumbnails.clearSelection()
    win.delete_pages_action.trigger()
    assert labels(win) == numbered(1, 2, 3, 4, 6, 7, 8, 9, 10)


def test_delete_everything_shows_error(win):
    win.thumbnails.select_pages(list(range(TEN_PAGES_COUNT)))
    win.delete_pages_action.trigger()
    assert win.errors and "at least one page" in win.errors[0][1]
    assert win.session.page_count == TEN_PAGES_COUNT


def test_undo_redo_actions(win):
    win.thumbnails.select_pages([0])
    win.delete_pages_action.trigger()
    win.undo_action.trigger()
    assert labels(win) == numbered(*ALL)
    assert not win.isWindowModified()
    assert not win.undo_action.isEnabled()
    assert win.redo_action.text() == "&Redo Delete 1 page"
    win.redo_action.trigger()
    assert labels(win) == numbered(*ALL[1:])
    assert win.page_view.page_count == 9


def test_rotate_keeps_selection(win):
    win.thumbnails.select_pages([2, 3], current=2)
    win.rotate_right_action.trigger()
    assert [win.session.doc[i].rotation for i in (2, 3)] == [90, 90]
    assert win.thumbnails.selected_pages() == [2, 3]
    item = win.page_view._items[2]
    assert (item.boundingRect().width(), item.boundingRect().height()) == (842, 595)
    win.rotate_left_action.trigger()
    assert win.session.doc[2].rotation == 0


def test_move_up_down(win):
    win.thumbnails.select_pages([3], current=3)
    win.move_up_action.trigger()
    assert labels(win)[:5] == numbered(1, 2, 4, 3, 5)
    assert win.thumbnails.selected_pages() == [2]
    win.move_down_action.trigger()
    win.move_down_action.trigger()
    assert labels(win)[:5] == numbered(1, 2, 3, 5, 4)
    assert win.thumbnails.selected_pages() == [4]


def test_move_up_at_top_does_nothing(win):
    win.thumbnails.select_pages([0], current=0)
    win.move_up_action.trigger()
    assert labels(win) == numbered(*ALL)
    assert not win.session.can_undo


def test_drag_thumbnails_reorders(win):
    mime = QMimeData()
    mime.setData(PAGES_MIME, QByteArray(json.dumps([0, 1]).encode()))
    model = win.thumbnails.model()
    model.dropMimeData(mime, None, 6, 0, model.index(-1))
    assert labels(win)[:6] == numbered(3, 4, 5, 6, 1, 2)
    assert win.thumbnails.selected_pages() == [4, 5]


def test_drop_pdf_file_on_thumbnails_inserts(win, pdfs):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(pdfs["plain_text"]))])
    model = win.thumbnails.model()
    assert model.canDropMimeData(mime, None, 2, 0, model.index(-1))
    model.dropMimeData(mime, None, 2, 0, model.index(-1))
    assert win.session.page_count == TEN_PAGES_COUNT + 2
    assert win.thumbnails.selected_pages() == [2, 3]
    assert win.page_view.current_page == 2


def test_insert_pages_dialog_inserts_after_selection(win, pdfs):
    win._ask_open_path = lambda title: str(pdfs["plain_text"])
    win.thumbnails.select_pages([4], current=4)
    win.insert_pages_action.trigger()
    assert win.session.page_count == TEN_PAGES_COUNT + 2
    assert labels(win)[4:8] == ["Page 5", "Page 1", "Page 2", "Page 6"]


def test_insert_encrypted_file_asks_password(win, pdfs):
    from fixtures.make_fixtures import ENCRYPTED_USER_PW

    win._ask_password = lambda path, wrong: ENCRYPTED_USER_PW
    win.insert_pages_from([pdfs["encrypted"]], 0)
    assert win.session.page_count == TEN_PAGES_COUNT + 1


def test_insert_bad_file_reports_error(win, tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_text("nope")
    win.insert_pages_from([bad], 0)
    assert win.errors
    assert not win.session.can_undo


def test_extract_pages_dialog(win, tmp_path):
    out = tmp_path / "out.pdf"
    win._ask_save_path = lambda title, suggestion: str(out)
    win.thumbnails.select_pages([0, 9])
    win.extract_pages_action.trigger()
    assert labels_of(out) == numbered(1, 10)
    assert not win.isWindowModified()


def test_save_writes_file(win, ten_path):
    assert not win.save_action.isEnabled()
    win.thumbnails.select_pages([0])
    win.delete_pages_action.trigger()
    win.save_action.trigger()
    assert labels_of(ten_path) == numbered(*ALL[1:])
    assert not win.isWindowModified()
    assert not win.save_action.isEnabled()
    assert win.page_view.page_count == 9


def test_save_as(win, tmp_path, ten_path):
    target = tmp_path / "renamed.pdf"
    win._ask_save_path = lambda title, suggestion: str(target)
    win.thumbnails.select_pages([0])
    win.delete_pages_action.trigger()
    assert win.save_as()
    assert win.session.path == target.resolve()
    assert win.windowTitle().startswith("renamed.pdf")
    assert labels_of(ten_path) == numbered(*ALL)
    assert win._recent_files()[0] == str(target.resolve())


def _modify(win):
    win.thumbnails.select_pages([0])
    win.rotate_right_action.trigger()


def test_close_with_changes_cancel(win):
    _modify(win)
    win._ask_save_changes = lambda name: "cancel"
    assert not win.close_document()
    assert win.session is not None


def test_close_with_changes_discard(win, ten_path):
    _modify(win)
    win._ask_save_changes = lambda name: "discard"
    assert win.close_document()
    assert win.session is None
    with __import__("pymupdf").open(ten_path) as doc:
        assert doc[0].rotation == 0


def test_close_with_changes_save(win, ten_path):
    _modify(win)
    win._ask_save_changes = lambda name: "save"
    assert win.close_document()
    with __import__("pymupdf").open(ten_path) as doc:
        assert doc[0].rotation == 90


def test_window_close_cancelled_keeps_window(win, qapp):
    _modify(win)
    win._ask_save_changes = lambda name: "cancel"
    win.close()
    qapp.processEvents()
    assert win.isVisible()


def test_open_other_file_asks_about_changes(win, pdfs):
    _modify(win)
    asked = []
    win._ask_save_changes = lambda name: asked.append(name) or "cancel"
    assert not win.open_file(pdfs["plain_text"])
    assert asked == ["ten_pages.pdf"]
    assert win.session.page_count == TEN_PAGES_COUNT


def test_unmodified_close_does_not_ask(win):
    win._ask_save_changes = lambda name: pytest.fail("should not ask")
    assert win.close_document()


def test_delete_disabled_for_single_page(window, pdfs):
    window.open_file(pdfs["subset_font"])
    assert window.session.page_count == 1
    assert not window.delete_pages_action.isEnabled()
