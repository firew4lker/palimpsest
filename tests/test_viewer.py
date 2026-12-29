"""Phase 1 viewer: opening, navigation, zoom, thumbnails, recent files."""

import time

from PySide6.QtCore import QMimeData, QUrl

from conftest import process_until, settle
from fixtures.make_fixtures import ENCRYPTED_USER_PW, MANY_PAGES_COUNT
from palimpsest.ui.main_window import MainWindow, pdf_paths_from_mime
from palimpsest.ui.page_view import BASE_SCALE, PAGE_GAP, FitMode


def test_open_file_shows_document(window, pdfs):
    assert window.open_file(pdfs["plain_text"])
    assert window.page_view.page_count == 2
    assert window.windowTitle().startswith("plain_text.pdf")
    assert window.page_count_label.text().strip() == "of 2"
    assert window.close_action.isEnabled()


def test_close_document(window, pdfs, qapp):
    window.open_file(pdfs["plain_text"])
    window.close_document()
    assert window.session is None
    assert window.page_view.page_count == 0
    assert window.windowTitle() == "Palimpsest"
    assert not window.close_action.isEnabled()


def test_open_error_is_reported(window, tmp_path):
    errors = []
    window._show_error = lambda title, msg: errors.append(title)
    bad = tmp_path / "bad.pdf"
    bad.write_text("garbage")
    assert not window.open_file(bad)
    assert errors and "bad.pdf" in errors[0]
    assert window.session is None


def test_password_prompt_retries(window, pdfs):
    answers = iter(["wrong", ENCRYPTED_USER_PW])
    asked = []

    def ask(path, wrong):
        asked.append(wrong)
        return next(answers)

    window._ask_password = ask
    assert window.open_file(pdfs["encrypted"])
    assert asked == [False, True]


def test_password_prompt_cancel(window, pdfs):
    window._ask_password = lambda path, wrong: None
    assert not window.open_file(pdfs["encrypted"])
    assert window.session is None


def test_only_visible_pages_are_rendered(window, pdfs, qapp):
    window.open_file(pdfs["many_pages"])
    settle(qapp, 0.5)
    view = window.page_view
    assert 1 <= view.render_count <= 6
    assert all(i < 6 for i in view.cached_pages)


def test_go_to_page_scrolls_and_renders_there(window, pdfs, qapp):
    window.open_file(pdfs["many_pages"])
    view = window.page_view
    view.go_to_page(250)
    assert process_until(qapp, lambda: 250 in view.cached_pages)
    assert view.current_page == 250
    assert window.page_box.value() == 251
    visible = view.mapToScene(view.viewport().rect()).boundingRect()
    assert visible.top() <= view._tops[250] <= visible.bottom()


def test_page_box_navigates(window, pdfs, qapp):
    window.open_file(pdfs["many_pages"])
    window.page_box.setValue(42)
    assert window.page_view.current_page == 41


def test_next_prev_actions(window, pdfs):
    window.open_file(pdfs["many_pages"])
    assert not window.prev_page_action.isEnabled()
    window.next_page_action.trigger()
    assert window.page_view.current_page == 1
    window.prev_page_action.trigger()
    assert window.page_view.current_page == 0
    window.last_page_action.trigger()
    assert window.page_view.current_page == MANY_PAGES_COUNT - 1
    assert not window.next_page_action.isEnabled()


def test_fit_width(window, pdfs, qapp):
    window.open_file(pdfs["plain_text"])
    view = window.page_view
    view.set_fit_mode(FitMode.WIDTH)
    expected = view.viewport().width() / ((595 + 2 * PAGE_GAP) * BASE_SCALE)
    assert abs(view.zoom - expected) < 1e-6
    assert window.zoom_box.currentText() == "Fit Width"
    # Fit width follows window resizes.
    window.resize(1400, 800)
    qapp.processEvents()
    expected = view.viewport().width() / ((595 + 2 * PAGE_GAP) * BASE_SCALE)
    assert abs(view.zoom - expected) < 1e-6


def test_fit_page_shows_whole_page(window, pdfs, qapp):
    window.open_file(pdfs["plain_text"])
    view = window.page_view
    view.set_fit_mode(FitMode.PAGE)
    page_px_height = (842 + 2 * PAGE_GAP) * view.zoom * BASE_SCALE
    assert page_px_height <= view.viewport().height() + 1


def test_zoom_in_out_and_box(window, pdfs, qapp):
    window.open_file(pdfs["plain_text"])
    view = window.page_view
    window.actual_size_action.trigger()
    assert view.zoom == 1.0
    assert window.zoom_box.currentText() == "100%"
    window.zoom_in_action.trigger()
    assert abs(view.zoom - 1.25) < 1e-9
    window.zoom_out_action.trigger()
    assert abs(view.zoom - 1.0) < 1e-9
    window._on_zoom_text("200%")
    assert abs(view.zoom - 2.0) < 1e-9
    window._on_zoom_text("not a number")
    assert abs(view.zoom - 2.0) < 1e-9
    window._on_zoom_text("10000")
    assert view.zoom == 4.0  # clamped


def test_rerender_after_zoom_is_sharp(window, pdfs, qapp):
    window.open_file(pdfs["plain_text"])
    view = window.page_view
    view.set_zoom(2.0)
    assert process_until(qapp, lambda: view._items[0].pixmap is not None
                         and view._items[0].pixmap.width()
                         == round(595 * 2.0 * BASE_SCALE * view.devicePixelRatioF()))


def test_thumbnails_are_lazy(window, pdfs, qapp):
    window.open_file(pdfs["many_pages"])
    model = window.thumbnails.thumbnail_model
    assert model.rowCount() == MANY_PAGES_COUNT
    assert process_until(qapp, lambda: model.render_count > 0)
    settle(qapp, 0.5)
    assert model.render_count < 30
    assert 0 in model.rendered_rows


def test_thumbnail_click_navigates(window, pdfs, qapp):
    window.open_file(pdfs["many_pages"])
    panel = window.thumbnails
    panel.setCurrentIndex(panel.model().index(10))
    assert window.page_view.current_page == 10


def test_scroll_updates_thumbnail_selection(window, pdfs, qapp):
    window.open_file(pdfs["many_pages"])
    window.page_view.go_to_page(30)
    qapp.processEvents()
    assert window.thumbnails.currentIndex().row() == 30


def test_rotated_pages_layout(window, pdfs, qapp):
    window.open_file(pdfs["rotated_pages"])
    items = window.page_view._items
    assert (items[1].boundingRect().width(), items[1].boundingRect().height()) == (842, 595)


def test_recent_files(window, pdfs, settings):
    window.open_file(pdfs["plain_text"])
    window.open_file(pdfs["images"])
    window.open_file(pdfs["plain_text"])
    recent = window._recent_files()
    assert recent[:2] == [str(pdfs["plain_text"].resolve()), str(pdfs["images"].resolve())]
    assert len(recent) == 2
    texts = [a.text() for a in window.recent_menu.actions() if a.text()]
    assert any("plain_text.pdf" in t for t in texts)
    # Persisted to settings: a new window sees the same list.
    other = MainWindow(settings)
    assert other._recent_files() == recent
    other.close()


def test_recent_files_capped(window, pdfs, tmp_path):
    for n in range(15):
        target = tmp_path / f"copy{n}.pdf"
        target.write_bytes(pdfs["plain_text"].read_bytes())
        window.open_file(target)
    assert len(window._recent_files()) == 10
    assert window._recent_files()[0].endswith("copy14.pdf")


def test_drop_mime_filters_pdfs(tmp_path):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(tmp_path / "a.txt")),
                  QUrl.fromLocalFile(str(tmp_path / "b.PDF")),
                  QUrl("https://example.com/c.pdf")])
    assert [p.name for p in pdf_paths_from_mime(mime)] == ["b.PDF"]


def test_large_document_opens_quickly(window, pdfs, qapp):
    start = time.perf_counter()
    window.open_file(pdfs["many_pages"])
    assert process_until(qapp, lambda: window.page_view.render_count > 0)
    assert time.perf_counter() - start < 2.0


def test_scrolling_through_large_document(window, pdfs, qapp):
    """Scroll the whole 500 pages; renders stay bounded and the cache stays small."""
    window.open_file(pdfs["many_pages"])
    view = window.page_view
    bar = view.verticalScrollBar()
    start = time.perf_counter()
    for value in range(0, bar.maximum() + 1, max(1, bar.maximum() // 50)):
        bar.setValue(value)
        qapp.processEvents()
    elapsed = time.perf_counter() - start
    assert elapsed < 5.0
    # Fast scrolling skips pages that were only passed over.
    assert view.render_count < MANY_PAGES_COUNT
    from palimpsest.ui.page_view import CACHE_BUDGET_BYTES
    assert view._cache_bytes <= CACHE_BUDGET_BYTES
