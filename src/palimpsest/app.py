"""Application entry point."""

from __future__ import annotations

import sys
from importlib import resources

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


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    if "--version" in argv[1:]:
        print(f"Palimpsest {__version__}")
        return 0
    if "--self-test" in argv[1:]:
        from palimpsest.core import selftest
        return selftest.run()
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
