"""Drawing shapes on a page, and changing them later (restyle, resize, move an end).

A new shape goes into a form of its own, drawn on top of the page. The form's content
is in displayed page coordinates (its /Matrix maps them to the page's PDF coordinates)
and its info records the shape (``shapes.record``), so it is a placed form like those of
``placement``: moving the shape alone only changes the /Matrix, and opacity and arrange
work on it as on any object.

Changing a shape rewrites its form's content from the changed :class:`Shape`. A shape
that is no longer alone in its form (it was moved together with other objects) is first
isolated into a form of its own where it is, keeping its place in the stacking order.
The line width never scales: a resized shape is drawn again at its new size.
"""

from __future__ import annotations

from collections.abc import Sequence

import pymupdf

from palimpsest.core import placement as P
from palimpsest.core import shapes as S
from palimpsest.core.content_filter import page_transform
from palimpsest.core.objects import ObjectError, PageObject
from palimpsest.core.session import DocumentSession
from palimpsest.core.text_edit import _add_resource


def _check(shape: S.Shape) -> None:
    problem = shape.problem()
    if problem:
        raise ObjectError(problem)


def _write(doc: pymupdf.Document, page: pymupdf.Page, shape: S.Shape,
           xref: int | None = None) -> int:
    """Make form ``xref`` (a new one if None) draw ``shape``; returns its xref. A form's
    transparency group and opacity are kept."""
    ctm, _box = page_transform(page)
    to_pdf = ~ctm
    main, parts = S.boxes(shape)
    info = {}
    group = None
    if xref is None:
        xref = doc.get_new_xref()
    else:
        info = P._info(doc, xref)
        kind, value = doc.xref_get_key(xref, "Group")
        group = value if kind in ("dict", "xref") else None
    outer = S.outer_box(shape)
    doc.update_object(xref, (
        "<</Type/XObject/Subtype/Form"
        f"/BBox{P._reach(outer)}"
        f"/Matrix[{' '.join(P._n(v) for v in to_pdf)}]/Resources<<>>"
        + (f"/Group {group}" if group else "") + ">>"))
    doc.update_stream(xref, S.content(shape))
    unrotated = main * page.derotation_matrix
    new_info = {"matrix": list(to_pdf), "objects": [["drawing", *unrotated]],
                "shapes": [S.record(shape, pymupdf.Matrix(pymupdf.Identity))]}
    if "opacity" in info:
        new_info["opacity"] = info["opacity"]
    P._set_info(doc, xref, new_info)
    return xref


def _expected(shape: S.Shape) -> tuple[str, tuple]:
    main, parts = S.boxes(shape)
    box = pymupdf.Rect(main)
    for part in parts:
        box |= part
    return "drawing", tuple(box)


def _find(session: DocumentSession, index: int, shape: S.Shape) -> list[PageObject]:
    found = P.find_objects(session, index, [_expected(shape)])
    return [o for o in found if o.shape is not None]


def verb(shape: S.Shape) -> str:
    return shape.label.lower()


def draw_shape(session: DocumentSession, index: int, shape: S.Shape) -> list[PageObject]:
    """Draw ``shape`` (displayed coordinates) on top of page ``index``: one undo step
    "Draw rectangle" and so on. Returns the new shape's object."""
    _check(shape)
    with session.edit(f"Draw {verb(shape)}") as doc:
        page = doc[index]
        xref = _write(doc, page, shape)
        name = f"PEd{xref}"
        _add_resource(doc, page, "XObject", name, xref)
        P._invoke_on_top(doc, page, name)
    found = _find(session, index, shape)
    if not found:
        raise ObjectError("The shape was drawn but can't be found again.")
    return found


def _rewrite(doc: pymupdf.Document, target: PageObject, shape: S.Shape) -> None:
    xref, _name = P._form_for(doc, target.page, [target])
    _write(doc, doc[target.page], shape, xref)
    P._widen_forms(doc, doc[target.page])


def change_shapes(session: DocumentSession, targets: Sequence[PageObject],
                  new_shapes: Sequence[S.Shape], label: str) -> list[PageObject]:
    """Replace each target shape by its new version (same place in the stacking order,
    same opacity), as one undo step. Returns the new shapes' objects."""
    pairs = [(t, s) for t, s in zip(targets, new_shapes) if t.shape is not None]
    if not pairs:
        raise ObjectError("No shape is selected.")
    for _t, shape in pairs:
        _check(shape)
    with session.edit(label) as doc:
        # Later targets stay valid: changing one shape doesn't move the others' paths.
        for target, shape in pairs:
            _rewrite(doc, target, shape)
    result: list[PageObject] = []
    for target, shape in pairs:
        result += _find(session, target.page, shape)
    return result


def restyle(session: DocumentSession, targets: Sequence[PageObject],
            **changes) -> list[PageObject]:
    """Change the style of the selected shapes (one undo step "Change shape style").
    ``changes``: Style fields; a fill is only given to closed shapes, arrowheads only to
    lines, and a line always keeps an outline."""
    shapes = [t for t in targets if t.shape is not None]
    if not shapes:
        raise ObjectError("No shape is selected.")
    new = []
    for t in shapes:
        own = dict(changes)
        if not t.shape.closed:
            own.pop("fill", None)
            own.pop("radius", None)
            if own.get("stroke", t.shape.style.stroke) is None:
                own.pop("stroke")
        else:
            own.pop("heads", None)
        new.append(t.shape.styled(**own))
    label = "Change shape style" if len(shapes) == 1 else "Change shape styles"
    return change_shapes(session, shapes, new, label)


def resize_shape(session: DocumentSession, target: PageObject,
                 new_box: Sequence[float]) -> list[PageObject]:
    """Draw the shape again so that its selection box becomes ``new_box`` (displayed
    coordinates); the line width and arrowheads keep their size. "Resize rectangle"…"""
    shape = target.shape
    if shape is None:
        raise ObjectError("Only shapes can be resized this way.")
    x0, y0, x1, y1 = new_box
    if x1 - x0 < P.MIN_SIZE and y1 - y0 < P.MIN_SIZE:
        raise ObjectError(f"A shape can't be smaller than {P.MIN_SIZE:g} pt.")
    new = S.fitted(shape, pymupdf.Rect(target.display_bbox), pymupdf.Rect(new_box))
    return change_shapes(session, [target], [new], f"Resize {verb(shape)}")


def move_ends(session: DocumentSession, target: PageObject, p0: S.Point,
              p1: S.Point) -> list[PageObject]:
    """Give a line or arrow new ends (displayed coordinates)."""
    shape = target.shape
    if shape is None or shape.kind != S.LINE:
        raise ObjectError("Only lines have ends to move.")
    return change_shapes(session, [target], [shape.moved(p0, p1)], f"Resize {verb(shape)}")
