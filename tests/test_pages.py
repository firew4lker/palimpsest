"""core.pages and the session's undo/redo/save."""

import os
import stat
import sys

import pymupdf
import pytest

from fixtures.make_fixtures import ENCRYPTED_OWNER_PW, ENCRYPTED_USER_PW, TEN_PAGES_COUNT
from helpers import copy_fixture, labels_of, numbered, page_labels, qpdf_ok
from palimpsest.core import pages, session as session_module
from palimpsest.core.pages import PageError
from palimpsest.core.session import DocumentSession, PasswordRequired, SaveError

ALL = list(range(1, TEN_PAGES_COUNT + 1))


@pytest.fixture
def ten(pdfs, tmp_path):
    session = DocumentSession.open(copy_fixture(pdfs["ten_pages"], tmp_path))
    yield session
    session.close()


def labels(session):
    return page_labels(session.doc)


# ------------------------------------------------------------------ delete

def test_delete_pages(ten):
    pages.delete_pages(ten, [0, 4, 9])
    assert labels(ten) == numbered(2, 3, 4, 6, 7, 8, 9)
    assert ten.page_count == 7
    assert ten.modified
    assert ten.undo_label == "Delete 3 pages"


def test_delete_all_pages_refused(ten):
    with pytest.raises(PageError, match="at least one page"):
        pages.delete_pages(ten, range(TEN_PAGES_COUNT))
    assert not ten.can_undo


@pytest.mark.parametrize("bad", [[], [10], [-1]])
def test_delete_invalid_indices(ten, bad):
    with pytest.raises(PageError):
        pages.delete_pages(ten, bad)


# ------------------------------------------------------------------ rotate

def test_rotate_accumulates_and_updates_sizes(ten):
    pages.rotate_pages(ten, [1], 90)
    assert ten.doc[1].rotation == 90
    assert ten.page_size(1) == (842.0, 595.0)
    pages.rotate_pages(ten, [1], -90)
    assert ten.doc[1].rotation == 0
    pages.rotate_pages(ten, [1, 2], 180)
    assert [ten.doc[i].rotation for i in (1, 2)] == [180, 180]
    assert ten.undo_label == "Rotate 2 pages 180°"


def test_rotate_rejects_non_right_angles(ten):
    with pytest.raises(PageError):
        pages.rotate_pages(ten, [0], 45)


def test_rotate_by_360_is_no_op(ten):
    pages.rotate_pages(ten, [0], 360)
    assert not ten.can_undo


# -------------------------------------------------------------------- move

@pytest.mark.parametrize("rows, target, expected, new_positions", [
    ([4], 0, [5, 1, 2, 3, 4, 6, 7, 8, 9, 10], [0]),
    ([0], 10, [2, 3, 4, 5, 6, 7, 8, 9, 10, 1], [9]),
    ([0, 1], 5, [3, 4, 5, 1, 2, 6, 7, 8, 9, 10], [3, 4]),
    ([1, 7], 4, [1, 3, 4, 2, 8, 5, 6, 7, 9, 10], [3, 4]),
    ([8, 2], 0, [3, 9, 1, 2, 4, 5, 6, 7, 8, 10], [0, 1]),
])
def test_move_pages(ten, rows, target, expected, new_positions):
    assert pages.move_pages(ten, rows, target) == new_positions
    assert labels(ten) == numbered(*expected)


def test_move_to_same_place_is_no_op(ten):
    assert pages.move_pages(ten, [3], 3) == [3]
    assert pages.move_pages(ten, [3], 4) == [3]
    assert not ten.can_undo


def test_move_target_out_of_range(ten):
    with pytest.raises(PageError):
        pages.move_pages(ten, [0], 11)


# ------------------------------------------------------------------ insert

@pytest.mark.parametrize("at", [0, 5, TEN_PAGES_COUNT])
def test_insert_from_file(ten, pdfs, at):
    inserted = pages.insert_from_file(ten, pdfs["plain_text"], at)
    assert inserted == [at, at + 1]
    assert ten.page_count == TEN_PAGES_COUNT + 2
    result = labels(ten)
    assert result[at:at + 2] == ["Page 1", "Page 2"]  # plain_text's own page labels
    assert result[:at] == numbered(*ALL[:at])
    assert result[at + 2:] == numbered(*ALL[at:])
    assert ten.undo_label == "Insert 2 pages from plain_text.pdf"


def test_insert_encrypted_source(ten, pdfs):
    with pytest.raises(PasswordRequired):
        pages.insert_from_file(ten, pdfs["encrypted"], 0)
    assert not ten.can_undo
    assert pages.insert_from_file(ten, pdfs["encrypted"], 0, ENCRYPTED_USER_PW) == [0]


def test_insert_position_out_of_range(ten, pdfs):
    with pytest.raises(PageError):
        pages.insert_from_file(ten, pdfs["plain_text"], 99)


# ----------------------------------------------------------------- extract

def test_extract_pages(ten, tmp_path):
    out = tmp_path / "extract.pdf"
    pages.extract_pages(ten, [7, 1, 2], out)
    assert labels_of(out) == numbered(2, 3, 8)
    assert qpdf_ok(out)
    assert not ten.modified


def test_extract_to_bad_location(ten, tmp_path):
    with pytest.raises(SaveError):
        pages.extract_pages(ten, [0], tmp_path / "missing-dir" / "x.pdf")


# ------------------------------------------------------------- undo / redo

def test_undo_redo_sequence(ten):
    pages.delete_pages(ten, [0])
    pages.move_pages(ten, [0], 9)
    pages.rotate_pages(ten, [0], 90)
    after = labels(ten)
    ten.undo()
    assert ten.doc[0].rotation == 0
    ten.undo()
    assert labels(ten) == numbered(*ALL[1:])
    ten.undo()
    assert labels(ten) == numbered(*ALL)
    assert not ten.can_undo and not ten.modified
    assert ten.redo_label == "Delete 1 page"
    ten.redo(); ten.redo(); ten.redo()
    assert labels(ten) == after
    assert ten.doc[0].rotation == 90
    assert ten.page_size(0) == (842.0, 595.0)


def test_new_edit_clears_redo(ten):
    pages.delete_pages(ten, [0])
    ten.undo()
    assert ten.can_redo
    pages.rotate_pages(ten, [0], 90)
    assert not ten.can_redo


def test_failed_edit_restores_document(ten):
    with pytest.raises(ZeroDivisionError):
        with ten.edit("Broken") as doc:
            doc.delete_page(0)
            1 / 0
    assert labels(ten) == numbered(*ALL)
    assert not ten.can_undo
    assert not ten.modified


def test_undo_budget_keeps_at_least_one_step(ten):
    ten.set_undo_limits(100, 1)
    for _ in range(3):
        pages.rotate_pages(ten, [0], 90)
    assert ten.can_undo
    ten.undo()
    assert not ten.can_undo


def test_undo_step_limit(ten):
    ten.set_undo_limits(2, session_module.UNDO_BUDGET_BYTES)
    for _ in range(4):
        pages.rotate_pages(ten, [0], 90)
    ten.undo(); ten.undo()
    assert not ten.can_undo


# ------------------------------------------------------------------- save

def test_modified_tracks_saved_state(ten):
    pages.delete_pages(ten, [0])
    ten.save()
    assert not ten.modified
    ten.undo()
    assert ten.modified
    ten.redo()
    assert not ten.modified


def test_save_in_place(ten):
    path = ten.path
    pages.delete_pages(ten, [0, 1])
    ten.save()
    assert labels_of(path) == numbered(*ALL[2:])
    assert qpdf_ok(path)
    # Still editable and undoable after saving.
    ten.undo()
    assert ten.page_count == TEN_PAGES_COUNT


def test_save_as_switches_path(ten, tmp_path):
    original = ten.path
    pages.delete_pages(ten, [0])
    target = tmp_path / "copy.pdf"
    ten.save(target)
    assert ten.path == target.resolve()
    assert labels_of(target) == numbered(*ALL[1:])
    assert labels_of(original) == numbered(*ALL)  # original untouched


def test_save_removes_deleted_content(pdfs, tmp_path):
    session = DocumentSession.open(copy_fixture(pdfs["many_pages"], tmp_path))
    before = session.path.stat().st_size
    pages.delete_pages(session, range(1, session.page_count))
    session.save()
    assert session.path.stat().st_size < before / 10
    session.close()


def test_save_keeps_encryption(pdfs, tmp_path):
    session = DocumentSession.open(copy_fixture(pdfs["encrypted"], tmp_path), ENCRYPTED_USER_PW)
    pages.rotate_pages(session, [0], 90)
    session.save()
    with pymupdf.open(session.path) as doc:
        assert doc.needs_pass
        assert doc.authenticate(ENCRYPTED_OWNER_PW)
        assert doc[0].rotation == 90
    assert qpdf_ok(session.path, ENCRYPTED_USER_PW)
    # Undo/redo work on an encrypted document too.
    session.undo()
    assert session.doc[0].rotation == 0
    session.close()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no file modes")
def test_save_preserves_file_mode(ten):
    os.chmod(ten.path, 0o640)
    pages.rotate_pages(ten, [0], 90)
    ten.save()
    assert stat.S_IMODE(ten.path.stat().st_mode) == 0o640


def test_failed_save_keeps_original(ten, tmp_path):
    with pytest.raises(SaveError):
        ten.save(tmp_path / "no-such-dir" / "out.pdf")
    pages.delete_pages(ten, [0])
    # Nothing can be written: a read-only file (Windows) or directory.
    locked = ten.path if sys.platform == "win32" else ten.path.parent
    os.chmod(locked, 0o500)
    try:
        with pytest.raises(SaveError):
            ten.save()
    finally:
        os.chmod(locked, 0o700)
    assert [p.name for p in ten.path.parent.glob(".*.pdf")] == []   # no temporary file left
    assert labels_of(ten.path) == numbered(*ALL)
    assert ten.modified


def test_lowering_undo_limits_drops_oldest_steps_at_once(ten):
    for _ in range(4):
        pages.rotate_pages(ten, [0], 90)
    ten.set_undo_limits(1, session_module.UNDO_BUDGET_BYTES)
    ten.undo()
    assert not ten.can_undo
