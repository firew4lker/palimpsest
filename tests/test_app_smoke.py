"""The application window can be created (headless)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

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


@pytest.mark.skipif(sys.platform == "win32", reason="LD_LIBRARY_PATH is for Linux")
def test_frozen_build_gives_children_the_original_library_path():
    from palimpsest.app import restore_system_library_path
    bundle = "/opt/palimpsest/_internal"
    # PyInstaller saved the user's own value: it comes back as it was.
    env = {"LD_LIBRARY_PATH": f"{bundle}:/home/me/lib", "LD_LIBRARY_PATH_ORIG": "/home/me/lib"}
    restore_system_library_path(env, bundle)
    assert env == {"LD_LIBRARY_PATH": "/home/me/lib"}
    # There was none: the bundle's entry goes, and the variable with it.
    env = {"LD_LIBRARY_PATH": bundle + "/", "PATH": "/usr/bin"}
    restore_system_library_path(env, bundle)
    assert env == {"PATH": "/usr/bin"}
    # Other entries without a saved original are kept.
    env = {"LD_LIBRARY_PATH": f"{bundle}:/usr/local/lib"}
    restore_system_library_path(env, bundle)
    assert env == {"LD_LIBRARY_PATH": "/usr/local/lib"}


def test_self_test_reports_a_bundle_on_the_library_path(monkeypatch, tmp_path):
    from palimpsest.core import selftest
    bundle = tmp_path / "bundle"
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", str(bundle))
    lines = []
    assert selftest.run(tmp_path, out=lines.append) == 1
    assert any(line.startswith("FAIL  installed fonts") for line in lines)


def test_self_test_fails_when_only_the_standard_fonts_are_known(monkeypatch, tmp_path):
    """Without fontconfig only the standard PDF families are listed."""
    from palimpsest.core import fonts, selftest
    monkeypatch.setattr(fonts, "installed_families",
                        lambda: tuple(sorted(fonts.STANDARD_FAMILIES)))
    lines = []
    assert selftest.run(tmp_path, out=lines.append) == 1
    assert any(line.startswith("FAIL  installed fonts") for line in lines)


def test_the_app_and_the_tests_load_qt_before_pymupdf():
    """On Windows, PyMuPDF loaded before Qt makes the Qt import crash (see app.py)."""
    code = ("import sys, palimpsest.app; names = list(sys.modules); "
            "print(names.index('PySide6.QtCore') < names.index('pymupdf'))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert out.stdout.strip() == "True", out.stderr
    names = list(sys.modules)          # this test process, set up by conftest.py
    assert names.index("PySide6.QtCore") < names.index("pymupdf")
