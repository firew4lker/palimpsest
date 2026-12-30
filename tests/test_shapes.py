"""Phase 10: drawing shapes (core/shapes.py, core/drawing.py)."""

import math
import shutil
import subprocess

import pymupdf
import pytest

from helpers import copy_fixture
from palimpsest.core import drawing as D
from palimpsest.core import objects as O
from palimpsest.core import placement as PL
from palimpsest.core import shapes as S
from palimpsest.core.objects import ObjectError
from palimpsest.core.session import DocumentSession

RED, BLACK, BLUE = (1.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)


@pytest.fixture
def session(pdfs, tmp_path):
    return DocumentSession.open(copy_fixture(pdfs["plain_text"], tmp_path))


@pytest.fixture
def rotated(pdfs, tmp_path):
    """Page 2 of "layers": /Rotate 90, here also cropped (crop box offset)."""
    path = copy_fixture(pdfs["layers"], tmp_path)
    doc = pymupdf.open(path)
    doc[1].set_cropbox(pymupdf.Rect(15, 25, doc[1].mediabox.x1 - 10,
                                    doc[1].mediabox.y1 - 5))
    cropped = tmp_path / "cropped.pdf"
    doc.save(cropped)
    doc.close()
    return DocumentSession.open(cropped)


def shapes_on(s, page=0):
    return [o for o in O.page_objects(s, page) if o.shape is not None]


def pix(s, page=0, scale=1.0):
    return s.doc[page].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)


def rgb(p, x, y, scale=1.0):
    return p.pixel(int(x * scale), int(y * scale))


def close(a, b, tol=40):
    return all(abs(u - round(v * 255)) <= tol for u, v in zip(a, b))


def check_qpdf(s, tmp_path):
    if shutil.which("qpdf") is None:
        pytest.skip("qpdf not installed")
    out = tmp_path / "out.pdf"
    s.save(out)
    assert subprocess.run(["qpdf", "--check", str(out)], capture_output=True).returncode == 0


def draw(s, kind, p0, p1, page=0, **style):
    [obj] = D.draw_shape(s, page, S.Shape(kind, p0, p1, S.Style(**style)))
    return obj


# ------------------------------------------------------------------ rendering

@pytest.mark.parametrize("which", ["plain", "rotated"])
def test_each_kind_renders_as_drawn(which, session, rotated):
    s, page = (session, 0) if which == "plain" else (rotated, 1)
    # (The rotated page shows 275 × 370 pt; its image is at 140..200, 100..160.)
    draw(s, S.RECT, (20, 20), (100, 80), page, stroke=BLACK, fill=RED, width=4)
    draw(s, S.ELLIPSE, (120, 20), (200, 80), page, stroke=None, fill=BLUE)
    draw(s, S.ROUNDED, (20, 180), (100, 240), page, stroke=BLACK, fill=RED, width=2,
         radius=30)
    draw(s, S.LINE, (120, 220), (240, 220), page, stroke=BLUE, width=3, heads="end")
    p = pix(s, page)
    assert close(rgb(p, 60, 50), RED)                     # the rectangle's fill
    assert close(rgb(p, 20, 50), BLACK)                   # ... its 4 pt outline
    assert close(rgb(p, 14, 50), (1, 1, 1))               # outside
    assert close(rgb(p, 160, 50), BLUE)                   # the ellipse's centre
    assert close(rgb(p, 123, 23), (1, 1, 1))              # its box corner: not drawn
    assert close(rgb(p, 60, 210), RED)                    # rounded rectangle's fill
    assert close(rgb(p, 23, 183), (1, 1, 1))              # ... its rounded corner
    assert close(rgb(p, 180, 220), BLUE)                  # the line
    assert close(rgb(p, 230, 223), BLUE)                  # the arrowhead, wider
    assert close(rgb(p, 180, 223), (1, 1, 1))             # (the line is 3 pt)
    assert len(shapes_on(s, page)) == 4


def test_dashes_and_dots_leave_gaps(session):
    draw(session, S.LINE, (50, 300), (450, 300), stroke=BLACK, width=2, dash="dash")
    draw(session, S.LINE, (50, 340), (450, 340), stroke=BLACK, width=2, dash="dot")
    draw(session, S.LINE, (50, 380), (450, 380), stroke=BLACK, width=2)
    p = pix(session, 0, 2.0)

    def changes(y):
        dark = [sum(rgb(p, x / 2, y, 2.0)) < 300 for x in range(120, 880)]
        return sum(1 for a, b in zip(dark, dark[1:]) if a != b)

    assert changes(300) > 40          # 6 pt dash, 4 pt gap
    assert changes(340) > 80          # a dot every 4 pt
    assert changes(380) == 0          # solid


def test_arrowheads_at_the_chosen_ends(session):
    obj = draw(session, S.LINE, (100, 300), (300, 300), stroke=BLACK, width=2,
               heads="start")
    assert obj.description == "Arrow" and len(obj.parts) == 1
    p = pix(session)
    assert close(rgb(p, 108, 302), BLACK)       # a head at the start...
    assert close(rgb(p, 292, 302), (1, 1, 1))   # ...not at the end
    both = draw(session, S.LINE, (100, 400), (300, 400), stroke=BLACK, width=2,
                heads="both")
    assert len(both.parts) == 2
    assert draw(session, S.LINE, (100, 500), (300, 500), stroke=BLACK).description == "Line"


def test_drawing_is_one_undo_step_and_valid(session, tmp_path):
    before = pix(session).samples
    draw(session, S.ROUNDED, (50, 300), (200, 400), stroke=RED, fill=BLUE, width=3)
    assert session.undo_label == "Draw rounded rectangle"
    check_qpdf(session, tmp_path)
    session.undo()
    assert pix(session).samples == before


def test_text_extraction_is_unchanged(session):
    text = session.doc[0].get_text()
    draw(session, S.RECT, (40, 60), (500, 200), stroke=RED, fill=(1, 1, 0.6), width=2)
    draw(session, S.LINE, (40, 70), (500, 190), stroke=BLUE, width=1, heads="both")
    assert session.doc[0].get_text() == text


# --------------------------------------------------------- one object per shape

def test_an_arrow_is_one_object(session):
    arrow = draw(session, S.LINE, (100, 300), (300, 380), stroke=RED, width=3,
                 heads="both")
    listed = shapes_on(session)
    assert len(listed) == 1 and len(listed[0].parts) == 2
    # Nothing of it is listed as a separate drawing.
    assert len(O.page_objects(session, 0)) == len(
        [o for o in O.page_objects(session, 0) if o.shape is None]) + 1
    x0, y0, x1, y1 = arrow.display_bbox
    assert (x0, y0, x1, y1) == pytest.approx((100, 300, 300, 380), abs=8)


def test_moving_an_arrow_moves_its_heads(session):
    before = pix(session).samples
    arrow = draw(session, S.LINE, (100, 300), (300, 300), stroke=RED, width=3,
                 heads="both")
    [moved] = PL.move_objects(session, [arrow], 0, 100)
    assert moved.shape is not None and len(moved.parts) == 2
    p = pix(session)
    assert close(rgb(p, 108, 402), RED) and close(rgb(p, 292, 402), RED)
    PL.move_objects(session, [moved], 0, -100)
    O.delete_objects(session, shapes_on(session))
    assert pix(session).samples == before     # heads gone too


def test_copy_and_paste_keep_a_shape(session):
    rect = draw(session, S.RECT, (50, 300), (150, 360), stroke=RED, width=2)
    fragment = PL.Fragment.from_bytes(PL.copy_objects(session, [rect]).to_bytes())
    [pasted] = PL.paste(session, 0, fragment, (200, 0))
    assert pasted.shape is not None and pasted.shape.kind == S.RECT
    assert pasted.shape.p0 == pytest.approx((250, 300), abs=0.01)
    [restyled] = D.restyle(session, [pasted], fill=BLUE)
    assert restyled.shape.style.fill == BLUE
    assert close(rgb(pix(session), 300, 330), BLUE)
    assert close(rgb(pix(session), 100, 330), (1, 1, 1))   # the original is unchanged


def test_opacity_and_arrange_act_on_the_whole_shape(pdfs, tmp_path):
    s = DocumentSession.open(copy_fixture(pdfs["layers"], tmp_path))
    before = pix(s).samples
    arrow = draw(s, S.LINE, (40, 40), (380, 40), stroke=BLACK, width=4, heads="both")
    [faded] = PL.set_opacity(s, [arrow], 0.0)
    assert pix(s).samples == before            # line and heads both hidden
    [shown] = PL.set_opacity(s, [faded], 1.0)
    rect = draw(s, S.RECT, (100, 80), (180, 140), stroke=None, fill=RED)  # over the box
    [back] = PL.arrange(s, [rect], "back")
    assert back.shape is not None
    assert not close(rgb(pix(s), 140, 110), RED)  # under the green box now
    assert shown.shape is not None and len(shown.parts) == 2


# ---------------------------------------------------------- restyle and resize

def test_restyle_changes_only_what_is_asked(session):
    rect = draw(session, S.RECT, (50, 300), (200, 400), stroke=RED, fill=BLUE, width=3,
                dash="dash")
    [new] = D.restyle(session, [rect], stroke=BLACK)
    assert new.shape.style == S.Style(stroke=BLACK, fill=BLUE, width=3, dash="dash")
    assert session.undo_label == "Change shape style"
    [line] = D.restyle(session, [draw(session, S.LINE, (50, 500), (200, 500))],
                       fill=RED, stroke=None, heads="end")
    assert line.shape.style.fill is None and line.shape.style.stroke == BLACK
    assert line.shape.is_arrow


def test_restyling_back_renders_identically(session):
    rect = draw(session, S.ELLIPSE, (50, 300), (200, 400), stroke=RED, width=3)
    before = pix(session).samples
    [rect] = D.restyle(session, [rect], width=8, fill=BLUE)
    assert pix(session).samples != before
    D.restyle(session, [rect], width=3, fill=None)
    assert pix(session).samples == before


def _outline_thickness(s, x, y0, y1, scale=4.0):
    p = pix(s, 0, scale)
    return sum(1 for y in range(int(y0 * scale), int(y1 * scale))
               if sum(rgb(p, x, y / scale, scale)) < 200) / scale


def test_resizing_keeps_the_line_width(session):
    rect = draw(session, S.RECT, (100, 600), (200, 660), stroke=BLACK, width=2)
    assert _outline_thickness(session, 150, 590, 610) == pytest.approx(2, abs=0.5)
    [big] = D.resize_shape(session, rect, (100, 600, 300, 720))
    assert big.shape.style.width == 2
    assert tuple(big.shape.box) == pytest.approx((100, 600, 300, 720), abs=0.01)
    assert _outline_thickness(session, 250, 590, 610) == pytest.approx(2, abs=0.5)
    assert _outline_thickness(session, 250, 710, 730) == pytest.approx(2, abs=0.5)
    assert session.undo_label == "Resize rectangle"


def test_resizing_an_arrow_keeps_its_heads(session):
    arrow = draw(session, S.LINE, (100, 300), (200, 300), stroke=BLACK, width=2,
                 heads="end")
    head = arrow.parts[0].display_bbox
    box = arrow.display_bbox
    [long] = D.resize_shape(session, arrow, (box[0], box[1], box[2] + 100, box[3]))
    new_head = long.parts[0].display_bbox
    assert new_head[2] - new_head[0] == pytest.approx(head[2] - head[0], abs=0.01)
    assert long.shape.p1 == pytest.approx((300, 300), abs=0.01)


def test_moving_a_line_end(session):
    line = draw(session, S.LINE, (100, 300), (200, 300), stroke=BLACK)
    [moved] = D.move_ends(session, line, (100, 300), (200, 400))
    assert moved.shape.p1 == pytest.approx((200, 400))
    assert session.undo_label == "Resize line"


def test_restyle_after_moving_with_other_objects(session):
    rect = draw(session, S.RECT, (50, 300), (150, 360), stroke=RED, width=2)
    text = next(o for o in O.page_objects(session, 0) if o.kind is O.Kind.TEXT)
    moved = PL.move_objects(session, [rect, text], 10, 10)
    shape = next(o for o in moved if o.shape is not None)
    assert shape.shape.p0 == pytest.approx((60, 310), abs=0.01)
    [green] = D.restyle(session, [shape], stroke=(0.0, 0.8, 0.0))
    assert green.shape.style.stroke == (0.0, 0.8, 0.0)
    [alone] = PL.move_objects(session, [green], 0, 100)   # out of the group form
    assert alone.shape is not None and alone.shape.p0 == pytest.approx((60, 410), abs=0.01)


def test_opacity_survives_restyling(session):
    rect = draw(session, S.RECT, (50, 300), (150, 360), stroke=None, fill=BLACK)
    [half] = PL.set_opacity(session, [rect], 0.5)
    [half] = D.restyle(session, [half], fill=BLUE)
    assert PL.opacity_of(session, [half]) == pytest.approx(0.5)
    assert rgb(pix(session), 100, 330) == pytest.approx((128, 128, 255), abs=3)


def test_shapes_survive_saving_and_reopening(session, tmp_path):
    draw(session, S.LINE, (50, 300), (150, 360), stroke=RED, width=2, heads="both",
         dash="dot")
    out = tmp_path / "saved.pdf"
    session.save(out)
    again = DocumentSession.open(out)
    [line] = shapes_on(again)
    assert line.shape.style == S.Style(stroke=RED, width=2, heads="both", dash="dot")


def test_invalid_shapes_are_refused(session):
    with pytest.raises(ObjectError):
        draw(session, S.LINE, (50, 300), (150, 360), stroke=None)
    with pytest.raises(ObjectError):
        draw(session, S.RECT, (50, 300), (150, 360), stroke=None, fill=None)
    with pytest.raises(ObjectError):
        draw(session, S.ELLIPSE, (50, 300), (50.1, 360))
    assert not session.can_undo


# ------------------------------------------------------------- page objects

def test_a_line_under_text_is_not_an_underline(session):
    text = next(o for o in O.page_objects(session, 0) if o.kind is O.Kind.TEXT)
    x0, _y0, x1, y1 = text.display_bbox
    draw(session, S.LINE, (x0, y1 + 0.5), (x1, y1 + 0.5), stroke=BLACK, width=0.8)
    line_text = next(o for o in O.page_objects(session, 0) if o.kind is O.Kind.TEXT)
    assert not line_text.decorations
    assert len(shapes_on(session)) == 1


def test_a_diagonal_line_is_hit_only_near_it(session):
    draw(session, S.LINE, (100, 300), (300, 500), stroke=BLACK, width=2)
    objects = O.page_objects(session, 0)
    assert [o.description for o in O.objects_at(objects, 200, 401)] == ["Line"]
    assert not [o for o in O.objects_at(objects, 280, 320) if o.shape is not None]


def test_outlined_shapes_are_hit_on_the_outline(session):
    draw(session, S.ELLIPSE, (100, 300), (300, 400), stroke=BLACK, width=2)
    objects = O.page_objects(session, 0)
    assert O.objects_at(objects, 100, 350) and O.objects_at(objects, 200, 300)
    assert not [o for o in O.objects_at(objects, 200, 350) if o.shape is not None]
    draw(session, S.RECT, (100, 500), (300, 600), stroke=None, fill=RED)
    assert O.objects_at(O.page_objects(session, 0), 200, 550)


# ---------------------------------------------------------------- geometry

def test_constraints():
    assert S.constrained(S.RECT, (0, 0), (30, -10), even=True) == ((0, 0), (30, -30))
    assert S.constrained(S.RECT, (10, 10), (20, 30), centred=True) == ((0, -10),
                                                                        (20, 30))
    _a, (x, y) = S.constrained(S.LINE, (0, 0), (100, 10), even=True)
    assert (x, y) == pytest.approx((math.hypot(100, 10), 0))
    _a, (x, y) = S.constrained(S.LINE, (0, 0), (100, 95), even=True)
    assert math.degrees(math.atan2(y, x)) == pytest.approx(45)
    assert S.default_points(S.RECT, (100, 100)) == ((64, 64), (136, 136))
    assert S.default_points(S.LINE, (100, 100)) == ((64, 100), (136, 100))


def test_fitted_keeps_the_margins():
    shape = S.Shape(S.RECT, (10, 10), (110, 60), S.Style(width=4))
    new = S.fitted(shape, pymupdf.Rect(8, 8, 112, 62), pymupdf.Rect(8, 8, 212, 112))
    assert (new.p0, new.p1) == ((10, 10), (210, 110))
    flat = S.Shape(S.LINE, (10, 10), (110, 10))
    moved = S.fitted(flat, pymupdf.Rect(10, 10, 110, 10), pymupdf.Rect(10, 20, 210, 20))
    assert (moved.p0, moved.p1) == ((10, 20), (210, 20))


def test_style_json_round_trip_and_defaults():
    style = S.Style(stroke=None, fill=(0.1, 0.2, 0.3), width=2.5, dash="dot", radius=4,
                    heads="both")
    assert S.Style.from_json(style.to_json()) == style
    assert S.Style.from_json("not json") == S.Style()
    odd = S.Style.from_json('{"width": 99, "dash": "wavy", "stroke": [2, -1, 0.5]}')
    assert odd.width == S.MAX_WIDTH and odd.dash == "solid"
    assert odd.stroke == (1.0, 0.0, 0.5)
