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
* **Transform** (resize) is a move by any matrix: the form's ``/Matrix`` scales too, so
  images are never resampled.
* **Opacity** draws the form as a transparency group under an ExtGState with ``/ca``.
* **Arrange** moves the form's invocation to another place in the drawing order.

Offsets and matrices are in displayed page coordinates (what the user sees, rotation
applied).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field

import pymupdf

from palimpsest.core import content_stream as cs
from palimpsest.core import objects as O
from palimpsest.core import shapes as S
from palimpsest.core.content_filter import filter_page, page_transform, pdf_to_page
from palimpsest.core.objects import Kind, ObjectError, PageObject
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import _add_resource

PLACED_KEY = "PDFEditorPlaced"      # on forms we placed: JSON of what they hold
MATCH_TOLERANCE = 1.0               # points, finding objects again after a change
PASTE_STEP = 12.0                   # points, offset of a paste over its original
MIME_TYPE = "application/x-palimpsest-objects"
# Our forms' /BBox reaches this far (points) around the page: a form clips what it draws
# to its BBox, so with the page's own box, the part of an object that was off the page
# when it was placed would stay cut off after moving it back.
FORM_REACH = 14400.0


@dataclass
class Fragment:
    """Copied objects: a one-page PDF (rotation 0, the size of the displayed page)."""

    pdf: bytes
    size: tuple[float, float]                       # displayed page size it came from
    boxes: list[tuple[str, tuple[float, float, float, float]]]  # kind, display bbox
    text: str = ""                                  # the text lines, for other apps
    source: tuple[int, int] = (0, 0)                # (id of document, page index)
    pastes: int = field(default=0, compare=False)   # pastes so far (to cascade them)
    shapes: list[dict] = field(default_factory=list)  # shapes.record()s, displayed

    @property
    def bbox(self) -> pymupdf.Rect:
        rect = pymupdf.Rect()
        for _kind, box in self.boxes:
            rect |= pymupdf.Rect(box)
        return rect

    def to_bytes(self) -> bytes:
        """Serialized for the system clipboard (MIME_TYPE)."""
        header = json.dumps({"size": self.size, "boxes": self.boxes, "text": self.text,
                             "shapes": self.shapes})
        return header.encode() + b"\n" + self.pdf

    @classmethod
    def from_bytes(cls, data: bytes) -> Fragment:
        header, _, pdf = bytes(data).partition(b"\n")
        info = json.loads(header)
        return cls(pdf=pdf, size=tuple(info["size"]), text=info.get("text", ""),
                   boxes=[(k, tuple(b)) for k, b in info["boxes"]],
                   shapes=[r for r in info.get("shapes", []) if isinstance(r, dict)])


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


def _shift(dx: float, dy: float) -> pymupdf.Matrix:
    return pymupdf.Matrix(1, 0, 0, 1, dx, dy)


def _place(doc: pymupdf.Document, page: pymupdf.Page, source_index: int,
           move: pymupdf.Matrix, after_events: tuple[int, int] | None = None) -> int:
    """Draw page ``source_index`` of ``doc`` onto ``page`` as a form, so that it appears
    transformed by ``move`` in displayed coordinates. Returns the form's xref.

    The form keeps the source page's own PDF coordinates; its /Matrix maps them through
    the source's displayed coordinates (shifted) into the target's PDF coordinates, so
    rotation and crop boxes of either page don't matter.
    """
    source = doc[source_index]
    src_ctm, src_box = page_transform(source)
    dst_ctm, _ = page_transform(page)
    matrix = src_ctm * move * ~dst_ctm
    kind, resources = doc.xref_get_key(source.xref, "Resources")
    if kind not in ("xref", "dict"):
        resources = "<<>>"
    xref = doc.get_new_xref()
    doc.update_object(xref, (
        "<</Type/XObject/Subtype/Form"
        f"/BBox{_reach(src_box)}"
        f"/Matrix[{' '.join(_n(v) for v in matrix)}]/Resources {resources}>>"))
    doc.update_stream(xref, source.read_contents())
    name = f"PEd{xref}"
    _add_resource(doc, page, "XObject", name, xref)
    if after_events is not None and _insert_in_order(doc, page, name, *after_events):
        return xref
    _invoke_on_top(doc, page, name)
    return xref


def _reach(box: pymupdf.Rect) -> str:
    """A /BBox around ``box`` that clips nothing near it (FORM_REACH)."""
    r = FORM_REACH
    return (f"[{_n(min(box.x0, -r))} {_n(min(box.y0, -r))} "
            f"{_n(max(box.x1, r))} {_n(max(box.y1, r))}]")


def _widen_forms(doc: pymupdf.Document, page: pymupdf.Page) -> None:
    """Give our forms on the page (also nested ones) a BBox that clips nothing. Forms
    placed before this fix had the page's box, which cut off whatever was off the page
    at the time; the content is all still there, so this shows it again."""
    for xref, _name, _invoker, bbox in page.get_xobjects():
        if doc.xref_get_key(xref, PLACED_KEY)[0] != "string":
            continue
        kind, value = doc.xref_get_key(xref, "BBox")
        if kind != "array":
            continue
        try:
            x0, y0, x1, y1 = (float(v) for v in value.strip("[] ").split())
        except ValueError:
            continue
        if x0 > -FORM_REACH or y0 > -FORM_REACH or x1 < FORM_REACH or y1 < FORM_REACH:
            doc.xref_set_key(xref, "BBox", _reach(pymupdf.Rect(x0, y0, x1, y1)))


def _invoke_on_top(doc: pymupdf.Document, page: pymupdf.Page, name: str,
                   alpha: str = "") -> None:
    page.wrap_contents()   # balanced graphics state before our invocation
    invoke = doc.get_new_xref()
    doc.update_object(invoke, "<<>>")
    doc.update_stream(invoke, f"q {alpha}/{name} Do Q".encode())
    contents = page.get_contents()
    doc.xref_set_key(page.xref, "Contents",
                     "[" + " ".join(f"{x} 0 R" for x in [*contents, invoke]) + "]")


def _insert_in_order(doc, page, name: str, before: int, total: int,
                     ops: list | None = None, alpha: str = "") -> bool:
    """Draw form ``name`` after the first ``before`` drawing events of the page (keeps
    the moved objects' place in the stacking order). False if that can't be done.
    ``ops``: the page's content if already parsed; ``alpha``: an opacity ``gs``."""
    ops = cs.page_ops(page) if ops is None else ops
    point = cs.drawing_insertion_point(doc, page, ops, before, total)
    if point is None:
        return False
    undo = ~point.ctm
    reset = _reset_state(doc, page)
    invoke = cs.parse(f"q {' '.join(_n(v) for v in undo)} cm {reset} {alpha}/{name} Do Q"
                      .encode())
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


def _expected(targets: Sequence[PageObject], move: pymupdf.Matrix):
    return [(t.kind.value, tuple(pymupdf.Rect(t.display_bbox) * move)) for t in targets]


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
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return list(targets)
    label = "Move " + O.delete_label(targets).removeprefix("Delete ")
    return transform_objects(session, targets, _shift(dx, dy), label)


def transform_objects(session: DocumentSession, targets: Sequence[PageObject],
                      move: pymupdf.Matrix, label: str) -> list[PageObject]:
    """Transform objects by ``move`` (displayed coordinates) as one undo step; returns
    them at their new place. Raises ObjectError (nothing changed) if one can't be found."""
    if not targets:
        return []
    by_page: dict[int, list[PageObject]] = {}
    for t in targets:
        by_page.setdefault(t.page, []).append(t)
    with session.edit(label) as doc:
        for index, page_targets in by_page.items():
            if not _relocate(doc, doc[index], page_targets, move):
                _move_on_page(doc, index, page_targets, move)
            _widen_forms(doc, doc[index])
    moved: list[PageObject] = []
    for index, page_targets in by_page.items():
        moved += find_objects(session, index, _expected(page_targets, move))
    return moved


def resize_matrix(old: Sequence[float], new: Sequence[float]) -> pymupdf.Matrix:
    """The displayed-coordinate matrix that maps rectangle ``old`` onto ``new``."""
    ox0, oy0, ox1, oy1 = old
    nx0, ny0, nx1, ny1 = new
    if ox1 - ox0 <= 0 or oy1 - oy0 <= 0:
        raise ObjectError("The object has no size to scale.")
    sx, sy = (nx1 - nx0) / (ox1 - ox0), (ny1 - ny0) / (oy1 - oy0)
    return _shift(-ox0, -oy0) * pymupdf.Matrix(sx, 0, 0, sy, 0, 0) * _shift(nx0, ny0)


MIN_SIZE = 1.0      # points: the smallest a resized object may get


def resize_objects(session: DocumentSession, targets: Sequence[PageObject],
                   new_box: Sequence[float]) -> list[PageObject]:
    """Scale the objects (all on one page) so that together they fill ``new_box``
    (displayed coordinates); one undo step "Resize …"."""
    box = _union(targets)
    if new_box[2] - new_box[0] < MIN_SIZE or new_box[3] - new_box[1] < MIN_SIZE:
        raise ObjectError(f"An object can't be smaller than {MIN_SIZE:g} pt.")
    label = "Resize " + O.delete_label(targets).removeprefix("Delete ")
    return transform_objects(session, targets, resize_matrix(box, new_box), label)


def _union(targets: Sequence[PageObject]) -> pymupdf.Rect:
    box = pymupdf.Rect(targets[0].display_bbox)
    for t in targets[1:]:
        box |= pymupdf.Rect(t.display_bbox)
    return box


def _forget_shapes(doc: pymupdf.Document, page: pymupdf.Page, targets) -> None:
    """Drop the targets' shape records from the forms they are drawn by now (they are
    about to be isolated into a new form, which records them)."""
    boxes = [pymupdf.Rect(S.boxes(t.shape)[0]) for t in targets if t.shape is not None]
    if not boxes:
        return
    ctm, _ = page_transform(page)
    for xref, _name, invoker, _bbox in page.get_xobjects():
        info = _info(doc, xref) if invoker == 0 else {}
        records = info.get("shapes")
        if not records:
            continue
        to_display = _matrix(doc, xref) * ctm
        kept = []
        for rec in records:
            try:
                box = pymupdf.Rect(rec["box"]) * to_display
            except (KeyError, TypeError, ValueError):
                continue
            if not any(max(abs(a - b) for a, b in zip(box, t)) <= MATCH_TOLERANCE
                       for t in boxes):
                kept.append(rec)
        if len(kept) != len(records):
            info["shapes"] = kept
            _set_info(doc, xref, info)


def _move_on_page(doc, index, targets, move: pymupdf.Matrix) -> int:
    order = _drawing_order(doc[index], targets)
    _forget_shapes(doc, doc[index], targets)
    copy = _isolate_here(doc, index, targets)
    try:
        page = doc[index]   # (adding a page invalidates earlier Page objects)
        O.delete_on_page(page, list(targets))
        cs.drop_empty_forms(doc, page)   # empty forms draw no events: order still holds
        xref = _place(doc, page, copy, move, after_events=order)
    finally:
        doc.delete_page(copy)
    _mark(doc, xref, targets, ~page_transform(doc[index])[0])
    return xref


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


def _mark(doc: pymupdf.Document, xref: int, targets: Sequence[PageObject],
          to_form: pymupdf.Matrix) -> None:
    """Record on our form what it holds: the targets' boxes (unrotated page coordinates)
    as they were, i.e. at the identity matrix (the copy has the page's own geometry),
    and the shapes among them (``to_form`` maps displayed coordinates to the form's)."""
    info = {"matrix": [1, 0, 0, 1, 0, 0],
            "objects": [[t.kind.value, *t.bbox] for t in targets]}
    records = [S.record(t.shape, to_form) for t in targets if t.shape is not None]
    if records:
        info["shapes"] = records
    _set_info(doc, xref, info)


def _matrix(doc: pymupdf.Document, xref: int) -> pymupdf.Matrix:
    kind, value = doc.xref_get_key(xref, "Matrix")
    if kind != "array":
        return pymupdf.Matrix(pymupdf.Identity)
    return pymupdf.Matrix(*[float(v) for v in value.strip("[] ").split()])


def _relocate(doc, page, targets, move: pymupdf.Matrix) -> bool:
    """If ``targets`` are exactly what one of our placed forms holds, transform that
    form."""
    found = _own_form(doc, page, targets)
    if found is None:
        return False
    xref, _name = found
    ctm, _ = page_transform(page)
    new = _matrix(doc, xref) * ctm * move * ~ctm
    doc.xref_set_key(xref, "Matrix", "[" + " ".join(_n(v) for v in new) + "]")
    return True


def _own_form(doc, page, targets) -> tuple[int, str] | None:
    """(xref, resource name) of our placed form that holds exactly ``targets`` and is
    drawn once, directly by the page; None if there is none."""
    to_page = pdf_to_page(page)
    wanted = sorted((t.kind.value, *t.bbox) for t in targets)
    for xref, name, invoker, _bbox in page.get_xobjects():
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
        return xref, name
    return None


def _form_for(doc, index: int, targets) -> tuple[int, str]:
    """Our placed form holding exactly ``targets`` on page ``index``: the existing one,
    or a new one made by isolating them where they are (an identity move)."""
    found = _own_form(doc, doc[index], targets)
    if found is not None:
        return found
    xref = _move_on_page(doc, index, targets, pymupdf.Matrix(pymupdf.Identity))
    return xref, f"PEd{xref}"


def _info(doc: pymupdf.Document, xref: int) -> dict:
    kind, raw = doc.xref_get_key(xref, PLACED_KEY)
    try:
        info = json.loads(raw) if kind == "string" else {}
    except ValueError:
        info = {}
    return info if isinstance(info, dict) else {}


def _set_info(doc: pymupdf.Document, xref: int, info: dict) -> None:
    doc.xref_set_key(xref, PLACED_KEY, pymupdf.get_pdf_str(json.dumps(info)))


def _invocations(doc: pymupdf.Document, xref: int) -> int:
    return sum(1 for page in doc for x, *_rest in page.get_xobjects() if x == xref)


# ------------------------------------------------------------ opacity, arrange

# Operators our invocations set before ``Do`` (see _insert_in_order, _reset_state).
_INVOCATION_STATE = {"cm", "gs", "g", "G", "w", "J", "j", "M", "d", "ri", "i", "Tc", "Tw",
                     "Tz", "TL", "Ts", "Tr"}


def _invocation_range(ops: list, name: str) -> tuple[int, int] | None:
    """The ops[start:end] that draw form ``name``: ``q <state> /name Do Q``."""
    for d, item in enumerate(ops):
        if cs.operator(item) != "Do" or str(item.operands[0]) != "/" + name:
            continue
        start = d
        while start > 0 and cs.operator(ops[start - 1]) in _INVOCATION_STATE:
            start -= 1
        if start == 0 or cs.operator(ops[start - 1]) != "q":
            return None
        if d + 1 >= len(ops) or cs.operator(ops[d + 1]) != "Q":
            return None
        return start - 1, d + 2
    return None


def _alpha_gs(doc: pymupdf.Document, page: pymupdf.Page, opacity: float) -> str:
    """A ``gs`` operator setting the opacity (fill and stroke), or "" for 100%."""
    if opacity >= 1.0:
        return ""
    gs = doc.get_new_xref()
    value = _n(round(max(0.0, opacity), 4))
    doc.update_object(gs, f"<</Type/ExtGState/ca {value}/CA {value}>>")
    _add_resource(doc, page, "ExtGState", f"PEdA{gs}", gs)
    return f"/PEdA{gs} gs "


def _reinvoke(doc: pymupdf.Document, page: pymupdf.Page, name: str, opacity: float,
              events_before: int | None = None) -> None:
    """Draw form ``name`` again with ``opacity``, after the first ``events_before``
    drawing events of the rest of the page (None: where it is now)."""
    _widen_forms(doc, page)
    ops = cs.page_ops(page)
    found = _invocation_range(ops, name)
    counts = cs._event_counts(doc, page.xref, ops, is_page=True)
    if found is None or counts is None:
        raise ObjectError("The page's content is too unusual to change this here.")
    start, end = found
    before = sum(counts[:start]) if events_before is None else events_before
    rest = ops[:start] + ops[end:]
    total = sum(counts) - sum(counts[start:end])
    alpha = _alpha_gs(doc, page, opacity)
    if _insert_in_order(doc, page, name, before, total, ops=rest, alpha=alpha):
        return
    if before < total:
        raise ObjectError("The page's content is too unusual to change this here.")
    cs.set_page_ops(page, rest)
    _invoke_on_top(doc, page, name, alpha)


def _by_page(targets: Sequence[PageObject]) -> dict[int, list[PageObject]]:
    pages: dict[int, list[PageObject]] = {}
    for t in targets:
        pages.setdefault(t.page, []).append(t)
    return pages


def opacity_of(session: DocumentSession, targets: Sequence[PageObject]) -> float:
    """The opacity we gave these objects (1.0 if none: their own transparency, if any,
    always stays and is multiplied by this)."""
    if not targets:
        return 1.0
    page = session.doc[targets[0].page]
    found = _own_form(session.doc, page, targets)
    if found is None:
        return 1.0
    return float(_info(session.doc, found[0]).get("opacity", 1.0))


def set_opacity(session: DocumentSession, targets: Sequence[PageObject],
                opacity: float) -> list[PageObject]:
    """Draw the objects with ``opacity`` (0–1) as one undo step "Change opacity". The
    objects are drawn as one transparency group, so overlaps among them don't show
    through each other; their own transparency is kept (multiplied)."""
    if not targets:
        return []
    opacity = min(1.0, max(0.0, opacity))
    with session.edit("Change opacity") as doc:
        for index, page_targets in _by_page(targets).items():
            xref, name = _form_for(doc, index, page_targets)
            _apply_opacity(doc, index, xref, name, opacity)
    found: list[PageObject] = []
    for index, page_targets in _by_page(targets).items():
        found += find_objects(session, index, _expected(page_targets, _shift(0, 0)))
    return found


def _apply_opacity(doc: pymupdf.Document, index: int, xref: int, name: str,
                   opacity: float) -> None:
    """Draw our form as a transparency group at ``opacity``; at 100% as a plain form
    again (exactly as before)."""
    info = _info(doc, xref)
    if opacity < 1.0:
        info["opacity"] = round(opacity, 4)
        doc.xref_set_key(xref, "Group", "<</Type/Group/S/Transparency>>")
    else:
        info.pop("opacity", None)
        doc.xref_set_key(xref, "Group", "null")
    _set_info(doc, xref, info)
    _reinvoke(doc, doc[index], name, opacity)


class Arrange:
    FRONT = "front"
    FORWARD = "forward"
    BACKWARD = "backward"
    BACK = "back"


ARRANGE_LABELS = {Arrange.FRONT: "Bring to front", Arrange.FORWARD: "Bring forward",
                  Arrange.BACKWARD: "Send backward", Arrange.BACK: "Send to back"}


def _events(page: pymupdf.Page) -> list[tuple]:
    """Every drawing event of the page, in drawing order: ("glyph", point), ("image",
    rect), ("path", rect, kind), ("shading", rect); unrotated page coordinates."""
    events: list[tuple] = []

    def note(*event) -> bool:
        events.append(event)
        return False

    filter_page(page, glyph=lambda o: note("glyph", o), image=lambda r: note("image", r),
                path=lambda r, k: note("path", r, k), shading=lambda r: note("shading", r),
                dry_run=True)
    return events


class _Owners:
    """Which of the objects overlapping the targets each drawing event belongs to."""

    def __init__(self, session: DocumentSession, targets: Sequence[PageObject]) -> None:
        index = targets[0].page
        box = pymupdf.Rect(targets[0].bbox)
        for t in targets[1:]:
            box |= pymupdf.Rect(t.bbox)
        self.box = box
        self.targets = O.TargetMatcher(targets)
        self.others = [(o, O.TargetMatcher([o])) for o in O.page_objects(session, index)
                       if o not in targets and pymupdf.Rect(o.bbox).intersects(box)]

    def is_target(self, event: tuple) -> bool:
        return _hits(self.targets, event)

    def owner(self, event: tuple):
        if event[0] == "shading":
            return ("shading", tuple(event[1])) if event[1].intersects(self.box) else None
        for obj, match in self.others:
            if _hits(match, event):
                return obj
        return None


def _hits(match: O.TargetMatcher, event: tuple) -> bool:
    kind = event[0]
    if kind == "glyph":
        return match.glyph(event[1])
    if kind == "image":
        return match.image(event[1])
    if kind == "path":
        return match.path(event[1], event[2])
    return False


def _arrange_target(events: list[tuple], owners: _Owners, where: str,
                    first: int, last: int) -> int | None:
    """Where the targets go, as a count of the *other* events drawn before them; None if
    nothing overlapping is in the way. ``first``..``last``: the targets' events."""
    others = [e for i, e in enumerate(events) if not first <= i <= last]
    at = first                       # others drawn before the targets now
    owner = [owners.owner(e) for e in others]
    above = [j for j in range(at, len(others)) if owner[j] is not None]
    below = [j for j in range(at) if owner[j] is not None]
    if where == Arrange.FRONT:
        return len(others) if above else None
    if where == Arrange.BACK:
        return 0 if below else None
    if where == Arrange.FORWARD:
        if not above:
            return None
        o = owner[above[0]]
        return max(j for j in range(len(others)) if owner[j] == o) + 1
    if not below:
        return None
    o = owner[below[-1]]
    return min(j for j in range(len(others)) if owner[j] == o)


def _target_span(events: list[tuple], owners: _Owners) -> tuple[int, int] | None:
    hits = [i for i, e in enumerate(events) if owners.is_target(e)]
    return (hits[0], hits[-1]) if hits else None


def arrange_options(session: DocumentSession, targets: Sequence[PageObject]) -> set[str]:
    """Which of the Arrange moves would change anything (nothing is changed)."""
    if not targets or len({t.page for t in targets}) != 1:
        return set()
    owners = _Owners(session, targets)
    events = _events(session.doc[targets[0].page])
    span = _target_span(events, owners)
    if span is None:
        return set()
    return {w for w in ARRANGE_LABELS
            if _arrange_target(events, owners, w, *span) is not None}


def arrange(session: DocumentSession, targets: Sequence[PageObject],
            where: str) -> list[PageObject]:
    """Move the objects (all on one page) in the stacking order: to the front or back,
    or past the next object that overlaps them. One undo step; ObjectError if nothing
    overlapping is in the way (nothing changes)."""
    if not targets:
        return []
    if len({t.page for t in targets}) != 1:
        raise ObjectError("Arrange objects on one page at a time.")
    index = targets[0].page
    owners = _Owners(session, targets)
    span = _target_span(_events(session.doc[index]), owners)
    if span is None:
        raise ObjectError("The selected objects could not be located in the page content.")
    direction = {Arrange.FRONT: "above", Arrange.FORWARD: "above"}.get(where, "below")
    with session.edit(ARRANGE_LABELS[where]) as doc:
        xref, name = _form_for(doc, index, targets)
        page = doc[index]
        events = _events(page)
        span = _target_span(events, owners)
        position = _arrange_target(events, owners, where, *span) if span else None
        if position is None:
            raise ObjectError(f"Nothing overlapping is {direction} the selection.")
        _reinvoke(doc, page, name, float(_info(doc, xref).get("opacity", 1.0)), position)
    return find_objects(session, index, _expected(targets, _shift(0, 0)))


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
                    text="\n".join(texts), source=(id(session), index),
                    shapes=[S.record(t.shape, pymupdf.Matrix(pymupdf.Identity))
                            for t in targets if t.shape is not None])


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
                xref = _place(doc, doc[index], temp, _shift(dx, dy))
                if fragment.shapes:
                    # The form's coordinates are the fragment page's PDF coordinates.
                    to_form = ~page_transform(doc[temp])[0]
                    _set_info(doc, xref, {"matrix": [1, 0, 0, 1, 0, 0], "objects": [],
                                          "shapes": [S.record_in(r, to_form)
                                                     for r in fragment.shapes]})
                _widen_forms(doc, doc[index])
            finally:
                doc.delete_page(temp)
    finally:
        source.close()
    boxes = [(k, tuple(pymupdf.Rect(b) + (dx, dy, dx, dy))) for k, b in fragment.boxes]
    return find_objects(session, index, boxes)


IMAGE_DPI = 96          # an image's pixels become points at this resolution
IMAGE_FIT = 0.9         # ... fitted into this much of the page


def paste_image(session: DocumentSession, index: int, data: bytes,
                at: tuple[float, float] | None = None) -> list[PageObject]:
    """Insert an image (PNG/JPEG bytes from another app) at its size in points
    (96 dpi), fitted into the page, centred on ``at`` or on the page."""
    return insert_image(session, index, data, at, "Paste image",
                        "The clipboard image could not be read.")


def insert_image(session: DocumentSession, index: int, data: bytes,
                 at: tuple[float, float] | None = None, label: str = "Insert image",
                 unreadable: str = "The image could not be read.") -> list[PageObject]:
    """Insert an image file's bytes (PNG, JPEG, TIFF, BMP, GIF, …: what MuPDF reads) at
    96 dpi, fitted into 90% of the page, centred on ``at`` (a displayed point) or on the
    page; one undo step. JPEG data is embedded as it is; the same image inserted again
    reuses the same image object."""
    try:
        pixmap = pymupdf.Pixmap(data)
    except Exception as exc:  # noqa: BLE001 - any decoding failure
        raise ObjectError(unreadable) from exc
    page = session.doc[index]
    width, height = pixmap.width * 72 / IMAGE_DPI, pixmap.height * 72 / IMAGE_DPI
    area = page.rect
    scale = min(1.0, area.width * IMAGE_FIT / width, area.height * IMAGE_FIT / height)
    width, height = width * scale, height * scale
    cx, cy = at if at is not None else (area.width / 2, area.height / 2)
    shown = pymupdf.Rect(cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)
    with session.edit(label) as doc:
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


def opacity_preview(session: DocumentSession, targets: Sequence[PageObject],
                    opacity: float, scale: float) -> pymupdf.Pixmap:
    """The page as it would look with the objects (all on one page) at ``opacity``,
    rendered at ``scale`` pixels per point, in their real place in the stacking order.
    Nothing in the document changes. Raises ObjectError."""
    index = targets[0].page
    local = [_on_page(t, 0) for t in targets]
    work = pymupdf.open()
    try:
        work.insert_pdf(session.doc, from_page=index, to_page=index)
        xref, name = _form_for(work, 0, local)
        _apply_opacity(work, 0, xref, name, min(1.0, max(0.0, opacity)))
        return work[0].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
    finally:
        work.close()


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
