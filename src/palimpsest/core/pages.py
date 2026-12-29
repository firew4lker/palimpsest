"""Page operations: delete, rotate, move, insert from another PDF, extract.

Every modifying operation is one undoable step on the session. Page indices
are 0-based positions in the current document.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pymupdf

from palimpsest.core.session import PDF_ERRORS, DocumentSession, SaveError, open_pdf


class PageError(ValueError):
    """An invalid page operation (bad indices, deleting every page, ...)."""


def pages_label(count: int) -> str:
    return f"{count} page" if count == 1 else f"{count} pages"


def _normalize(session: DocumentSession, indices: Iterable[int]) -> list[int]:
    result = sorted(set(indices))
    if not result:
        raise PageError("No pages selected")
    if result[0] < 0 or result[-1] >= session.page_count:
        raise PageError(f"Page index out of range (document has {session.page_count} pages)")
    return result


def delete_pages(session: DocumentSession, indices: Iterable[int]) -> None:
    pages = _normalize(session, indices)
    if len(pages) == session.page_count:
        raise PageError("A PDF must keep at least one page")
    with session.edit(f"Delete {pages_label(len(pages))}") as doc:
        doc.delete_pages(pages)


def rotate_pages(session: DocumentSession, indices: Iterable[int], degrees: int) -> None:
    """Rotate pages clockwise by ``degrees`` (a multiple of 90, may be negative)."""
    if degrees % 90:
        raise PageError("Rotation must be a multiple of 90 degrees")
    pages = _normalize(session, indices)
    if degrees % 360 == 0:
        return
    direction = {90: "right", 180: "180°", 270: "left"}[degrees % 360]
    with session.edit(f"Rotate {pages_label(len(pages))} {direction}") as doc:
        for index in pages:
            page = doc[index]
            page.set_rotation((page.rotation + degrees) % 360)


def move_pages(session: DocumentSession, indices: Iterable[int], target: int) -> list[int]:
    """Move pages so they sit, in their current order, before position ``target``.

    ``target`` is an insertion point in the current document (0 = before the
    first page, ``page_count`` = after the last). Returns the pages' new indices.
    Moving pages to where they already are is a no-op (no undo step).
    """
    pages = _normalize(session, indices)
    count = session.page_count
    if not 0 <= target <= count:
        raise PageError(f"Target position {target} out of range")
    moving = set(pages)
    rest = [i for i in range(count) if i not in moving]
    insert_at = target - sum(1 for i in pages if i < target)
    order = rest[:insert_at] + pages + rest[insert_at:]
    new_positions = list(range(insert_at, insert_at + len(pages)))
    if order == list(range(count)):
        return new_positions
    with session.edit(f"Move {pages_label(len(pages))}") as doc:
        doc.select(order)
    return new_positions


def insert_from_file(session: DocumentSession, source: str | Path, at: int,
                     password: str | None = None) -> list[int]:
    """Insert all pages of another PDF before position ``at``; return their indices.

    Raises DocumentError / PasswordRequired if ``source`` can't be opened.
    """
    if not 0 <= at <= session.page_count:
        raise PageError(f"Insert position {at} out of range")
    source = Path(source)
    src = open_pdf(source, password)
    try:
        count = src.page_count
        if count == 0:
            raise PageError(f"{source.name} has no pages")
        with session.edit(f"Insert {pages_label(count)} from {source.name}") as doc:
            doc.insert_pdf(src, start_at=at)
    finally:
        src.close()
    return list(range(at, at + count))


def extract_pages(session: DocumentSession, indices: Iterable[int], path: str | Path) -> None:
    """Write the given pages, in document order, to a new PDF. Doesn't modify the session."""
    pages = _normalize(session, indices)
    out = pymupdf.open()
    try:
        for start, end in _runs(pages):
            out.insert_pdf(session.doc, from_page=start, to_page=end)
        out.save(Path(path), garbage=3, deflate=True)
    except (OSError, *PDF_ERRORS) as exc:
        raise SaveError(f"Could not write {Path(path).name}: {exc}") from exc
    finally:
        out.close()


def _runs(pages: list[int]) -> list[tuple[int, int]]:
    """Consecutive runs in a sorted list: [1,2,3,7,8] -> [(1,3),(7,8)]."""
    runs: list[tuple[int, int]] = []
    for page in pages:
        if runs and page == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], page)
        else:
            runs.append((page, page))
    return runs
