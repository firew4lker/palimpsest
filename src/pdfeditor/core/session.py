"""The open document: loading, password handling and page rendering.

This module must not import Qt. Rendered pages are returned as raw RGB bytes;
the UI converts them to images.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pymupdf


class DocumentError(Exception):
    """The file could not be opened as a PDF."""


class PasswordRequired(DocumentError):
    """The PDF is encrypted and no password, or a wrong one, was given."""

    def __init__(self, path: Path, *, wrong_password: bool) -> None:
        self.path = path
        self.wrong_password = wrong_password
        reason = "Wrong password" if wrong_password else "A password is required"
        super().__init__(f"{reason} for {path.name}")


@dataclass(frozen=True)
class RenderedPage:
    """A rendered page as packed 8-bit RGB pixels (3 bytes per pixel)."""

    width: int
    height: int
    stride: int
    samples: bytes


class DocumentSession:
    """Owns one open PDF document. Use :meth:`open` to create one."""

    def __init__(self, doc: pymupdf.Document, path: Path) -> None:
        self._doc = doc
        self.path = path
        # Display sizes in points, with /Rotate already applied.
        self._sizes: list[tuple[float, float]] = [
            (page.rect.width, page.rect.height) for page in doc
        ]

    @classmethod
    def open(cls, path: str | Path, password: str | None = None) -> DocumentSession:
        path = Path(path)
        try:
            doc = pymupdf.open(path)
        except RuntimeError as exc:  # pymupdf.FileNotFoundError, FileDataError, ...
            raise DocumentError(str(exc)) from exc

        if not doc.is_pdf:
            doc.close()
            raise DocumentError(f"{path.name} is not a PDF file")
        if doc.needs_pass and not (password is not None and doc.authenticate(password)):
            doc.close()
            raise PasswordRequired(path, wrong_password=password is not None)
        return cls(doc, path)

    # ------------------------------------------------------------------ queries

    @property
    def page_count(self) -> int:
        return len(self._sizes)

    def page_size(self, index: int) -> tuple[float, float]:
        """Displayed (width, height) of a page in points."""
        return self._sizes[index]

    @property
    def max_page_width(self) -> float:
        return max((w for w, _h in self._sizes), default=0.0)

    # ---------------------------------------------------------------- rendering

    def render_page(self, index: int, scale: float) -> RenderedPage:
        """Render a page at ``scale`` pixels per point, annotations included."""
        page = self._doc[index]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return RenderedPage(pix.width, pix.height, pix.stride, pix.samples)

    # ---------------------------------------------------------------- lifecycle

    def close(self) -> None:
        self._doc.close()
