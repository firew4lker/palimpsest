"""Operator-level page content editing (pikepdf parser, PyMuPDF document).

Used for structures MuPDF's content filter doesn't expose to callbacks:
marked-content blocks (``BDC … EMC``, e.g. watermark artifacts and layer
content) and XObject invocations (``/Name Do``).

Removing a range keeps graphics-state operators (``q``/``Q``, ``cm``, colours,
text state outside text objects), so whatever follows the range is drawn
exactly as before; only painting is dropped.
"""

from __future__ import annotations

from dataclasses import dataclass

import pikepdf
import pymupdf

# Operators that only change state; kept when a range is removed.
STATE_OPS = {
    "q", "Q", "cm", "gs", "w", "J", "j", "M", "d", "ri", "i",
    "CS", "cs", "SC", "SCN", "sc", "scn", "G", "g", "RG", "rg", "K", "k",
    "Tc", "Tw", "Tz", "TL", "Tf", "Tr", "Ts",  # text state (only outside BT … ET)
}
INVOKE_ONLY_OPS = {"q", "Q", "cm", "Do"}


@dataclass(frozen=True)
class MarkedBlock:
    start: int           # index of the BDC/BMC operator
    end: int             # index of the matching EMC
    tag: str             # e.g. "/Artifact", "/OC"
    properties: object   # pikepdf.Dictionary, pikepdf.Name (named resource) or None


def parse(data: bytes) -> list:
    """Parse content-stream bytes into pikepdf instructions."""
    scratch = pikepdf.new()
    return list(pikepdf.parse_content_stream(pikepdf.Stream(scratch, data)))


def page_ops(page: pymupdf.Page) -> list:
    return parse(page.read_contents())


def operator(item) -> str:
    return str(item.operator)


def set_page_ops(page: pymupdf.Page, ops: list) -> None:
    """Replace the page's content with ``ops`` and drop resources no longer used."""
    doc = page.parent
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, pikepdf.unparse_content_stream(ops))
    page.set_contents(xref)
    page.clean_contents(sanitize=True)
    # MuPDF's clean-up leaves an empty "q Q" at the end each time: drop empty pairs.
    contents = page.get_contents()
    if len(contents) == 1:
        cleaned = page_ops(page)
        kept = _without_empty_groups(cleaned)
        if len(kept) != len(cleaned):
            doc.update_stream(contents[0], pikepdf.unparse_content_stream(kept))


def _without_empty_groups(ops: list) -> list:
    """``ops`` without ``q Q`` pairs that enclose nothing."""
    out: list = []
    for item in ops:
        if operator(item) == "Q" and out and operator(out[-1]) == "q":
            out.pop()
            continue
        out.append(item)
    return out


def marked_blocks(ops: list) -> list[MarkedBlock]:
    """All marked-content blocks, outermost first within each nesting."""
    blocks: list[MarkedBlock] = []
    stack: list[tuple[int, str, object]] = []
    for index, item in enumerate(ops):
        op = operator(item)
        if op in ("BDC", "BMC"):
            operands = list(item.operands)
            tag = str(operands[0]) if operands else ""
            props = operands[1] if op == "BDC" and len(operands) > 1 else None
            stack.append((index, tag, props))
        elif op == "EMC" and stack:
            start, tag, props = stack.pop()
            blocks.append(MarkedBlock(start, index, tag, props))
    blocks.sort(key=lambda b: b.start)
    return blocks


def xobject_invocations(ops: list) -> list[tuple[int, str]]:
    """(index, resource name without slash) of every ``Do`` operator."""
    return [(i, str(item.operands[0])[1:]) for i, item in enumerate(ops)
            if operator(item) == "Do" and item.operands]


def remove(ops: list, ranges: list[tuple[int, int]] = (), indices: set[int] = frozenset()) -> list:
    """Drop painting inside inclusive index ``ranges``, and the operators at ``indices``.

    Inside a range, state operators are kept (outside text objects) so the
    graphics state after the range is unchanged; text objects, paths, images
    and marked-content operators are dropped.
    """
    in_range = [False] * len(ops)
    for start, end in ranges:
        for i in range(start, end + 1):
            in_range[i] = True
    result = []
    in_text = False
    for i, item in enumerate(ops):
        op = operator(item)
        if i in indices:
            continue
        if not in_range[i]:
            result.append(item)
            continue
        if op == "BT":
            in_text = True
            continue
        if op == "ET":
            in_text = False
            continue
        if not in_text and op in STATE_OPS:
            result.append(item)
    return result


# ------------------------------------------------------------- resources

def resource_xref(doc: pymupdf.Document, owner_xref: int, category: str, name: str,
                  *, is_page: bool) -> int | None:
    """xref of ``/Resources/<category>/<name>`` of a page or form (None if absent/direct).

    Page resources may be inherited from ancestor /Pages nodes.
    """
    node = owner_xref
    for _ in range(64):  # guard against cycles
        kind, value = doc.xref_get_key(node, f"Resources/{category}/{name}")
        if kind == "xref":
            return int(value.split()[0])
        if kind != "null" or not is_page:
            return None
        parent_kind, parent = doc.xref_get_key(node, "Parent")
        if parent_kind != "xref":
            return None
        node = int(parent.split()[0])
    return None


def form_ops(doc: pymupdf.Document, xref: int) -> list:
    return parse(doc.xref_stream(xref) or b"")


def only_invokes(doc: pymupdf.Document, form_xref: int, targets: set[int],
                 _depth: int = 0) -> bool:
    """Does this form draw nothing but (forms that draw nothing but) ``targets``?"""
    if form_xref in targets:
        return True
    if _depth > 8:
        return False
    ops = form_ops(doc, form_xref)
    invoked = False
    for item in ops:
        op = operator(item)
        if op not in INVOKE_ONLY_OPS:
            return False
        if op == "Do":
            name = str(item.operands[0])[1:]
            child = resource_xref(doc, form_xref, "XObject", name, is_page=False)
            if child is None or not only_invokes(doc, child, targets, _depth + 1):
                return False
            invoked = True
    return invoked


# ------------------------------------------------------------ text placement

SHOW_OPS = {"Tj", "TJ", "'", '"'}
MAX_FORM_DEPTH = 8


def _code_length(doc: pymupdf.Document, font_xref: int | None) -> int | None:
    """Bytes per character code of a font: 1 (simple), 2 (Identity-H), None (other)."""
    if font_xref is None:
        return None
    if doc.xref_get_key(font_xref, "Subtype")[1] != "/Type0":
        return 1
    return 2 if doc.xref_get_key(font_xref, "Encoding")[1] in ("/Identity-H", "/Identity-V") \
        else None


def _shown_glyphs(item, code_length: int) -> int:
    count = 0
    for operand in item.operands:
        values = operand if isinstance(operand, pikepdf.Array) else [operand]
        for value in values:
            if isinstance(value, pikepdf.String):
                count += len(bytes(value)) // code_length
    return count


def _form_glyphs(doc: pymupdf.Document, xref: int, depth: int) -> int | None:
    """Glyphs drawn by a form XObject (None if they can't be counted)."""
    if depth > MAX_FORM_DEPTH:
        return None
    count = 0
    code_length: int | None = 1
    for item in form_ops(doc, xref):
        op = operator(item)
        if op == "Tf":
            font = resource_xref(doc, xref, "Font", str(item.operands[0])[1:], is_page=False)
            code_length = _code_length(doc, font)
        elif op in SHOW_OPS:
            if code_length is None:
                return None
            count += _shown_glyphs(item, code_length)
        elif op == "Do":
            child = resource_xref(doc, xref, "XObject", str(item.operands[0])[1:],
                                  is_page=False)
            if child and doc.xref_get_key(child, "Subtype")[1] == "/Form":
                inner = _form_glyphs(doc, child, depth + 1)
                if inner is None:
                    return None
                count += inner
    return count


# Operators that may sit between a text-showing operator and the next positioning
# operator without depending on the text position.
_POSITION_FREE = {"Tf", "Tc", "Tw", "Tz", "TL", "Ts", "Tr", "rg", "RG", "g", "G", "k", "K",
                  "cs", "CS", "sc", "scn", "SC", "SCN", "gs", "w", "J", "j", "M", "d", "ri",
                  "i"}
_REPOSITION = {"Td", "TD", "Tm", "T*", "'", '"', "ET"}


@dataclass
class InsertionPoint:
    index: int                  # insert before ops[index]
    ctm: pymupdf.Matrix         # CTM there
    reopen: pymupdf.Matrix | None = None  # inside a text object: its line matrix


def text_insertion_point(doc: pymupdf.Document, page: pymupdf.Page, ops: list,
                         glyphs_before: int) -> InsertionPoint | None:
    """Where to insert new text so it follows the first ``glyphs_before`` glyphs.

    Right after the operator that draws glyph number ``glyphs_before``: inside its
    text object when the next text operator repositions anyway (then ``reopen``
    holds the line matrix to restore), else after the text object (or form). Before
    the first text object when ``glyphs_before`` is 0. None when glyphs can't be
    counted (unusual font encodings).
    """
    ctm = pymupdf.Matrix(pymupdf.Identity)
    stack: list[pymupdf.Matrix] = []
    count = 0
    code_length: int | None = 1
    block_start: InsertionPoint | None = None
    after_block = False
    tlm = pymupdf.Matrix(pymupdf.Identity)
    leading = 0.0
    clipping = False
    for i, item in enumerate(ops):
        op = operator(item)
        if op == "q":
            stack.append(ctm)
        elif op == "Q":
            ctm = stack.pop() if stack else ctm
        elif op == "cm" and len(item.operands) == 6:
            ctm = pymupdf.Matrix(*(float(v) for v in item.operands)) * ctm
        elif op == "BT":
            block_start = InsertionPoint(i, ctm)
            tlm = pymupdf.Matrix(pymupdf.Identity)
        elif op == "ET":
            if after_block:
                return InsertionPoint(i + 1, ctm)
            block_start = None
        elif op == "Tf":
            font = resource_xref(doc, page.xref, "Font", str(item.operands[0])[1:],
                                 is_page=True)
            code_length = _code_length(doc, font)
        elif op == "Tr" and item.operands:
            clipping = int(item.operands[0]) >= 4
        elif op == "TL" and item.operands:
            leading = float(item.operands[0])
        elif op in ("Td", "TD") and len(item.operands) == 2:
            tx, ty = (float(v) for v in item.operands)
            if op == "TD":
                leading = -ty
            tlm = pymupdf.Matrix(1, 0, 0, 1, tx, ty) * tlm
        elif op == "Tm" and len(item.operands) == 6:
            tlm = pymupdf.Matrix(*(float(v) for v in item.operands))
        elif op in ("T*", "'", '"'):
            tlm = pymupdf.Matrix(1, 0, 0, 1, 0, -leading) * tlm
        if op in SHOW_OPS:
            if code_length is None:
                return None
            shown = _shown_glyphs(item, code_length)
            if shown and glyphs_before == 0:
                return block_start if block_start else InsertionPoint(i, ctm)
            count += shown
            if count >= glyphs_before and not after_block:
                after_block = True
                if block_start is not None and not clipping and \
                        _repositions_next(ops, i + 1):
                    return InsertionPoint(i + 1, ctm, reopen=pymupdf.Matrix(tlm))
        elif op == "Do":
            child = resource_xref(doc, page.xref, "XObject", str(item.operands[0])[1:],
                                  is_page=True)
            if child and doc.xref_get_key(child, "Subtype")[1] == "/Form":
                inner = _form_glyphs(doc, child, 0)
                if inner is None:
                    return None
                if inner and glyphs_before == 0:
                    return InsertionPoint(i, ctm)
                count += inner
                if count >= glyphs_before:
                    return InsertionPoint(i + 1, ctm)
    return InsertionPoint(len(ops), ctm)


def _repositions_next(ops: list, start: int) -> bool:
    """Does the next text-position-dependent operator set the position anew?"""
    for item in ops[start:]:
        op = operator(item)
        if op in _REPOSITION:
            return True
        if op not in _POSITION_FREE:
            return False
    return False


# ------------------------------------------------------------ drawing order

# Operators that paint a path (each is one event for MuPDF's content filter).
PAINT_OPS = {"f", "F", "f*", "S", "s", "B", "B*", "b", "b*"}


def _event_counts(doc: pymupdf.Document, owner: int, ops: list, *, is_page: bool,
                  depth: int = 0) -> list[int] | None:
    """How many drawing events (glyphs, images, painted paths, shadings) each operator
    produces, in the order MuPDF's content filter reports them. None if that can't be
    counted (unusual font encodings, too deep nesting)."""
    if depth > MAX_FORM_DEPTH:
        return None
    counts: list[int] = []
    code_length: int | None = 1
    for item in ops:
        op = operator(item)
        n = 0
        if op == "Tf":
            font = resource_xref(doc, owner, "Font", str(item.operands[0])[1:],
                                 is_page=is_page)
            code_length = _code_length(doc, font)
        elif op in SHOW_OPS:
            if code_length is None:
                return None
            n = _shown_glyphs(item, code_length)
        elif op in PAINT_OPS or op == "sh" or op == "INLINE IMAGE":
            n = 1
        elif op == "Do":
            child = resource_xref(doc, owner, "XObject", str(item.operands[0])[1:],
                                  is_page=is_page)
            subtype = doc.xref_get_key(child, "Subtype")[1] if child else ""
            if subtype == "/Image":
                n = 1
            elif subtype == "/Form":
                inner = _event_counts(doc, child, form_ops(doc, child), is_page=False,
                                      depth=depth + 1)
                if inner is None:
                    return None
                n = sum(inner)
        counts.append(n)
    return counts


@dataclass
class DrawPoint:
    index: int                  # insert before ops[index]
    ctm: pymupdf.Matrix         # CTM there (undo it to draw in page space)


def drawing_insertion_point(doc: pymupdf.Document, page: pymupdf.Page, ops: list,
                            events_before: int, total_events: int) -> DrawPoint | None:
    """Where to draw something so that it comes right after the first
    ``events_before`` drawing events (keeping its place in the stacking order).

    The point is outside text objects and at the page's base nesting level (the
    level of ``q``/``Q`` that encloses all drawing), so no local clip applies there.
    None if events can't be counted, or don't add up to ``total_events`` (what
    MuPDF reported), so the caller can fall back to drawing on top.
    """
    counts = _event_counts(doc, page.xref, ops, is_page=True)
    if counts is None or sum(counts) != total_events:
        return None
    # Graphics state before each operator.
    depth, in_text = 0, False
    ctm = pymupdf.Matrix(pymupdf.Identity)
    stack: list[pymupdf.Matrix] = []
    states = []
    for item in ops:
        states.append((depth, in_text, pymupdf.Matrix(ctm)))
        op = operator(item)
        if op == "q":
            stack.append(pymupdf.Matrix(ctm))
            depth += 1
        elif op == "Q":
            ctm = stack.pop() if stack else ctm
            depth = max(0, depth - 1)
        elif op == "cm" and len(item.operands) == 6:
            ctm = pymupdf.Matrix(*(float(v) for v in item.operands)) * ctm
        elif op == "BT":
            in_text = True
        elif op == "ET":
            in_text = False
    states.append((depth, in_text, pymupdf.Matrix(ctm)))
    # The base level: the lowest nesting depth anywhere from the first drawing operator
    # to the last (between separate q...Q groups that is their outer level; a q...Q
    # around the whole page stays enclosing).
    painting = [i for i, n in enumerate(counts) if n]
    base = min(states[i][0] for i in range(painting[0], painting[-1] + 1)) \
        if painting else 0
    # Any boundary from just after the operator completing the first events_before
    # events up to the operator with the next event keeps the drawing order exactly.
    low, seen = 0, 0
    if events_before > 0:
        for i, n in enumerate(counts):
            seen += n
            if seen >= events_before:
                low = i + 1
                break
    high = next((i for i in range(low, len(ops)) if counts[i]), len(ops))

    def usable(i: int) -> bool:
        level, text, _matrix = states[i]
        return level == base and not text

    for i in range(low, high + 1):
        if usable(i):
            return DrawPoint(i, states[i][2])
    # None in between (the next event is in the same group or text object): the
    # nearest usable point after it.
    for i in range(high, len(ops) + 1):
        if usable(i):
            return DrawPoint(i, states[i][2])
        if states[i][0] < base:
            break
    return None


def drop_empty_forms(doc: pymupdf.Document, page: pymupdf.Page) -> int:
    """Remove page-level invocations of forms that draw nothing (e.g. emptied by a
    move or a deletion); returns how many. Forms that can't be counted are kept."""
    ops = page_ops(page)
    empty = set()
    for i, item in enumerate(ops):
        if operator(item) != "Do":
            continue
        child = resource_xref(doc, page.xref, "XObject", str(item.operands[0])[1:],
                              is_page=True)
        if not child or doc.xref_get_key(child, "Subtype")[1] != "/Form":
            continue
        counts = _event_counts(doc, child, form_ops(doc, child), is_page=False)
        if counts is not None and sum(counts) == 0:
            empty.add(i)
    if empty:
        set_page_ops(page, [item for i, item in enumerate(ops) if i not in empty])
    return len(empty)
