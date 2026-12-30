"""Selectable page objects (text lines, images, vector drawings), hit-testing and deletion.

Each object carries two boxes:

* ``bbox``: PyMuPDF page coordinates (unrotated page, top-left origin), used
  to identify the object in the content stream;
* ``display_bbox`` / ``hit_boxes``: coordinates on the page as displayed (with
  /Rotate applied), which is the coordinate system of the page view.

Deletion goes through :mod:`content_filter`, so only the selected object's own
glyphs/image/path are removed, even where other content overlaps it.
"""

from __future__ import annotations

from collections import Counter

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import Enum

import pymupdf

from palimpsest.core import shapes as S
from palimpsest.core.content_filter import PointSet, filter_page
from palimpsest.core.session import DocumentSession

Box = tuple[float, float, float, float]

IMAGE_TOLERANCE = 0.5     # points, matching image boxes
PATH_TOLERANCE = 1.0      # points, matching path boxes
SAME_PLACE_TOLERANCE = 2.0  # points, "same object on another page"
HIT_TOLERANCE = 3.0       # points, clicking near thin lines / outlines


class Kind(Enum):
    TEXT = "text"
    IMAGE = "image"
    DRAWING = "drawing"


class ObjectError(ValueError):
    """An object could not be deleted precisely."""


@dataclass(frozen=True, eq=False)
class PageObject:
    kind: Kind
    page: int
    index: int                 # position within its kind on the page
    bbox: Box                  # unrotated page coordinates
    display_bbox: Box          # displayed (rotated) page coordinates
    hit_boxes: tuple[Box, ...]  # displayed coordinates
    text: str = ""             # TEXT: the line's characters
    origins: tuple[tuple[float, float], ...] = ()  # TEXT: glyph origins (unrotated)
    # TEXT: origins of the line's spaces; some may be gaps MuPDF reports as spaces, so
    # they go with the line but needn't be found.
    space_origins: tuple[tuple[float, float], ...] = ()
    xref: int = 0              # IMAGE: image object number (0 = inline image)
    pixel_size: tuple[int, int] = (0, 0)           # IMAGE
    path_type: str = ""        # DRAWING: "f", "s" or "fs"
    stroke_width: float = 0.0  # DRAWING
    stroke_color: tuple | None = None
    fill_color: tuple | None = None
    outline_only: bool = False  # DRAWING: stroked, not filled (hit only near edges)
    font_size: float = 0.0     # TEXT: size of the line's first visible span
    angle: float = 0.0         # TEXT: baseline direction in degrees (0 = left to right)
    color: int = 0             # TEXT: sRGB colour as 0xRRGGBB
    alpha: int = 255           # TEXT: opacity 0-255
    has_mask: bool = False     # IMAGE: soft mask / transparency
    # TEXT: underlines and strikethroughs drawn for the line (DRAWING objects): they go
    # with the text when it is deleted, moved or copied, and aren't selectable alone.
    decorations: tuple[PageObject, ...] = ()
    # DRAWING: a shape drawn with Palimpsest (displayed coordinates), and its other
    # drawings (arrowheads), which go with it like a text line's decorations. ``bbox``
    # is the main path's box; ``display_bbox`` covers the parts too.
    shape: S.Shape | None = None
    parts: tuple[PageObject, ...] = ()

    @property
    def description(self) -> str:
        if self.kind is Kind.TEXT:
            text = self.text if len(self.text) <= 40 else self.text[:39] + "…"
            return f"Text “{text}”"
        if self.kind is Kind.IMAGE:
            w, h = self.pixel_size
            return f"Image {w}×{h} px" + ("" if self.xref else " (inline)")
        if self.shape is not None:
            return self.shape.label
        return "Shape"

    def same_as(self, other: PageObject) -> bool:
        """Is ``other`` the same object (e.g. repeated on another page)?"""
        if self.kind is not other.kind:
            return False
        if self.kind is Kind.IMAGE and self.xref:
            return self.xref == other.xref
        if not _close(self.bbox, other.bbox, SAME_PLACE_TOLERANCE):
            return False
        if self.kind is Kind.TEXT:
            return self.text == other.text
        if self.kind is Kind.DRAWING:
            return (self.path_type == other.path_type
                    and abs(self.stroke_width - other.stroke_width) < 0.01
                    and _close_color(self.stroke_color, other.stroke_color)
                    and _close_color(self.fill_color, other.fill_color))
        return True  # inline images: same place


# ------------------------------------------------------------------- listing

def page_objects(session: DocumentSession, index: int) -> list[PageObject]:
    """All selectable objects on a page (cached until the document changes)."""
    return (text_objects(session, index) + image_objects(session, index)
            + drawing_objects(session, index))


def text_objects(session: DocumentSession, index: int) -> list[PageObject]:
    return session.cached(("text", index), lambda: _list_text(session, index))


def image_objects(session: DocumentSession, index: int) -> list[PageObject]:
    return session.cached(("images", index), lambda: _list_images(session, index))


def drawing_objects(session: DocumentSession, index: int) -> list[PageObject]:
    return session.cached(("drawings", index), lambda: _list_drawings(session, index))


def _display(rect: pymupdf.Rect, page: pymupdf.Page) -> Box:
    return tuple(pymupdf.Rect(rect) * page.rotation_matrix)


def _list_text(session: DocumentSession, index: int) -> list[PageObject]:
    return list_text_on_page(session.doc[index], index, decorations(session, index))


def decorations(session: DocumentSession, index: int) -> dict[int, list[Decoration]]:
    """Underlines and strikethroughs of the page's text lines, by line index."""
    return session.cached(("decorations", index),
                          lambda: find_decorations(session.doc[index]))


def raw_text(page: pymupdf.Page) -> dict:
    """``rawdict`` text of the page, including glyphs of lines that run off the page
    (they belong to the line: moving it back must bring them along). Lines entirely
    outside the page are left out."""
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_MEDIABOX_CLIP
    raw = page.get_text("rawdict", clip=pymupdf.INFINITE_RECT(), flags=flags)
    area = page.rect * page.derotation_matrix   # the page, unrotated
    for block in raw["blocks"]:
        if "lines" in block:
            block["lines"] = [ln for ln in block["lines"]
                              if pymupdf.Rect(ln["bbox"]).intersects(area)]
    raw["blocks"] = [b for b in raw["blocks"] if "lines" not in b or b["lines"]]
    return raw


def list_text_on_page(page: pymupdf.Page, index: int,
                      decos: dict[int, list[Decoration]] | None = None) -> list[PageObject]:
    objects: list[PageObject] = []
    if decos is None:
        decos = find_decorations(page)
    for block in raw_text(page)["blocks"]:
        for line in block.get("lines", []):
            chars = [c for span in line["spans"] for c in span["chars"]]
            visible = [c for c in chars if not c["c"].isspace()]
            if not visible:
                continue
            boxes = tuple(_display(pymupdf.Rect(c["bbox"]), page) for c in visible)
            span = next(sp for sp in line["spans"] if any(not c["c"].isspace() for c in sp["chars"]))
            cos, sin = line.get("dir", (1.0, 0.0))
            objects.append(PageObject(
                kind=Kind.TEXT, page=index, index=len(objects),
                bbox=tuple(line["bbox"]), display_bbox=_display(pymupdf.Rect(line["bbox"]), page),
                hit_boxes=boxes,
                text="".join(c["c"] for c in chars).strip(),
                origins=tuple(tuple(c["origin"]) for c in visible),
                space_origins=tuple(tuple(c["origin"]) for c in chars if c["c"].isspace()),
                font_size=float(span.get("size", 0.0)),
                angle=math.degrees(math.atan2(-sin, cos)),  # PyMuPDF y axis points down
                color=int(span.get("color", 0)), alpha=int(span.get("alpha", 255)),
                decorations=tuple(d.shape for d in decos.get(len(objects), ())),
            ))
    return objects


# ------------------------------------------------------- underline, strikethrough

UNDERLINE_ZONE = (0.0, 0.42)     # centre below the baseline, in font sizes
STRIKE_ZONE = (-0.62, -0.12)     # centre above the baseline (negative: up)
DECORATION_MAX = 0.13            # thickest decoration, in font sizes
DECORATION_SLACK = 0.35          # how far it may reach past the text, in font sizes


@dataclass(frozen=True)
class Decoration:
    """An underline or strikethrough: a thin bar along a text line."""
    kind: str                      # "underline" or "strike"
    shape: PageObject              # the drawing (to remove, move or copy it)
    t0: float                      # along the line, from its first glyph's origin
    t1: float
    offset: float                  # its centre across the line, from the baseline (+ down)
    thickness: float
    color: int                     # 0xRRGGBB


def find_decorations(page: pymupdf.Page, raw: dict | None = None,
                     drawings: list | None = None) -> dict[int, list[Decoration]]:
    """Thin bars drawn along text lines, just under the baseline (underlines) or through
    the middle of the letters (strikethroughs), by text line index (as in text_objects).
    Each drawing belongs to one line at most."""
    raw = raw or raw_text(page)
    drawings = page.get_drawings() if drawings is None else drawings
    _mains, in_shapes = S.match_drawings(page, drawings)   # drawn shapes are no underlines
    bars = [(i, d) for i, d in enumerate(drawings) if _bar_like(d) and i not in in_shapes]
    found: dict[int, list[Decoration]] = {}
    if not bars:
        return found
    used: set[int] = set()
    index = -1
    for block in raw["blocks"]:
        for line in block.get("lines", []):
            chars = [c for span in line["spans"] for c in span["chars"]]
            visible = [c for c in chars if not c["c"].isspace()]
            if not visible:
                continue
            index += 1
            d = pymupdf.Point(line.get("dir", (1.0, 0.0)))
            if min(abs(d.x), abs(d.y)) > 1e-3:
                continue                        # diagonal text: boxes don't tell
            size = max(span["size"] for span in line["spans"]) or 1.0
            origin = pymupdf.Point(visible[0]["origin"])
            normal = pymupdf.Point(-d.y, d.x)

            def along(p, d=d, origin=origin):
                q = pymupdf.Point(p) - origin
                return q.x * d.x + q.y * d.y

            def across(p, normal=normal, origin=origin):
                q = pymupdf.Point(p) - origin
                return q.x * normal.x + q.y * normal.y

            starts = [along(c["origin"]) for c in visible]
            ends = [t + abs(pymupdf.Rect(c["bbox"]).width * d.x)
                    + abs(pymupdf.Rect(c["bbox"]).height * d.y)
                    for t, c in zip(starts, visible)]
            first, last = min(starts), max(ends)
            for i, drawing in bars:
                if i in used:
                    continue
                rect = pymupdf.Rect(drawing["rect"])
                ts = [along(p) for p in (rect.tl, rect.br)]
                ns = [across(p) for p in (rect.tl, rect.br)]
                t0, t1 = min(ts), max(ts)
                n0, n1 = min(ns), max(ns)
                thickness = n1 - n0
                if drawing.get("type") == "s" or thickness < 1e-3:
                    thickness = max(thickness, float(drawing.get("width") or 0.0))
                middle = (n0 + n1) / 2
                if not 0 < thickness <= DECORATION_MAX * size or t1 - t0 < 0.3 * size:
                    continue
                if t0 < first - DECORATION_SLACK * size or t1 > last + DECORATION_SLACK * size:
                    continue
                if not any(t0 <= (a + b) / 2 <= t1 for a, b in zip(starts, ends)):
                    continue
                if UNDERLINE_ZONE[0] * size < middle <= UNDERLINE_ZONE[1] * size:
                    kind = "underline"
                elif STRIKE_ZONE[0] * size <= middle <= STRIKE_ZONE[1] * size:
                    kind = "strike"
                else:
                    continue
                used.add(i)
                color = drawing.get("fill") if drawing.get("type") != "s" else None
                color = color or drawing.get("color") or (0, 0, 0)
                rgb = tuple(max(0, min(255, round(v * 255))) for v in color[:3])
                found.setdefault(index, []).append(Decoration(
                    kind, _drawing_object(drawing, page, page.number, i), t0, t1, middle, thickness,
                    (rgb[0] << 16) | (rgb[1] << 8) | rgb[2]))
    return found


def _bar_like(drawing: dict) -> bool:
    """A path that may be an underline: one line or one quadrilateral, no clipping."""
    items = drawing.get("items") or []
    if not items or drawing.get("type") not in ("f", "s", "fs"):
        return False
    kinds = [item[0] for item in items]
    if kinds in (["re"], ["qu"], ["l"]):
        return True
    return len(kinds) <= 4 and all(k == "l" for k in kinds)


def _list_images(session: DocumentSession, index: int) -> list[PageObject]:
    return list_images_on_page(session.doc[index], index)


def _image_key(info: dict) -> tuple:
    return tuple(round(v, 1) for v in info["bbox"]) + (info["width"], info["height"])


def _content_image_keys(page: pymupdf.Page) -> Counter | None:
    """Images drawn by the page's own content (not by annotations, form fields or
    signature stamps, which MuPDF lists too); None if the page has no annotations."""
    if page.first_annot is None and page.first_widget is None:
        return None
    work = pymupdf.open()
    try:
        work.insert_pdf(page.parent, from_page=page.number, to_page=page.number,
                        annots=False, widgets=False, links=False)
        return Counter(_image_key(info) for info in work[0].get_image_info())
    finally:
        work.close()


def list_images_on_page(page: pymupdf.Page, index: int) -> list[PageObject]:
    objects: list[PageObject] = []
    content = _content_image_keys(page)
    for info in page.get_image_info(xrefs=True):
        rect = pymupdf.Rect(info["bbox"])
        if rect.is_empty:
            continue
        if content is not None:
            key = _image_key(info)
            if content[key] <= 0:
                continue        # drawn by an annotation, not part of the page content
            content[key] -= 1
        display = _display(rect, page)
        objects.append(PageObject(
            kind=Kind.IMAGE, page=index, index=len(objects), bbox=tuple(rect),
            display_bbox=display, hit_boxes=(display,), xref=info.get("xref", 0),
            pixel_size=(info["width"], info["height"]), has_mask=bool(info.get("has-mask")),
        ))
    return objects


def _list_drawings(session: DocumentSession, index: int) -> list[PageObject]:
    page = session.doc[index]
    objects: list[PageObject] = []
    # Underlines and strikethroughs belong to their text (see find_decorations).
    taken = {d.shape.index for decos in decorations(session, index).values() for d in decos}
    drawings = page.get_drawings()
    shapes, in_shapes = S.match_drawings(page, drawings)
    for i, drawing in enumerate(drawings):
        rect = pymupdf.Rect(drawing["rect"])
        if i in shapes:
            found, heads = shapes[i]
            parts = tuple(_drawing_object(drawings[h], page, index, h) for h in heads)
            obj = _drawing_object(drawing, page, index, len(objects))
            box = pymupdf.Rect(obj.display_bbox)
            for part in parts:
                box |= pymupdf.Rect(part.display_bbox)
            objects.append(replace(obj, display_bbox=tuple(box), hit_boxes=(tuple(box),),
                                   shape=found.shape, parts=parts, outline_only=False))
            continue
        if (rect.width <= 0 and rect.height <= 0) or i in taken or i in in_shapes:
            continue
        objects.append(_drawing_object(drawing, page, index, len(objects)))
    return objects


def _drawing_object(drawing: dict, page: pymupdf.Page, page_index: int,
                    index: int) -> PageObject:
    rect = pymupdf.Rect(drawing["rect"])
    path_type = drawing.get("type", "f")
    display = _display(rect, page)
    return PageObject(
        kind=Kind.DRAWING, page=page_index, index=index, bbox=tuple(rect),
        display_bbox=display, hit_boxes=(display,), path_type=path_type,
        stroke_width=float(drawing.get("width") or 0.0),
        stroke_color=_color(drawing.get("color")), fill_color=_color(drawing.get("fill")),
        outline_only=path_type == "s",
    )


# --------------------------------------------------------------- hit-testing

def objects_at(objects: Iterable[PageObject], x: float, y: float) -> list[PageObject]:
    """Objects under a displayed-page point, best candidate first.

    Text wins over images and drawings; otherwise smaller objects win (a logo
    over a full-page background, a line over a filled box).
    """
    hits = [obj for obj in objects if _hit(obj, x, y)]
    hits.sort(key=lambda o: (o.kind is not Kind.TEXT, _area(o.display_bbox)))
    return hits


def objects_in_rect(objects: Iterable[PageObject], rect: Box) -> list[PageObject]:
    """Objects whose displayed box lies entirely inside ``rect``."""
    area = pymupdf.Rect(rect)
    return [obj for obj in objects if area.contains(pymupdf.Rect(obj.display_bbox))]


def _hit(obj: PageObject, x: float, y: float) -> bool:
    if obj.kind is Kind.TEXT:
        return any(_inside(box, x, y, 0.5) for box in obj.hit_boxes)
    box = obj.display_bbox
    if obj.kind is Kind.DRAWING:
        if not _inside(box, x, y, HIT_TOLERANCE):
            return False
        if obj.shape is not None:
            return S.hit(obj.shape, x, y, HIT_TOLERANCE)
        if obj.outline_only:
            # Stroked, unfilled shapes: only near their outline.
            inner = (box[0] + HIT_TOLERANCE, box[1] + HIT_TOLERANCE,
                     box[2] - HIT_TOLERANCE, box[3] - HIT_TOLERANCE)
            return not (inner[0] < inner[2] and inner[1] < inner[3]
                        and _inside(inner, x, y, 0))
        return True
    return _inside(box, x, y, 0)


# ------------------------------------------------------------------ deletion

def matching_objects(session: DocumentSession, obj: PageObject) -> list[PageObject]:
    """``obj`` and every object that is the same on any page (in page order)."""
    listing = {Kind.TEXT: text_objects, Kind.IMAGE: image_objects,
               Kind.DRAWING: drawing_objects}[obj.kind]
    return [other for index in range(session.page_count)
            for other in listing(session, index) if obj.same_as(other)]


def delete_objects(session: DocumentSession, objects: Sequence[PageObject],
                   label: str | None = None) -> None:
    """Delete objects as one undoable step. Raises ObjectError (nothing changes)."""
    if not objects:
        return
    with session.edit(label or delete_label(objects)) as doc:
        by_page: dict[int, list[PageObject]] = {}
        for obj in objects:
            by_page.setdefault(obj.page, []).append(obj)
        for index, targets in sorted(by_page.items()):
            delete_on_page(doc[index], targets)


def delete_everywhere(session: DocumentSession, obj: PageObject) -> int:
    """Delete ``obj`` from every page it appears on; returns the number of pages."""
    matches = matching_objects(session, obj)
    pages = sorted({m.page for m in matches})
    delete_objects(session, matches,
                   f"Delete {obj.kind.value} on {len(pages)} page{'s' if len(pages) != 1 else ''}")
    return len(pages)


class TargetMatcher:
    """Recognises the targets' glyphs, images and paths during content filtering."""

    def __init__(self, targets: Sequence[PageObject]) -> None:
        self.texts = [t for t in targets if t.kind is Kind.TEXT]
        self.images = [t for t in targets if t.kind is Kind.IMAGE]
        self.drawings = [t for t in targets if t.kind is Kind.DRAWING]
        self.origins = PointSet([o for t in self.texts for o in t.origins])
        self.spaces = PointSet([o for t in self.texts for o in t.space_origins])
        self._image_boxes = [pymupdf.Rect(t.bbox) for t in self.images]
        self._path_boxes = [_path_boxes(t) for t in self.drawings]
        # The texts' underlines go with them (not counted: a missing one is no error).
        # So do a shape's arrowheads.
        self._decoration_boxes = [box for t in self.texts for d in t.decorations
                                  for box in _path_boxes(d)]
        self._decoration_boxes += [box for t in self.drawings for d in t.parts
                                   for box in _path_boxes(d)]
        self.glyph_hits = 0
        self.image_hits = 0
        self.path_hits = [0] * len(self.drawings)

    @property
    def has_decorations(self) -> bool:
        return bool(self._decoration_boxes)

    def glyph(self, origin: pymupdf.Point) -> bool:
        if (origin.x, origin.y) in self.origins:
            self.glyph_hits += 1
            return True
        return (origin.x, origin.y) in self.spaces

    def image(self, rect: pymupdf.Rect) -> bool:
        if any(_close(tuple(rect), tuple(box), IMAGE_TOLERANCE) for box in self._image_boxes):
            self.image_hits += 1
            return True
        return False

    def path(self, rect: pymupdf.Rect, kind: str = "") -> bool:
        for i, boxes in enumerate(self._path_boxes):
            if any(_close(tuple(rect), box, PATH_TOLERANCE) for box in boxes):
                self.path_hits[i] += 1
                return True
        return any(_close(tuple(rect), box, PATH_TOLERANCE) for box in self._decoration_boxes)

    def missing(self) -> str:
        """Which kind of target was not found ("" if all were)."""
        if self.glyph_hits < len(self.origins):
            return "text"
        if self.image_hits < len(self.images):
            return "image"
        if any(hits == 0 for hits in self.path_hits):
            return "shape"
        return ""


def delete_on_page(page: pymupdf.Page, targets: list[PageObject], *, strict: bool = True) -> None:
    """Delete ``targets`` (all on this page) inside an open edit.

    With ``strict``, raise ObjectError if any target can't be located.
    """
    match = TargetMatcher(targets)
    filter_page(page,
                glyph=match.glyph if match.texts else None,
                image=match.image if match.images else None,
                path=match.path if match.drawings or match.has_decorations else None)
    if not strict:
        return
    # Every selected object must have been found; otherwise roll back.
    missing = match.missing()
    if missing == "text":
        raise ObjectError("Some of the selected text could not be located in the page "
                          "content, so nothing was deleted.")
    if missing == "image":
        raise ObjectError("The selected image could not be located in the page content, "
                          "so nothing was deleted.")
    if missing == "shape":
        raise ObjectError("The selected shape could not be located in the page content, "
                          "so nothing was deleted.")


def _path_boxes(obj: PageObject) -> list[Box]:
    """Boxes MuPDF may report for this path: the fill box and/or the stroke box."""
    rect = pymupdf.Rect(obj.bbox)
    half = obj.stroke_width / 2
    stroked = tuple(rect + (-half, -half, half, half))
    if obj.path_type == "f":
        return [tuple(rect)]
    if obj.path_type == "s":
        return [stroked, tuple(rect)]
    return [tuple(rect), stroked]


def delete_label(objects: Sequence[PageObject]) -> str:
    if len(objects) == 1:
        return f"Delete {objects[0].kind.value}"
    kinds = {o.kind for o in objects}
    noun = next(iter(kinds)).value if len(kinds) == 1 else "object"
    plural = {"text": "text lines", "image": "images", "drawing": "drawings",
              "object": "objects"}[noun]
    return f"Delete {len(objects)} {plural}"


# ------------------------------------------------------------------- helpers

def _close(a: Box, b: Box, tolerance: float) -> bool:
    return all(abs(p - q) <= tolerance for p, q in zip(a, b))


def _close_color(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return len(a) == len(b) and all(abs(p - q) < 0.01 for p, q in zip(a, b))


def _color(value) -> tuple | None:
    return tuple(value) if value is not None else None


def _inside(box: Box, x: float, y: float, tolerance: float) -> bool:
    return (box[0] - tolerance <= x <= box[2] + tolerance
            and box[1] - tolerance <= y <= box[3] + tolerance)


def _area(box: Box) -> float:
    return max(box[2] - box[0], 0.0) * max(box[3] - box[1], 0.0)


# ------------------------------------------------------------ on top of the page

def overlay_at(page: pymupdf.Page, point: pymupdf.Point) -> str:
    """What is drawn on top of the page at ``point`` (unrotated page coordinates) by
    something other than the page content: "signature" (a signed signature field),
    "field" (any other form field) or "annotation"; "" if nothing."""
    doc = page.parent
    for widget in page.widgets():
        if pymupdf.Rect(widget.rect).contains(point):
            if widget.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE:
                signed = doc.xref_get_key(widget.xref, "V")[0] != "null"
                return "signature" if signed else "field"
            return "field"
    for annot in page.annots():
        if annot.type[0] in (pymupdf.PDF_ANNOT_LINK, pymupdf.PDF_ANNOT_POPUP):
            continue
        if pymupdf.Rect(annot.rect).contains(point):
            return "annotation"
    return ""


OVERLAY_EXPLANATIONS = {
    "signature": "This is the visible stamp of a digital signature. The signature draws it "
                 "on top of the page; it isn't part of the page content, so it can't be "
                 "selected or edited.",
    "field": "This is a form field, drawn on top of the page. Palimpsest doesn't edit "
             "forms.",
    "annotation": "This is an annotation (a comment, stamp or mark added on top of the "
                  "page), not page content, so it can't be selected here. Tools ▸ Remove "
                  "Watermarks can remove watermark and stamp annotations.",
}
