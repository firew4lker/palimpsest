"""The application window can be created (headless)."""

import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def test_main_window_opens(window):
    assert window.isVisible()
    assert window.windowTitle() == "Palimpsest"


def test_core_does_not_import_qt():
    code = ("import sys, palimpsest.core.session; "
            "sys.exit(any(m.startswith('PySide6') for m in sys.modules))")
    # The child doesn't get pytest's pythonpath setting: give it the source tree
    # (needed where the package isn't installed, as in a distribution's check()).
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        p for p in (str(SRC), os.environ.get("PYTHONPATH", "")) if p))
    assert subprocess.run([sys.executable, "-c", code], env=env).returncode == 0
