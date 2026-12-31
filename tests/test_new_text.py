"""Phase 11: adding new text (core/new_text.py)."""

import pymupdf
import pytest

from helpers import copy_fixture, qpdf_ok
from palimpsest.core import new_text as N
from palimpsest.core import objects as O
from palimpsest.core import placement as PL
from palimpsest.core import text_edit
from palimpsest.core.formatting import Format
from palimpsest.core.paragraph import Align
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import TextEditError


@pytest.fixture
def session(pdfs, tmp_path):
    return DocumentSession.open(copy_fixture(pdfs["plain_text"], tmp_path))


@pytest.fixture
def blank(tmp_path):
    """Four blank A4 pages: rotated 0, 90, 180 and 270; the last two also cropped."""
    doc = pymupdf.open()
    for rotation in (0, 90, 180, 270):
        page = doc.new_page()
        page.set_rotation(rotation)
        if rotation >= 180:
            page.set_cropbox(pymupdf.Rect(20, 30, page.mediabox.x1 - 15,
                                          page.mediabox.y1 - 10))
    path = tmp_path / "blank.pdf"
    doc.save(path)
    return DocumentSession.open(path)


def chars(session, index):
    """(char, displayed origin, font, size, colour) of every character on the page."""
    page = session.doc[index]
    rot = page.rotation_matrix
    out = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for c in span["chars"]:
                    out.append((c["c"], pymupdf.Point(c["origin"]) * rot, span["font"],
                                span["size"], span["color"]))
    return out


def on_line(session, obj):
    """Characters on the page on the baseline of ``obj`` (page 0: not rotated)."""
    y = obj.origins[0][1]
    return {c[0]: c for c in chars(session, obj.page) if c[1].y == pytest.approx(y, abs=0.5)}


def saved(session, tmp_path, name="out.pdf"):
    out = tmp_path / name
    session.save(out)
    return out


@pytest.mark.parametrize("index", [0, 1, 2, 3])
def test_text_lands_where_asked_on_every_rotation(blank, index):
    objs = N.insert_text(blank, index, (100, 150), "Hello, world")
    assert [o.text for o in objs] == ["Hello, world"]
    assert objs[0].display_bbox[0] == pytest.approx(100, abs=0.5)   # top-left at `at`
    assert objs[0].display_bbox[1] == pytest.approx(150, abs=0.5)
    first, second = chars(blank, index)[:2]
    assert first[0] == "H"
    assert second[1].x > first[1].x + 1                     # reads left to right
    assert second[1].y == pytest.approx(first[1].y, abs=0.01)
    assert objs[0].font_size == pytest.approx(12)


def test_text_reads_back_exactly_and_survives_saving(session, tmp_path):
    text = "Added: naïve café, 12 € ✓ Ωμέγα"
    N.insert_text(session, 0, (72, 500), text)
    assert text in session.doc[0].get_text()
    out = saved(session, tmp_path)
    assert qpdf_ok(out)
    with pymupdf.open(out) as doc:
        assert text in doc[0].get_text()


def test_one_undo_step(session):
    before = session.doc[0].get_text()
    N.insert_text(session, 0, (72, 500), "Line one\nLine two", width=300)
    assert session.undo_label == "Add text"
    session.undo()
    assert session.doc[0].get_text() == before
    assert not session.modified
    session.redo()
    assert "Line one\nLine two" in session.doc[0].get_text()


@pytest.mark.parametrize("text", ["", "   ", "\n\n", " \t \n "])
def test_nothing_visible_adds_nothing(session, text):
    assert N.insert_text(session, 0, (72, 500), text) == []
    assert not session.can_undo
    assert N.plan_text(session, 0, text).lines == []


def test_formats_choose_font_size_colour_and_decorations(session):
    text = "Bold Serif"
    fmts = ([Format(family="Helvetica", bold=True, size=20, color=0xCC0000,
                    underline=True)] * 5
            + [Format(family="Times", italic=True, size=11, color=0x0000FF)] * 5)
    objs = N.insert_text(session, 0, (72, 500), text, fmts)
    assert [o.text for o in objs] == [text]
    found = on_line(session, objs[0])
    assert found["B"][2] == "Helvetica-Bold" and found["B"][3] == pytest.approx(20)
    assert found["B"][4] == 0xCC0000
    assert found["S"][2] == "Times-Italic" and found["S"][3] == pytest.approx(11)
    assert found["S"][4] == 0x0000FF
    assert len(objs[0].decorations) == 1           # the underline goes with the text


def test_a_font_on_the_page_is_reused(session):
    fonts_before = {f[0] for f in session.doc[0].get_fonts(full=True)}
    N.insert_text(session, 0, (72, 500), "Plain",
                  [Format(family="Helvetica", bold=True, size=14)] * 5)
    after = {f[0] for f in session.doc[0].get_fonts(full=True)}
    assert after == fonts_before                  # Helvetica-Bold is already there


def test_missing_characters_fall_back_per_character(session):
    plan = N.plan_text(session, 0, "Price ΑΒΓ ✓")
    assert plan.substitutes                        # the Greek and ✓ need another font
    obj = N.insert_text(session, 0, (72, 500), "Price ΑΒΓ ✓")[0]
    found = on_line(session, obj)
    assert found["P"][2] == "Helvetica"            # not moved to the fallback font
    assert found["Α"][2] != "Helvetica"


def test_wrapping_at_a_width(session):
    text = "The quick brown fox jumps over the lazy dog and keeps running far away."
    plan = N.plan_text(session, 0, text, width=200)
    objs = N.insert_text(session, 0, (72, 450), text, width=200)
    assert [o.text for o in objs] == plan.lines
    assert len(objs) == 2
    assert " ".join(plan.lines) == text
    for obj in objs:
        assert obj.display_bbox[0] == pytest.approx(72, abs=0.5)
        assert obj.display_bbox[2] <= 72 + 200 + 0.5
    tops = [o.display_bbox[1] for o in objs]
    assert tops[1] - tops[0] == pytest.approx(N.LINE_PITCH * 12, abs=0.5)


def test_a_word_wider_than_the_box_is_broken(session):
    plan = N.plan_text(session, 0, "Supercalifragilistic", width=40)
    assert len(plan.lines) > 1
    assert "".join(plan.lines) == "Supercalifragilistic"


def test_lines_as_typed_without_a_width(session):
    objs = N.insert_text(session, 0, (72, 450), "First\r\nSecond line\n\nFourth")
    assert [o.text for o in objs] == ["First", "Second line", "Fourth"]
    assert objs[2].display_bbox[1] - objs[0].display_bbox[1] == pytest.approx(
        3 * N.LINE_PITCH * 12, abs=0.5)


@pytest.mark.parametrize("align", [Align.LEFT, Align.CENTER, Align.RIGHT, Align.JUSTIFY])
def test_alignment(session, align):
    text = "One two three four five six seven eight nine ten"
    objs = N.insert_text(session, 0, (100, 450), text, width=150, align=align)
    first, last = objs[0].display_bbox, objs[-1].display_bbox
    if align is Align.LEFT:
        assert first[0] == pytest.approx(100, abs=0.5)
    elif align is Align.RIGHT:
        assert first[2] == pytest.approx(250, abs=0.5)
        assert last[2] == pytest.approx(250, abs=0.5)
    elif align is Align.CENTER:
        assert (first[0] + first[2]) / 2 == pytest.approx(175, abs=0.5)
    else:
        assert first[0] == pytest.approx(100, abs=0.5)
        assert first[2] == pytest.approx(250, abs=0.5)   # justified: fills the box
        assert last[2] < 250 - 5                         # but not the last line
    assert " ".join(o.text for o in objs) == text


def test_written_in_a_placed_form_of_its_own(blank):
    forms_before = len(blank.doc[1].get_xobjects())
    objs = N.insert_text(blank, 1, (100, 150), "Boxed text here", width=60,
                         align=Align.RIGHT)
    forms = blank.doc[1].get_xobjects()
    assert len(forms) == forms_before + 1
    info = PL._info(blank.doc, forms[-1][0])
    assert info["text"] == {"width": 60, "align": "right"}
    recorded = sorted(v for o in info["objects"] for v in o[1:])
    assert recorded == pytest.approx(sorted(v for o in objs for v in o.bbox), abs=0.01)
    moved = PL.move_objects(blank, objs, 10, 20)       # moves this form, no new one
    assert len(blank.doc[1].get_xobjects()) == forms_before + 1
    assert moved[0].display_bbox[1] == pytest.approx(170, abs=0.5)


def test_added_text_can_be_edited_moved_and_deleted(session):
    obj = N.insert_text(session, 0, (72, 500), "Added words")[0]
    text_edit.replace_text(session, obj, "Added more words")
    edited = next(o for o in O.text_objects(session, 0) if o.text == "Added more words")
    moved = PL.move_objects(session, [edited], 30, 40)[0]
    assert moved.display_bbox[:2] == pytest.approx((102, 540), abs=0.5)
    O.delete_objects(session, [moved])
    assert "Added more words" not in session.doc[0].get_text()


def test_bad_input(session, monkeypatch):
    with pytest.raises(ValueError):
        N.insert_text(session, 0, (72, 500), "abc", [Format(family="Helvetica")])
    with pytest.raises(TextEditError):
        N.insert_text(session, 0, (72, 500), "abc", width=0)
    monkeypatch.setattr(N.fonts, "fallback_fonts",
                        lambda name, flags, chars: dict.fromkeys(chars))   # no font has it
    with pytest.raises(TextEditError, match="No installed font"):
        N.insert_text(session, 0, (72, 500), "Ω")
    assert not session.can_undo


# ------------------------------------------------------------ pasting text

def test_paste_text_centres_it_on_a_point(session):
    objs = N.paste_text(session, 0, "Pasted line", centre=(300, 400))
    assert [o.text for o in objs] == ["Pasted line"]
    box = objs[0].display_bbox
    assert (box[0] + box[2]) / 2 == pytest.approx(300, abs=1)
    assert (box[1] + box[3]) / 2 == pytest.approx(400, abs=3)
    assert session.undo_label == "Paste text"


def test_paste_text_defaults_to_the_page_centre_and_stays_inside(blank):
    w, h = blank.page_size(1)                      # rotated: displayed size
    box = N.paste_text(blank, 1, "Centred")[0].display_bbox
    assert (box[0] + box[2]) / 2 == pytest.approx(w / 2, abs=1)
    box = N.paste_text(blank, 1, "Near the corner", centre=(w - 2, h - 2))[0].display_bbox
    assert box[2] <= w + 0.5 and box[3] <= h + 0.5


def test_long_pasted_lines_wrap_inside_the_page(session):
    w, _h = session.page_size(0)
    text = " ".join(["word"] * 200)
    objs = N.paste_text(session, 0, text)
    assert len(objs) > 1
    assert max(o.display_bbox[2] for o in objs) - min(o.display_bbox[0] for o in objs) \
        <= N.PASTE_FIT * w + 0.5
    assert " ".join(o.text for o in objs) == text


def test_paste_text_in_a_format(session):
    fmt = Format(family="Times", bold=True, size=16, color=0x2255AA)
    obj = N.paste_text(session, 0, "Bold Times", fmt)[0]
    found = on_line(session, obj)
    assert found["B"][2] == "Times-Bold" and found["B"][3] == pytest.approx(16)


@pytest.mark.parametrize("text", ["   \n\t", "x" * (N.MAX_PASTE + 1)])
def test_paste_text_refuses_empty_and_huge_text(session, text):
    with pytest.raises(TextEditError):
        N.paste_text(session, 0, text)
    assert not session.can_undo
