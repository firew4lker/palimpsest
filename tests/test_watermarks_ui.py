"""Phase 4 UI: Tools ▸ Remove Watermarks and the review dialog."""

import pytest
from PySide6.QtCore import Qt

from fixtures.make_fixtures import WATERMARK_PAGES
from helpers import copy_fixture
from palimpsest.core import watermarks as W
from palimpsest.ui.dialogs.watermarks import WatermarkDialog


@pytest.fixture
def open_win(window, pdfs, tmp_path):
    def opener(name):
        window.infos, window.errors = [], []
        window._show_info = lambda title, msg: window.infos.append((title, msg))
        window._show_error = lambda title, msg: window.errors.append((title, msg))
        assert window.open_file(copy_fixture(pdfs[name], tmp_path))
        return window
    return opener


def test_remove_watermarks_flow(open_win):
    win = open_win("wm_repeated_text")
    shown = []

    def review(candidates):
        shown.extend(candidates)
        return [c for c in candidates if c.confident]

    win._review_watermarks = review
    win.remove_watermarks_action.trigger()
    assert shown and shown[0].confident
    assert all("CONFIDENTIAL" not in win.session.doc[i].get_text()
               for i in range(WATERMARK_PAGES))
    assert win.undo_action.text() == "&Undo Remove watermark"
    assert win.statusBar().currentMessage() == "Removed 1 watermark"
    assert win.isWindowModified()


def test_cancel_review_changes_nothing(open_win):
    win = open_win("wm_ocg")
    win._review_watermarks = lambda candidates: None
    win.remove_watermarks_action.trigger()
    assert not win.session.can_undo


def test_nothing_found_message(open_win):
    win = open_win("images")
    win._review_watermarks = lambda c: pytest.fail("should not review")
    win.remove_watermarks_action.trigger()
    assert win.infos and win.infos[0][0] == "No watermarks found"


def test_dialog_preselects_confident_items(open_win, qapp):
    win = open_win("shared_logo")
    session = win.session
    cands = W.detect(session)
    dialog = WatermarkDialog(session, cands, win)
    assert dialog.chosen() == []          # the logo is offered but not ticked
    assert not dialog.remove_button.isEnabled()
    dialog.list.item(0).setCheckState(Qt.CheckState.Checked)
    assert dialog.chosen() == cands
    assert dialog.remove_button.text() == "Remove 1"
    dialog.close()


def test_dialog_previews_and_select_buttons(open_win, qapp):
    win = open_win("wm_xobject")
    cands = W.detect(win.session)
    dialog = WatermarkDialog(win.session, cands, win)
    dialog.show()
    qapp.processEvents()
    assert not dialog.before.pixmap().isNull()
    assert not dialog.after.pixmap().isNull()
    assert dialog.before.pixmap().toImage() != dialog.after.pixmap().toImage()
    assert dialog.preview_caption.text() == "Page 1"
    dialog._check_all(False)
    assert dialog.chosen() == []
    dialog._check_all(True)
    assert len(dialog.chosen()) == len(cands)
    dialog.close()


def test_menu_disabled_without_document(window):
    assert not window.remove_watermarks_action.isEnabled()
