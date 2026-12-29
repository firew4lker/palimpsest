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

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum

import pymupdf

from pdfeditor.core.content_filter import PointSet, filter_page
from pdfeditor.core.session import DocumentSession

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

    @property
    def description(self) -> str:
        if self.kind is Kind.TEXT:
            text = self.text if len(self.text) <= 40 else self.text[:39] + "…"
            return f"Text “{text}”"
        if self.kind is Kind.IMAGE:
            w, h = self.pixel_size
            return f"Image {w}×{h} px" + ("" if self.xref else " (inline)")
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
    return list_text_on_page(session.doc[index], index)


def list_text_on_page(page: pymupdf.Page, index: int) -> list[PageObject]:
    objects: list[PageObject] = []
    for block in page.get_text("rawdict")["blocks"]:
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
                font_size=float(span.get("size", 0.0)),
                angle=math.degrees(math.atan2(-sin, cos)),  # PyMuPDF y axis points down
                color=int(span.get("color", 0)), alpha=int(span.get("alpha", 255)),
            ))
    return objects


def _list_images(session: DocumentSession, index: int) -> list[PageObject]:
    return list_images_on_page(session.doc[index], index)


def list_images_on_page(page: pymupdf.Page, index: int) -> list[PageObject]:
    objects: list[PageObject] = []
    for info in page.get_image_info(xrefs=True):
        rect = pymupdf.Rect(info["bbox"])
        if rect.is_empty:
            continue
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
    for drawing in page.get_drawings():
        rect = pymupdf.Rect(drawing["rect"])
        if rect.width <= 0 and rect.height <= 0:
            continue
        path_type = drawing.get("type", "f")
        display = _display(rect, page)
        objects.append(PageObject(
            kind=Kind.DRAWING, page=index, index=len(objects), bbox=tuple(rect),
            display_bbox=display, hit_boxes=(display,), path_type=path_type,
            stroke_width=float(drawing.get("width") or 0.0),
            stroke_color=_color(drawing.get("color")), fill_color=_color(drawing.get("fill")),
            outline_only=path_type == "s",
        ))
    return objects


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


def delete_on_page(page: pymupdf.Page, targets: list[PageObject], *, strict: bool = True) -> None:
    """Delete ``targets`` (all on this page) inside an open edit.

    With ``strict``, raise ObjectError if any target can't be located.
    """
    texts = [t for t in targets if t.kind is Kind.TEXT]
    images = [t for t in targets if t.kind is Kind.IMAGE]
    drawings = [t for t in targets if t.kind is Kind.DRAWING]

    origins = PointSet([o for t in texts for o in t.origins])
    image_boxes = [pymupdf.Rect(t.bbox) for t in images]
    path_boxes = [_path_boxes(t) for t in drawings]
    path_hits = [0] * len(drawings)

    def glyph(origin: pymupdf.Point) -> bool:
        return (origin.x, origin.y) in origins

    def image(rect: pymupdf.Rect) -> bool:
        return any(_close(tuple(rect), tuple(box), IMAGE_TOLERANCE) for box in image_boxes)

    def path(rect: pymupdf.Rect, kind: str) -> bool:
        for i, boxes in enumerate(path_boxes):
            if any(_close(tuple(rect), box, PATH_TOLERANCE) for box in boxes):
                path_hits[i] += 1
                return True
        return False

    result = filter_page(page,
                         glyph=glyph if texts else None,
                         image=image if images else None,
                         path=path if drawings else None)

    if not strict:
        return
    # Every selected object must have been found; otherwise roll back.
    if result.glyphs < len(origins):
        raise ObjectError("Some of the selected text could not be located in the page "
                          "content, so nothing was deleted.")
    if result.images < len(images):
        raise ObjectError("The selected image could not be located in the page content, "
                          "so nothing was deleted.")
    if any(hits == 0 for hits in path_hits):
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
