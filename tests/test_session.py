"""core.session: opening, passwords, page sizes, rendering."""

import pytest

from fixtures.make_fixtures import ENCRYPTED_USER_PW, MANY_PAGES_COUNT
from palimpsest.core.session import DocumentError, DocumentSession, PasswordRequired


def test_open_and_page_count(pdfs):
    session = DocumentSession.open(pdfs["many_pages"])
    assert session.page_count == MANY_PAGES_COUNT
    assert session.page_size(0) == (595.0, 842.0)
    session.close()


def test_rotated_page_sizes_are_display_sizes(pdfs):
    session = DocumentSession.open(pdfs["rotated_pages"])
    assert [session.page_size(i) for i in range(4)] == [
        (595.0, 842.0), (842.0, 595.0), (595.0, 842.0), (842.0, 595.0)]
    assert session.max_page_width == 842.0
    session.close()


def test_render_page_dimensions(pdfs):
    session = DocumentSession.open(pdfs["plain_text"])
    page = session.render_page(0, 2.0)
    assert (page.width, page.height) == (1190, 1684)
    assert page.stride == page.width * 3
    assert len(page.samples) == page.stride * page.height
    session.close()


def test_missing_file(tmp_path):
    with pytest.raises(DocumentError):
        DocumentSession.open(tmp_path / "missing.pdf")


def test_corrupt_file(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_text("this is not a pdf")
    with pytest.raises(DocumentError):
        DocumentSession.open(bad)


def test_non_pdf_document_rejected(tmp_path):
    text = tmp_path / "notes.txt"
    text.write_text("PyMuPDF can open text files, but we only edit PDFs.\n")
    with pytest.raises(DocumentError, match="not a PDF"):
        DocumentSession.open(text)


def test_password_required(pdfs):
    with pytest.raises(PasswordRequired) as info:
        DocumentSession.open(pdfs["encrypted"])
    assert not info.value.wrong_password


def test_wrong_password(pdfs):
    with pytest.raises(PasswordRequired) as info:
        DocumentSession.open(pdfs["encrypted"], "nope")
    assert info.value.wrong_password


def test_right_password(pdfs):
    session = DocumentSession.open(pdfs["encrypted"], ENCRYPTED_USER_PW)
    assert session.page_count == 1
    session.close()
