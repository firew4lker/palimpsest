"""Shared helpers for tests."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pikepdf
import pymupdf

# Installed fonts that the tests use: (on Windows, ones that come with it)
if sys.platform == "win32":
    SANS, SANS_REGULAR, SERIF, CHECK_MARK_FONT = (
        "Segoe UI", "Segoe UI Regular", "Georgia", "Segoe UI Symbol")
else:
    SANS, SANS_REGULAR, SERIF, CHECK_MARK_FONT = (
        "DejaVu Sans", "DejaVu Sans Book", "DejaVu Serif", "DejaVu Sans")


def qpdf_ok(path: Path, password: str | None = None) -> bool:
    """``qpdf --check`` finds no problem (without the program: pikepdf's qpdf library)."""
    if shutil.which("qpdf") is None:
        with pikepdf.open(path, password=password or "") as pdf:
            return not pdf.check_pdf_syntax() and not pdf.get_warnings()
    cmd = ["qpdf", "--check", str(path)]
    if password:
        cmd.insert(1, f"--password={password}")
    return subprocess.run(cmd, capture_output=True).returncode == 0


def child_env(**variables: str) -> dict[str, str]:
    """A minimal environment for a child process."""
    if sys.platform == "win32":     # Python doesn't start without SystemRoot
        keep = ("SystemRoot", "PATH", "TEMP", "LOCALAPPDATA", "USERPROFILE")
        return {**{k: os.environ[k] for k in keep if k in os.environ}, **variables}
    return {"PATH": "/usr/bin:/bin", **variables}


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
