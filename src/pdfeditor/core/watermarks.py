"""Watermark detection and removal.

Detectors, from most to least certain:

========== ======================================================== =================
Source     Detection                                                Removal
========== ======================================================== =================
annotation Watermark annotations; Stamp / FreeText annotations      delete annotation
           repeated on many pages
artifact   marked content ``/Artifact <</Subtype /Watermark>>``     drop the BDC…EMC
layer      optional content groups named like "Watermark"           drop its content
xobject    the same Form XObject drawn on many pages                drop its ``Do``
text       the same text at the same place on many pages, or        content filter
           rotated + large text (also on a single page)
image      the same image at the same place on many pages           content filter
========== ======================================================== =================

Every candidate says why it was flagged. ``confident`` candidates look like
watermarks (rotated, large, light, transparent, tagged…) and are pre-selected
in the review dialog; others (repeated headers, footers, logos) are offered but
not pre-selected. Nothing is removed without the user's confirmation.

Text and images that would disappear anyway with a structural candidate (e.g.
the letters inside a watermark layer) are not listed twice.
"""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import Enum

import pikepdf
import pymupdf

from pdfeditor.core import content_stream as cs
from pdfeditor.core import objects
from pdfeditor.core.objects import Box, Kind, PageObject
from pdfeditor.core.session import DocumentSession, RenderedPage

REPEAT_SHARE = 0.5          # "on many pages": at least this share of pages...
MIN_REPEAT_PAGES = 2        # ...and at least this many
MARGIN_SHARE = 0.08         # top/bottom share of the page treated as header/footer
SAME_PLACE = 2.0            # points
LAYER_NAME = re.compile(r"water\s*mark|\bwm\b|draft|confidential|sample|copy|stamp",
                        re.IGNORECASE)

Progress = Callable[[int, int], None]


class Source(Enum):
    ANNOTATION = "annotation"
    ARTIFACT = "artifact"
    LAYER = "layer"
    XOBJECT = "xobject"
    TEXT = "text"
    IMAGE = "image"


STRUCTURAL = {Source.ANNOTATION, Source.ARTIFACT, Source.LAYER, Source.XOBJECT}


@dataclass(eq=False)
class Candidate:
    source: Source
    title: str
    pages: list[int]
    confident: bool
    reasons: list[str] = field(default_factory=list)
    preview_box: Box | None = None          # displayed coordinates on pages[0]
    annots: dict[int, list[int]] = field(default_factory=dict)  # page -> annot xrefs
    layer_xref: int = 0
    form_xref: int = 0
    targets: list[PageObject] = field(default_factory=list)     # TEXT / IMAGE

    def detail(self, page_count: int) -> str:
        where = (f"page {self.pages[0] + 1}" if len(self.pages) == 1
                 else f"{len(self.pages)} of {page_count} pages")
        return " · ".join([where] + self.reasons)


@dataclass
class RemovalReport:
    removed: int = 0
    skipped: list[str] = field(default_factory=list)


# ================================================================= detection

def detect(session: DocumentSession, progress: Progress | None = None) -> list[Candidate]:
    """Find watermark candidates in the whole document, most certain first."""
    doc = session.doc
    count = session.page_count
    repeat = max(MIN_REPEAT_PAGES, math.ceil(count * REPEAT_SHARE))
    layers = {xref: info["name"] for xref, info in (doc.get_ocgs() or {}).items()
              if LAYER_NAME.search(info.get("name", ""))}

    annot_groups: dict[tuple, Candidate] = {}
    artifact_pages: list[int] = []
    layer_pages: dict[int, list[int]] = {x: [] for x in layers}
    form_pages: dict[int, set[int]] = {}
    form_boxes: dict[int, Box] = {}
    form_parents: dict[int, set[int]] = {}

    for index in range(count):
        if progress:
            progress(index, count)
        page = doc[index]
        # Warm the per-page object caches used by the text/image detectors.
        objects.text_objects(session, index)
        objects.image_objects(session, index)
        _scan_annotations(page, index, annot_groups)
        ops = cs.page_ops(page)
        for block in cs.marked_blocks(ops):
            if _is_watermark_artifact(doc, page, block):
                if not artifact_pages or artifact_pages[-1] != index:
                    artifact_pages.append(index)
            layer = _block_layer(doc, page, block)
            if layer in layer_pages and index not in layer_pages[layer]:
                layer_pages[layer].append(index)
        for xref, _name, invoker, bbox in page.get_xobjects():
            if doc.xref_get_key(xref, "Subtype")[1] != "/Form":
                continue
            form_pages.setdefault(xref, set()).add(index)
            form_parents.setdefault(xref, set()).add(invoker)
            if invoker == 0:
                form_boxes.setdefault(xref, _display(pymupdf.Rect(bbox), page))
            for layer in layer_pages:
                if _xref_layer(doc, xref) == layer and index not in layer_pages[layer]:
                    layer_pages[layer].append(index)
    if progress:
        progress(count, count)

    candidates: list[Candidate] = []
    candidates += _annotation_candidates(annot_groups, repeat)
    if artifact_pages:
        candidates.append(Candidate(Source.ARTIFACT, "Tagged watermark (artifact)",
                                    artifact_pages, True, ["marked as watermark"]))
    for xref, pages in layer_pages.items():
        if pages:
            candidates.append(Candidate(Source.LAYER, f"Layer “{layers[xref]}”", sorted(pages),
                                        True, ["named like a watermark"], layer_xref=xref))
    candidates += _xobject_candidates(doc, form_pages, form_parents, form_boxes, repeat)

    content = _text_candidates(session, repeat) + _image_candidates(session, repeat)
    candidates += _not_covered(session, content, [c for c in candidates
                                                  if c.source in STRUCTURAL])
    candidates.sort(key=lambda c: (not c.confident, list(Source).index(c.source)))
    return candidates


def _scan_annotations(page: pymupdf.Page, index: int, groups: dict[tuple, Candidate]) -> None:
    for annot in page.annots() or []:
        kind = annot.type[0]
        info = annot.info
        if kind == pymupdf.PDF_ANNOT_WATERMARK:
            key = ("watermark",)
            title = "Watermark annotations"
        elif kind == pymupdf.PDF_ANNOT_STAMP:
            label = info.get("content") or info.get("name") or "stamp"
            key = ("stamp", label)
            title = f"Stamp “{label}”"
        elif kind == pymupdf.PDF_ANNOT_FREE_TEXT:
            label = (info.get("content") or "").strip()
            if not label:
                continue
            key = ("freetext", label)
            title = f"Text box “{label[:30]}”"
        else:
            continue
        cand = groups.setdefault(key, Candidate(
            Source.ANNOTATION, title, [], False,
            preview_box=_display(annot.rect, page)))
        if index not in cand.pages:
            cand.pages.append(index)
        cand.annots.setdefault(index, []).append(annot.xref)


def _annotation_candidates(groups: dict[tuple, Candidate], repeat: int) -> list[Candidate]:
    result = []
    for key, cand in groups.items():
        repeated = len(cand.pages) >= repeat
        if key[0] == "watermark":
            cand.confident, cand.reasons = True, ["watermark annotation"]
        elif key[0] == "stamp":
            cand.confident = repeated
            cand.reasons = ["stamp annotation"] + (["repeated"] if repeated else [])
        elif repeated:  # free text: only when repeated
            cand.reasons = ["text box annotation", "repeated"]
        else:
            continue
        result.append(cand)
    return result


def _is_watermark_artifact(doc: pymupdf.Document, page: pymupdf.Page,
                           block: cs.MarkedBlock) -> bool:
    if block.tag != "/Artifact" or block.properties is None:
        return False
    props = block.properties
    if isinstance(props, pikepdf.Dictionary):
        return str(props.get("/Subtype", "")) == "/Watermark"
    if isinstance(props, pikepdf.Name):
        xref = cs.resource_xref(doc, page.xref, "Properties", str(props)[1:], is_page=True)
        return xref is not None and doc.xref_get_key(xref, "Subtype")[1] == "/Watermark"
    return False


def _block_layer(doc: pymupdf.Document, page: pymupdf.Page, block: cs.MarkedBlock) -> int:
    if block.tag != "/OC" or not isinstance(block.properties, pikepdf.Name):
        return 0
    return cs.resource_xref(doc, page.xref, "Properties", str(block.properties)[1:],
                            is_page=True) or 0


def _xref_layer(doc: pymupdf.Document, xref: int) -> int:
    kind, value = doc.xref_get_key(xref, "OC")
    return int(value.split()[0]) if kind == "xref" else 0


def _xobject_candidates(doc, form_pages, form_parents, form_boxes, repeat) -> list[Candidate]:
    shared = {x for x, pages in form_pages.items() if len(pages) >= repeat}
    result = []
    for xref in sorted(shared):
        # Report the outermost shared form only.
        if form_parents.get(xref, set()) & shared:
            continue
        reasons = _form_style(doc, xref)
        result.append(Candidate(
            Source.XOBJECT, f"Shared drawing object (#{xref})", sorted(form_pages[xref]),
            confident=bool(reasons), reasons=reasons or ["repeated object"],
            preview_box=form_boxes.get(xref), form_xref=xref))
    return result


def _form_style(doc: pymupdf.Document, xref: int, depth: int = 0) -> list[str]:
    """Watermark-like traits of a form's content (searching nested forms)."""
    reasons: list[str] = []
    try:
        ops = cs.form_ops(doc, xref)
    except Exception:
        return reasons
    for item in ops:
        op = cs.operator(item)
        if op in ("cm", "Tm") and len(item.operands) == 6:
            a, b, c, d = (float(v) for v in list(item.operands)[:4])
            if abs(b) > 1e-3 and abs(a) > 1e-3 and "rotated" not in reasons:
                reasons.append("rotated")
        elif op == "gs" and "semi-transparent" not in reasons:
            gs = cs.resource_xref(doc, xref, "ExtGState", str(item.operands[0])[1:],
                                  is_page=False)
            if gs and _transparent(doc, gs):
                reasons.append("semi-transparent")
        elif op == "Do" and depth < 4:
            child = cs.resource_xref(doc, xref, "XObject", str(item.operands[0])[1:],
                                     is_page=False)
            if child and doc.xref_get_key(child, "Subtype")[1] == "/Form":
                for r in _form_style(doc, child, depth + 1):
                    if r not in reasons:
                        reasons.append(r)
    return reasons


def _transparent(doc: pymupdf.Document, gs_xref: int) -> bool:
    for key in ("ca", "CA"):
        kind, value = doc.xref_get_key(gs_xref, key)
        if kind in ("int", "float") and float(value) < 0.99:
            return True
    return False


def _text_candidates(session: DocumentSession, repeat: int) -> list[Candidate]:
    count = session.page_count
    lines = [obj for i in range(count) for obj in objects.text_objects(session, i)]
    if not lines:
        return []
    body_size = statistics.median(o.font_size for o in lines if o.font_size > 0) if lines else 12

    groups: list[list[PageObject]] = []
    by_text: dict[str, list[list[PageObject]]] = {}
    for obj in lines:
        for group in by_text.setdefault(obj.text, []):
            if objects._close(group[0].bbox, obj.bbox, SAME_PLACE):
                group.append(obj)
                break
        else:
            group = [obj]
            by_text[obj.text].append(group)
            groups.append(group)

    result = []
    for group in groups:
        first = group[0]
        pages = sorted({o.page for o in group})
        style = _text_style(first, body_size)
        repeated = len(pages) >= repeat
        if repeated and style:
            confident, reasons = True, style + ["repeated"]
        elif "rotated" in style and "large" in style:
            confident, reasons = True, style
        elif repeated and _in_margin(session, first):
            confident, reasons = False, ["repeated header/footer"]
        else:
            continue
        result.append(Candidate(Source.TEXT, f"Text “{_short(first.text)}”", pages, confident,
                                reasons, preview_box=first.display_bbox, targets=group))
    return result


def _text_style(obj: PageObject, body_size: float) -> list[str]:
    reasons = []
    angle = obj.angle % 90
    if 3 < angle < 87:
        reasons.append("rotated")
    if obj.font_size >= max(30.0, 1.8 * body_size):
        reasons.append("large")
    r, g, b = (obj.color >> 16) & 255, (obj.color >> 8) & 255, obj.color & 255
    if 0.2126 * r + 0.7152 * g + 0.0722 * b >= 0.6 * 255:
        reasons.append("light")
    if obj.alpha < 250:
        reasons.append("semi-transparent")
    return reasons


def _in_margin(session: DocumentSession, obj: PageObject) -> bool:
    _w, h = session.page_size(obj.page)
    y0, y1 = obj.display_bbox[1], obj.display_bbox[3]
    return y1 <= h * MARGIN_SHARE or y0 >= h * (1 - MARGIN_SHARE)


def _image_candidates(session: DocumentSession, repeat: int) -> list[Candidate]:
    groups: dict[tuple, list[PageObject]] = {}
    for index in range(session.page_count):
        for obj in objects.image_objects(session, index):
            if not obj.xref:
                continue
            key = (obj.xref, tuple(round(v / SAME_PLACE) for v in obj.bbox))
            groups.setdefault(key, []).append(obj)
    result = []
    for group in groups.values():
        pages = sorted({o.page for o in group})
        if len(pages) < repeat:
            continue
        first = group[0]
        w, h = session.page_size(first.page)
        box = first.display_bbox
        area = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        centered = abs(cx - w / 2) < 0.1 * w and abs(cy - h / 2) < 0.1 * h
        reasons = []
        if first.has_mask:
            reasons.append("semi-transparent")
        if area >= 0.25:
            reasons.append("large")
        if centered:
            reasons.append("centered")
        confident = first.has_mask or (area >= 0.25 and centered)
        result.append(Candidate(Source.IMAGE, first.description, pages, confident,
                                reasons + ["repeated"],
                                preview_box=box, targets=group))
    return result


def _not_covered(session: DocumentSession, content: list[Candidate],
                 structural: list[Candidate]) -> list[Candidate]:
    """Drop text/image candidates that a structural candidate removes anyway."""
    if not content or not structural:
        return content
    scratch = pymupdf.open(stream=session.doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP),
                           filetype="pdf")
    if scratch.needs_pass:
        scratch.authenticate(session._password or "")
    try:
        cleaned: set[int] = set()
        kept = []
        for cand in content:
            index = cand.pages[0]
            if index not in cleaned:
                _apply_structural(scratch, structural, index)
                cleaned.add(index)
            page = scratch[index]
            target = cand.targets[0]
            if cand.source is Source.TEXT:
                survivors = objects.list_text_on_page(page, index)
                alive = any(o.text == target.text
                            and objects._close(o.bbox, target.bbox, SAME_PLACE)
                            for o in survivors)
            else:
                survivors = objects.list_images_on_page(page, index)
                alive = any(o.xref == target.xref for o in survivors)
            if alive:
                kept.append(cand)
        return kept
    finally:
        scratch.close()


# =================================================================== removal

def remove(session: DocumentSession, candidates: Sequence[Candidate]) -> RemovalReport:
    """Remove the chosen candidates as one undoable step."""
    report = RemovalReport()
    if not candidates:
        return report
    label = ("Remove watermark" if len(candidates) == 1
             else f"Remove {len(candidates)} watermarks")
    with session.edit(label) as doc:
        report = _apply(doc, candidates)
    return report


def _apply(doc: pymupdf.Document, candidates: Sequence[Candidate],
           only_page: int | None = None) -> RemovalReport:
    report = RemovalReport()
    pages = sorted({p for c in candidates for p in c.pages})
    if only_page is not None:
        pages = [p for p in pages if p == only_page]
    for index in pages:
        report.skipped += _apply_structural(doc, candidates, index)
        targets = [t for c in candidates if c.source in (Source.TEXT, Source.IMAGE)
                   for t in c.targets if t.page == index]
        if targets:
            # Not strict: a structural removal may already have taken some of it.
            objects.delete_on_page(doc[index], targets, strict=False)
    report.removed = len(candidates)
    return report


def _apply_structural(doc: pymupdf.Document, candidates: Sequence[Candidate],
                      index: int) -> list[str]:
    """Apply annotation/artifact/layer/xobject removals on one page."""
    skipped: list[str] = []
    page = doc[index]
    relevant = [c for c in candidates if c.source in STRUCTURAL and index in c.pages]
    for cand in relevant:
        if cand.source is Source.ANNOTATION:
            for xref in cand.annots.get(index, []):
                annot = page.load_annot(xref)
                if annot is not None:
                    page.delete_annot(annot)
    stream_cands = [c for c in relevant if c.source in (Source.ARTIFACT, Source.LAYER,
                                                         Source.XOBJECT)]
    if not stream_cands:
        return skipped
    ops = cs.page_ops(page)
    ranges: list[tuple[int, int]] = []
    drop: set[int] = set()
    layers = {c.layer_xref for c in stream_cands if c.source is Source.LAYER}
    forms = {c.form_xref for c in stream_cands if c.source is Source.XOBJECT}
    want_artifacts = any(c.source is Source.ARTIFACT for c in stream_cands)
    for block in cs.marked_blocks(ops):
        if want_artifacts and _is_watermark_artifact(doc, page, block):
            ranges.append((block.start, block.end))
        elif layers and _block_layer(doc, page, block) in layers:
            ranges.append((block.start, block.end))
    found_forms: set[int] = set()
    for i, name in cs.xobject_invocations(ops):
        xref = cs.resource_xref(doc, page.xref, "XObject", name, is_page=True)
        if xref is None:
            continue
        if layers and _xref_layer(doc, xref) in layers:
            drop.add(i)
        for form in forms:
            if cs.only_invokes(doc, xref, {form}):
                drop.add(i)
                found_forms.add(form)
    for form in forms - found_forms:
        skipped.append(f"Page {index + 1}: shared object #{form} is drawn inside other "
                       "content and was left in place")
    if ranges or drop:
        cs.set_page_ops(page, cs.remove(ops, ranges, drop))
    return skipped


# =================================================================== preview

def preview(session: DocumentSession, candidate: Candidate,
            scale: float) -> tuple[RenderedPage, RenderedPage]:
    """Renderings of the candidate's first page before and after removing it."""
    index = candidate.pages[0]
    before = session.render_page(index, scale)
    scratch = pymupdf.open(stream=session.doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP),
                           filetype="pdf")
    if scratch.needs_pass:
        scratch.authenticate(session._password or "")
    try:
        _apply(scratch, [candidate], only_page=index)
        pix = scratch[index].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        after = RenderedPage(pix.width, pix.height, pix.stride, pix.samples)
    finally:
        scratch.close()
    return before, after


# =================================================================== helpers

def _display(rect: pymupdf.Rect, page: pymupdf.Page) -> Box:
    return tuple(pymupdf.Rect(rect) * page.rotation_matrix)


def _short(text: str, limit: int = 30) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"
