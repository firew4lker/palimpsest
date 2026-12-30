"""Phase 6: preferences, keyboard shortcuts, error reporting, self-test, packaging files."""

import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence

from conftest import process_until
from helpers import copy_fixture
from palimpsest.core import pages
from palimpsest.core.session import DocumentSession, backup_path
from palimpsest.ui.errors import ErrorReporter, environment_report
from palimpsest.ui.main_window import MainWindow
from palimpsest.ui.page_view import FitMode
from palimpsest.ui.preferences import Preferences, PreferencesDialog
from palimpsest.ui.shortcuts import ShortcutsDialog

ROOT = Path(__file__).parent.parent
MB = 1024 * 1024


def accept_with(window, change):
    """Make the window's next dialog run ``change(dialog)`` and be accepted."""
    def run(dialog):
        change(dialog)
        return True
    window._run_dialog = run


# ------------------------------------------------------------------ preferences

def test_preferences_round_trip_through_settings(settings):
    prefs = Preferences(view_zoom="page", view_thumbnails=False, view_background="#112233",
                        edit_fit="shrink", edit_showInfo=False, memory_undoSteps=7,
                        memory_undoMB=64, memory_cacheMB=48, save_backup=False,
                        save_compact=False)
    prefs.save(settings)
    reread = QSettings(settings.fileName(), QSettings.Format.IniFormat)
    assert Preferences.load(reread) == prefs


def test_broken_preference_values_fall_back_to_defaults(settings):
    for key, value in {"view/zoom": "huge", "view/background": "not a colour",
                       "edit/fit": "squash", "memory/undoSteps": "lots",
                       "memory/cacheMB": 999999}.items():
        settings.setValue(key, value)
    prefs = Preferences.load(settings)
    defaults = Preferences()
    assert prefs.view_zoom == defaults.view_zoom
    assert prefs.view_background == defaults.view_background
    assert prefs.edit_fit == defaults.edit_fit
    assert prefs.memory_undoSteps == defaults.memory_undoSteps
    assert prefs.memory_cacheMB == Preferences.LIMITS["memory_cacheMB"][1]


def test_preferences_dialog_shows_and_returns_values(qapp):
    prefs = Preferences(view_zoom="actual", save_backup=False, memory_undoSteps=12)
    dialog = PreferencesDialog(prefs)
    assert dialog.preferences == prefs
    dialog.undo_steps.setValue(30)
    dialog.compact.setChecked(False)
    assert dialog.preferences.memory_undoSteps == 30
    assert dialog.preferences.save_compact is False
    dialog.buttons.button(dialog.buttons.StandardButton.RestoreDefaults).click()
    assert dialog.preferences == Preferences()


def test_preferences_apply_to_the_window(window, pdfs, tmp_path, qapp, settings):
    assert window.open_file(copy_fixture(pdfs["ten_pages"], tmp_path))

    def change(dialog):
        dialog.background.set_color("#204060")
        dialog.cache_mb.setValue(16)
        dialog.undo_steps.setValue(2)
        dialog.fit.setCurrentIndex(dialog.fit.findData("condense"))
        dialog.show_info.setChecked(False)
    accept_with(window, change)
    for _ in range(4):
        pages.rotate_pages(window.session, [0], 90)
    assert window.preferences_dialog()

    assert window.page_view.backgroundBrush().color() == QColor("#204060")
    assert window.page_view.cache_budget == 16 * MB
    assert window.page_view.show_edit_info is False
    assert window.fit_mode.value == "condense"
    window.session.undo()
    window.session.undo()
    assert not window.session.can_undo          # only two steps kept
    assert Preferences.load(settings).memory_undoSteps == 2   # saved


def test_cancelled_preferences_change_nothing(window, settings):
    window._run_dialog = lambda dialog: (dialog.undo_steps.setValue(3), False)[1]
    assert not window.preferences_dialog()
    assert window.prefs.memory_undoSteps == Preferences().memory_undoSteps
    assert settings.value("memory/undoSteps") is None


def test_zoom_and_thumbnails_preferences_on_open(qapp, settings, pdfs, tmp_path):
    Preferences(view_zoom="page", view_thumbnails=False).save(settings)
    win = MainWindow(settings)
    win.resize(900, 700)
    win.show()
    try:
        assert not win.thumbnails.isVisible()
        assert not win.thumbnails_action.isChecked()
        win.page_view.set_fit_mode(FitMode.WIDTH)      # whatever was used before
        assert win.open_file(copy_fixture(pdfs["ten_pages"], tmp_path))
        assert win.page_view._fit_mode is FitMode.PAGE
    finally:
        win._ask_save_changes = lambda name: "discard"
        win.close()


def test_fit_menu_and_preferences_share_the_setting(window, settings):
    window.fit_actions[next(f for f in window.fit_actions if f.value == "shrink")].trigger()
    assert window.prefs.edit_fit == "shrink"
    assert Preferences.load(settings).edit_fit == "shrink"


def test_save_keeps_backup_when_asked(pdfs, tmp_path):
    path = copy_fixture(pdfs["ten_pages"], tmp_path)
    original = path.read_bytes()
    s = DocumentSession.open(path)
    pages.delete_pages(s, [0])
    s.save(backup=True)
    assert backup_path(path).read_bytes() == original
    assert pymupdf.open(path).page_count == 9
    s.close()


def test_save_without_backup_or_compaction(pdfs, tmp_path):
    path = copy_fixture(pdfs["ten_pages"], tmp_path)
    s = DocumentSession.open(path)
    pages.delete_pages(s, [0])
    s.save(compact=False)
    assert not backup_path(path).exists()
    with pymupdf.open(path) as doc:
        assert doc.page_count == 9
    s.close()


def test_window_saves_with_backup_preference(window, pdfs, tmp_path):
    path = copy_fixture(pdfs["ten_pages"], tmp_path)
    original = path.read_bytes()
    assert Preferences().save_backup            # on by default
    window.apply_preferences(Preferences())
    assert window.open_file(path)
    pages.delete_pages(window.session, [0])
    assert window.save()
    assert backup_path(path).read_bytes() == original


def test_window_saves_without_backup_when_turned_off(window, pdfs, tmp_path):
    path = copy_fixture(pdfs["ten_pages"], tmp_path)
    window.apply_preferences(Preferences(save_backup=False))
    assert window.open_file(path)
    pages.delete_pages(window.session, [0])
    assert window.save()
    assert not backup_path(path).exists()


def test_a_stored_choice_outlives_the_new_default(settings):
    """Someone who turned the backup off keeps it off."""
    settings.setValue("save/backup", False)
    assert Preferences.load(settings).save_backup is False


# -------------------------------------------------------------------- shortcuts

def test_every_menu_command_is_listed_with_its_menu(window):
    commands = window.shortcuts.commands
    assert commands["save"].label == "File ▸ Save"
    assert commands["edit_text"].label == "Edit ▸ Edit Text"
    assert commands["remove_watermarks"].label == "Tools ▸ Remove Watermarks"
    assert commands["edit_text"].scope is window.page_view
    assert commands["delete_pages"].scope is window.thumbnails
    assert commands["save"].scope is None
    assert not window.shortcuts.conflicts(window.shortcuts.current())


def test_changed_shortcut_is_saved_and_restored(window, settings, qapp):
    def change(dialog):
        dialog.set_keys("edit_text", ["Ctrl+E"])
    accept_with(window, change)
    assert window.shortcuts_dialog()
    assert window.edit_text_action.shortcut() == QKeySequence("Ctrl+E")
    settings.sync()

    again = MainWindow(QSettings(settings.fileName(), QSettings.Format.IniFormat))
    try:
        assert again.edit_text_action.shortcut() == QKeySequence("Ctrl+E")
        assert again.save_action.shortcut() == QKeySequence(QKeySequence.StandardKey.Save)
    finally:
        again.close()


def test_removing_and_restoring_shortcuts(window, settings):
    accept_with(window, lambda d: d.set_keys("save", []))
    window.shortcuts_dialog()
    assert window.save_action.shortcut().isEmpty()
    accept_with(window, lambda d: d.restore_defaults())
    window.shortcuts_dialog()
    assert window.save_action.shortcut() == QKeySequence(QKeySequence.StandardKey.Save)
    settings.beginGroup("shortcuts")
    assert settings.childKeys() == []       # only differences from defaults are stored
    settings.endGroup()


def test_conflicting_shortcuts_block_ok(window, qapp):
    dialog = ShortcutsDialog(window.shortcuts, window)
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    assert ok.isEnabled()
    dialog.set_keys("open", ["Ctrl+S"])              # Save's shortcut
    assert not ok.isEnabled()
    assert "same shortcut" in dialog.message.text()
    dialog.set_keys("open", ["Ctrl+O"])
    assert ok.isEnabled()


def test_same_key_in_different_panels_is_not_a_conflict(window):
    mapping = window.shortcuts.current()
    assert mapping["delete_selection"] == mapping["delete_pages"]   # Delete, both
    assert not window.shortcuts.conflicts(mapping)
    mapping["save"] = list(mapping["delete_pages"])                # window-wide Delete
    clashes = window.shortcuts.conflicts(mapping)
    assert {"save", "delete_pages", "delete_selection"} <= set(clashes)


def test_dialog_filter_finds_commands_and_keys(window):
    dialog = ShortcutsDialog(window.shortcuts, window)
    dialog.filter.setText("watermark")
    visible = [dialog.table.item(r, 0).text() for r in range(dialog.table.rowCount())
               if not dialog.table.isRowHidden(r)]
    assert visible == ["Tools ▸ Remove Watermarks"]
    dialog.filter.setText("F2")
    visible = [dialog.table.item(r, 0).text() for r in range(dialog.table.rowCount())
               if not dialog.table.isRowHidden(r)]
    assert visible == ["Edit ▸ Edit Text", "Edit ▸ Edit Paragraph"]


def test_unknown_or_broken_saved_shortcuts_are_ignored(settings, qapp):
    settings.setValue("shortcuts/no_such_command", "Ctrl+K")
    settings.setValue("shortcuts/save", "")
    win = MainWindow(settings)
    try:
        assert win.save_action.shortcut().isEmpty()      # explicitly removed
        assert "no_such_command" not in win.shortcuts.commands
    finally:
        win.close()


# --------------------------------------------------------------- error reporting

@pytest.fixture
def reporter(tmp_path, qapp):
    r = ErrorReporter(tmp_path / "logs")
    r.install()
    r.run_dialog = lambda dialog: 0
    yield r
    r.uninstall()


def test_uncaught_error_in_a_slot_is_logged_and_shown(reporter, qapp):
    def boom():
        raise RuntimeError("simulated failure")
    QTimer.singleShot(0, boom)
    assert process_until(qapp, lambda: reporter.shown)
    report = reporter.shown[0]
    assert "RuntimeError: simulated failure" in report
    assert "Palimpsest" in report and "PyMuPDF" in report
    log = (reporter.folder / "palimpsest.log").read_text()
    assert "simulated failure" in log


def test_error_in_a_thread_is_shown_on_the_main_thread(reporter, qapp):
    thread = threading.Thread(target=lambda: 1 / 0)
    thread.start()
    thread.join()
    assert process_until(qapp, lambda: reporter.shown)
    assert "ZeroDivisionError" in reporter.shown[0]


def test_error_dialog_restores_the_busy_cursor(reporter, qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    reporter.handle(ValueError, ValueError("x"), None)
    assert QApplication.overrideCursor() is None


def test_error_dialog_copies_the_report(qapp):
    from PySide6.QtGui import QGuiApplication
    from palimpsest.ui.errors import ErrorDialog
    dialog = ErrorDialog("Unexpected Error", "msg", "the report")
    dialog.copy_report()
    assert QGuiApplication.clipboard().text() == "the report"


def test_previous_crash_is_reported_once(tmp_path, qapp):
    folder = tmp_path / "logs"
    # A child process that crashes hard after installing the reporter.
    code = ("import faulthandler, sys\n"
            "from pathlib import Path\n"
            "from palimpsest.ui.errors import ErrorReporter\n"
            f"r = ErrorReporter(Path({str(folder)!r})); r.install()\n"
            "faulthandler._sigsegv()\n")
    env_path = str(ROOT / "src")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True,
                            env={"PYTHONPATH": env_path, "QT_QPA_PLATFORM": "offscreen",
                                 "PATH": "/usr/bin:/bin"})
    assert result.returncode != 0
    r = ErrorReporter(folder)
    r.run_dialog = lambda dialog: 0
    crash = r.previous_crash()
    assert "Segmentation fault" in crash
    assert r.report_previous_crash(crash)
    assert "Segmentation fault" in r.shown[0]
    assert r.previous_crash() == ""                  # moved aside: shown only once


def test_environment_report_has_versions_only():
    report = environment_report()
    for name in ("Palimpsest", "Python", "Qt", "PyMuPDF", "pikepdf", "fontTools"):
        assert name in report
    assert str(Path.home()) not in report


def test_about_dialog_shows_versions(window):
    shown = []
    window._run_dialog = lambda box: shown.append(box.detailedText()) or True
    window.about_dialog()
    assert "PyMuPDF" in shown[0]


# ---------------------------------------------------------- self-test, packaging

def test_self_test_passes(tmp_path):
    from palimpsest.core import selftest
    lines = []
    assert selftest.run(tmp_path, lines.append) == 0
    assert lines[-1] == "self-test passed"
    assert not any(line.startswith("FAIL") for line in lines)


def test_command_line_version_and_self_test():
    env = {"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin",
           "QT_QPA_PLATFORM": "offscreen", "HOME": "/nonexistent"}
    out = subprocess.run([sys.executable, "-m", "palimpsest", "--version"],
                         capture_output=True, text=True, env=env)
    assert out.stdout.strip().startswith("Palimpsest ")
    out = subprocess.run([sys.executable, "-m", "palimpsest", "--self-test"],
                         capture_output=True, text=True, env=env, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr


def test_packaging_files_exist_and_are_valid():
    for name in ("palimpsest.desktop", "palimpsest.metainfo.xml", "palimpsest.spec",
                 "launcher.py", "build_appimage.sh"):
        assert (ROOT / "packaging" / name).is_file(), name
    icon = ROOT / "src" / "palimpsest" / "resources" / "palimpsest.svg"
    from PySide6.QtGui import QIcon
    assert not QIcon(str(icon)).pixmap(64, 64).isNull()
    if shutil.which("desktop-file-validate"):
        result = subprocess.run(["desktop-file-validate",
                                 str(ROOT / "packaging" / "palimpsest.desktop")],
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr


def test_settings_from_the_old_app_name_are_carried_over(tmp_path, qapp):
    from PySide6.QtCore import QSettings
    from palimpsest.app import migrate_settings
    old = QSettings(str(tmp_path / "old.ini"), QSettings.Format.IniFormat)
    old.setValue("edit/fit", "shrink")
    old.setValue("shortcuts/save", "Ctrl+Shift+S")
    new = QSettings(str(tmp_path / "new.ini"), QSettings.Format.IniFormat)
    assert migrate_settings(new, old) == 2
    assert new.value("edit/fit") == "shrink"
    assert new.value("shortcuts/save") == "Ctrl+Shift+S"
    old.setValue("edit/fit", "condense")
    assert migrate_settings(new, old) == 0          # only once
    assert new.value("edit/fit") == "shrink"


def test_saving_a_signed_document_asks_first(window, tmp_path):
    from test_objects import _annotated_and_signed
    path = _annotated_and_signed(tmp_path / "signed.pdf")
    asked = []
    window._ask_save_signed = lambda name, overwriting: asked.append(overwriting) or False
    assert window.open_file(path)
    assert "digitally signed" in window.notice.text
    from palimpsest.core import pages
    pages.rotate_pages(window.session, [0], 90)
    assert not window.save()                       # cancelled: nothing written
    assert asked == [True]
    window._ask_save_signed = lambda name, overwriting: asked.append(overwriting) or True
    assert window.save() and window.save()         # asked once per opened document
    assert asked == [True, True]


def test_signed_document_shows_a_notice(window, tmp_path, pdfs):
    from test_objects import _annotated_and_signed
    assert window.open_file(_annotated_and_signed(tmp_path / "signed.pdf"))
    assert window.notice.isVisible()
    assert "digitally signed" in window.notice.text
    asked = []
    window._ask_save_path = lambda title, suggestion: asked.append(title) or ""
    window.notice.action.click()                      # "Save a Copy…" is Save As
    assert asked == ["Save As"]
    window.notice.close_button.click()
    assert not window.notice.isVisible()
    from helpers import copy_fixture
    assert window.open_file(copy_fixture(pdfs["images"], tmp_path))
    assert not window.notice.isVisible()


def test_clicking_a_signature_stamp_explains_it(window, tmp_path, qapp):
    from PySide6.QtCore import QPointF
    from PySide6.QtTest import QTest
    from test_objects import _annotated_and_signed
    assert window.open_file(_annotated_and_signed(tmp_path / "signed.pdf"))
    window.page_view.set_zoom(1.0)
    pv = window.page_view
    pos = pv.mapFromScene(pv._items[0].mapToScene(QPointF(90, 70)))   # on the stamp
    QTest.mouseClick(pv.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert pv.selection == []
    assert "stamp of a digital signature" in window.statusBar().currentMessage()
