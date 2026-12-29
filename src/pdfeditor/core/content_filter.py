"""Precise removal of glyphs, images and paths from a page's content.

Runs MuPDF's content-stream filter (the machinery behind its redaction) with
Python callbacks that decide, per drawing operation, whether to drop it:

* glyphs are identified by their origin point, so overlapping text (e.g. body
  text under a big rotated watermark) is never removed by accident;
* images and paths are identified by their bounding box;
* removed glyphs are replaced by positioning adjustments, so the rest of the
  text on the line keeps its position;
* nested Form XObjects are processed too; a form shared with other pages is
  copied first (``instance_forms``), so edits stay on this page;
* unused resources are dropped, so deleted images vanish from the saved file.

All coordinates are PyMuPDF page coordinates (unrotated, top-left origin).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import pymupdf
from pymupdf import mupdf

# PyMuPDF's own helpers for driving the filter (used by Page.get_image_info).
from pymupdf import _as_pdf_page, _make_PdfFilterOptions

PATH_KINDS = {
    mupdf.FZ_CULL_PATH_FILL: "fill",
    mupdf.FZ_CULL_PATH_STROKE: "stroke",
    mupdf.FZ_CULL_PATH_FILL_STROKE: "fill-stroke",
}

GlyphTest = Callable[[pymupdf.Point], bool]
RectTest = Callable[[pymupdf.Rect], bool]
PathTest = Callable[[pymupdf.Rect, str], bool]


@dataclass
class FilterResult:
    glyphs: int = 0
    images: int = 0
    paths: int = 0
    shadings: int = 0
    removed_glyph_origins: list[pymupdf.Point] = field(default_factory=list)


def _matrix(m) -> pymupdf.Matrix:
    m = mupdf.FzMatrix(m)
    return pymupdf.Matrix(m.a, m.b, m.c, m.d, m.e, m.f)


def _rect(r, transform: pymupdf.Matrix) -> pymupdf.Rect:
    r = mupdf.FzRect(r)
    return pymupdf.Rect(r.x0, r.y0, r.x1, r.y1) * transform


def page_transform(page: pymupdf.Page) -> tuple[pymupdf.Matrix, pymupdf.Rect]:
    """MuPDF's rendering transform (PDF user space -> displayed page, 72 dpi, rotation
    applied) and the visible page box in PDF user space."""
    pdf_page = _as_pdf_page(page)
    media, ctm = mupdf.FzRect(), mupdf.FzMatrix()
    mupdf.pdf_page_transform(pdf_page, media, ctm)
    return (pymupdf.Matrix(ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f),
            pymupdf.Rect(media.x0, media.y0, media.x1, media.y1))


def pdf_to_page(page: pymupdf.Page) -> pymupdf.Matrix:
    """PDF user space -> PyMuPDF page coordinates (unrotated, top-left of the crop box).

    ``page.transformation_matrix`` drops the crop box offset on rotated pages, so this
    takes MuPDF's rendering transform (rotation included) and rotates it back.
    """
    return page_transform(page)[0] * page.derotation_matrix


def filter_page(page: pymupdf.Page, *, glyph: GlyphTest | None = None,
                image: RectTest | None = None, path: PathTest | None = None,
                shading: RectTest | None = None, dry_run: bool = False) -> FilterResult:
    """Remove every glyph/image/path/shading for which the matching test returns True.

    Clipping paths are never removed (what remains keeps its exact appearance).

    With ``dry_run`` nothing is written; the result still reports what would go.
    """
    to_page = pdf_to_page(page)
    result = FilterResult()
    errors: list[BaseException] = []

    class Options(mupdf.PdfSanitizeFilterOptions2):
        def __init__(self) -> None:
            super().__init__()
            if glyph is not None:
                self.use_virtual_text_filter()
            if image is not None or path is not None or shading is not None:
                self.use_virtual_culler()

        def text_filter(self, ctx, ucsbuf, ucslen, trm, ctm, bbox, *rest) -> int:
            try:
                origin = pymupdf.Point(mupdf.FzMatrix(trm).e, mupdf.FzMatrix(trm).f)
                origin = origin * _matrix(ctm) * to_page
                if glyph(origin):
                    result.glyphs += 1
                    result.removed_glyph_origins.append(origin)
                    return 1
            except BaseException as exc:  # never let an exception cross into C
                errors.append(exc)
            return 0

        def culler(self, ctx, bbox, kind) -> int:
            try:
                if kind == mupdf.FZ_CULL_IMAGE and image is not None:
                    if image(_rect(bbox, to_page)):
                        result.images += 1
                        return 1
                elif kind in PATH_KINDS and path is not None:
                    if path(_rect(bbox, to_page), PATH_KINDS[kind]):
                        result.paths += 1
                        return 1
                elif kind == mupdf.FZ_CULL_SHADING and shading is not None:
                    if shading(_rect(bbox, to_page)):
                        result.shadings += 1
                        return 1
            except BaseException as exc:
                errors.append(exc)
            return 0

    options = Options()
    filter_options = _make_PdfFilterOptions(
        recurse=1, instance_forms=1, ascii=0, no_update=1 if dry_run else 0,
        sanitize=1, sopts=options)
    pdf_page = _as_pdf_page(page)
    mupdf.pdf_filter_page_contents(pdf_page.doc(), pdf_page, filter_options)
    if errors:
        raise errors[0]
    return result


class PointSet:
    """Points with tolerant membership tests (glyph origins)."""

    def __init__(self, points, tolerance: float = 0.05) -> None:
        self._tol = tolerance
        self._cell = max(tolerance * 4, 0.5)
        self._grid: dict[tuple[int, int], list[tuple[float, float]]] = {}
        for x, y in points:
            self._grid.setdefault(self._key(x, y), []).append((x, y))

    def _key(self, x: float, y: float) -> tuple[int, int]:
        return int(x // self._cell), int(y // self._cell)

    def __contains__(self, point) -> bool:
        x, y = point
        kx, ky = self._key(x, y)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for px, py in self._grid.get((kx + dx, ky + dy), ()):
                    if abs(px - x) <= self._tol and abs(py - y) <= self._tol:
                        return True
        return False

    def __len__(self) -> int:
        return sum(len(v) for v in self._grid.values())
