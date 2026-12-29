"""Application entry point."""

from __future__ import annotations

import sys
from importlib import resources

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from pdfeditor import __version__
from pdfeditor.ui.errors import ErrorReporter
from pdfeditor.ui.main_window import MainWindow


def app_icon() -> QIcon:
    """The installed theme icon if there is one, else the bundled SVG."""
    bundled = resources.files("pdfeditor") / "resources" / "pdfeditor.svg"
    return QIcon.fromTheme("pdfeditor", QIcon(str(bundled)))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    if "--version" in argv[1:]:
        print(f"PDF Editor {__version__}")
        return 0
    if "--self-test" in argv[1:]:
        from pdfeditor.core import selftest
        return selftest.run()
    app = QApplication(argv)
    app.setOrganizationName("pdfeditor")
    app.setApplicationName("PDF Editor")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName("pdfeditor")   # matches pdfeditor.desktop (icon, grouping)
    app.setWindowIcon(app_icon())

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
