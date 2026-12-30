"""Phase 8: formatting selected text — bold, italic, font, size, colour, underline,
strikethrough; and keeping the styles PDF writers fake (stroked, slanted, bars)."""

import dataclasses
import shutil
import subprocess

import pymupdf
import pytest

from fixtures.make_fixtures import LINES, PARA_LEFT, STYLE_LINES
from helpers import copy_fixture
from palimpsest.core import formatting as F
from palimpsest.core import objects as O
from palimpsest.core import paragraph as P
from palimpsest.core import placement
from palimpsest.core import text_edit as T
from palimpsest.core.session import DocumentSession


def open_copy(pdfs, tmp_path, name):
    return DocumentSession.open(copy_fixture(pdfs[name], tmp_path))


def line_obj(s, text, page=0):
    return next(o for o in O.text_objects(s, page) if o.text == text)


def formats(s, text):
    return F.line_formats(T.read_line(s, line_obj(s, text)))


def styled(fmts, text, word, **changes):
    """``fmts`` with ``changes`` on the characters of ``word`` in ``text``."""
    i = text.index(word)
    return [dataclasses.replace(f, **changes) if i <= j < i + len(word) else f
            for j, f in enumerate(fmts)]


def render(s, page=0):
    return s.doc[page].get_pixmap(dpi=96).samples


def format_line(s, text, word, **changes):
    fmts = formats(s, text)
    plan = T.replace_text(s, line_obj(s, text), text, formats=styled(fmts, text, word,
                                                                      **changes))
    return fmts, plan


# ---------------------------------------------------------------- reading styles

def test_styles_that_pdf_writers_fake_are_read(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "text_styles")
    under = formats(s, STYLE_LINES[0])
    assert [f.underline for f in under] == [
        STYLE_LINES[0].index("underlined") <= i < STYLE_LINES[0].index("underlined") + 10
        for i in range(len(STYLE_LINES[0]))]
    assert all(f.bold for f in formats(s, STYLE_LINES[1]))           # fill + stroke
    assert all(f.italic for f in formats(s, STYLE_LINES[3]))         # slanted matrix
    struck = [f.strike for f in formats(s, STYLE_LINES[4])]
    assert struck.count(True) == len("struck out")
    assert not any(f.underline for f in formats(s, STYLE_LINES[5]))  # a table rule
    # The bars belong to their lines; the rule is a shape of its own.
    assert len(line_obj(s, STYLE_LINES[0]).decorations) == 1
    assert len(line_obj(s, STYLE_LINES[4]).decorations) == 1
    assert len(O.drawing_objects(s, 0)) == 1


def test_editing_keeps_faked_styles(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "text_styles")
    for text in STYLE_LINES[1:4]:
        T.replace_text(s, line_obj(s, text), text + " more")
    assert all(f.bold for f in formats(s, STYLE_LINES[1] + " more"))
    assert all(f.italic for f in formats(s, STYLE_LINES[3] + " more"))
    hidden = T.read_line(s, line_obj(s, STYLE_LINES[2] + " more"))
    assert {hidden.styles[g.style].render for g in hidden.glyphs} == {3}   # still invisible
    clip = pymupdf.Rect(line_obj(s, STYLE_LINES[2] + " more").bbox)
    pix = s.doc[0].get_pixmap(dpi=72, clip=clip)
    assert set(pix.samples) == {255}


def test_typing_inside_an_underlined_word_extends_the_bar(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "text_styles")
    old = line_obj(s, STYLE_LINES[0]).decorations[0]
    new_text = STYLE_LINES[0].replace("underlined", "under-the-lined")
    T.replace_text(s, line_obj(s, STYLE_LINES[0]), new_text)
    obj = line_obj(s, new_text)
    assert len(obj.decorations) == 1 and len(O.drawing_objects(s, 0)) == 1
    bar = pymupdf.Rect(obj.decorations[0].bbox)
    assert bar.width > pymupdf.Rect(old.bbox).width + 10
    fmts = formats(s, new_text)
    start = new_text.index("under-the-lined")
    assert all(f.underline for f in fmts[start:start + len("under-the-lined")])
    assert not fmts[0].underline and not fmts[-1].underline


# ------------------------------------------------------------- applying formats

CHANGES = {
    "bold": {"bold": True},
    "italic": {"italic": True},
    "colour": {"color": 0xCC2200},
    "size": {"size": 20.0},
    "underline": {"underline": True},
    "strike": {"strike": True},
    "font": {"family": "DejaVu Serif"},
    "several": {"bold": True, "italic": True, "underline": True, "color": 0x0044AA},
}


@pytest.mark.parametrize("fixture", ["plain_text", "subset_font"])
@pytest.mark.parametrize("change", CHANGES)
def test_format_reads_back_and_reverts_pixel_identically(pdfs, tmp_path, fixture, change):
    s = open_copy(pdfs, tmp_path, fixture)
    before = render(s)
    fmts, _plan = format_line(s, LINES[0], "brown fox", **CHANGES[change])
    assert s.doc[0].get_text().count(LINES[0]) == 1          # the text is unchanged
    assert formats(s, LINES[0]) == styled(fmts, LINES[0], "brown fox", **CHANGES[change])
    assert render(s) != before
    T.replace_text(s, line_obj(s, LINES[0]), LINES[0], formats=fmts)
    assert formats(s, LINES[0]) == fmts
    assert render(s) == before
    assert not O.drawing_objects(s, 0) and not line_obj(s, LINES[0]).decorations


def test_bold_uses_the_best_available_face(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "plain_text")
    serif = "Serif line in Times-Roman."                 # the page has no Times-Bold
    _f, plan = format_line(s, serif, "Serif", bold=True)
    assert plan.notes == ["Times-Bold (standard font)"] and not plan.substitutes
    (tmp_path / "b").mkdir()
    s = open_copy(pdfs, tmp_path / "b", "subset_font")
    _f, plan = format_line(s, LINES[0], "quick", bold=True)
    assert plan.notes == ["DejaVu Sans Bold (installed)"] and not plan.substitutes


def test_page_fonts_come_first(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "text_layout")
    text = "Total due: 1,200 EUR by Friday."
    bold_xref = next(x for x, _e, _t, base, *_r in s.doc[0].get_fonts(full=True)
                     if base == "Helvetica-Bold")
    _f, plan = format_line(s, text, "Total", bold=True)
    assert plan.notes == [] and not plan.substitutes
    line = T.read_line(s, line_obj(s, text))
    assert line.styles[line.glyphs[0].style].font_xref == bold_xref


def test_bold_and_italic_are_simulated_without_a_real_face(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "text_styles")
    text = STYLE_LINES[6]                               # "Zorgfont": installed nowhere
    _f, plan = format_line(s, text, "Rare", bold=True)
    assert plan.notes == ["bold simulated"]
    _f, plan = format_line(s, text, "line", italic=True)
    assert plan.notes == ["italic simulated"]
    line = T.read_line(s, line_obj(s, text))
    fmts = F.line_formats(line)
    assert all(f.bold for f in fmts[:4]) and not fmts[5].bold
    assert all(f.italic for f in fmts[10:14]) and not fmts[0].italic
    assert {line.styles[g.style].encoder.name for g in line.glyphs} == {"Zorgfont"}
    assert {line.styles[g.style].render for g in line.glyphs[:4]} == {2}
    # Editing the text later keeps the simulated styles.
    T.replace_text(s, line_obj(s, text), "Rarest font line here")
    fmts = formats(s, "Rarest font line here")
    assert all(f.bold for f in fmts[:6]) and all(f.italic for f in fmts[12:16])


def test_removing_a_simulated_style(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "text_styles")
    fmts = formats(s, STYLE_LINES[1])
    plain = [dataclasses.replace(f, bold=False) for f in fmts]
    T.replace_text(s, line_obj(s, STYLE_LINES[1]), STYLE_LINES[1], formats=plain)
    line = T.read_line(s, line_obj(s, STYLE_LINES[1]))
    assert {line.styles[g.style].render for g in line.glyphs} == {0}
    assert not any(f.bold for f in F.line_formats(line))


def test_new_text_continues_the_format_typed_with(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "plain_text")
    fmts = formats(s, LINES[0])
    new = LINES[0].replace("quick", "very quick")
    i = new.index("very ")
    red = dataclasses.replace(fmts[0], color=0xFF0000)
    new_fmts = fmts[:i] + [red] * 5 + fmts[i:]
    T.replace_text(s, line_obj(s, LINES[0]), new, formats=new_fmts)
    got = formats(s, new)
    assert [f.color for f in got[i:i + 5]] == [0xFF0000] * 5
    assert got[i + 5].color == 0 and got[0].color == 0


# --------------------------------------------------- underlines go with their text

def test_underline_moves_copies_and_deletes_with_its_text(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "plain_text")
    format_line(s, LINES[0], "brown", underline=True)
    obj = line_obj(s, LINES[0])
    assert len(obj.decorations) == 1 and not O.drawing_objects(s, 0)
    bar = pymupdf.Rect(obj.decorations[0].bbox)
    moved = placement.move_objects(s, [obj], 0, 100)
    assert len(moved) == 1 and len(moved[0].decorations) == 1
    assert pymupdf.Rect(moved[0].decorations[0].bbox).y0 == pytest.approx(bar.y0 + 100,
                                                                           abs=0.5)
    fragment = placement.copy_objects(s, moved)
    placement.paste(s, 0, fragment, (0, 200))
    assert sum(len(o.decorations) for o in O.text_objects(s, 0)
               if o.text == LINES[0]) == 2
    O.delete_objects(s, [o for o in O.text_objects(s, 0) if o.text == LINES[0]])
    assert not s.doc[0].get_drawings()


# ----------------------------------------------------------------- paragraphs

def test_formatting_part_of_a_paragraph(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "paragraphs")
    obj = next(o for o in O.text_objects(s, 0) if o.text.startswith("Paragraph editing"))
    para = P.read_paragraph(s, obj)
    before = render(s)
    fmts = F.paragraph_formats(para)
    assert fmts[para.text.index("important")].bold
    new = styled(fmts, para.text, "whole block", italic=True, underline=True)
    plan = P.replace_paragraph(s, obj, para.text, new)
    assert plan.rewritten >= 1 and plan.old_lines == plan.new_lines
    again = P.read_paragraph(s, next(o for o in O.text_objects(s, 0)
                                     if o.text.startswith("Paragraph editing")))
    assert again.text == para.text == PARA_LEFT
    got = F.paragraph_formats(again)
    i = again.text.index("whole block")
    assert all(f.italic and f.underline for f in got[i:i + len("whole block")])
    assert got[again.text.index("important")].bold and not got[0].italic
    P.replace_paragraph(s, next(o for o in O.text_objects(s, 0)
                                if o.text.startswith("Paragraph editing")), para.text, fmts)
    assert render(s) == before


def test_larger_text_pushes_the_lines_below_down(pdfs, tmp_path):
    s = open_copy(pdfs, tmp_path, "paragraphs")
    obj = next(o for o in O.text_objects(s, 0) if o.text.startswith("Paragraph editing"))
    para = P.read_paragraph(s, obj)
    second = para.lines[1].text.split()[1]
    bigger = styled(F.paragraph_formats(para), para.text, second, size=15.0)
    P.replace_paragraph(s, obj, para.text, bigger)
    again = P.read_paragraph(s, next(o for o in O.text_objects(s, 0)
                                     if o.text.startswith("Paragraph editing")))
    assert len(again.lines) == len(para.lines)          # still one paragraph
    assert again.baselines[0] == pytest.approx(para.baselines[0], abs=0.1)
    assert again.baselines[1] > para.baselines[1] + 1
    gaps = [b - a for a, b in zip(again.baselines[1:], again.baselines[2:])]
    assert all(g == pytest.approx(para.pitch, abs=0.2) for g in gaps)
    # Smaller text moves nothing.
    s2 = open_copy(pdfs, tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path,
                   "paragraphs")
    obj2 = next(o for o in O.text_objects(s2, 0) if o.text.startswith("Paragraph editing"))
    para2 = P.read_paragraph(s2, obj2)
    P.replace_paragraph(s2, obj2, para2.text,
                        styled(F.paragraph_formats(para2), para2.text, second, size=8.0))
    after = P.read_paragraph(s2, next(o for o in O.text_objects(s2, 0)
                                      if o.text.startswith("Paragraph editing")))
    assert after.baselines == pytest.approx(para2.baselines, abs=0.05)


def test_formatted_files_pass_qpdf(pdfs, tmp_path):
    if shutil.which("qpdf") is None:
        pytest.skip("qpdf not installed")
    s = open_copy(pdfs, tmp_path, "subset_font")
    format_line(s, LINES[0], "quick", bold=True, underline=True)
    format_line(s, LINES[1], "box", italic=True, family="DejaVu Serif", color=0x2255AA)
    format_line(s, LINES[2], "black", strike=True, size=18.0)
    out = tmp_path / "formatted.pdf"
    s.save(out)
    assert subprocess.run(["qpdf", "--check", str(out)],
                          capture_output=True).returncode == 0
    reopened = DocumentSession.open(out)
    assert formats(reopened, LINES[0])[LINES[0].index("quick")].bold
