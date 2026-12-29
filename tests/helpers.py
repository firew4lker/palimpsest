"""Shared helpers for tests."""

import shutil
from pathlib import Path

import pymupdf


def page_labels(doc: pymupdf.Document) -> list[str]:
    """First text line of every page ("Page 3", ...)."""
    return [page.get_text().split("\n", 1)[0] for page in doc]


def labels_of(path: Path, password: str | None = None) -> list[str]:
    with pymupdf.open(path) as doc:
        if password is not None:
            doc.authenticate(password)
        return page_labels(doc)


def numbered(*numbers: int) -> list[str]:
    return [f"Page {n}" for n in numbers]


def copy_fixture(src: Path, tmp_path: Path, name: str | None = None) -> Path:
    """Copy a fixture so a test can modify/save it in place."""
    target = tmp_path / (name or src.name)
    shutil.copy(src, target)
    return target
