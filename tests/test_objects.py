"""core.objects / core.content_filter: listing, hit-testing, precise deletion."""

import subprocess

import pymupdf
import pytest

from fixtures.make_fixtures import OVERLAP_BODY, WATERMARK_PAGES
from helpers import copy_fixture
from palimpsest.core import objects as O
from palimpsest.core.objects import Kind, ObjectError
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


def find(session, page, kind, text=None):
    objs = [o for o in O.page_objects(session, page) if o.kind is kind]
    if text is not None:
        objs = [o for o in objs if text in o.text]
    assert objs, f"no {kind} {text!r} on page {page}"
    return objs[0]


def words(session, page=0):
    return [(w[4], round(w[0], 1), round(w[3], 1)) for w in session.doc[page].get_text("words")]


def qpdf_ok(path):
    return subprocess.run(["qpdf", "--check", str(path)], capture_output=True).returncode == 0


# ------------------------------------------------------------------- listing

def test_lists_text_images_and_drawings(open_copy):
    s = open_copy("images")
    kinds = [o.kind for o in O.page_objects(s, 0)]
    assert kinds.count(Kind.IMAGE) == 2
    assert kinds.count(Kind.DRAWING) == 1
    assert kinds.count(Kind.TEXT) == 7
    image = find(s, 0, Kind.IMAGE)
    assert image.pixel_size == (300, 200)
    assert image.description == "Image 300×200 px"


def test_inline_image_listed(open_copy):
    s = open_copy("overlap")
    image = find(s, 0, Kind.IMAGE)
    assert image.xref == 0
    assert "inline" in image.description


def test_display_boxes_follow_rotation(open_copy):
    s = open_copy("rotated_pages")
    line = find(s, 1, Kind.TEXT, "Rotation 90")
    x0, y0, x1, y1 = line.display_bbox
    # On a page rotated 90°, horizontal text runs down the right-hand side.
    assert x0 > 700 and y1 - y0 > x1 - x0


def test_object_cache_invalidated_by_edits(open_copy):
    s = open_copy("images")
    before = O.page_objects(s, 0)
    assert O.page_objects(s, 0) is before or O.page_objects(s, 0) == before
    O.delete_objects(s, [find(s, 0, Kind.DRAWING)])
    assert all(o.kind is not Kind.DRAWING for o in O.page_objects(s, 0))


# --------------------------------------------------------------- hit-testing

def test_text_wins_over_image_underneath(open_copy):
    s = open_copy("images")
    line = find(s, 0, Kind.TEXT, "Text drawn on top")
    x0, y0, x1, y1 = line.hit_boxes[3]
    hits = O.objects_at(O.page_objects(s, 0), (x0 + x1) / 2, (y0 + y1) / 2)
    assert hits[0] is line
    assert any(o.kind is Kind.IMAGE for o in hits)


def test_image_hit_outside_text(open_copy):
    s = open_copy("images")
    hits = O.objects_at(O.page_objects(s, 0), 100, 120)
    assert hits[0].kind is Kind.IMAGE


def test_outline_hit_only_near_edge(open_copy):
    s = open_copy("images")  # stroked rectangle 300,340 - 500,440
    objs = O.page_objects(s, 0)
    assert any(o.kind is Kind.DRAWING for o in O.objects_at(objs, 300.5, 390))
    assert not any(o.kind is Kind.DRAWING for o in O.objects_at(objs, 400, 390))


def test_smaller_object_wins(open_copy):
    s = open_copy("overlap")
    objs = O.page_objects(s, 0)
    # A point on the red line: the line, not the big background box.
    assert O.objects_at(objs, 300, 600)[0].path_type == "s"
    # Empty part of the background box: the box.
    assert O.objects_at(objs, 500, 550)[0].path_type == "f"


def test_objects_in_rect(open_copy):
    s = open_copy("images")
    inside = O.objects_in_rect(O.page_objects(s, 0), (60, 90, 380, 310))
    assert {o.kind for o in inside} == {Kind.IMAGE, Kind.TEXT}
    assert len([o for o in inside if o.kind is Kind.IMAGE]) == 1


# ------------------------------------------------------------------ deletion

def test_delete_image_keeps_text_and_drawing(open_copy):
    s = open_copy("images")
    O.delete_objects(s, [find(s, 0, Kind.IMAGE)])
    page = s.doc[0]
    assert len(page.get_image_info()) == 1
    assert len(page.get_drawings()) == 1
    assert "Text drawn on top of the image." in page.get_text()
    assert s.undo_label == "Delete image"


def test_delete_image_shrinks_saved_file(open_copy):
    s = open_copy("images")
    before = s.path.stat().st_size
    O.delete_objects(s, [o for o in O.page_objects(s, 0) if o.kind is Kind.IMAGE])
    s.save()
    assert s.path.stat().st_size < before
    assert qpdf_ok(s.path)
    with pymupdf.open(s.path) as doc:
        assert not doc[0].get_images()


def test_delete_inline_image(open_copy):
    s = open_copy("overlap")
    O.delete_objects(s, [find(s, 0, Kind.IMAGE)])
    assert not s.doc[0].get_image_info()
    assert "Hello" in s.doc[0].get_text()


def test_delete_watermark_text_keeps_overlapping_body(open_copy):
    s = open_copy("overlap")
    O.delete_objects(s, [find(s, 0, Kind.TEXT, "CONFIDENTIAL")])
    text = s.doc[0].get_text()
    assert "CONFIDENTIAL" not in text
    for line in OVERLAP_BODY:
        assert line in text


def test_delete_part_of_text_object_keeps_positions(open_copy):
    s = open_copy("overlap")
    before = [w for w in words(s) if w[0] == "World"]
    hello = find(s, 0, Kind.TEXT, "Hello")
    # Delete only the glyphs of "Hello " (as if just that word were selected).
    word = O.PageObject(kind=Kind.TEXT, page=0, index=hello.index, bbox=hello.bbox,
                        display_bbox=hello.display_bbox, hit_boxes=hello.hit_boxes[:5],
                        text="Hello", origins=hello.origins[:5])
    O.delete_objects(s, [word])
    after = words(s)
    assert [w for w in after if w[0] == "World"] == before
    assert not [w for w in after if w[0] == "Hello"]


def test_delete_drawing_keeps_text_on_it(open_copy):
    s = open_copy("overlap")
    box = [o for o in O.page_objects(s, 0) if o.kind is Kind.DRAWING and o.path_type == "f"][0]
    O.delete_objects(s, [box])
    drawings = s.doc[0].get_drawings()
    assert len(drawings) == 1 and drawings[0]["type"] == "s"
    assert all(line in s.doc[0].get_text() for line in OVERLAP_BODY)


def test_delete_stroked_line(open_copy):
    s = open_copy("overlap")
    line = [o for o in O.page_objects(s, 0) if o.kind is Kind.DRAWING and o.path_type == "s"][0]
    O.delete_objects(s, [line])
    assert [d["type"] for d in s.doc[0].get_drawings()] == ["f"]


def test_delete_several_objects_one_undo_step(open_copy):
    s = open_copy("images")
    objs = O.page_objects(s, 0)
    O.delete_objects(s, [o for o in objs if o.kind is not Kind.TEXT])
    assert s.undo_label == "Delete 3 objects"
    assert not s.doc[0].get_image_info() and not s.doc[0].get_drawings()
    s.undo()
    assert len(s.doc[0].get_image_info()) == 2 and len(s.doc[0].get_drawings()) == 1


def test_text_in_shared_form_deleted_on_one_page_only(open_copy):
    s = open_copy("wm_xobject")
    O.delete_objects(s, [find(s, 0, Kind.TEXT, "SAMPLE")])
    assert "SAMPLE" not in s.doc[0].get_text()
    assert all("SAMPLE" in s.doc[i].get_text() for i in range(1, WATERMARK_PAGES))


def test_delete_shared_logo_on_one_page(open_copy):
    s = open_copy("shared_logo")
    O.delete_objects(s, [find(s, 2, Kind.IMAGE)])
    assert [len(s.doc[i].get_image_info()) for i in range(5)] == [1, 1, 0, 1, 1]


def test_matching_and_delete_everywhere(open_copy):
    s = open_copy("shared_logo")
    logo = find(s, 0, Kind.IMAGE)
    assert [m.page for m in O.matching_objects(s, logo)] == [0, 1, 2, 3, 4]
    assert O.delete_everywhere(s, logo) == 5
    assert all(not s.doc[i].get_image_info() for i in range(5))
    assert s.undo_label == "Delete image on 5 pages"
    before = s.path.stat().st_size
    s.save()
    assert s.path.stat().st_size < before
    with pymupdf.open(s.path) as doc:
        assert not any(page.get_images() for page in doc)


def test_delete_repeated_text_everywhere(open_copy):
    s = open_copy("wm_repeated_text")
    mark = find(s, 0, Kind.TEXT, "CONFIDENTIAL")
    assert O.delete_everywhere(s, mark) == WATERMARK_PAGES
    for page in s.doc:
        assert "CONFIDENTIAL" not in page.get_text()
        assert "quick brown fox" in page.get_text()


def test_same_text_elsewhere_is_not_matched(open_copy):
    s = open_copy("ten_pages")
    line = find(s, 0, Kind.TEXT, "quick brown fox")
    assert len(O.matching_objects(s, line)) == 10
    title = find(s, 0, Kind.TEXT, "Page 1")
    assert [m.page for m in O.matching_objects(s, title)] == [0]


def test_failed_delete_rolls_back(open_copy):
    s = open_copy("images")
    real = find(s, 0, Kind.IMAGE)
    ghost = O.PageObject(kind=Kind.IMAGE, page=0, index=9, bbox=(1, 1, 2, 2),
                         display_bbox=(1, 1, 2, 2), hit_boxes=((1, 1, 2, 2),), xref=real.xref)
    with pytest.raises(ObjectError):
        O.delete_objects(s, [real, ghost])
    assert len(s.doc[0].get_image_info()) == 2
    assert not s.can_undo


def test_deleted_text_is_gone_from_saved_file(open_copy):
    s = open_copy("overlap")
    O.delete_objects(s, [find(s, 0, Kind.TEXT, "CONFIDENTIAL")])
    s.save()
    assert qpdf_ok(s.path)
    with pymupdf.open(s.path) as doc:
        assert "CONFIDENTIAL" not in doc[0].get_text()
        raw = doc[0].read_contents()
        assert b"CONFIDENTIAL" not in raw


def _annotated_and_signed(path, signed=True):
    """A page with one image in its content and another drawn only by a signature
    field's appearance (like a signature stamp)."""
    import pikepdf
    import zlib
    with pikepdf.new() as pdf:
        def image(rgb):
            data = zlib.compress(bytes(rgb) * 4)
            return pdf.make_stream(data, Type=pikepdf.Name.XObject,
                                   Subtype=pikepdf.Name.Image, Width=2, Height=2,
                                   ColorSpace=pikepdf.Name.DeviceRGB, BitsPerComponent=8,
                                   Filter=pikepdf.Name.FlateDecode)
        content_image, stamp_image = image((200, 30, 30)), image((30, 30, 200))
        appearance = pdf.make_stream(
            b"q 160 0 0 45 0 0 cm /S Do Q", Type=pikepdf.Name.XObject,
            Subtype=pikepdf.Name.Form, BBox=[0, 0, 160, 45],
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(S=stamp_image)))
        widget = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget, FT=pikepdf.Name.Sig,
            T=pikepdf.String("Signature1"), Rect=[15, 750, 175, 795], F=4,
            AP=pikepdf.Dictionary(N=appearance)))
        if signed:
            widget.V = pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.Sig, Filter=pikepdf.Name("/Adobe.PPKLite"),
                Contents=pikepdf.String(b"\0" * 16), ByteRange=[0, 0, 0, 0]))
        page = pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 595, 842], Annots=[widget],
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=content_image)),
            Contents=pdf.make_stream(b"q 100 0 0 80 300 600 cm /I Do Q"))
        pdf.pages.append(pikepdf.Page(page))
        widget.P = pdf.pages[0].obj
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=[widget], SigFlags=3)
        pdf.save(path)
    return path


def test_images_drawn_by_annotations_are_not_page_objects(tmp_path):
    from palimpsest.core import placement
    s = DocumentSession.open(_annotated_and_signed(tmp_path / "signed.pdf"))
    assert len(s.doc[0].get_image_info()) == 2          # MuPDF lists both
    images = O.image_objects(s, 0)
    assert len(images) == 1 and images[0].bbox[0] == pytest.approx(300)
    placement.move_objects(s, images, 10, 0)            # the content image still moves
    assert O.image_objects(s, 0)[0].bbox[0] == pytest.approx(310)


def test_signed_documents_are_recognised(tmp_path):
    assert DocumentSession.open(_annotated_and_signed(tmp_path / "a.pdf")).is_signed
    unsigned = _annotated_and_signed(tmp_path / "b.pdf", signed=False)
    assert not DocumentSession.open(unsigned).is_signed
