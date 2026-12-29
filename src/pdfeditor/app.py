"""Application entry point."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from pdfeditor import __version__
from pdfeditor.ui.main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    app = QApplication(argv)
    app.setOrganizationName("pdfeditor")
    app.setApplicationName("PDF Editor")
    app.setApplicationVersion(__version__)

    window = MainWindow()
    window.show()
    # Qt removes the arguments it understands; the first remaining one is a file.
    files = app.arguments()[1:]
    if files:
        window.open_file(files[0])
    return app.exec()
