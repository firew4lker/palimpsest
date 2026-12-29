"""The application window can be created (headless)."""

from PySide6.QtWidgets import QApplication

from pdfeditor.ui.main_window import MainWindow


def test_main_window_opens():
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    assert window.isVisible()
    assert window.windowTitle() == "PDF Editor"
    window.close()


def test_core_does_not_import_qt():
    import subprocess
    import sys

    code = ("import sys, pdfeditor.core; "
            "sys.exit(any(m.startswith('PySide6') for m in sys.modules))")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
