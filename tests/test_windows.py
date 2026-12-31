"""Windows-specific parts: finding fonts without fontconfig, saving over the open file."""

import os
import stat
import sys

import pytest

from palimpsest.core import fonts, pages, windows_fonts
from palimpsest.core.session import DocumentSession, SaveError
from palimpsest.ui.errors import CRASH_NAME, ErrorReporter

from helpers import copy_fixture

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="for Windows")


def test_installed_families_are_found():
    assert {"Arial", "Times New Roman", "Segoe UI"} <= set(fonts.installed_families())


@pytest.mark.parametrize("bold, italic, style", [
    (False, False, "Regular"), (True, False, "Bold"),
    (False, True, "Italic"), (True, True, "Bold Italic")])
def test_the_exact_face_comes_first(bold, italic, style):
    face = windows_fonts.match("Georgia", bold, italic)[0]
    assert (face.family, face.style) == ("Georgia", style)


def test_twins_generic_and_unknown_families():
    def first(name):
        return windows_fonts.match(name, False, False)[0].family
    assert first("Liberation Serif") == "Times New Roman"
    assert first("monospace") == "Courier New"
    assert first("No Such Font") == "Arial"


def test_characters_are_looked_for_in_all_fonts():
    for ch in "Ω✓א":
        face = windows_fonts.match("sans-serif", False, False, ch)[0]
        assert fonts._covers(face.path, face.index, ch)
    assert windows_fonts.match("sans-serif", False, False, "\U0010fffd") == []


def test_saving_over_the_open_file_twice(pdfs, tmp_path):
    s = DocumentSession.open(copy_fixture(pdfs["plain_text"], tmp_path))
    for rotation in (90, 180):
        pages.rotate_pages(s, [0], 90)
        s.save(backup=True)
        assert s.doc[0].rotation == rotation
    assert sorted(p.name for p in tmp_path.iterdir()) == ["plain_text.pdf", "plain_text.pdf.bak"]


def test_a_read_only_file_is_not_replaced(pdfs, tmp_path):
    s = DocumentSession.open(copy_fixture(pdfs["plain_text"], tmp_path))
    pages.rotate_pages(s, [0], 90)
    before = s.path.read_bytes()
    os.chmod(s.path, stat.S_IREAD)
    try:
        with pytest.raises(SaveError):
            s.save()
        assert s.path.read_bytes() == before
        assert [p.name for p in tmp_path.iterdir()] == ["plain_text.pdf"]
    finally:
        os.chmod(s.path, stat.S_IWRITE)


def test_errors_windows_handled_are_not_reported_as_a_crash(tmp_path, qapp):
    reporter = ErrorReporter(tmp_path)
    reporter.install()
    reporter._crash_file.write("Windows fatal exception: code 0x8001010d\n")
    reporter.uninstall()                            # a normal exit
    assert (tmp_path / CRASH_NAME).read_text() == ""
    assert ErrorReporter(tmp_path).previous_crash() == ""
