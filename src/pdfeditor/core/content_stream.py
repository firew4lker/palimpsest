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
