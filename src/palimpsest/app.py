"""Application entry point."""

from __future__ import annotations

import os
import sys
from importlib import resources
from typing import MutableMapping

# Qt must be imported before PyMuPDF (palimpsest.ui and palimpsest.core load it): on
# Windows, importing PyMuPDF or onnxruntime first makes the Qt import crash with an
# access violation, most likely because they load an older C++ runtime (msvcp140.dll)
# that Qt then uses. Qt first is fine (checked on Windows 10 with scripts/test-windows.ps1).
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from palimpsest import __version__
from palimpsest.ui.errors import ErrorReporter
from palimpsest.ui.main_window import MainWindow


def app_icon() -> QIcon:
    """The installed theme icon if there is one, else the bundled SVG."""
    bundled = resources.files("palimpsest") / "resources" / "palimpsest.svg"
    return QIcon.fromTheme("palimpsest", QIcon(str(bundled)))


OLD_SETTINGS = ("pdfeditor", "PDF Editor")   # organization, application before the rename


def migrate_settings(new: QSettings, old: QSettings) -> int:
    """Copy the settings saved under the app's old name, once: only while ``new`` is
    still empty. Returns how many values were copied."""
    if new.allKeys() or not old.allKeys():
        return 0
    keys = old.allKeys()
    for key in keys:
        new.setValue(key, old.value(key))
    new.sync()
    return len(keys)


def restore_system_library_path(environ: MutableMapping[str, str], bundle: str) -> None:
    """Undo the frozen build's LD_LIBRARY_PATH for the programs Palimpsest starts.

    PyInstaller's bootloader puts the bundle's own libraries first on LD_LIBRARY_PATH
    (saving the original as LD_LIBRARY_PATH_ORIG). The dynamic loader reads it only
    once, at start-up, so this process keeps its bundled libraries; but child
    processes inherit the variable, so system programs such as fc-match, fc-list or
    xdg-open would load the bundle's older libraries and fail (fontconfig: "undefined
    symbol"). Restore the original for them.
    """
    original = environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is not None:
        environ["LD_LIBRARY_PATH"] = original
        return
    bundle = os.path.normpath(bundle)
    kept = [part for part in environ.get("LD_LIBRARY_PATH", "").split(os.pathsep)
            if part and os.path.normpath(part) != bundle]
    if kept:
        environ["LD_LIBRARY_PATH"] = os.pathsep.join(kept)
    else:
        environ.pop("LD_LIBRARY_PATH", None)


def set_up_windows() -> None:
    """Windows only: our own taskbar button and icon (not Python's), and the font index
    built in the background, ready for the first text edit."""
    import ctypes

    from palimpsest.core import windows_fonts
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("palimpsest.Palimpsest")
    windows_fonts.index_in_background()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    if getattr(sys, "frozen", False):
        restore_system_library_path(os.environ, getattr(sys, "_MEIPASS", ""))
    if "--version" in argv[1:]:
        print(f"Palimpsest {__version__}")
        return 0
    if "--self-test" in argv[1:]:
        from palimpsest.core import selftest
        if sys.stdout is not None:      # a failure may quote text the console can't show
            sys.stdout.reconfigure(errors="backslashreplace")
        return selftest.run()
    if sys.platform == "win32":
        set_up_windows()
    app = QApplication(argv)
    app.setOrganizationName("palimpsest")
    app.setApplicationName("Palimpsest")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName("palimpsest")   # matches palimpsest.desktop (icon, grouping)
    app.setWindowIcon(app_icon())
    migrate_settings(QSettings(), QSettings(*OLD_SETTINGS))

    reporter = ErrorReporter()
    crash = reporter.previous_crash()       # before install() reopens crash.log
    reporter.install()

    window = MainWindow()
    window.show()
    if crash:
        QTimer.singleShot(0, lambda: reporter.report_previous_crash(crash))
    # Qt removes the arguments it understands; the first remaining one is a file.
    files = app.arguments()[1:]
    if files:
        window.open_file(files[0])
    try:
        return app.exec()
    finally:
        reporter.uninstall()
