"""Phase 7: paragraph editing — finding paragraphs, re-wrapping, keeping styles."""

import shutil
import subprocess

import pymupdf
import pytest

from fixtures.make_fixtures import (
    PARA_CENTERED, PARA_HEADING, PARA_JUSTIFIED, PARA_LEFT, PARA_SPLIT,
)
from helpers import copy_fixture
from palimpsest.core import objects as O
from palimpsest.core import paragraph as P
from palimpsest.core.paragraph import Align
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import TextEditError


@pytest.fixture
def para_session(pdfs, tmp_path):
    return DocumentSession.open(copy_fixture(pdfs["paragraphs"], tmp_path))


def line_starting(s, prefix):
    return next(o for o in O.text_objects(s, 0) if o.text.startswith(prefix))


def page_lines(s):
    return [line for line in s.doc[0].get_text().splitlines() if line.strip()]


def render(s, clip=None):
    return s.doc[0].get_pixmap(dpi=72, clip=clip)


def same(a, b) -> bool:
    return a.samples == b.samples


def spans_of(s, word):
    found = []
    for block in s.doc[0].get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                if word in span["text"]:
                    found.append(span)
    return found


# ------------------------------------------------------------------ finding

def test_paragraphs_are_found(para_session):
    s = para_session
    sizes = {PARA_HEADING: 1, PARA_LEFT[:20]: 4, PARA_JUSTIFIED[:20]: 3,
             PARA_CENTERED[:20]: 2, PARA_SPLIT[0][:20]: 1, PARA_SPLIT[1][:20]: 2}
    for prefix, count in sizes.items():
        first = line_starting(s, prefix)
        members = P.find_paragraph(s, first)
        assert len(members) == count, prefix
        # Any line of the paragraph finds the same paragraph.
        for member in members:
            assert [m.index for m in P.find_paragraph(s, member)] == \
                [m.index for m in members]


def test_paragraph_text_and_alignment(para_session):
    s = para_session
    cases = [(PARA_LEFT, Align.LEFT), (PARA_JUSTIFIED, Align.JUSTIFY),
             (PARA_CENTERED, Align.CENTER), (PARA_SPLIT[1], Align.LEFT)]
    for text, align in cases:
        para = P.read_paragraph(s, line_starting(s, text[:20]))
        assert para.text == text
        assert para.align is align, text
    justified = P.read_paragraph(s, line_starting(s, PARA_JUSTIFIED[:20]))
    assert justified.indent == pytest.approx(18, abs=0.5)
    assert justified.right - justified.left == pytest.approx(300, abs=0.5)
    assert justified.pitch == pytest.approx(13.5, abs=0.05)


def test_unchanged_text_changes_nothing(para_session):
    s = para_session
    obj = line_starting(s, PARA_LEFT[:20])
    plan = P.replace_paragraph(s, obj, PARA_LEFT + "  ")
    assert plan.rewritten == 0
    assert not s.can_undo


# ------------------------------------------------------------------ editing

@pytest.mark.parametrize("text, change", [
    (PARA_LEFT, ("change", "rewrite")),
    (PARA_LEFT, ("Paragraph editing", "Editing")),
    (PARA_JUSTIFIED, ("Justified", "Fully justified")),
    (PARA_SPLIT[1], ("follows", "comes after it")),
])
def test_edit_and_revert_renders_identically(para_session, text, change):
    s = para_session
    before = render(s)
    obj = line_starting(s, text[:20])
    plan = P.replace_paragraph(s, obj, text.replace(*change))
    assert plan.rewritten >= 1
    assert text.replace(*change).split()[-1] in s.doc[0].get_text()
    edited = line_starting(s, text.replace(*change)[:12])
    P.replace_paragraph(s, edited, text)
    assert same(render(s), before)


def test_lines_after_the_change_rewrap_and_earlier_ones_stay(para_session):
    s = para_session
    obj = line_starting(s, PARA_LEFT[:20])
    first_line = obj.bbox
    clip = pymupdf.Rect(0, 0, 595, first_line[3] + 1)
    top = render(s, clip)
    new = PARA_LEFT.replace("same width", "very same width as before")
    plan = P.replace_paragraph(s, obj, new)
    assert plan.rewritten < plan.new_lines            # the first line was kept
    assert same(render(s, clip), top)
    text = " ".join(page_lines(s))
    assert new in text


def test_bold_word_keeps_its_font_when_it_moves(para_session):
    s = para_session
    obj = line_starting(s, PARA_LEFT[:20])
    new = PARA_LEFT.replace("This one has", "This rather longer one has")
    P.replace_paragraph(s, obj, new)
    spans = spans_of(s, "important")
    assert spans and all("Bold" in span["font"] for span in spans)
    assert not any("Bold" in sp["font"] for sp in spans_of(s, "rather"))
    assert new in " ".join(page_lines(s))


def test_growing_paragraph_adds_lines_at_the_pitch(para_session):
    s = para_session
    obj = line_starting(s, PARA_SPLIT[1][:20])
    extra = " It now goes on with a further sentence, long enough for another line."
    plan = P.replace_paragraph(s, obj, PARA_SPLIT[1] + extra)
    assert plan.old_lines == 2 and plan.new_lines >= 3
    lines = [o for o in O.text_objects(s, 0) if o.bbox[1] > obj.bbox[1] - 1]
    bottoms = sorted(o.bbox[3] for o in lines)
    steps = [b - a for a, b in zip(bottoms, bottoms[1:])]
    assert all(step == pytest.approx(14, abs=0.2) for step in steps)
    assert (PARA_SPLIT[1] + extra) in " ".join(page_lines(s))
    # The paragraph above it is untouched and still separate.
    assert PARA_SPLIT[0] in page_lines(s)


def test_shrinking_paragraph_removes_lines(para_session):
    s = para_session
    obj = line_starting(s, PARA_LEFT[:20])
    plan = P.replace_paragraph(s, obj, "Short now.")
    assert (plan.old_lines, plan.new_lines) == (4, 1)
    text = page_lines(s)
    assert "Short now." in text
    assert not any("bold word" in line for line in text)


def test_justified_lines_reach_the_margin(para_session):
    s = para_session
    obj = line_starting(s, PARA_JUSTIFIED[:20])
    new = PARA_JUSTIFIED.replace("Justified text", "Text set justified")
    P.replace_paragraph(s, obj, new)
    para = P.read_paragraph(s, line_starting(s, "Text set"))
    assert para.text == new
    assert para.align is Align.JUSTIFY
    for end in para.ends[:-1]:
        assert end == pytest.approx(para.right, abs=0.6)
    assert para.ends[-1] < para.right - 20               # the last line is natural
    assert para.indent == pytest.approx(18, abs=0.5)


def test_centred_lines_stay_centred(para_session):
    s = para_session
    obj = line_starting(s, PARA_CENTERED[:20])
    centre = (obj.bbox[0] + obj.bbox[2]) / 2
    P.replace_paragraph(s, obj, PARA_CENTERED.replace("short", "rather short"))
    members = P.find_paragraph(s, line_starting(s, "A rather"))
    assert len(members) == 2
    for line in members:
        assert (line.bbox[0] + line.bbox[2]) / 2 == pytest.approx(centre, abs=0.6)


def test_hard_line_break_starts_a_new_indented_paragraph(para_session):
    s = para_session
    obj = line_starting(s, PARA_JUSTIFIED[:20])
    first, second = PARA_JUSTIFIED.split(" The first line")
    new = first + "\nThe first line" + second
    plan = P.replace_paragraph(s, obj, new)
    assert plan.new_lines >= 3
    lines = page_lines(s)
    start = next(i for i, line in enumerate(lines) if line.startswith("Justified"))
    after = next(i for i, line in enumerate(lines) if line.startswith("The first line"))
    assert after > start
    new_first = line_starting(s, "The first line")
    old_first = line_starting(s, "Justified")
    assert new_first.bbox[0] == pytest.approx(old_first.bbox[0], abs=0.5)   # indented


def test_missing_characters_use_a_fallback_font(para_session):
    s = para_session
    obj = line_starting(s, PARA_LEFT[:20])
    new = PARA_LEFT.replace("whole block", "whole Ω block")
    plan = P.replace_paragraph(s, obj, new)
    assert plan.substituted
    assert "Ω" in s.doc[0].get_text()


def test_one_undo_step(para_session):
    s = para_session
    before = render(s)
    obj = line_starting(s, PARA_LEFT[:20])
    P.replace_paragraph(s, obj, PARA_LEFT.replace("change", "rewrite completely"))
    assert s.undo_label == "Edit paragraph"
    s.undo()
    assert same(render(s), before)


def test_plan_does_not_change_the_page(para_session):
    s = para_session
    para = P.read_paragraph(s, line_starting(s, PARA_LEFT[:20]))
    plan = P.plan_paragraph_edit(para, PARA_LEFT + " And then a lot more words, enough "
                                 "to need at least one more line of text.")
    assert plan.new_lines == 5 and plan.old_lines == 4
    assert not s.can_undo


def test_saved_file_is_valid(para_session, tmp_path):
    s = para_session
    obj = line_starting(s, PARA_JUSTIFIED[:20])
    P.replace_paragraph(s, obj, PARA_JUSTIFIED.replace("book", "printed book"))
    out = tmp_path / "out.pdf"
    s.save(out)
    assert subprocess.run(["qpdf", "--check", str(out)],
                          capture_output=True).returncode == 0
    with pymupdf.open(out) as doc:
        assert "printed book" in " ".join(doc[0].get_text().split())


def test_word_hyphenated_across_lines_is_joined(tmp_path):
    path = tmp_path / "hyphen.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    lines = ["This line ends with a broken sen-", "tence that continues on the next",
             "line of the same paragraph here."]
    for i, line in enumerate(lines):
        page.insert_text((72, 100 + 14 * i), line, fontsize=11)
    doc.save(path)
    s = DocumentSession.open(path)
    para = P.read_paragraph(s, O.text_objects(s, 0)[0])
    assert "broken sentence that" in para.text
    P.replace_paragraph(s, O.text_objects(s, 0)[0], para.text.replace("This", "Now this"))
    text = " ".join(page_lines(s))
    assert "sentence" in text and "sen-" not in text


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice not installed")
def test_libreoffice_paragraph(tmp_path):
    html = tmp_path / "doc.html"
    html.write_text(
        '<html><body style="font-family: Liberation Serif; font-size: 12pt">'
        '<p style="text-align: justify">Justified text written by LibreOffice Writer '
        "stretches the spaces between the words of every line except the last one, "
        "which keeps its natural spacing. This paragraph is long enough to wrap over "
        "several lines of the page.</p></body></html>")
    result = subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir",
                             str(tmp_path), str(html)], capture_output=True, timeout=120)
    pdf = tmp_path / "doc.pdf"
    if result.returncode or not pdf.exists():
        pytest.skip("LibreOffice could not convert")
    s = DocumentSession.open(pdf)
    obj = O.text_objects(s, 0)[0]
    para = P.read_paragraph(s, obj)
    assert para.align is Align.JUSTIFY and len(para.lines) >= 2
    new = para.text.replace("Justified text", "Fully justified text")
    P.replace_paragraph(s, obj, new)
    assert new in " ".join(page_lines(s))


def test_refuses_what_lines_refuse(pdfs, tmp_path):
    s = DocumentSession.open(copy_fixture(pdfs["text_type3"], tmp_path))
    obj = O.text_objects(s, 0)[0]
    assert P.check_paragraph(s, obj)
    with pytest.raises(TextEditError):
        P.replace_paragraph(s, obj, "new")
