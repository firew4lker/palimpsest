"""core.watermarks: detection, removal (render-compared with clean pages), previews."""

import io
import subprocess

import pikepdf
import pymupdf
import pytest

from fixtures.make_fixtures import WATERMARK_PAGES, _text_doc
from helpers import copy_fixture
from palimpsest.core import watermarks as W
from palimpsest.core.session import DocumentSession
from palimpsest.core.watermarks import Source

WATERMARK_FIXTURES = {
    "wm_annotation": Source.ANNOTATION,
    "wm_artifact": Source.ARTIFACT,
    "wm_ocg": Source.LAYER,
    "wm_xobject": Source.XOBJECT,
    "wm_repeated_text": Source.TEXT,
}
CLEAN_FIXTURES = ["plain_text", "ten_pages", "images", "subset_font", "rotated_pages",
                  "shared_logo"]


@pytest.fixture
def open_copy(pdfs, tmp_path):
    sessions = []

    def opener(name_or_path):
        if name_or_path in pdfs:
            path = copy_fixture(pdfs[name_or_path], tmp_path)
        else:
            path = name_or_path  # built by the test itself, already a private copy
        session = DocumentSession.open(path)
        sessions.append(session)
        return session

    yield opener
    for session in sessions:
        session.close()


def render(page, scale=1.0):
    return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)


def differing_share(a, b) -> float:
    """Share of pixels that differ noticeably between two same-size renderings."""
    assert (a.width, a.height) == (b.width, b.height)
    sa, sb = a.samples, b.samples
    differ = sum(1 for i in range(0, len(sa), 3)
                 if abs(sa[i] - sb[i]) + abs(sa[i + 1] - sb[i + 1]) + abs(sa[i + 2] - sb[i + 2]) > 24)
    return differ / (a.width * a.height)


CLEAN = _text_doc(WATERMARK_PAGES)


def assert_matches_clean(session):
    for index in range(WATERMARK_PAGES):
        share = differing_share(render(session.doc[index]), render(CLEAN[index]))
        assert share < 0.0005, f"page {index + 1}: {share:.4%} of pixels differ from clean"


# ----------------------------------------------------------------- detection

@pytest.mark.parametrize("name, source", WATERMARK_FIXTURES.items())
def test_watermark_detected(open_copy, name, source):
    s = open_copy(name)
    confident = [c for c in W.detect(s) if c.confident]
    assert [c.source for c in confident] == [source]
    assert confident[0].pages == list(range(WATERMARK_PAGES))
    assert confident[0].reasons


@pytest.mark.parametrize("name", CLEAN_FIXTURES)
def test_no_confident_candidates_in_clean_documents(open_copy, name):
    s = open_copy(name)
    assert not [c for c in W.detect(s) if c.confident]


def test_repeated_logo_offered_but_not_preselected(open_copy):
    s = open_copy("shared_logo")
    cands = W.detect(s)
    assert [(c.source, c.confident) for c in cands] == [(Source.IMAGE, False)]


@pytest.mark.parametrize("name, hidden_text", [
    ("wm_ocg", "WATERMARK"), ("wm_xobject", "SAMPLE"), ("wm_artifact", "DRAFT")])
def test_structural_watermark_text_not_listed_twice(open_copy, name, hidden_text):
    s = open_copy(name)
    assert not [c for c in W.detect(s) if hidden_text in c.title]


def test_single_page_rotated_large_text(open_copy):
    s = open_copy("overlap")
    cands = W.detect(s)
    assert len(cands) == 1 and cands[0].confident
    assert "CONFIDENTIAL" in cands[0].title
    assert "rotated" in cands[0].reasons and "large" in cands[0].reasons


def test_repeated_footer_is_low_confidence(open_copy, tmp_path):
    doc = _text_doc(3)
    for page in doc:
        page.insert_text((72, page.rect.height - 30), "ACME Corp — internal use only",
                         fontsize=9)
    path = tmp_path / "footer.pdf"
    doc.save(path)
    s = open_copy(path)
    cands = W.detect(s)
    assert [(c.source, c.confident) for c in cands] == [(Source.TEXT, False)]
    assert cands[0].reasons == ["repeated header/footer"]


def test_named_property_artifact(open_copy, tmp_path):
    """Acrobat style: /Artifact /MC0 BDC with /MC0 in the page's /Properties."""
    data = _text_doc(2).tobytes()
    with pikepdf.open(io.BytesIO(data)) as pdf:
        props = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Pagination,
                                                     Subtype=pikepdf.Name.Watermark))
        font = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        for page in pdf.pages:
            res = page.obj.Resources
            res.Properties = pikepdf.Dictionary(MC0=props)
            res.Font.FWm = font
            page.contents_add(pikepdf.Stream(
                pdf, b"/Artifact /MC0 BDC BT /FWm 50 Tf 100 400 Td (TOP SECRET) Tj ET EMC"))
        path = tmp_path / "named.pdf"
        pdf.save(path)
    s = open_copy(path)
    cands = [c for c in W.detect(s) if c.confident]
    assert [c.source for c in cands] == [Source.ARTIFACT]
    W.remove(s, cands)
    assert all("TOP SECRET" not in page.get_text() for page in s.doc)


def test_progress_reported(open_copy):
    s = open_copy("ten_pages")
    calls = []
    W.detect(s, lambda done, total: calls.append((done, total)))
    assert calls[0] == (0, 10) and calls[-1] == (10, 10)


# ------------------------------------------------------------------- removal

@pytest.mark.parametrize("name", WATERMARK_FIXTURES)
def test_removal_matches_clean_document(open_copy, name):
    s = open_copy(name)
    report = W.remove(s, [c for c in W.detect(s) if c.confident])
    assert report.removed == 1 and not report.skipped
    assert_matches_clean(s)
    assert not [c for c in W.detect(s) if c.confident]


@pytest.mark.parametrize("name", WATERMARK_FIXTURES)
def test_removed_watermark_gone_from_saved_file(open_copy, name):
    s = open_copy(name)
    W.remove(s, [c for c in W.detect(s) if c.confident])
    s.save()
    assert subprocess.run(["qpdf", "--check", str(s.path)], capture_output=True).returncode == 0
    with pymupdf.open(s.path) as doc:
        for page in doc:
            text = page.get_text()
            assert not any(word in text for word in ("DRAFT", "WATERMARK", "SAMPLE",
                                                     "CONFIDENTIAL"))
            assert "quick brown fox" in text
            assert not list(page.annots())


def test_removal_is_one_undo_step(open_copy):
    s = open_copy("wm_repeated_text")
    W.remove(s, [c for c in W.detect(s) if c.confident])
    assert s.undo_label == "Remove watermark"
    s.undo()
    assert all("CONFIDENTIAL" in page.get_text() for page in s.doc)
    assert not s.can_undo


def test_remove_several(open_copy):
    s = open_copy("shared_logo")
    doc_cands = W.detect(s)
    W.remove(s, doc_cands)  # including the unticked logo
    assert all(not page.get_image_info() for page in s.doc)


def test_removing_nothing_does_nothing(open_copy):
    s = open_copy("wm_ocg")
    assert W.remove(s, []).removed == 0
    assert not s.can_undo


# ------------------------------------------------------------------- preview

def test_preview_before_and_after(open_copy):
    s = open_copy("wm_xobject")
    cand = [c for c in W.detect(s) if c.confident][0]
    before, after = W.preview(s, cand, 0.5)
    assert (before.width, before.height) == (after.width, after.height)
    assert before.samples != after.samples
    clean = render(CLEAN[0], 0.5)
    assert after.samples == clean.samples or differing_share(
        pymupdf.Pixmap(pymupdf.csRGB, after.width, after.height, after.samples, False),
        clean) < 0.0005
    # The preview never touches the real document.
    assert "SAMPLE" in s.doc[0].get_text()
    assert not s.can_undo
