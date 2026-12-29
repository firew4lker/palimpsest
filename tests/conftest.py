import os
import time

# Run Qt without a display (CI, headless tests). Must be set before Qt is imported.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from fixtures.make_fixtures import build_all


@pytest.fixture(scope="session")
def pdfs(tmp_path_factory) -> dict:
    """All generated test PDFs, keyed by fixture name."""
    return build_all(tmp_path_factory.mktemp("pdfs"))


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path, qapp):
    """An isolated QSettings file, so tests never touch the user's settings."""
    from PySide6.QtCore import QSettings

    return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def window(qapp, settings):
    from palimpsest.ui.main_window import MainWindow

    win = MainWindow(settings)
    win.resize(1000, 800)
    win.show()
    qapp.processEvents()
    yield win
    # Never block on a real "Save changes?" dialog when tearing down.
    win._ask_save_changes = lambda name: "discard"
    win.close()
    qapp.processEvents()


def process_until(qapp, condition, timeout: float = 5.0) -> bool:
    """Run the event loop until ``condition()`` is true or ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return condition()


def settle(qapp, seconds: float = 0.2) -> None:
    """Let pending timers (lazy rendering) run."""
    process_until(qapp, lambda: False, seconds)
