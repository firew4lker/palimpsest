"""core.text_edit / core.fonts: in-place text editing.

The central check is a round trip: change a word, change it back, and the page
must render exactly as before. That proves the rest of the line kept its glyph
positions, font, size, spacing, colour and stacking.
"""

import subprocess

import pymupdf
import pytest

from fixtures.make_fixtures import CUSTOM_ENCODING_TEXT, LAYOUT_COVER, LAYOUT_LINES, LINES
from helpers import copy_fixture
from palimpsest.core import fonts
from palimpsest.core import objects as O
from palimpsest.core import text_edit as T
from palimpsest.core.session import DocumentSession


@pytest.fixture
def open_copy(pdfs, tmp_path):
    sessions = []

    def opener(name):
        session = DocumentSession.open(copy_fixture(pdfs[name], tmp_path))
        sessions.append(session)
        return session

    yield opener
    for session in sessions:
        session.close()


def line(session, text, page=0):
    return next(o for o in O.text_objects(session, page) if o.text == text)


def texts(session, page=0):
    return [o.text for o in O.text_objects(session, page)]


def render(session, page=0, clip=None):
    return session.doc[page].get_pixmap(dpi=144, clip=clip)


def differing(a, b) -> int:
    sa, sb = a.samples, b.samples
    assert len(sa) == len(sb)
    n = a.n
    return sum(1 for i in range(0, len(sa), n)
               if sum(abs(sa[i + k] - sb[i + k]) for k in range(min(n, 3))) > 24)


def edit(session, old, new, page=0, fit=T.Fit.KEEP):
    return T.replace_text(session, line(session, old, page), new, fit)


# ------------------------------------------------------------- round trips

ROUND_TRIPS = [
    ("plain_text", 0, LINES[0], "brown", "red"),
    ("plain_text", 0, "Invoice total: 1,234.56 EUR · due 2027-01-31.", "1,234.56", "77.00"),
    ("plain_text", 0, "Serif line in Times-Roman.", "Serif", "Roman"),
    ("plain_text", 0, "Bold line in Helvetica-Bold.", "Bold", "Heavy"),
    ("subset_font", 0, LINES[0], "brown", "Ωμέγα"),      # through a fallback font
    ("rotated_pages", 1, "Rotation 90", "90", "ninety"),
    ("rotated_pages", 3, "Rotation 270", "270", "two-seventy"),
    ("overlap", 0, "Body line 0 sits under the watermark.", "under", "beneath"),
    ("text_layout", 0, LAYOUT_LINES[0], "condensed", "squeezed"),   # Tc + Tz
    ("text_layout", 0, LAYOUT_LINES[1], "kerned", "edited"),        # Tw + kerning
    ("text_layout", 0, LAYOUT_LINES[2], "sized", "scaled"),         # Tm-scaled, in a cm
    ("text_layout", 0, LAYOUT_LINES[3], "1,200", "98,765.43"),      # bold span
    ("text_layout", 0, LAYOUT_LINES[4], "Hidden", "Covered"),       # under a box
    ("text_layout", 0, LAYOUT_LINES[5], "half", "fully"),           # colour + opacity
    ("text_layout", 0, LAYOUT_LINES[6], "line", "row"),             # 45 degrees
    ("text_shared_block", 0, "First line in a block", "First", "Opening"),
    ("text_custom_encoding", 0, CUSTOM_ENCODING_TEXT, "bad", "BIG"),  # unused codes
]


@pytest.mark.parametrize("name, page, text, word, other", ROUND_TRIPS)
def test_edit_and_revert_is_pixel_identical(open_copy, name, page, text, word, other):
    s = open_copy(name)
    before = render(s, page)
    edited = text.replace(word, other, 1)
    edit(s, text, edited, page)
    assert edited in texts(s, page)
    edit(s, edited, text, page)
    assert text in texts(s, page)
    assert differing(before, render(s, page)) == 0


@pytest.mark.parametrize("name, page, text, word, other", ROUND_TRIPS)
def test_edit_changes_only_its_line(open_copy, name, page, text, word, other):
    s = open_copy(name)
    others = [t for t in texts(s, page) if t != text]
    edited = text.replace(word, other, 1)
    edit(s, text, edited, page)
    assert sorted(texts(s, page)) == sorted(others + [edited])
    # Reading order (unsorted extraction) is kept: the line stays where it was.
    order = [ln.strip() for ln in s.doc[page].get_text().splitlines() if ln.strip()]
    assert order.index(edited) == [ln.strip() for ln in
                                   DocumentSession.open(s.path).doc[page].get_text()
                                   .splitlines() if ln.strip()].index(text)


# ---------------------------------------------------------------- fonts

def test_original_font_reused_when_glyphs_allow(open_copy):
    s = open_copy("subset_font")
    fonts_before = {f[0] for f in s.doc[0].get_fonts(full=True)}
    plan = edit(s, LINES[0], "The quick brown fox jumps over the lazy cat.")
    assert plan.substitutes == []
    assert {f[0] for f in s.doc[0].get_fonts(full=True)} == fonts_before


def test_missing_glyph_uses_fallback_only_for_that_character(open_copy):
    s = open_copy("subset_font")
    plan = edit(s, LINES[0], "The quick brown fox jumps over the lazy døg€.")
    assert plan.substitutes == ["DejaVu Sans"]
    spans = [sp for b in s.doc[0].get_text("dict")["blocks"]
             for ln in b["lines"][:1] for sp in ln["spans"]]
    original = [sp["text"] for sp in spans if sp["font"] == "DejaVu Sans Book"]
    assert "The quick brown fox jumps over the lazy d" in "".join(original)


def test_standard_font_fallback_needs_no_embedding(open_copy):
    s = open_copy("plain_text")
    size = len(s.doc.tobytes())
    plan = edit(s, LINES[0], "The quick brown fox — ✓")
    assert "DejaVu Sans" in plan.substitutes[0]   # ✓ isn't in Helvetica
    assert "The quick brown fox — ✓" in texts(s)
    assert len(s.doc.tobytes()) - size < 30_000   # a subset, not a whole font


def test_several_scripts_each_get_a_font(open_copy):
    s = open_copy("plain_text")
    edit(s, LINES[0], "Fox Ωμέγα and ✓ done")
    assert "Fox Ωμέγα and ✓ done" in texts(s)


def test_fallback_order():
    # A standard font for the standard families: nothing to embed.
    assert fonts.fallback_font("Helvetica-Bold", 0, "Hi").base14 == "Helvetica-Bold"
    assert fonts.fallback_font("Times-Italic", 0, "Hi").base14 == "Times-Italic"
    # Otherwise the installed font of the same family, if there is one...
    dejavu = fonts.fallback_font("DejaVuSans", 4, "Hi")   # MuPDF flags it serif
    assert dejavu.path and "DejaVu" in dejavu.display
    # ...else the metric-compatible standard font.
    arial = fonts.fallback_font("ArialMT", 0, "Hi")
    assert arial.base14 == "Helvetica" or "Arial" in arial.display
    times = fonts.fallback_font("TimesNewRomanPS-BoldItalicMT", 0, "Hi")
    assert times.base14 == "Times-BoldItalic" or "Times New Roman" in times.display
    assert fonts.fallback_font("NoSuchFont", 0, "Hi").base14 == "Helvetica"


def test_family_names():
    assert fonts.family_of("TimesNewRomanPS-BoldMT") == "Times New Roman"
    assert fonts.family_of("ABCDEF+DejaVu Sans Book") == "DejaVu Sans"
    assert fonts.family_of("Helvetica-Bold") == "Helvetica"


def test_subset_font_knows_its_glyphs(pdfs):
    with pymupdf.open(pdfs["subset_font"]) as doc:
        xref = doc[0].get_fonts(full=True)[0][0]
        enc = fonts.font_encoder(doc, xref)
        assert enc.covers("quick brown")
        assert not enc.covers("Ω")


# ------------------------------------------------------------- behaviour

def test_fit_modes(open_copy, pdfs):
    longer = "Sphinx of black quartz, judge my vow — and then some more words."
    ends = {}
    for fit in T.Fit:
        s = open_copy("plain_text")
        plan = edit(s, LINES[2], longer, fit=fit)
        ends[fit] = line(s, longer).bbox[2]
        if fit is T.Fit.KEEP:
            assert plan.overflow > 50 and plan.fit_factor == 1
        else:
            assert plan.fit_factor < 1
    assert ends[T.Fit.KEEP] > ends[T.Fit.SHRINK]
    assert abs(ends[T.Fit.SHRINK] - ends[T.Fit.CONDENSE]) < 2


def test_fit_keeps_short_edits_alone(open_copy):
    s = open_copy("plain_text")
    plan = edit(s, LINES[2], "Sphinx of quartz.", fit=T.Fit.SHRINK)
    assert plan.fit_factor == 1 and plan.overflow == 0


def test_shrink_fits_within_old_width(open_copy):
    s = open_copy("plain_text")
    old = line(s, LINES[2]).bbox
    longer = LINES[2] + " Again!"
    edit(s, LINES[2], longer, fit=T.Fit.SHRINK)
    assert line(s, longer).bbox[2] <= old[2] + 1


def test_text_under_a_box_stays_under_it(open_copy):
    s = open_copy("text_layout")
    clip = pymupdf.Rect(LAYOUT_COVER)
    before = render(s, clip=clip)
    edit(s, LAYOUT_LINES[4], "Hidden under a much wider box!")
    assert differing(before, render(s, clip=clip)) == 0


def test_style_and_colour_kept(open_copy):
    s = open_copy("text_layout")
    edit(s, LAYOUT_LINES[5], "Red half transparent letters")
    span = next(sp for b in s.doc[0].get_text("dict")["blocks"] for ln in b["lines"]
                for sp in ln["spans"] if "letters" in sp["text"])
    assert span["color"] == 0xCC1A1A and span["alpha"] == 128 and span["size"] == 16


def test_edit_text_inside_shared_form_only_on_that_page(open_copy):
    s = open_copy("wm_xobject")
    edit(s, "SAMPLE", "EXAMPLE", page=0)
    assert "EXAMPLE" in texts(s, 0)
    assert "SAMPLE" in texts(s, 1)


def test_delete_all_text_of_line(open_copy):
    s = open_copy("plain_text")
    edit(s, LINES[1], "")
    assert LINES[1] not in texts(s) and LINES[0] in texts(s)


def test_unchanged_text_is_not_an_edit(open_copy):
    s = open_copy("plain_text")
    edit(s, LINES[0], LINES[0] + "  ")
    assert not s.can_undo


def test_one_undo_step(open_copy):
    s = open_copy("plain_text")
    before = render(s)
    edit(s, LINES[0], "Changed.")
    assert s.undo_label == "Edit text"
    s.undo()
    assert differing(before, render(s)) == 0
    assert not s.can_undo


def test_saved_file_is_valid(open_copy):
    s = open_copy("text_layout")
    edit(s, LAYOUT_LINES[3], "Total due: 5 EUR by Monday, Ωμέγα.")
    s.save()
    assert subprocess.run(["qpdf", "--check", str(s.path)], capture_output=True).returncode == 0
    with pymupdf.open(s.path) as doc:
        assert "Total due: 5 EUR by Monday, Ωμέγα." in doc[0].get_text()


def test_plan_does_not_change_the_document(open_copy):
    s = open_copy("subset_font")
    plan = T.plan_edit(s, line(s, LINES[0]), "Ωμέγα")
    assert plan.substitutes and not s.can_undo


def test_cursor_index(open_copy):
    s = open_copy("plain_text")
    ln = T.read_line(s, line(s, LINES[0]))
    assert T.cursor_index(ln, ln.origin) == 0
    middle = ln.glyphs[4]
    assert T.cursor_index(ln, pymupdf.Point(middle.origin) + (1, 0)) == 4
    assert T.cursor_index(ln, ln.origin + (500, 0)) == len(ln.text)


# -------------------------------------------------------------- refusals

def test_type3_text_refused(open_copy):
    s = open_copy("text_type3")
    assert "Type3" in T.check_editable(s, O.text_objects(s, 0)[0])
    assert T.check_editable(s, line(s, "A normal line.")) is None
    with pytest.raises(T.TextEditError):
        T.replace_text(s, O.text_objects(s, 0)[0], "nope")
    assert not s.can_undo


def test_font_without_character_map_refused(open_copy):
    s = open_copy("text_no_unicode")
    problem = T.check_editable(s, O.text_objects(s, 0)[0])
    assert problem and "characters" in problem
    assert T.check_editable(s, line(s, "A normal line.")) is None


def test_stale_object_refused(open_copy):
    s = open_copy("plain_text")
    old = line(s, LINES[0])
    edit(s, LINES[0], "Something else entirely")
    with pytest.raises(T.TextEditError):
        T.replace_text(s, old, "again")


def test_not_text_refused(open_copy):
    s = open_copy("images")
    image = O.image_objects(s, 0)[0]
    assert T.check_editable(s, image)


def test_edit_inside_a_shared_text_object_keeps_reading_order(open_copy):
    s = open_copy("text_shared_block")
    edit(s, "First line in a block", "The opening line in a block")
    lines = [ln for ln in s.doc[0].get_text().splitlines() if ln.strip()]
    assert lines == ["The opening line in a block", "Second line in a block"]


def test_unused_codes_are_not_drawn_in_the_original_font(open_copy):
    s = open_copy("text_custom_encoding")
    plan = edit(s, CUSTOM_ENCODING_TEXT, "a bad cab Zed")
    assert plan.substitutes == ["Times-Roman"]     # Z, e: not in the font's encoding
    assert "a bad cab Zed" in texts(s)
    words = [w[4] for w in s.doc[0].get_text("words")]
    assert words == ["a", "bad", "cab", "Zed"]


def test_glyph_names_from_the_adobe_glyph_list():
    assert fonts.glyph_unicode("/a") == "a"
    assert fonts.glyph_unicode("/Euro") == "€"
    assert fonts.glyph_unicode("/fi") == "ﬁ"
    assert fonts.glyph_unicode("/uni03A9") == "Ω"
    assert fonts.glyph_unicode("/a.sc") == "a"
    assert fonts.glyph_unicode("/zz0x") is None


def test_missing_glyph_not_borrowed_from_another_weight(tmp_path):
    """A letter missing from a regular subset must not come from the bold subset of
    the same family on the line (that would make it bold)."""
    from fixtures.make_fixtures import _find_font
    doc = pymupdf.open()
    page = doc.new_page()
    regular = _find_font("DejaVu Sans:style=Book")
    bold = _find_font("DejaVu Sans:style=Bold")
    page.insert_text((72, 100), "Plain ", fontsize=14, fontname="FR", fontfile=regular)
    x = 72 + pymupdf.Font(fontfile=regular).text_length("Plain ", fontsize=14)
    page.insert_text((x, 100), "box", fontsize=14, fontname="FB", fontfile=bold)
    doc.subset_fonts()
    path = tmp_path / "weights.pdf"
    doc.save(path)
    s = DocumentSession.open(path)
    edit(s, "Plain box", "Plxin box")
    spans = [(sp["font"], sp["text"]) for b in s.doc[0].get_text("dict")["blocks"]
             for ln in b["lines"] for sp in ln["spans"]]
    x_font = next(font for font, text in spans if "x" in text and "box" not in text)
    assert "Bold" not in x_font
    s.close()
