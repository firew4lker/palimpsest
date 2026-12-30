"""Phase 9: inserting images, resizing, opacity and stacking order (placement.py)."""

import shutil
import subprocess

import pymupdf
import pytest

from fixtures.make_fixtures import LAYER_TEXT, _square_png
from helpers import copy_fixture
from palimpsest.core import content_stream as cs
from palimpsest.core import objects as O
from palimpsest.core import placement as PL
from palimpsest.core.objects import Kind, ObjectError
from palimpsest.core.session import DocumentSession

RED = (300, 200, 360, 260)       # the red image on page 1 of "layers"
BLUE = (20, 220, 80, 280)        # the half-transparent blue image


@pytest.fixture
def session(pdfs, tmp_path):
    return DocumentSession.open(copy_fixture(pdfs["layers"], tmp_path))


def image_at(s, box, page=0):
    return next(o for o in O.page_objects(s, page) if o.kind is Kind.IMAGE
                and max(abs(a - b) for a, b in zip(o.display_bbox, box)) < 1)


def render(s, page=0):
    return s.doc[page].get_pixmap(dpi=72).samples


def pixel(s, x, y, page=0):
    pix = s.doc[page].get_pixmap(dpi=72)
    return pix.pixel(int(x), int(y))


def jpeg_bytes(rgb=(40, 160, 90), size=(64, 48)) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, *size), False)
    pix.set_rect(pix.irect, rgb)
    return pix.tobytes("jpeg")


def check_qpdf(s, tmp_path):
    if shutil.which("qpdf") is None:
        pytest.skip("qpdf not installed")
    out = tmp_path / "out.pdf"
    s.save(out)
    assert subprocess.run(["qpdf", "--check", str(out)], capture_output=True).returncode == 0


# ------------------------------------------------------------------- insert image

def test_insert_jpeg_keeps_its_data_and_size(session):
    data = jpeg_bytes(size=(96, 48))
    [img] = PL.insert_image(session, 0, data, (100, 100))
    assert img.kind is Kind.IMAGE
    assert img.display_bbox == pytest.approx((64, 82, 136, 118), abs=0.01)  # 96 dpi
    assert session.doc.xref_stream_raw(img.xref) == data                    # as is
    assert session.doc.xref_get_key(img.xref, "Filter")[1] == "/DCTDecode"
    assert session.undo_label == "Insert image"
    session.undo()
    assert len([o for o in O.page_objects(session, 0) if o.kind is Kind.IMAGE]) == 2


def test_insert_png_keeps_its_transparency(session):
    before = render(session)
    [img] = PL.insert_image(session, 0, _square_png((0, 0, 0), alpha=0))   # invisible
    assert session.doc.xref_get_key(img.xref, "SMask")[0] == "xref"
    # 40 px at 96 dpi = 30 pt, centred on the page.
    assert img.display_bbox == pytest.approx((185, 135, 215, 165), abs=0.01)
    assert render(session) == before


def test_large_images_are_fitted_and_repeats_share_one_object(session):
    big = jpeg_bytes(size=(2000, 500))
    [a] = PL.insert_image(session, 0, big)
    x0, y0, x1, y1 = a.display_bbox
    assert x1 - x0 == pytest.approx(360, abs=0.01)          # 90% of the page width
    assert (y1 - y0) == pytest.approx(90, abs=0.01)          # proportions kept
    [b] = PL.insert_image(session, 0, big, (100, 100))
    assert a.xref == b.xref
    assert len({x for x, *_rest in session.doc[0].get_images()}) == 3


def test_unreadable_image_changes_nothing(session):
    with pytest.raises(ObjectError, match="could not be read"):
        PL.insert_image(session, 0, b"not an image")
    assert not session.can_undo


# ------------------------------------------------------------------------ resize

def test_resize_and_back_is_pixel_identical_without_resampling(session):
    before = render(session)
    img = image_at(session, RED)
    xref, stream = img.xref, session.doc.xref_stream_raw(img.xref)
    [big] = PL.resize_objects(session, [img], (250, 150, 370, 270))
    assert big.display_bbox == pytest.approx((250, 150, 370, 270), abs=0.01)
    assert session.undo_label == "Resize image"
    assert big.xref == xref and session.doc.xref_stream_raw(xref) == stream
    assert pixel(session, 260, 160) == (220, 30, 30)
    [back] = PL.resize_objects(session, [big], RED)
    assert back.display_bbox == pytest.approx(RED, abs=0.01)
    assert render(session) == before


def test_resizing_a_moved_image_does_not_nest_forms(session):
    [img] = PL.move_objects(session, [image_at(session, RED)], -10, -10)
    [img] = PL.resize_objects(session, [img], (290, 190, 330, 210))
    [img] = PL.move_objects(session, [img], 5, 5)
    [img] = PL.resize_objects(session, [img], (295, 195, 355, 255))
    assert img.display_bbox == pytest.approx((295, 195, 355, 255), abs=0.01)
    forms = [x for x, _n, invoker, _b in session.doc[0].get_xobjects() if invoker == 0
             and session.doc.xref_get_key(x, PL.PLACED_KEY)[0] == "string"]
    assert len(forms) == 1
    nested = [x for x, _n, invoker, _b in session.doc[0].get_xobjects() if invoker != 0]
    assert not any(session.doc.xref_get_key(x, PL.PLACED_KEY)[0] == "string"
                   for x in nested)


def test_resize_on_a_rotated_page(session):
    img = image_at(session, (140, 100, 200, 160), page=1)
    [big] = PL.resize_objects(session, [img], (140, 100, 260, 130))   # stretched
    assert big.display_bbox == pytest.approx((140, 100, 260, 130), abs=0.01)
    [back] = PL.resize_objects(session, [big], (140, 100, 200, 160))
    assert back.display_bbox == pytest.approx((140, 100, 200, 160), abs=0.01)


def test_resize_matrix_and_limits(session):
    m = PL.resize_matrix((10, 10, 20, 30), (0, 0, 40, 10))
    assert pymupdf.Rect(10, 10, 20, 30) * m == pymupdf.Rect(0, 0, 40, 10)
    with pytest.raises(ObjectError, match="smaller than"):
        PL.resize_objects(session, [image_at(session, RED)], (300, 200, 300.5, 260))
    assert not session.can_undo


# ----------------------------------------------------------------------- opacity

def test_opacity_blends_and_returns_exactly(session):
    before = render(session)
    red = image_at(session, RED)
    bg = pixel(session, 290, 190)                     # the background colour
    [half] = PL.set_opacity(session, [red], 0.5)
    assert session.undo_label == "Change opacity"
    assert PL.opacity_of(session, [half]) == 0.5
    r, g, b = pixel(session, 330, 230)
    assert abs(r - (220 + bg[0]) / 2) <= 2 and abs(g - (30 + bg[1]) / 2) <= 2
    [none] = PL.set_opacity(session, [half], 0.0)
    assert pixel(session, 330, 230) == bg
    [full] = PL.set_opacity(session, [none], 1.0)
    assert PL.opacity_of(session, [full]) == 1.0
    assert render(session) == before


def test_opacity_multiplies_an_images_own_transparency(session):
    blue = image_at(session, BLUE)
    smask = session.doc.xref_get_key(blue.xref, "SMask")
    own = pixel(session, 50, 250)
    [half] = PL.set_opacity(session, [blue], 0.5)
    assert session.doc.xref_get_key(half.xref, "SMask") == smask
    bg = pixel(session, 10, 290)
    mixed = pixel(session, 50, 250)
    # Half of the image's own (already half-transparent) colour change.
    for c, o, b in zip(mixed, own, bg):
        assert abs(c - (b + (o - b) / 2)) <= 2


def test_opacity_preview_matches_the_result(session):
    red = image_at(session, RED)
    shown = PL.opacity_preview(session, [red], 0.3, 1.0)
    assert not session.can_undo                       # nothing changed
    PL.set_opacity(session, [red], 0.3)
    assert shown.samples == session.doc[0].get_pixmap(matrix=pymupdf.Matrix(1, 1)).samples


def test_opacity_of_text_and_shapes(session):
    text = next(o for o in O.page_objects(session, 0) if o.kind is Kind.TEXT)
    [faded] = PL.set_opacity(session, [text], 0.25)
    assert session.doc[0].get_text().strip() == LAYER_TEXT
    assert PL.opacity_of(session, [faded]) == 0.25


# --------------------------------------------------------------- stacking order

def put_red_on_the_box(s):
    [img] = PL.move_objects(s, [image_at(s, RED)], -220, -110)   # over box and text
    return img


def test_arrange_steps_past_each_overlapping_object(session):
    img = put_red_on_the_box(session)                 # (80, 90, 140, 150): on top
    assert PL.arrange_options(session, [img]) == {"back", "backward"}
    on_top = pixel(session, 100, 100)
    assert on_top == (220, 30, 30)

    [img] = PL.arrange(session, [img], "back")        # under the full-page background
    assert session.undo_label == "Send to back"
    assert pixel(session, 100, 100) != (220, 30, 30)
    assert PL.arrange_options(session, [img]) == {"front", "forward"}

    [img] = PL.arrange(session, [img], "forward")     # above the background...
    assert pixel(session, 100, 100) == (25, 153, 25)  # ...still under the green box
    assert PL.arrange_options(session, [img]) == {"front", "forward", "back", "backward"}

    [img] = PL.arrange(session, [img], "forward")     # above the box, under the text
    assert pixel(session, 100, 100) == (220, 30, 30)
    [img] = PL.arrange(session, [img], "forward")     # above the text
    assert PL.arrange_options(session, [img]) == {"back", "backward"}
    assert session.doc[0].get_text().strip() == LAYER_TEXT   # reading order kept

    [img] = PL.arrange(session, [img], "backward")    # back under the text
    [img] = PL.arrange(session, [img], "backward")    # under the box
    assert pixel(session, 100, 100) == (25, 153, 25)


def test_arrange_with_nothing_in_the_way(session):
    red = image_at(session, RED)                      # only over the background
    assert PL.arrange_options(session, [red]) == {"back", "backward"}
    with pytest.raises(ObjectError, match="Nothing overlapping is above"):
        PL.arrange(session, [red], "front")
    assert not session.can_undo


def test_arrange_keeps_opacity_and_undo_restores(session):
    img = put_red_on_the_box(session)
    [img] = PL.set_opacity(session, [img], 0.5)
    shown = render(session)
    [img] = PL.arrange(session, [img], "back")
    [img] = PL.arrange(session, [img], "front")
    assert PL.opacity_of(session, [img]) == 0.5
    assert render(session) == shown
    session.undo()
    session.undo()
    assert render(session) == shown


def test_arrange_text_and_shapes(session):
    box = next(o for o in O.page_objects(session, 0) if o.kind is Kind.DRAWING
               and o.display_bbox[0] == pytest.approx(60))
    [box] = PL.arrange(session, [box], "front")       # over the text
    assert pixel(session, 75, 115) == (25, 153, 25)
    assert session.doc[0].get_text().strip() == LAYER_TEXT


def test_saved_files_pass_qpdf(session, tmp_path):
    PL.insert_image(session, 0, jpeg_bytes(), (150, 150))
    img = put_red_on_the_box(session)
    [img] = PL.resize_objects(session, [img], (70, 80, 150, 160))
    [img] = PL.set_opacity(session, [img], 0.6)
    PL.arrange(session, [img], "back")
    check_qpdf(session, tmp_path)


def test_page_content_does_not_collect_empty_groups(session):
    page = session.doc[0]
    for _ in range(3):
        cs.set_page_ops(page, cs.page_ops(page))
    ops = [cs.operator(o) for o in cs.page_ops(page)]
    assert not any(a == "q" and b == "Q" for a, b in zip(ops, ops[1:]))


# ------------------------------------- objects that were partly off the page stay whole

def coverage(s, obj) -> float:
    """How much of the object's box (on the page) it actually draws, from 0 to 1."""
    shown = PL.preview(s, [obj], 1.0)
    pic = shown.objects
    box = pymupdf.Rect(obj.display_bbox) & s.doc[obj.page].rect
    inside = covered = 0
    for y in range(int(box.y0) + 1, int(box.y1) - 1, 2):
        for x in range(int(box.x0) + 1, int(box.x1) - 1, 2):
            px, py = int(x - shown.rect.x0), int(y - shown.rect.y0)
            if 0 <= px < pic.width and 0 <= py < pic.height:
                inside += 1
                covered += pic.pixel(px, py)[3] > 0
    return covered / inside


def test_an_image_moved_back_onto_the_page_is_whole(session):
    red = image_at(session, RED)
    text = next(o for o in O.page_objects(session, 0) if o.kind is Kind.TEXT)
    PL.move_objects(session, [red, text], 80, 0)           # half off the right edge
    red = next(o for o in O.page_objects(session, 0) if o.kind is Kind.IMAGE
               and o.display_bbox[0] == pytest.approx(380, abs=1))
    [red] = PL.move_objects(session, [red], -100, 0)        # alone: a new form
    assert red.display_bbox == pytest.approx((280, 200, 340, 260), abs=0.5)
    assert coverage(session, red) == 1.0


def test_pasting_an_image_that_was_partly_off_the_page(session):
    [red] = PL.move_objects(session, [image_at(session, RED)], 70, 0)   # 30 pt off
    fragment = PL.copy_objects(session, [red])
    [pasted] = PL.paste(session, 0, fragment, PL.paste_offset(session, 0, fragment))
    x0, _y0, x1, _y1 = pasted.display_bbox
    assert x1 <= 400 and x1 - x0 == pytest.approx(60, abs=0.5)        # on the page
    assert coverage(session, pasted) == 1.0


def test_forms_clipped_by_older_versions_are_repaired(session):
    [red] = PL.move_objects(session, [image_at(session, RED)], 70, 0)   # 30 pt off
    form = next(x for x, _n, _i, _b in session.doc[0].get_xobjects()
                if session.doc.xref_get_key(x, PL.PLACED_KEY)[0] == "string")
    # As earlier versions left it after moving it back 100 pt: the form's BBox (in its
    # own space, where the image is at x 300..360) ended at the page edge's x = 330.
    with session.edit("old version") as doc:
        doc.xref_set_key(form, "BBox", "[0 0 330 300]")
        doc.xref_set_key(form, "Matrix", "[1 0 0 1 -30 0]")
    clipped = image_at(session, (270, 200, 330, 260))
    assert coverage(session, clipped) == pytest.approx(0.5, abs=0.06)
    [red] = PL.move_objects(session, [clipped], 1, 0)            # any change repairs it
    assert coverage(session, red) == 1.0
