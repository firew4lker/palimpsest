"""core.placement: moving, copying, cutting and pasting page objects exactly."""

import subprocess

import pymupdf
import pytest

from fixtures.make_fixtures import LAYOUT_LINES, LINES
from helpers import copy_fixture
from palimpsest.core import objects as O
from palimpsest.core import placement as P
from palimpsest.core import text_edit
from palimpsest.core.objects import Kind
from palimpsest.core.session import DocumentSession

DPI = 72          # 1 px = 1 pt, so whole-point offsets shift renders by whole pixels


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


def render(session, page=0, clip=None):
    return session.doc[page].get_pixmap(dpi=DPI, clip=clip)


def differing(a, b, threshold=40) -> int:
    """Pixels that differ visibly between two same-size renders."""
    assert (a.width, a.height) == (b.width, b.height)
    sa, sb, n = a.samples, b.samples, a.n
    return sum(1 for i in range(0, len(sa), n)
               if max(abs(sa[i + k] - sb[i + k]) for k in range(3)) > threshold)


def shifted_equal(before, session, dx, dy, page=0, margin=4) -> int:
    """Differences between the old render and the new one shifted back by (dx, dy)."""
    w, h = session.page_size(page)
    area = pymupdf.Rect(max(0, dx) + margin, max(0, dy) + margin,
                        w + min(0, dx) - margin, h + min(0, dy) - margin)
    old = before_page(before, area - (dx, dy, dx, dy))
    new = render(session, page, area)
    return differing(old, new)


def before_page(doc_bytes, clip):
    with pymupdf.open(stream=doc_bytes, filetype="pdf") as doc:
        return doc[0].get_pixmap(dpi=DPI, clip=clip)


def snapshot(session, page=0) -> bytes:
    """A one-page PDF of the page as it is now (to render old areas later)."""
    doc = pymupdf.open()
    doc.insert_pdf(session.doc, from_page=page, to_page=page)
    return doc.tobytes()


def text_line(session, text, page=0):
    return next(o for o in O.text_objects(session, page) if o.text == text)


# ------------------------------------------------------------------------ move

@pytest.mark.parametrize("page", [0, 1, 2, 3])
def test_moving_everything_shifts_the_page_exactly(open_copy, page):
    """On pages rotated 0/90/180/270, moving all objects shifts the render by the
    displayed offset, pixel for pixel."""
    s = open_copy("rotated_pages")
    before = snapshot(s, page)
    everything = O.page_objects(s, page)
    moved = P.move_objects(s, everything, 30, 12)
    assert len(moved) == len(everything)
    assert shifted_equal(before, s, 30, 12, page) == 0


@pytest.mark.parametrize("fixture", ["images", "overlap", "text_layout", "subset_font",
                                     "wm_xobject", "wm_ocg", "rotated_pages"])
def test_move_and_back_renders_identically(open_copy, fixture):
    s = open_copy(fixture)
    original = render(s)
    for obj in O.page_objects(s, 0):
        current = P.find_objects(s, 0, [(obj.kind.value, obj.display_bbox)])
        assert current, f"lost {obj.description}"
        there = P.move_objects(s, current, 17, -9)
        assert there, f"lost {obj.description} after moving"
        back = P.move_objects(s, there, -17, 9)
        assert back, f"lost {obj.description} after moving back"
    assert differing(original, render(s)) == 0


def test_moved_object_keeps_its_neighbours(open_copy):
    s = open_copy("overlap")
    image = O.image_objects(s, 0)[0]
    texts = [o.text for o in O.text_objects(s, 0)]
    moved = P.move_objects(s, [image], 40, 25)
    assert len(moved) == 1
    assert moved[0].display_bbox == pytest.approx(
        tuple(pymupdf.Rect(image.display_bbox) + (40, 25, 40, 25)), abs=0.5)
    assert [o.text for o in O.text_objects(s, 0)] == texts   # text under it untouched


def test_repeated_moves_reuse_one_form(open_copy):
    s = open_copy("images")
    image = O.image_objects(s, 0)[0]
    objs = [image]
    for step in range(12):
        objs = P.move_objects(s, objs, 3, 1)
        assert len(objs) == 1
    placed = [x for x, *_ in s.doc[0].get_xobjects()
              if s.doc.xref_get_key(x, P.PLACED_KEY)[0] == "string"]
    assert len(placed) == 1
    assert objs[0].display_bbox == pytest.approx(
        tuple(pymupdf.Rect(image.display_bbox) + (36, 12, 36, 12)), abs=0.5)


def test_moving_part_of_a_moved_group_splits_it(open_copy):
    s = open_copy("plain_text")
    lines = [text_line(s, LINES[0]), text_line(s, LINES[1])]
    both = P.move_objects(s, lines, 0, 50)
    one = P.move_objects(s, [both[0]], 20, 0)
    assert len(one) == 1
    texts = {o.text: o.display_bbox for o in O.text_objects(s, 0)}
    assert texts[LINES[0]][0] == pytest.approx(lines[0].display_bbox[0] + 20, abs=0.5)
    assert texts[LINES[1]][0] == pytest.approx(lines[1].display_bbox[0], abs=0.5)


def test_text_running_off_the_page_comes_back_whole(open_copy):
    s = open_copy("plain_text")
    line = text_line(s, LINES[0])
    width = s.page_size(0)[0]
    away = P.move_objects(s, [line], width - line.display_bbox[0] - 30, 0)
    assert away and away[0].text == LINES[0]        # glyphs past the edge still count
    back = P.move_objects(s, away, -(width - line.display_bbox[0] - 30), 0)
    assert back[0].text == LINES[0]


def test_move_is_one_undo_step(open_copy):
    s = open_copy("images")
    original = render(s)
    image = O.image_objects(s, 0)[0]
    P.move_objects(s, [image], 10, 10)
    assert s.undo_label == "Move image"
    s.undo()
    assert differing(original, render(s)) == 0
    assert not s.modified


def test_moved_text_can_be_edited_and_deleted(open_copy):
    s = open_copy("plain_text")
    moved = P.move_objects(s, [text_line(s, LINES[1])], 15, 40)
    text_edit.replace_text(s, moved[0], LINES[1].replace("box", "crate"))
    edited = text_line(s, LINES[1].replace("box", "crate"))
    assert edited.display_bbox[0] == pytest.approx(moved[0].display_bbox[0], abs=0.5)
    O.delete_objects(s, [edited])
    assert LINES[1].replace("box", "crate") not in [o.text for o in O.text_objects(s, 0)]


def test_moving_an_image_does_not_duplicate_it(open_copy, tmp_path):
    s = open_copy("images")
    image = O.image_objects(s, 0)[0]
    size_before = len(s.doc.tobytes(garbage=3, deflate=True))
    P.move_objects(s, [image], 50, 0)
    P.move_objects(s, O.page_objects(s, 0), 0, 20)    # everything, nested
    out = tmp_path / "moved.pdf"
    s.save(out)
    with pymupdf.open(out) as doc:
        images = {x for page in doc for x, *_ in page.get_images(full=True)}
    assert len(images) == 2
    assert out.stat().st_size < size_before + 20_000
    assert subprocess.run(["qpdf", "--check", str(out)], capture_output=True).returncode == 0


def test_zero_move_changes_nothing(open_copy):
    s = open_copy("images")
    image = O.image_objects(s, 0)[0]
    assert P.move_objects(s, [image], 0, 0) == [image]
    assert not s.can_undo


def test_text_on_rotated_cropped_page_is_found(tmp_path):
    """Deleting/moving relies on glyph positions; on rotated pages with a crop box
    PyMuPDF's own page matrix is off by the crop offset (regression)."""
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text((50, 100), "Rotated and cropped", fontsize=20)
    page.set_cropbox(pymupdf.Rect(30, 5, 370, 500))
    page.set_rotation(90)
    path = tmp_path / "rotcrop.pdf"
    doc.save(path)
    s = DocumentSession.open(path)
    line = O.text_objects(s, 0)[0]
    before = snapshot(s)
    moved = P.move_objects(s, [line], 5, 30)
    assert moved and moved[0].text == "Rotated and cropped"
    assert shifted_equal(before, s, 5, 30) == 0
    O.delete_objects(s, moved)
    assert O.text_objects(s, 0) == []
    s.close()


# ---------------------------------------------------------------- copy, paste

def blank_like(tmp_path, session, rotation=None, name="blank.pdf"):
    src = session.doc[0]
    doc = pymupdf.open()
    page = doc.new_page(width=src.mediabox.width, height=src.mediabox.height)
    page.set_rotation(src.rotation if rotation is None else rotation)
    path = tmp_path / name
    doc.save(path)
    return DocumentSession.open(path)


def test_copy_changes_nothing(open_copy):
    s = open_copy("images")
    P.copy_objects(s, O.page_objects(s, 0))
    assert not s.modified and not s.can_undo


@pytest.mark.parametrize("page", [0, 1, 2, 3])
def test_paste_into_another_document_looks_the_same(open_copy, tmp_path, page):
    s = open_copy("rotated_pages")
    s.doc.select([page])
    fragment = P.copy_objects(s, O.page_objects(s, 0))
    target = blank_like(tmp_path, s)
    pasted = P.paste(target, 0, fragment, P.paste_offset(target, 0, fragment))
    assert len(pasted) == len(fragment.boxes)
    assert differing(render(s), render(target)) == 0
    target.close()


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_paste_onto_a_differently_rotated_page_keeps_the_look(open_copy, tmp_path,
                                                              rotation):
    s = open_copy("images")
    image = O.image_objects(s, 0)[1]
    fragment = P.copy_objects(s, [image])
    target = blank_like(tmp_path, s, rotation, f"r{rotation}.pdf")
    offset = P.paste_offset(target, 0, fragment)
    pasted = P.paste(target, 0, fragment, offset)
    assert len(pasted) == 1
    w, h = image.pixel_size
    shown = pymupdf.Rect(pasted[0].display_bbox)
    src = pymupdf.Rect(image.display_bbox)
    assert (shown.width, shown.height) == pytest.approx((src.width, src.height), abs=0.5)
    # Same pixels as the original image area (rendered as displayed).
    a = render(s, clip=src)
    b = render(target, clip=shown)
    assert differing(a, b) == 0
    target.close()


def test_paste_on_same_page_steps_aside_and_cascades(open_copy):
    s = open_copy("images")
    image = O.image_objects(s, 0)[1]
    fragment = P.copy_objects(s, [image])
    first = P.paste(s, 0, fragment, P.paste_offset(s, 0, fragment))
    second = P.paste(s, 0, fragment, P.paste_offset(s, 0, fragment))
    x0 = image.display_bbox[0]
    assert first[0].display_bbox[0] == pytest.approx(x0 + P.PASTE_STEP, abs=0.5)
    assert second[0].display_bbox[0] == pytest.approx(x0 + 2 * P.PASTE_STEP, abs=0.5)
    assert len(O.image_objects(s, 0)) == 4


def test_paste_at_a_point_centres_there_and_stays_on_the_page(open_copy):
    s = open_copy("images")
    image = O.image_objects(s, 0)[1]
    fragment = P.copy_objects(s, [image])
    pasted = P.paste(s, 0, fragment, P.paste_offset(s, 0, fragment, at=(200, 300)))
    box = pymupdf.Rect(pasted[0].display_bbox)
    assert ((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2) == pytest.approx((200, 300),
                                                                           abs=0.5)
    w, h = s.page_size(0)
    pasted = P.paste(s, 0, fragment, P.paste_offset(s, 0, fragment, at=(w, h)))
    box = pymupdf.Rect(pasted[0].display_bbox)
    assert box.x1 <= w + 0.5 and box.y1 <= h + 0.5


def test_cut_then_paste_restores_in_place(open_copy):
    s = open_copy("text_layout")
    original = render(s)
    line = text_line(s, LAYOUT_LINES[5])          # coloured, half transparent
    fragment = P.cut_objects(s, [line])
    assert s.undo_label == "Cut text"
    assert LAYOUT_LINES[5] not in [o.text for o in O.text_objects(s, 0)]
    pasted = P.paste(s, 0, fragment, P.paste_offset(s, 0, fragment))
    assert pasted[0].text == LAYOUT_LINES[5]
    assert differing(original, render(s)) == 0


def test_fragment_survives_the_system_clipboard(open_copy, tmp_path):
    s = open_copy("plain_text")
    lines = [text_line(s, LINES[0]), text_line(s, LINES[2])]
    fragment = P.copy_objects(s, lines)
    assert fragment.text == f"{LINES[0]}\n{LINES[2]}"
    again = P.Fragment.from_bytes(fragment.to_bytes())
    assert again.boxes == fragment.boxes and again.size == fragment.size
    target = blank_like(tmp_path, s)
    pasted = P.paste(target, 0, again)
    assert sorted(o.text for o in pasted) == sorted([LINES[0], LINES[2]])
    target.close()


def test_pasted_objects_can_be_moved_and_edited(open_copy, tmp_path):
    s = open_copy("plain_text")
    fragment = P.copy_objects(s, [text_line(s, LINES[3])])
    target = blank_like(tmp_path, s)
    pasted = P.paste(target, 0, fragment)
    moved = P.move_objects(target, pasted, 0, 100)
    text_edit.replace_text(target, moved[0], "Pasted, moved and edited")
    assert "Pasted, moved and edited" in target.doc[0].get_text()
    target.close()


def test_copy_from_several_pages_is_refused(open_copy):
    s = open_copy("ten_pages")
    with pytest.raises(O.ObjectError):
        P.copy_objects(s, [O.text_objects(s, 0)[0], O.text_objects(s, 1)[0]])


def test_paste_image_from_another_app(open_copy):
    s = open_copy("plain_text")
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 96, 48), False)
    pix.set_rect(pix.irect, (10, 120, 200))
    pasted = P.paste_image(s, 0, pix.tobytes("png"), at=(200, 400))
    assert len(pasted) == 1 and pasted[0].kind is Kind.IMAGE
    box = pymupdf.Rect(pasted[0].display_bbox)
    assert (box.width, box.height) == pytest.approx((72, 36), abs=0.5)   # 96 dpi
    assert ((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2) == pytest.approx((200, 400),
                                                                           abs=0.5)


def test_paste_image_rejects_garbage(open_copy):
    s = open_copy("plain_text")
    with pytest.raises(O.ObjectError):
        P.paste_image(s, 0, b"not an image")
    assert not s.can_undo
