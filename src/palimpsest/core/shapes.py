"""Simple shapes drawn by Palimpsest: lines and arrows, rectangles, rounded rectangles and
ellipses, with an outline colour, a fill colour, a line width and a dash style.

A :class:`Shape` is given by two points in displayed page coordinates (what the user
sees, rotation applied): the ends of a line, or opposite corners of the box of a closed
shape. :func:`paths` turns it into path segments, which :func:`content` writes as PDF
operators and the page view draws as a live preview.

Each shape is drawn into a form of its own (see ``drawing``). The form records what the
shape is (:func:`record`), so that it can be restyled and resized later; the records
also travel with the shape when it is moved together with other objects, copied and
pasted. :func:`find_on_page` reads them back and matches them with MuPDF's drawings.

Geometry notes. Paths are drawn with round joins (``1 j``), except plain rectangles
(``re``, whose corners MuPDF handles exactly): with miter joins MuPDF's content filter
reports a path's box widened by the miter limit, which wouldn't match the drawing. An
arrowhead is a filled triangle of its own (no outline), so its tip is exactly at the
line's end and its box is exact; it is a *part* of the line's object.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace

import pymupdf

from palimpsest.core.content_filter import page_transform

PLACED_KEY = "PDFEditorPlaced"     # (as in placement): our forms' JSON info

LINE, RECT, ROUNDED, ELLIPSE = "line", "rect", "rounded", "ellipse"
KINDS = (LINE, RECT, ROUNDED, ELLIPSE)
CLOSED = (RECT, ROUNDED, ELLIPSE)
DASHES = ("solid", "dash", "dot")
HEADS = ("none", "end", "start", "both")
MIN_WIDTH, MAX_WIDTH = 0.25, 20.0
MAX_RADIUS = 500.0
DEFAULT_SIZE = 72.0        # points: a shape made by a click without a drag
KAPPA = 0.5523             # cubic Bézier approximation of a quarter circle
BOX_TOLERANCE = 1.0        # points: matching a record with MuPDF's drawing

Point = tuple[float, float]
Color = tuple[float, float, float]


@dataclass(frozen=True)
class Style:
    stroke: Color | None = (0.0, 0.0, 0.0)   # outline colour (None: no outline)
    fill: Color | None = None                 # closed shapes only (None: no fill)
    width: float = 1.0                        # line width, points
    dash: str = "solid"                       # DASHES
    radius: float = 8.0                       # rounded rectangles: corner radius
    heads: str = "none"                       # lines: arrowheads (HEADS)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str) -> Style:
        try:
            data = json.loads(text)
            return cls.from_dict(data) if isinstance(data, dict) else cls()
        except (TypeError, ValueError):
            return cls()

    @classmethod
    def from_dict(cls, data: dict) -> Style:
        def color(value):
            if value is None:
                return None
            try:
                r, g, b = (min(1.0, max(0.0, float(v))) for v in value)
            except (TypeError, ValueError):
                return None
            return (r, g, b)

        default = cls()
        style = cls(
            stroke=color(data.get("stroke", default.stroke)),
            fill=color(data.get("fill")),
            width=_number(data.get("width"), default.width, MIN_WIDTH, MAX_WIDTH),
            dash=data.get("dash") if data.get("dash") in DASHES else default.dash,
            radius=_number(data.get("radius"), default.radius, 0.0, MAX_RADIUS),
            heads=data.get("heads") if data.get("heads") in HEADS else default.heads)
        return style


def _number(value, default: float, low: float, high: float) -> float:
    try:
        return min(high, max(low, float(value)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Shape:
    kind: str                  # KINDS
    p0: Point                  # displayed page coordinates
    p1: Point
    style: Style = field(default_factory=Style)

    @property
    def closed(self) -> bool:
        return self.kind in CLOSED

    @property
    def is_arrow(self) -> bool:
        return self.kind == LINE and self.style.heads != "none"

    @property
    def label(self) -> str:
        if self.kind == LINE:
            return "Arrow" if self.is_arrow else "Line"
        return {RECT: "Rectangle", ROUNDED: "Rounded rectangle", ELLIPSE: "Ellipse"}[self.kind]

    @property
    def box(self) -> pymupdf.Rect:
        """The two points' box (the shape's geometry, without the line width)."""
        (x0, y0), (x1, y1) = self.p0, self.p1
        return pymupdf.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    def styled(self, **changes) -> Shape:
        return replace(self, style=replace(self.style, **changes))

    def moved(self, p0: Point, p1: Point) -> Shape:
        return replace(self, p0=tuple(p0), p1=tuple(p1))

    def problem(self) -> str:
        """Why this shape can't be drawn ("" if it can)."""
        if self.kind not in KINDS:
            return "Unknown shape."
        if self.kind == LINE and self.style.stroke is None:
            return "A line needs an outline colour."
        if self.style.stroke is None and self.style.fill is None:
            return "A shape needs an outline or a fill."
        box = self.box
        if self.kind == LINE and math.dist(self.p0, self.p1) < 0.5:
            return "The line is too short."
        if self.closed and (box.width < 0.5 or box.height < 0.5):
            return "The shape is too small."
        return ""


# --------------------------------------------------------------------- geometry

@dataclass
class Path:
    """One painted path: segments ("m", x, y), ("l", x, y), ("c", x1, y1, x2, y2, x, y),
    ("re", x, y, w, h), ("h",); ``paint`` is "S", "f" or "B"."""
    segments: list[tuple]
    paint: str
    head: bool = False         # an arrowhead (a part of the line's object)

    @property
    def rect(self) -> pymupdf.Rect:
        """The box of the path's points, as MuPDF reports it for the drawing."""
        xs: list[float] = []
        ys: list[float] = []
        for seg in self.segments:
            if seg[0] == "re":
                _op, x, y, w, h = seg
                xs += [x, x + w]
                ys += [y, y + h]
            else:
                xs += list(seg[1::2])
                ys += list(seg[2::2])
        return pymupdf.Rect(min(xs), min(ys), max(xs), max(ys))


def head_size(width: float) -> tuple[float, float]:
    """(length, half width) of an arrowhead for this line width."""
    length = 3.0 * width + 6.0
    return length, 0.4 * length


def paths(shape: Shape) -> list[Path]:
    style = shape.style
    if shape.kind == LINE:
        return _line_paths(shape)
    box = shape.box
    paint = "B" if style.stroke is not None and style.fill is not None else (
        "S" if style.stroke is not None else "f")
    if shape.kind == RECT:
        return [Path([("re", box.x0, box.y0, box.width, box.height)], paint)]
    if shape.kind == ELLIPSE:
        return [Path(_ellipse(box), paint)]
    return [Path(_rounded(box, style.radius), paint)]


def _line_paths(shape: Shape) -> list[Path]:
    (x0, y0), (x1, y1) = shape.p0, shape.p1
    length = math.dist(shape.p0, shape.p1)
    if length < 1e-9:
        return [Path([("m", x0, y0), ("l", x1, y1)], "S")]
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    heads = shape.style.heads
    ends = [e for e, on in (("start", heads in ("start", "both")),
                            ("end", heads in ("end", "both"))) if on]
    hl, hw = head_size(shape.style.width)
    if ends:
        k = min(1.0, 0.9 * length / (hl * len(ends)))   # heads fit on short lines
        hl, hw = hl * k, hw * k
    start, end = (x0, y0), (x1, y1)
    result: list[Path] = []
    for which in ends:
        tip, direction = ((x1, y1), (ux, uy)) if which == "end" else ((x0, y0), (-ux, -uy))
        dx, dy = direction
        bx, by = tip[0] - dx * hl, tip[1] - dy * hl
        nx, ny = -dy * hw, dx * hw
        result.append(Path([("m", *tip), ("l", bx + nx, by + ny), ("l", bx - nx, by - ny),
                            ("h",)], "f", head=True))
        # The line stops inside the head, so its end doesn't show at the tip.
        inside = (tip[0] - dx * 0.7 * hl, tip[1] - dy * 0.7 * hl)
        if which == "end":
            end = inside
        else:
            start = inside
    return [Path([("m", *start), ("l", *end)], "S"), *result]


def _ellipse(box: pymupdf.Rect) -> list[tuple]:
    cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    rx, ry = box.width / 2, box.height / 2
    kx, ky = KAPPA * rx, KAPPA * ry
    return [("m", box.x1, cy),
            ("c", box.x1, cy + ky, cx + kx, box.y1, cx, box.y1),
            ("c", cx - kx, box.y1, box.x0, cy + ky, box.x0, cy),
            ("c", box.x0, cy - ky, cx - kx, box.y0, cx, box.y0),
            ("c", cx + kx, box.y0, box.x1, cy - ky, box.x1, cy),
            ("h",)]


def corner_radius(box: pymupdf.Rect, radius: float) -> float:
    return max(0.0, min(radius, box.width / 2, box.height / 2))


def _rounded(box: pymupdf.Rect, radius: float) -> list[tuple]:
    r = corner_radius(box, radius)
    if r <= 1e-6:
        return [("m", box.x0, box.y0), ("l", box.x1, box.y0), ("l", box.x1, box.y1),
                ("l", box.x0, box.y1), ("h",)]
    k = (1 - KAPPA) * r
    x0, y0, x1, y1 = box
    return [("m", x0 + r, y0), ("l", x1 - r, y0),
            ("c", x1 - k, y0, x1, y0 + k, x1, y0 + r), ("l", x1, y1 - r),
            ("c", x1, y1 - k, x1 - k, y1, x1 - r, y1), ("l", x0 + r, y1),
            ("c", x0 + k, y1, x0, y1 - k, x0, y1 - r), ("l", x0, y0 + r),
            ("c", x0, y0 + k, x0 + k, y0, x0 + r, y0), ("h",)]


def dash_pattern(style: Style) -> tuple[list[float], int]:
    """(PDF dash array, line cap) for the style."""
    w = style.width
    if style.dash == "dash":
        return [3 * w, 2 * w], 0
    if style.dash == "dot":
        return [0, 2 * w], 1          # round caps: zero-length dashes are dots
    return [], 0


def _n(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"


def _rgb(color: Color) -> str:
    return " ".join(_n(v) for v in color)


def content(shape: Shape) -> bytes:
    """PDF operators drawing the shape, in displayed page coordinates (y down)."""
    style = shape.style
    dashes, cap = dash_pattern(style)
    out = []
    for path in paths(shape):
        ops = ["q"]
        if path.head:
            ops.append(f"{_rgb(style.stroke)} rg")
        else:
            join = 0 if path.segments[0][0] == "re" else 1
            ops.append(f"{_n(style.width)} w {join} j {cap} J "
                       f"[{' '.join(_n(v) for v in dashes)}] 0 d")
            if style.stroke is not None:
                ops.append(f"{_rgb(style.stroke)} RG")
            if style.fill is not None and path.paint != "S":
                ops.append(f"{_rgb(style.fill)} rg")
        for seg in path.segments:
            op, *values = seg
            ops.append(" ".join(_n(v) for v in values) + (" " if values else "") + op)
        ops.append(path.paint)
        ops.append("Q")
        out.append(" ".join(ops))
    return ("\n".join(out) + "\n").encode()


def boxes(shape: Shape) -> tuple[pymupdf.Rect, list[pymupdf.Rect]]:
    """(the main path's box, the arrowheads' boxes) as MuPDF reports the drawings,
    in displayed coordinates."""
    drawn = paths(shape)
    return drawn[0].rect, [p.rect for p in drawn[1:]]


def outer_box(shape: Shape) -> pymupdf.Rect:
    """Everything the shape covers, the line width included (displayed coordinates)."""
    main, parts = boxes(shape)
    half = shape.style.width / 2 if shape.style.stroke is not None else 0.0
    rect = main + (-half, -half, half, half)
    for part in parts:
        rect |= part
    return rect


# ------------------------------------------------------------------- hit-testing

def hit(shape: Shape, x: float, y: float, tolerance: float) -> bool:
    """Is the displayed point (x, y) on the shape (its outline, a fill, a head)?"""
    style = shape.style
    reach = tolerance + (style.width / 2 if style.stroke is not None else 0.0)
    if shape.kind == LINE:
        drawn = paths(shape)
        main = drawn[0].segments
        if _segment_distance((x, y), main[0][1:3], main[1][1:3]) <= reach:
            return True
        return any(_in_polygon((x, y), [s[1:3] for s in p.segments if s[0] in "ml"])
                   for p in drawn[1:])
    box = shape.box
    if shape.kind == ELLIPSE:
        rx, ry = box.width / 2, box.height / 2
        cx, cy = box.x0 + rx, box.y0 + ry
        if rx <= 0 or ry <= 0:
            return False
        r = math.hypot((x - cx) / rx, (y - cy) / ry)
        if style.fill is not None and r <= 1:
            return True
        return style.stroke is not None and abs(r - 1) * min(rx, ry) <= reach
    inside = box.x0 <= x <= box.x1 and box.y0 <= y <= box.y1
    if style.fill is not None and inside:
        return True
    if style.stroke is None:
        return False
    edge = min(abs(x - box.x0), abs(x - box.x1), abs(y - box.y0), abs(y - box.y1))
    near = (box.x0 - reach <= x <= box.x1 + reach and box.y0 - reach <= y <= box.y1 + reach)
    return near and (edge <= reach or not inside)


def _segment_distance(p: Point, a: Sequence[float], b: Sequence[float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy)
                                                / length2))
    return math.dist(p, (ax + t * dx, ay + t * dy))


def _in_polygon(p: Point, points: list[Sequence[float]]) -> bool:
    inside = False
    x, y = p
    for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


# -------------------------------------------------------- constraints while drawing

def constrained(kind: str, start: Point, end: Point, *, even: bool = False,
                centred: bool = False) -> tuple[Point, Point]:
    """The two points of a shape dragged from ``start`` to ``end``. ``even``: a square or
    circle (closed shapes) or a multiple of 15° (lines); ``centred``: ``start`` is the
    centre."""
    sx, sy = start
    ex, ey = end
    dx, dy = ex - sx, ey - sy
    if even:
        if kind == LINE:
            angle = round(math.atan2(dy, dx) / math.radians(15)) * math.radians(15)
            length = math.hypot(dx, dy)
            dx, dy = length * math.cos(angle), length * math.sin(angle)
        else:
            side = max(abs(dx), abs(dy))
            dx, dy = math.copysign(side, dx or 1), math.copysign(side, dy or 1)
    if centred:
        return (sx - dx, sy - dy), (sx + dx, sy + dy)
    return (sx, sy), (sx + dx, sy + dy)


def default_points(kind: str, at: Point) -> tuple[Point, Point]:
    """A DEFAULT_SIZE shape centred on ``at`` (a click without a drag)."""
    x, y = at
    half = DEFAULT_SIZE / 2
    if kind == LINE:
        return (x - half, y), (x + half, y)
    return (x - half, y - half), (x + half, y + half)


def fitted(shape: Shape, old: pymupdf.Rect, new: pymupdf.Rect) -> Shape:
    """The shape resized so that its outer box ``old`` (what the user sees selected)
    becomes ``new``; the line width and arrowheads keep their size."""
    geom = shape.box
    margins = (geom.x0 - old.x0, geom.y0 - old.y0, old.x1 - geom.x1, old.y1 - geom.y1)
    target = pymupdf.Rect(new.x0 + margins[0], new.y0 + margins[1],
                          new.x1 - margins[2], new.y1 - margins[3])

    def axis(v: float, a0: float, a1: float, b0: float, b1: float) -> float:
        if a1 - a0 < 1e-6:
            return v + ((b0 + b1) - (a0 + a1)) / 2     # no extent: keep, centred
        return b0 + (v - a0) * (b1 - b0) / (a1 - a0)

    def point(p: Point) -> Point:
        return (axis(p[0], geom.x0, geom.x1, target.x0, target.x1),
                axis(p[1], geom.y0, geom.y1, target.y0, target.y1))

    return shape.moved(point(shape.p0), point(shape.p1))


# ------------------------------------------------------------ records on our forms

def record(shape: Shape, to_form: pymupdf.Matrix) -> dict:
    """What a form records about a shape it draws, in the form's own coordinates
    (``to_form`` maps displayed page coordinates there)."""
    main, parts = boxes(shape)
    p0 = pymupdf.Point(shape.p0) * to_form
    p1 = pymupdf.Point(shape.p1) * to_form
    return {"kind": shape.kind, "p": [p0.x, p0.y, p1.x, p1.y],
            "style": asdict(shape.style),
            "box": list(main * to_form), "parts": [list(r * to_form) for r in parts]}


def record_in(rec: dict, matrix: pymupdf.Matrix) -> dict:
    """A record moved into other coordinates (``matrix`` maps the old ones there)."""
    x0, y0, x1, y1 = rec["p"]
    p0, p1 = pymupdf.Point(x0, y0) * matrix, pymupdf.Point(x1, y1) * matrix
    return {**rec, "p": [p0.x, p0.y, p1.x, p1.y],
            "box": list(pymupdf.Rect(rec["box"]) * matrix),
            "parts": [list(pymupdf.Rect(r) * matrix) for r in rec.get("parts", [])]}


@dataclass
class Found:
    """A shape on the page: what it is and where MuPDF's drawings for it should be."""
    shape: Shape                       # displayed coordinates, as it is now
    main: pymupdf.Rect                 # the main path's drawing box (displayed)
    parts: list[pymupdf.Rect]          # arrowheads' boxes (displayed)


def _from_record(rec: dict, matrix: pymupdf.Matrix) -> Found | None:
    try:
        rec = record_in(rec, matrix)
        x0, y0, x1, y1 = (float(v) for v in rec["p"])
        kind = rec["kind"]
        if kind not in KINDS:
            return None
        shape = Shape(kind, (x0, y0), (x1, y1), Style.from_dict(rec.get("style") or {}))
        return Found(shape, pymupdf.Rect(rec["box"]),
                     [pymupdf.Rect(r) for r in rec.get("parts", [])])
    except (KeyError, TypeError, ValueError):
        return None


def find_on_page(page: pymupdf.Page) -> list[Found]:
    """The shapes our forms on the page record, in displayed coordinates. Only forms
    drawn directly by the page count (a form inside another one was copied there by an
    earlier move, whose own form records the shapes again)."""
    doc = page.parent
    ctm, _box = page_transform(page)
    found: list[Found] = []
    for xref, _name, invoker, _bbox in page.get_xobjects():
        if invoker != 0:
            continue
        kind, raw = doc.xref_get_key(xref, PLACED_KEY)
        if kind != "string":
            continue
        try:
            info = json.loads(raw)
        except ValueError:
            continue
        records = info.get("shapes") if isinstance(info, dict) else None
        if not records:
            continue
        kind, value = doc.xref_get_key(xref, "Matrix")
        try:
            form = (pymupdf.Matrix(*[float(v) for v in value.strip("[] ").split()])
                    if kind == "array" else pymupdf.Matrix(pymupdf.Identity))
        except (TypeError, ValueError):
            continue
        for rec in records:
            item = _from_record(rec, form * ctm) if isinstance(rec, dict) else None
            if item is not None:
                found.append(item)
    return found


def match_drawings(page: pymupdf.Page, drawings: list[dict]
                   ) -> tuple[dict[int, tuple[Found, list[int]]], set[int]]:
    """Which of MuPDF's drawings (``page.get_drawings()``) are our shapes:
    ({index of the main drawing: (the shape, indices of its arrowheads)}, every index
    that belongs to a shape)."""
    records = find_on_page(page)
    if not records:
        return {}, set()
    rotate = page.rotation_matrix
    rects = [pymupdf.Rect(d["rect"]) * rotate for d in drawings]
    used: set[int] = set()
    mains: dict[int, tuple[Found, list[int]]] = {}

    def best(box: pymupdf.Rect, paint: str, style: Style | None = None) -> int | None:
        choice = None
        for i, rect in enumerate(rects):
            if i in used or not _type_fits(drawings[i].get("type"), paint):
                continue
            if style is not None and not _style_fits(drawings[i], style, paint):
                continue
            error = max(abs(a - b) for a, b in zip(rect, box))
            if error <= BOX_TOLERANCE and (choice is None or error < choice[0]):
                choice = (error, i)
        return None if choice is None else choice[1]

    for item in records:
        drawn = paths(item.shape)
        main = best(item.main, drawn[0].paint, item.shape.style)
        if main is None:
            continue
        used.add(main)
        heads = []
        for box in item.parts:
            i = best(box, "f")
            if i is not None:
                used.add(i)
                heads.append(i)
        mains[main] = (item, heads)
    return mains, used


def _type_fits(kind: str | None, paint: str) -> bool:
    return {"S": "s", "f": "f", "B": "fs"}[paint] == kind


def _style_fits(drawing: dict, style: Style, paint: str) -> bool:
    """Does MuPDF's drawing have the record's colours and width? (A record left on a
    form the shape has since been moved out of may describe an older style.)"""
    def same(a, b) -> bool:
        return a is not None and b is not None and len(a) >= 3 and all(
            abs(float(u) - float(v)) < 0.01 for u, v in zip(a, b))

    if paint in ("S", "B"):
        if not same(drawing.get("color"), style.stroke):
            return False
        if abs(float(drawing.get("width") or 0.0) - style.width) > 0.01:
            return False
    if paint in ("f", "B") and not same(drawing.get("fill"), style.fill):
        return False
    return True
