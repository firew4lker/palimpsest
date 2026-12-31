"""The open document: loading, password handling, rendering, undo/redo, saving.

This module must not import Qt. Rendered pages are returned as raw RGB bytes;
the UI converts them to images.

Undo is snapshot-based: before every edit the whole document is serialized to
bytes (fast: streams are copied as they are). Undo/redo swap the live document
for a snapshot. PyMuPDF's own journalling is not used because, while it is
enabled, some read operations (e.g. text extraction on rotated pages) fail.
"""

from __future__ import annotations

import itertools
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import pymupdf

T = TypeVar("T")

UNDO_BUDGET_BYTES = 1024 * 1024 * 1024   # total size of undo + redo snapshots
MAX_UNDO_STEPS = 100

# Errors PyMuPDF raises: its own (RuntimeError subclasses) and raw MuPDF ones.
PDF_ERRORS = (RuntimeError, pymupdf.mupdf.FzErrorBase)


class DocumentError(Exception):
    """The file could not be opened as a PDF."""


class PasswordRequired(DocumentError):
    """The PDF is encrypted and no password, or a wrong one, was given."""

    def __init__(self, path: Path, *, wrong_password: bool) -> None:
        self.path = path
        self.wrong_password = wrong_password
        reason = "Wrong password" if wrong_password else "A password is required"
        super().__init__(f"{reason} for {path.name}")


class SaveError(Exception):
    """The document could not be written."""


@dataclass(frozen=True)
class RenderedPage:
    """A rendered page as packed 8-bit RGB pixels (3 bytes per pixel)."""

    width: int
    height: int
    stride: int
    samples: bytes


@dataclass(frozen=True)
class _Snapshot:
    label: str
    data: bytes
    state: int


def open_pdf(path: str | Path, password: str | None = None) -> pymupdf.Document:
    """Open and authenticate a PDF, raising DocumentError/PasswordRequired."""
    path = Path(path)
    try:
        if sys.platform == "win32" and path.is_file():
            # MuPDF keeps the file it reads open, and Windows doesn't let an open file
            # be replaced: saving (here or in another program) would fail. Read it all.
            doc = pymupdf.open(stream=path.read_bytes(),
                               filetype=path.suffix.lstrip(".") or "pdf")
        else:
            doc = pymupdf.open(path)
    except OSError as exc:
        raise DocumentError(f"Cannot read {path.name}: {exc.strerror}") from exc
    except PDF_ERRORS as exc:  # pymupdf.FileNotFoundError, FileDataError, ...
        raise DocumentError(str(exc)) from exc
    if not doc.is_pdf:
        doc.close()
        raise DocumentError(f"{path.name} is not a PDF file")
    if doc.needs_pass and not (password is not None and doc.authenticate(password)):
        doc.close()
        raise PasswordRequired(path, wrong_password=password is not None)
    return doc


class DocumentSession:
    """Owns one open PDF document. Use :meth:`open` to create one."""

    def __init__(self, doc: pymupdf.Document, path: Path, password: str | None = None) -> None:
        self._doc = doc
        self.path = path
        self._password = password
        self._undo: list[_Snapshot] = []
        self._redo: list[_Snapshot] = []
        self._state_ids = itertools.count(1)
        self._state = 0          # id of the current document state
        self._saved_state = 0    # id of the state that matches the file on disk
        self._in_edit = False
        self._cache: dict[object, object] = {}
        self.max_undo_steps = MAX_UNDO_STEPS
        self.undo_budget_bytes = UNDO_BUDGET_BYTES
        self._refresh_sizes()

    @classmethod
    def open(cls, path: str | Path, password: str | None = None) -> DocumentSession:
        path = Path(path)
        return cls(open_pdf(path, password), path, password)

    # ------------------------------------------------------------------ queries

    @property
    def doc(self) -> pymupdf.Document:
        """The live PyMuPDF document. Modify it only inside :meth:`edit`."""
        return self._doc

    @property
    def page_count(self) -> int:
        return len(self._sizes)

    def page_size(self, index: int) -> tuple[float, float]:
        """Displayed (width, height) of a page in points."""
        return self._sizes[index]

    @property
    def max_page_width(self) -> float:
        return max((w for w, _h in self._sizes), default=0.0)

    @property
    def is_encrypted(self) -> bool:
        return bool(self._doc.is_encrypted or self._doc.needs_pass)

    @property
    def modified(self) -> bool:
        return self._state != self._saved_state

    def _refresh_sizes(self) -> None:
        # Called after every change of the live document (edit, undo, redo, save).
        # Display sizes in points, with /Rotate already applied.
        self._sizes = [(page.rect.width, page.rect.height) for page in self._doc]
        self._cache.clear()

    def cached(self, key: object, compute: Callable[[], T]) -> T:
        """Memoize a derived value until the document next changes."""
        if key not in self._cache:
            self._cache[key] = compute()
        return self._cache[key]  # type: ignore[return-value]

    # ---------------------------------------------------------------- rendering

    @property
    def is_signed(self) -> bool:
        """Whether the document has a signed digital signature field. Saving any change
        (we always rewrite the whole file) makes such a signature invalid."""
        if self._doc.is_form_pdf <= 0 or self._doc.get_sigflags() <= 0:
            return False
        for page in self._doc:
            for widget in page.widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE]):
                if self._doc.xref_get_key(widget.xref, "V")[0] != "null":
                    return True
        return False

    def render_page(self, index: int, scale: float) -> RenderedPage:
        """Render a page at ``scale`` pixels per point, annotations included."""
        page = self._doc[index]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return RenderedPage(pix.width, pix.height, pix.stride, pix.samples)

    # ------------------------------------------------------------------ editing

    @contextmanager
    def edit(self, label: str) -> Iterator[pymupdf.Document]:
        """Make one undoable change to the document.

        ``with session.edit("Delete page") as doc: doc.delete_page(0)``.
        If the block raises, the document is restored and the error re-raised.
        """
        if self._in_edit:
            raise RuntimeError("edits cannot be nested")
        before = self._snapshot(label, self._state)
        self._in_edit = True
        try:
            yield self._doc
        except BaseException:
            self._load(before.data)
            raise
        finally:
            self._in_edit = False
        self._undo.append(before)
        self._redo.clear()
        self._state = next(self._state_ids)
        self._enforce_budget()
        self._refresh_sizes()

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def undo_label(self) -> str | None:
        return self._undo[-1].label if self._undo else None

    @property
    def redo_label(self) -> str | None:
        return self._redo[-1].label if self._redo else None

    def undo(self) -> None:
        if not self._undo:
            return
        target = self._undo.pop()
        self._redo.append(self._snapshot(target.label, self._state))
        self._load(target.data)
        self._state = target.state

    def redo(self) -> None:
        if not self._redo:
            return
        target = self._redo.pop()
        self._undo.append(self._snapshot(target.label, self._state))
        self._load(target.data)
        self._state = target.state

    def _snapshot(self, label: str, state: int) -> _Snapshot:
        return _Snapshot(label, self._doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP), state)

    def _load(self, data: bytes) -> None:
        doc = pymupdf.open(stream=data, filetype="pdf")
        if doc.needs_pass:
            doc.authenticate(self._password or "")
        self._doc.close()
        self._doc = doc
        self._refresh_sizes()

    def set_undo_limits(self, max_steps: int, budget_bytes: int) -> None:
        """Change the undo limits (oldest steps are dropped at once if over)."""
        self.max_undo_steps = max(1, int(max_steps))
        self.undo_budget_bytes = max(1, int(budget_bytes))
        self._enforce_budget()

    def _enforce_budget(self) -> None:
        """Drop the oldest undo steps beyond the step and memory limits (keep ≥ 1)."""
        def total() -> int:
            return sum(len(s.data) for s in self._undo + self._redo)

        while len(self._undo) > self.max_undo_steps:
            self._undo.pop(0)
        while len(self._undo) > 1 and total() > self.undo_budget_bytes:
            self._undo.pop(0)

    # ------------------------------------------------------------------- saving

    def save(self, path: str | Path | None = None, *, backup: bool = False,
             compact: bool = True) -> None:
        """Save to ``path`` (default: the current file), keeping any encryption.

        Writes a temporary file next to the target and renames it into place, so
        a failed save never damages the existing file. Unused objects (deleted
        pages and images) are always removed from the output.

        ``backup``: before overwriting an existing file, keep it as ``<name>.bak``.
        ``compact``: also merge duplicate objects and compress streams (smaller,
        slower); otherwise streams are written as they are.
        """
        target = Path(path) if path is not None else self.path
        target = target.expanduser().resolve()
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=".pdf",
                                            dir=target.parent)
        except OSError as exc:
            raise SaveError(f"Cannot write to {target.parent}: {exc.strerror}") from exc
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            self._doc.save(tmp, garbage=3 if compact else 1, deflate=compact,
                           encryption=pymupdf.PDF_ENCRYPT_KEEP)
            if target.exists():
                # (Windows has only a read-only flag; a read-only file isn't replaced.)
                if sys.platform != "win32":
                    os.chmod(tmp, target.stat().st_mode & 0o7777)
                if backup:
                    shutil.copy2(target, backup_path(target))
            else:
                os.chmod(tmp, 0o666 & ~_umask())
            os.replace(tmp, target)
        except (OSError, *PDF_ERRORS) as exc:
            tmp.unlink(missing_ok=True)
            raise SaveError(f"Could not save {target.name}: {exc}") from exc

        # Continue from the file just written, so the view matches what's on disk.
        self._doc.close()
        self._doc = open_pdf(target, self._password)
        self._refresh_sizes()
        self.path = target
        self._saved_state = self._state

    # ---------------------------------------------------------------- lifecycle

    def close(self) -> None:
        self._doc.close()


def backup_path(path: Path) -> Path:
    """Where ``save(backup=True)`` keeps the previous version of ``path``."""
    return path.with_name(path.name + ".bak")


def _umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask
