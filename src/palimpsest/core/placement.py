"""Moving, copying and pasting page objects, exactly as they are drawn.

Selected objects are *isolated*: the page is copied and MuPDF's content filter removes
everything from the copy except their glyphs, images and paths (clipping paths and the
graphics state stay, so they look exactly as before). The copy is then drawn back onto
a page as a Form XObject (``show_pdf_page``), shifted to the new place.

* **Move** deletes the originals and places the isolated copy, shifted. The form is
  marked (``/PDFEditorPlaced``) with what it holds; moving the same objects again only
  changes the form's ``/Matrix``, so repeated moves don't nest forms.
* **Copy** makes a :class:`Fragment`: a one-page PDF holding the objects as they appear
  on screen (page rotation applied), for pasting on any page or into another document.
* **Paste** draws a fragment onto a page at a position.

Offsets are in displayed page coordinates (what the user sees, rotation applied).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field

import pymupdf

from palimpsest.core import content_stream as cs
from palimpsest.core import objects as O
from palimpsest.core.content_filter import filter_page, page_transform, pdf_to_page
from palimpsest.core.objects import Kind, ObjectError, PageObject
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import _add_resource

PLACED_KEY = "PDFEditorPlaced"      # on forms we placed: JSON of what they hold
MATCH_TOLERANCE = 1.0               # points, finding objects again after a change
PASTE_STEP = 12.0                   # points, offset of a paste over its original
MIME_TYPE = "application/x-palimpsest-objects"


@dataclass
class Fragment:
    """Copied objects: a one-page PDF (rotation 0, the size of the displayed page)."""

    pdf: bytes
    size: tuple[float, float]                       # displayed page size it came from
    boxes: list[tuple[str, tuple[float, float, float, float]]]  # kind, display bbox
    text: str = ""                                  # the text lines, for other apps
    source: tuple[int, int] = (0, 0)                # (id of document, page index)
    pastes: int = field(default=0, compare=False)   # pastes so far (to cascade them)

    @property
    def bbox(self) -> pymupdf.Rect:
        rect = pymupdf.Rect()
        for _kind, box in self.boxes:
            rect |= pymupdf.Rect(box)
        return rect

    def to_bytes(self) -> bytes:
        """Serialized for the system clipboard (MIME_TYPE)."""
        header = json.dumps({"size": self.size, "boxes": self.boxes, "text": self.text})
        return header.encode() + b"\n" + self.pdf

    @classmethod
    def from_bytes(cls, data: bytes) -> Fragment:
        header, _, pdf = bytes(data).partition(b"\n")
        info = json.loads(header)
        return cls(pdf=pdf, size=tuple(info["size"]), text=info.get("text", ""),
                   boxes=[(k, tuple(b)) for k, b in info["boxes"]])


# --------------------------------------------------------------------- isolate

def _isolate_here(doc: pymupdf.Document, index: int, targets: Sequence[PageObject]) -> int:
    """Add a copy of page ``index`` at the end of ``doc`` showing only ``targets``;
    returns its index. Raises ObjectError (the copy is removed again)."""
    doc.fullcopy_page(index)
    copy = doc.page_count - 1
    page = doc[copy]
    for annot in list(page.annots() or ()):
        page.delete_annot(annot)
    match = O.TargetMatcher(targets)
    filter_page(page,
                glyph=lambda origin: not match.glyph(origin),
                image=lambda rect: not match.image(rect),
                path=lambda rect, kind: not match.path(rect, kind),
                shading=lambda rect: True)
    if match.missing():
        doc.delete_page(copy)
        raise ObjectError(f"The selected {match.missing()} could not be located in the "
                          "page content, so nothing was changed.")
    cs.drop_empty_forms(doc, doc[copy])   # earlier forms holding only other objects
    return copy


def _place(doc: pymupdf.Document, page: pymupdf.Page, source_index: int,
           dx: float, dy: float, after_events: tuple[int, int] | None = None) -> int:
    """Draw page ``source_index`` of ``doc`` onto ``page`` as a form, so that it appears
    shifted by (dx, dy) in displayed coordinates. Returns the form's xref.

    The form keeps the source page's own PDF coordinates; its /Matrix maps them through
    the source's displayed coordinates (shifted) into the target's PDF coordinates, so
    rotation and crop boxes of either page don't matter.
    """
    source = doc[source_index]
    src_ctm, src_box = page_transform(source)
    dst_ctm, _ = page_transform(page)
    matrix = src_ctm * pymupdf.Matrix(1, 0, 0, 1, dx, dy) * ~dst_ctm
    kind, resources = doc.xref_get_key(source.xref, "Resources")
    if kind not in ("xref", "dict"):
        resources = "<<>>"
    xref = doc.get_new_xref()
    doc.update_object(xref, (
        "<</Type/XObject/Subtype/Form"
        f"/BBox[{_n(src_box.x0)} {_n(src_box.y0)} {_n(src_box.x1)} {_n(src_box.y1)}]"
        f"/Matrix[{' '.join(_n(v) for v in matrix)}]/Resources {resources}>>"))
    doc.update_stream(xref, source.read_contents())
    name = f"PEd{xref}"
    _add_resource(doc, page, "XObject", name, xref)
    if after_events is not None and _insert_in_order(doc, page, name, *after_events):
        return xref
    page.wrap_contents()   # balanced graphics state before our invocation
    invoke = doc.get_new_xref()
    doc.update_object(invoke, "<<>>")
    doc.update_stream(invoke, f"q /{name} Do Q".encode())
    contents = page.get_contents()
    doc.xref_set_key(page.xref, "Contents",
                     "[" + " ".join(f"{x} 0 R" for x in [*contents, invoke]) + "]")
    return xref


def _insert_in_order(doc, page, name: str, before: int, total: int) -> bool:
    """Draw form ``name`` after the first ``before`` drawing events of the page (keeps
    the moved objects' place in the stacking order). False if that can't be done."""
    ops = cs.page_ops(page)
    point = cs.drawing_insertion_point(doc, page, ops, before, total)
    if point is None:
        return False
    undo = ~point.ctm
    reset = _reset_state(doc, page)
    invoke = cs.parse(f"q {' '.join(_n(v) for v in undo)} cm {reset} /{name} Do Q".encode())
    cs.set_page_ops(page, ops[:point.index] + invoke + ops[point.index:])
    return True


# The graphics state a page starts with. The form's content was captured from the
# start of a page, so wherever it's drawn it must start from this state too.
_INITIAL_STATE = ("0 g 0 G 1 w 0 J 0 j 10 M [] 0 d /RelativeColorimetric ri 1 i "
                  "0 Tc 0 Tw 100 Tz 0 TL 0 Ts 0 Tr")
_RESET_GS = "<</Type/ExtGState/CA 1/ca 1/BM/Normal/SMask/None/AIS false/TK true/SA false>>"


def _reset_state(doc: pymupdf.Document, page: pymupdf.Page) -> str:
    gs = doc.get_new_xref()
    doc.update_object(gs, _RESET_GS)
    _add_resource(doc, page, "ExtGState", f"PEdGS{gs}", gs)
    return f"{_INITIAL_STATE} /PEdGS{gs} gs"


def _n(value: float) -> str:
    text = f"{value:.9f}".rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"


def _expected(targets: Sequence[PageObject], dx: float, dy: float):
    return [(t.kind.value, tuple(pymupdf.Rect(t.display_bbox) + (dx, dy, dx, dy)))
            for t in targets]


def find_objects(session: DocumentSession, index: int, boxes) -> list[PageObject]:
    """The objects on page ``index`` at these (kind, display bbox) places."""
    found: list[PageObject] = []
    candidates = O.page_objects(session, index)
    for kind, box in boxes:
        best = None
        for obj in candidates:
            if obj.kind.value != kind or obj in found:
                continue
            error = max(abs(a - b) for a, b in zip(obj.display_bbox, box))
            if error <= MATCH_TOLERANCE and (best is None or error < best[0]):
                best = (error, obj)
        if best is not None:
            found.append(best[1])
    return found


# ------------------------------------------------------------------------ move

def move_objects(session: DocumentSession, targets: Sequence[PageObject],
                 dx: float, dy: float) -> list[PageObject]:
    """Move objects by a displayed offset (one undo step); returns them at their new place.

    Raises ObjectError (and changes nothing) if an object can't be located.
    """
    if not targets or (abs(dx) < 1e-6 and abs(dy) < 1e-6):
        return list(targets)
    by_page: dict[int, list[PageObject]] = {}
    for t in targets:
        by_page.setdefault(t.page, []).append(t)
    label = "Move " + O.delete_label(targets).removeprefix("Delete ")
    with session.edit(label) as doc:
        for index, page_targets in by_page.items():
            if not _relocate(doc, doc[index], page_targets, dx, dy):
                _move_on_page(doc, index, page_targets, dx, dy)
    moved: list[PageObject] = []
    for index, page_targets in by_page.items():
        moved += find_objects(session, index, _expected(page_targets, dx, dy))
    return moved


def _move_on_page(doc, index, targets, dx, dy) -> None:
    order = _drawing_order(doc[index], targets)
    copy = _isolate_here(doc, index, targets)
    try:
        page = doc[index]   # (adding a page invalidates earlier Page objects)
        O.delete_on_page(page, list(targets))
        cs.drop_empty_forms(doc, page)   # empty forms draw no events: order still holds
        xref = _place(doc, page, copy, dx, dy, after_events=order)
    finally:
        doc.delete_page(copy)
    _mark(doc, xref, targets)


def _drawing_order(page: pymupdf.Page, targets) -> tuple[int, int] | None:
    """(drawing events before the first target, events that aren't targets), as MuPDF
    reports them; None if no target was seen."""
    match = O.TargetMatcher(targets)
    events = {"before": 0, "others": 0, "first": None}

    def note(is_target: bool) -> bool:
        if is_target and events["first"] is None:
            events["first"] = events["before"]
        if not is_target:
            events["others"] += 1
            if events["first"] is None:
                events["before"] += 1
        return False

    filter_page(page, glyph=lambda o: note(match.glyph(o)),
                image=lambda r: note(match.image(r)),
                path=lambda r, k: note(match.path(r, k)),
                shading=lambda r: note(False), dry_run=True)
    if events["first"] is None:
        return None
    return events["first"], events["others"]


def _mark(doc: pymupdf.Document, xref: int, targets: Sequence[PageObject]) -> None:
    """Record on our form what it holds: the targets' boxes (unrotated page coordinates)
    as they were, i.e. at the identity matrix (the copy has the page's own geometry)."""
    info = {"matrix": [1, 0, 0, 1, 0, 0],
            "objects": [[t.kind.value, *t.bbox] for t in targets]}
    doc.xref_set_key(xref, PLACED_KEY, pymupdf.get_pdf_str(json.dumps(info)))


def _matrix(doc: pymupdf.Document, xref: int) -> pymupdf.Matrix:
    kind, value = doc.xref_get_key(xref, "Matrix")
    if kind != "array":
        return pymupdf.Matrix(pymupdf.Identity)
    return pymupdf.Matrix(*[float(v) for v in value.strip("[] ").split()])


def _relocate(doc, page, targets, dx, dy) -> bool:
    """If ``targets`` are exactly what one of our placed forms holds, shift that form."""
    to_page = pdf_to_page(page)
    wanted = sorted((t.kind.value, *t.bbox) for t in targets)
    for xref, _name, invoker, _bbox in page.get_xobjects():
        if invoker != 0:
            continue
        kind, raw = doc.xref_get_key(xref, PLACED_KEY)
        if kind != "string":
            continue
        try:
            info = json.loads(raw)
            then = pymupdf.Matrix(*info["matrix"])
        except (ValueError, KeyError, TypeError):
            continue
        # How far the form moved since it was marked, in page coordinates.
        since = ~to_page * ~then * _matrix(doc, xref) * to_page
        held = []
        for k, x0, y0, x1, y1 in info["objects"]:
            box = pymupdf.Rect(x0, y0, x1, y1) * since
            held.append((k, box.x0, box.y0, box.x1, box.y1))
        held.sort()
        if len(held) != len(wanted) or not all(
                a[0] == b[0] and max(abs(p - q) for p, q in zip(a[1:], b[1:]))
                <= MATCH_TOLERANCE for a, b in zip(held, wanted)):
            continue
        if _invocations(doc, xref) != 1:
            continue
        ctm, _ = page_transform(page)
        shift = ctm * pymupdf.Matrix(1, 0, 0, 1, dx, dy) * ~ctm
        new = _matrix(doc, xref) * shift
        doc.xref_set_key(xref, "Matrix", "[" + " ".join(_n(v) for v in new) + "]")
        return True
    return False


def _invocations(doc: pymupdf.Document, xref: int) -> int:
    return sum(1 for page in doc for x, *_rest in page.get_xobjects() if x == xref)


# ------------------------------------------------------------------ copy, paste

def copy_objects(session: DocumentSession, targets: Sequence[PageObject]) -> Fragment:
    """The objects (all on one page) as a fragment; the document doesn't change."""
    if not targets:
        raise ObjectError("Nothing is selected.")
    index = targets[0].page
    if any(t.page != index for t in targets):
        raise ObjectError("Copy objects from one page at a time.")
    work = pymupdf.open()
    try:
        work.insert_pdf(session.doc, from_page=index, to_page=index, annots=False,
                        links=False)
        _isolate_here(work, 0, [_on_page(t, 0) for t in targets])
        work.delete_page(0)
        size = (work[0].rect.width, work[0].rect.height)
        pdf = work.tobytes(garbage=3, deflate=True)
    finally:
        work.close()
    texts = [t.text for t in sorted(targets, key=lambda t: (t.display_bbox[1],
                                                           t.display_bbox[0]))
             if t.kind is Kind.TEXT]
    return Fragment(pdf=pdf, size=size,
                    boxes=[(t.kind.value, tuple(t.display_bbox)) for t in targets],
                    text="\n".join(texts), source=(id(session), index))


def _on_page(obj: PageObject, index: int) -> PageObject:
    from dataclasses import replace
    return replace(obj, page=index)


def cut_objects(session: DocumentSession, targets: Sequence[PageObject]) -> Fragment:
    fragment = copy_objects(session, targets)
    O.delete_objects(session, targets, "Cut " + O.delete_label(targets).removeprefix(
        "Delete "))
    fragment.source = (0, -1)   # nothing left to paste over
    return fragment


def paste_offset(session: DocumentSession, index: int, fragment: Fragment,
                 at: tuple[float, float] | None = None) -> tuple[float, float]:
    """Where a paste goes, as an offset from where the objects were copied:

    * centred on ``at`` (a displayed page point) if given;
    * else the same place, stepped down-right while the originals are still there;
    * always moved (as little as possible) to lie on the page.
    """
    box = fragment.bbox
    if at is not None:
        dx, dy = at[0] - (box.x0 + box.x1) / 2, at[1] - (box.y0 + box.y1) / 2
    elif fragment.source == (id(session), index):
        fragment.pastes += 1
        dx = dy = PASTE_STEP * fragment.pastes
    else:
        dx = dy = 0.0
    width, height = session.page_size(index)
    dx = _into(box.x0 + dx, box.x1 + dx, width) - box.x0
    dy = _into(box.y0 + dy, box.y1 + dy, height) - box.y0
    return dx, dy


def _into(low: float, high: float, size: float) -> float:
    """Start of [low, high] moved into [0, size] (aligned to 0 if it doesn't fit)."""
    if high > size:
        low -= high - size
    return max(low, 0.0)


def paste(session: DocumentSession, index: int, fragment: Fragment,
          offset: tuple[float, float] = (0.0, 0.0)) -> list[PageObject]:
    """Draw ``fragment`` on page ``index`` shifted by ``offset`` (one undo step)."""
    dx, dy = offset
    source = pymupdf.open(stream=fragment.pdf, filetype="pdf")
    try:
        with session.edit("Paste") as doc:
            doc.insert_pdf(source, annots=False, links=False)
            temp = doc.page_count - 1
            try:
                _place(doc, doc[index], temp, dx, dy)
            finally:
                doc.delete_page(temp)
    finally:
        source.close()
    boxes = [(k, tuple(pymupdf.Rect(b) + (dx, dy, dx, dy))) for k, b in fragment.boxes]
    return find_objects(session, index, boxes)


def paste_image(session: DocumentSession, index: int, data: bytes,
                at: tuple[float, float] | None = None) -> list[PageObject]:
    """Insert an image (PNG/JPEG bytes from another app) at its size in points
    (96 dpi), fitted into the page, centred on ``at`` or on the page."""
    try:
        pixmap = pymupdf.Pixmap(data)
    except Exception as exc:  # noqa: BLE001 - any decoding failure
        raise ObjectError("The clipboard image could not be read.") from exc
    page = session.doc[index]
    width, height = pixmap.width * 72 / 96, pixmap.height * 72 / 96
    area = page.rect
    scale = min(1.0, area.width * 0.9 / width, area.height * 0.9 / height)
    width, height = width * scale, height * scale
    cx, cy = at if at is not None else (area.width / 2, area.height / 2)
    shown = pymupdf.Rect(cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)
    with session.edit("Paste image") as doc:
        page = doc[index]
        page.insert_image(shown * page.derotation_matrix, stream=data,
                          rotate=-page.rotation % 360)
    return find_objects(session, index, [("image", tuple(shown))])


# --------------------------------------------------------------------- preview

@dataclass
class Preview:
    """What a move looks like, for showing it live while dragging or nudging."""

    background: pymupdf.Pixmap     # the page without the objects (RGB, whole page)
    objects: pymupdf.Pixmap        # the objects alone (RGBA, transparent elsewhere)
    rect: pymupdf.Rect             # where ``objects`` sits, displayed page coordinates


PREVIEW_MARGIN = 2.0               # points around the objects (strokes, antialiasing)


def preview(session: DocumentSession, targets: Sequence[PageObject],
            scale: float) -> Preview:
    """Render the page without ``targets`` and the targets alone at ``scale`` pixels
    per point. Nothing in the document changes. Raises ObjectError."""
    index = targets[0].page
    local = [_on_page(t, 0) for t in targets]
    matrix = pymupdf.Matrix(scale, scale)
    work = pymupdf.open()
    try:
        work.insert_pdf(session.doc, from_page=index, to_page=index)
        copy = _isolate_here(work, 0, local)
        rect = pymupdf.Rect()
        for t in targets:
            rect |= pymupdf.Rect(t.display_bbox)
        rect = (rect + (-PREVIEW_MARGIN, -PREVIEW_MARGIN, PREVIEW_MARGIN, PREVIEW_MARGIN)) \
            & work[copy].rect
        shown = work[copy].get_pixmap(matrix=matrix, clip=rect, alpha=True,
                                      annots=False)
        O.delete_on_page(work[0], local, strict=False)
        background = work[0].get_pixmap(matrix=matrix, alpha=False)
    finally:
        work.close()
    return Preview(background, shown, rect)


FRAGMENT_IMAGE_DPI = 150
FRAGMENT_IMAGE_MAX_PIXELS = 16_000_000


def fragment_image(fragment: Fragment, dpi: int = FRAGMENT_IMAGE_DPI) -> bytes | None:
    """A PNG picture of the fragment's objects (transparent background), for pasting
    into other applications; None if there is nothing to show."""
    rect = fragment.bbox
    if rect.is_empty:
        return None
    scale = dpi / 72
    area = rect.width * rect.height * scale * scale
    if area > FRAGMENT_IMAGE_MAX_PIXELS:
        scale *= (FRAGMENT_IMAGE_MAX_PIXELS / area) ** 0.5
    try:
        with pymupdf.open(stream=fragment.pdf, filetype="pdf") as doc:
            clip = rect & doc[0].rect
            if clip.is_empty:
                return None
            pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip,
                                    alpha=True, annots=False)
            return pix.tobytes("png")
    except (RuntimeError, ValueError):
        return None
