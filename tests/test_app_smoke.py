"""The application window can be created (headless)."""

import subprocess
import sys


def test_main_window_opens(window):
    assert window.isVisible()
    assert window.windowTitle() == "Palimpsest"


def test_core_does_not_import_qt():
    code = ("import sys, palimpsest.core.session; "
            "sys.exit(any(m.startswith('PySide6') for m in sys.modules))")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
