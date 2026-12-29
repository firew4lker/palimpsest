"""Check that every generated fixture really has the property it exists to test."""

import pikepdf
import pymupdf
import pytest

from fixtures.make_fixtures import (
    ENCRYPTED_USER_PW, FIXTURES, LINES, MANY_PAGES_COUNT, WATERMARK_PAGES,
)


@pytest.mark.parametrize("name", [n for n in FIXTURES if n != "encrypted"])
def test_fixture_is_valid_pdf(pdfs, name):
    with pikepdf.open(pdfs[name]) as pdf:
        assert len(pdf.pages) > 0
    with pymupdf.open(pdfs[name]) as doc:
        assert doc.page_count > 0


def test_plain_text_is_extractable(pdfs):
    with pymupdf.open(pdfs["plain_text"]) as doc:
        text = doc[0].get_text()
    assert LINES[0] in text


def test_subset_font_is_embedded_subset(pdfs):
    with pymupdf.open(pdfs["subset_font"]) as doc:
        page = doc[0]
        fonts = page.get_fonts()
        assert any("+" in basefont and ext != "n/a"
                   for _xref, ext, _type, basefont, *_ in fonts)
        assert LINES[0] in page.get_text()


def test_images_page_has_two_images_and_a_drawing(pdfs):
    with pymupdf.open(pdfs["images"]) as doc:
        page = doc[0]
        assert len(page.get_image_info()) == 2
        assert page.get_drawings()


def test_shared_logo_uses_one_xref_everywhere(pdfs):
    with pymupdf.open(pdfs["shared_logo"]) as doc:
        xrefs = {img[0] for page in doc for img in page.get_images()}
        assert len(xrefs) == 1
        assert all(page.get_images() for page in doc)


def test_wm_annotation_has_stamp_on_every_page(pdfs):
    with pymupdf.open(pdfs["wm_annotation"]) as doc:
        assert doc.page_count == WATERMARK_PAGES
        for page in doc:
            types = [a.type[0] for a in page.annots()]
            assert pymupdf.PDF_ANNOT_STAMP in types


def test_wm_artifact_has_marked_watermark_content(pdfs):
    with pikepdf.open(pdfs["wm_artifact"]) as pdf:
        assert len(pdf.pages) == WATERMARK_PAGES
        for page in pdf.pages:
            ops = pikepdf.parse_content_stream(page)
            bdc = [operands for operands, op in ops if op == pikepdf.Operator("BDC")]
            assert any(o[0] == pikepdf.Name.Artifact
                       and o[1].get(pikepdf.Name.Subtype) == pikepdf.Name.Watermark
                       for o in bdc)
    with pymupdf.open(pdfs["wm_artifact"]) as doc:
        assert "DRAFT" in doc[0].get_text()


def test_wm_ocg_has_watermark_layer(pdfs):
    with pymupdf.open(pdfs["wm_ocg"]) as doc:
        names = [info["name"] for info in doc.get_ocgs().values()]
        assert "Watermark" in names
        assert "WATERMARK" in doc[0].get_text()


def test_wm_xobject_is_drawn_from_form_xobject(pdfs):
    with pymupdf.open(pdfs["wm_xobject"]) as doc:
        for page in doc:
            assert page.get_xobjects()
            assert "SAMPLE" in page.get_text()


def test_wm_repeated_text_on_every_page(pdfs):
    with pymupdf.open(pdfs["wm_repeated_text"]) as doc:
        assert all("CONFIDENTIAL" in page.get_text() for page in doc)


def test_rotated_pages(pdfs):
    with pymupdf.open(pdfs["rotated_pages"]) as doc:
        assert [page.rotation for page in doc] == [0, 90, 180, 270]


def test_encrypted_needs_password(pdfs):
    with pymupdf.open(pdfs["encrypted"]) as doc:
        assert doc.needs_pass
        assert not doc.authenticate("wrong")
        assert doc.authenticate(ENCRYPTED_USER_PW)
        assert LINES[0] in doc[0].get_text()


def test_many_pages_count(pdfs):
    with pymupdf.open(pdfs["many_pages"]) as doc:
        assert doc.page_count == MANY_PAGES_COUNT
