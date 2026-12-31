"""Error reporting: a log file, a dialog for unexpected errors, and crash detection.

* Everything logged goes to ``palimpsest.log`` in the state folder
  (``~/.local/state/palimpsest/Palimpsest``; on Windows,
  ``%LOCALAPPDATA%\\palimpsest\\Palimpsest\\State``), rotated at 1 MB.
* An uncaught Python exception (in a slot, a timer, a thread) is logged and shown in a
  dialog with a copyable report, instead of being lost on the terminal.
* A hard crash (segfault in a C library) is written to ``crash.log`` by
  :mod:`faulthandler`; the next start shows it.
"""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import platform
import sys
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QStyle, QVBoxLayout,
)

from palimpsest import __version__

log = logging.getLogger("palimpsest")
LOG_NAME = "palimpsest.log"
CRASH_NAME = "crash.log"


def log_dir() -> Path:
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.StateLocation)
    if not location:
        location = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation)
    return Path(location)


def environment_report() -> str:
    """Versions of everything that matters for a bug report (no personal data)."""
    import pymupdf
    import PySide6
    from PySide6 import QtCore

    lines = [f"Palimpsest {__version__}",
             f"Python {platform.python_version()} ({platform.python_implementation()})",
             f"Qt {QtCore.qVersion()}, PySide6 {PySide6.__version__}",
             f"PyMuPDF {pymupdf.VersionBind}, MuPDF {pymupdf.VersionFitz}"]
    for module in ("pikepdf", "fontTools"):
        try:
            lines.append(f"{module} {__import__(module).__version__}")
        except Exception:  # noqa: BLE001 - optional in a report
            lines.append(f"{module} not available")
    lines.append(f"{platform.system()} {platform.release()} ({platform.machine()})")
    app = QGuiApplication.instance()
    if app is not None:
        lines.append(f"Qt platform: {QGuiApplication.platformName()}")
    return "\n".join(lines)


def format_report(exc_type, exc, tb) -> str:
    trace = "".join(traceback.format_exception(exc_type, exc, tb))
    return f"{environment_report()}\n\n{trace}"


class ErrorDialog(QDialog):
    """Shows what went wrong, with the report to copy into a bug report."""

    def __init__(self, title: str, message: str, report: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.report = report
        icon = QLabel()
        icon.setPixmap(self.style().standardIcon(
            QStyle.StandardPixmap.SP_MessageBoxCritical).pixmap(40, 40))
        icon.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.message = QLabel(message)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        top = QHBoxLayout()
        top.addWidget(icon)
        top.addWidget(self.message, 1)

        self.details = QPlainTextEdit(report)
        self.details.setReadOnly(True)
        self.details.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.details.setVisible(False)
        self.details.setMinimumHeight(220)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(self.accept)
        self.details_button = QPushButton("Show Details")
        self.details_button.clicked.connect(self._toggle_details)
        copy = QPushButton("Copy Report")
        copy.clicked.connect(self.copy_report)
        folder = QPushButton("Open Log Folder")
        folder.clicked.connect(open_log_folder)
        for button in (self.details_button, copy, folder):
            self.buttons.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.details, 1)
        layout.addWidget(self.buttons)
        self.resize(560, 200)

    def copy_report(self) -> None:
        QGuiApplication.clipboard().setText(self.report)
        self.details_button.setFocus()

    def _toggle_details(self) -> None:
        show = not self.details.isVisible()
        self.details.setVisible(show)
        self.details_button.setText("Hide Details" if show else "Show Details")
        self.resize(self.width(), 480 if show else 200)


def open_log_folder() -> None:
    folder = log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


class ErrorReporter:
    """Installs logging, the exception hooks and faulthandler for the application."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or log_dir()
        self.parent_getter = lambda: QApplication.activeWindow()
        self.shown: list[str] = []      # reports shown (for tests)
        self.run_dialog = lambda dialog: dialog.exec()
        self._showing = False
        self._crash_file = None
        self._handler: logging.Handler | None = None
        self._old_hooks = None

    # ---------------------------------------------------------------- install

    def install(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self._handler = logging.handlers.RotatingFileHandler(
            self.folder / LOG_NAME, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        self._handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root = logging.getLogger()
        root.addHandler(self._handler)
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
        log.info("Started %s", environment_report().replace("\n", "; "))

        self._old_hooks = (sys.excepthook, threading.excepthook)
        sys.excepthook = self.handle
        threading.excepthook = lambda args: self.handle(
            args.exc_type, args.exc_value, args.exc_traceback)

        self._crash_file = open(self.folder / CRASH_NAME, "a", encoding="utf-8")  # noqa: SIM115
        faulthandler.enable(self._crash_file, all_threads=True)

    def uninstall(self) -> None:
        if self._old_hooks is not None:
            sys.excepthook, threading.excepthook = self._old_hooks
            self._old_hooks = None
        if self._crash_file is not None:
            faulthandler.disable()
            if sys.platform == "win32":
                # There faulthandler also writes down errors that Windows' own code (such
                # as the file dialogs) raises and handles. The app is closing normally,
                # so they were no crash: don't report one at the next start.
                self._crash_file.truncate(0)
            self._crash_file.close()
            self._crash_file = None
        if self._handler is not None:
            logging.getLogger().removeHandler(self._handler)
            self._handler.close()
            self._handler = None

    # ---------------------------------------------------------------- reports

    def previous_crash(self) -> str:
        """The crash written by the last run (if it crashed); moved aside once read."""
        path = self.folder / CRASH_NAME
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""
        if not text:
            return ""
        path.replace(self.folder / "crash-previous.log")
        return text

    def handle(self, exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            QApplication.quit()
            return
        log.error("Unexpected error", exc_info=(exc_type, exc, tb))
        report = format_report(exc_type, exc, tb)
        app = QApplication.instance()
        if app is None or self._showing:
            if sys.__stderr__ is not None:      # (None without a console on Windows)
                sys.__stderr__.write(report)
            return
        if threading.current_thread() is not threading.main_thread():
            QTimer.singleShot(0, app, lambda: self._show_unexpected(exc_type, exc, report))
            return
        self._show_unexpected(exc_type, exc, report)

    def _show_unexpected(self, exc_type, exc, report: str) -> None:
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()   # a busy cursor left by the failed step
        summary = f"{exc_type.__name__}: {exc}" if str(exc) else exc_type.__name__
        message = (
            "<b>Something went wrong.</b><br><br>"
            f"{_escape(summary)}<br><br>"
            "The document is still open and nothing was saved. If the page looks "
            "wrong, undo the last step, or save under a new name (File ▸ Save As) "
            "to keep the original file.<br><br>"
            "If you report this problem, please include the report "
            "(<i>Copy Report</i>).")
        self.show_report("Unexpected Error", message, report)

    def show_report(self, title: str, message: str, report: str) -> None:
        self.shown.append(report)
        self._showing = True
        try:
            dialog = ErrorDialog(title, message, report, self.parent_getter())
            self.run_dialog(dialog)
        finally:
            self._showing = False

    def report_previous_crash(self, crash: str) -> bool:
        """Show ``crash`` (from :meth:`previous_crash`, read before :meth:`install`)."""
        if not crash:
            return False
        log.warning("The previous run crashed:\n%s", crash)
        message = ("<b>Palimpsest closed unexpectedly last time.</b><br><br>"
                   "If you were editing a file, its last saved version is unchanged. "
                   "If you report this problem, please include the report "
                   "(<i>Copy Report</i>).")
        self.show_report("Previous Crash", message, f"{environment_report()}\n\n{crash}")
        return True


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
