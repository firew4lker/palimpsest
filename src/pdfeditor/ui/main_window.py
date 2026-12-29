"""Main application window."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QSettings, Qt
from PySide6.QtGui import QAction, QDragEnterEvent, QDropEvent, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QSpinBox, QSplitter, QStackedWidget,
)

from pdfeditor.core.session import DocumentError, DocumentSession, PasswordRequired
from pdfeditor.ui.page_view import FitMode, PageView
from pdfeditor.ui.thumbnails import ThumbnailPanel

APP_NAME = "PDF Editor"
MAX_RECENT = 10
PASSWORD_ATTEMPTS = 3
ZOOM_PRESETS = [50, 75, 100, 125, 150, 200, 300, 400]
FIT_WIDTH_TEXT = "Fit Width"
FIT_PAGE_TEXT = "Fit Page"


def pdf_paths_from_mime(mime: QMimeData) -> list[Path]:
    """Local .pdf files in a drag-and-drop payload."""
    if not mime.hasUrls():
        return []
    return [Path(url.toLocalFile()) for url in mime.urls()
            if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf")]


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings if settings is not None else QSettings()
        self._session: DocumentSession | None = None

        self.setWindowTitle(APP_NAME)
        self.resize(1200, 800)
        self.setAcceptDrops(True)

        self.page_view = PageView()
        self.thumbnails = ThumbnailPanel()
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.addWidget(self.thumbnails)
        self._splitter.addWidget(self.page_view)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([180, 1020])

        self._empty = QLabel("No document open\n\nFile ▸ Open… (Ctrl+O), or drop a PDF here")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._stack = QStackedWidget()
        self._stack.addWidget(self._empty)
        self._stack.addWidget(self._splitter)
        self.setCentralWidget(self._stack)

        self._create_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_statusbar()
        self._connect()
        self._update_ui()

    # ------------------------------------------------------------------ setup

    def _action(self, text: str, slot, shortcut=None, icon: str | None = None) -> QAction:
        action = QAction(text, self)
        if icon:
            action.setIcon(QIcon.fromTheme(icon))
        if shortcut is not None:
            if isinstance(shortcut, list):
                action.setShortcuts(shortcut)
            else:
                action.setShortcut(shortcut)
        action.triggered.connect(slot)
        self.addAction(action)  # shortcuts work even when the toolbar is hidden
        return action

    def _create_actions(self) -> None:
        SK = QKeySequence.StandardKey
        self.open_action = self._action("&Open…", self.open_dialog, SK.Open, "document-open")
        self.close_action = self._action("&Close", self.close_document, SK.Close,
                                         "document-close")
        self.quit_action = self._action("&Quit", self.close, SK.Quit, "application-exit")

        self.zoom_in_action = self._action(
            "Zoom &In", lambda: self.page_view.zoom_by(1.25),
            [QKeySequence(SK.ZoomIn), QKeySequence("Ctrl+=")], "zoom-in")
        self.zoom_out_action = self._action(
            "Zoom &Out", lambda: self.page_view.zoom_by(1 / 1.25), SK.ZoomOut, "zoom-out")
        self.actual_size_action = self._action(
            "&Actual Size", lambda: self.page_view.set_zoom(1.0), "Ctrl+0", "zoom-original")
        self.fit_width_action = self._action(
            "Fit &Width", lambda: self.page_view.set_fit_mode(FitMode.WIDTH), "Ctrl+1",
            "zoom-fit-width")
        self.fit_page_action = self._action(
            "Fit &Page", lambda: self.page_view.set_fit_mode(FitMode.PAGE), "Ctrl+2",
            "zoom-fit-best")

        self.prev_page_action = self._action(
            "&Previous Page", lambda: self.page_view.go_to_page(self.page_view.current_page - 1),
            None, "go-previous")
        self.next_page_action = self._action(
            "&Next Page", lambda: self.page_view.go_to_page(self.page_view.current_page + 1),
            None, "go-next")
        self.first_page_action = self._action(
            "&First Page", lambda: self.page_view.go_to_page(0), "Ctrl+Home", "go-first")
        self.last_page_action = self._action(
            "&Last Page", lambda: self.page_view.go_to_page(self.page_view.page_count - 1),
            "Ctrl+End", "go-last")
        self.go_to_action = self._action("&Go to Page…", self._focus_page_box, "Ctrl+G")

        self.thumbnails_action = self._action(
            "&Thumbnails", lambda checked: self.thumbnails.setVisible(checked), "F4")
        self.thumbnails_action.setCheckable(True)
        self.thumbnails_action.setChecked(True)

        self.document_actions = [
            self.close_action, self.zoom_in_action, self.zoom_out_action,
            self.actual_size_action, self.fit_width_action, self.fit_page_action,
            self.prev_page_action, self.next_page_action, self.first_page_action,
            self.last_page_action, self.go_to_action,
        ]

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("&File")
        file_menu.addAction(self.open_action)
        self.recent_menu = file_menu.addMenu("Open &Recent")
        file_menu.addSeparator()
        file_menu.addAction(self.close_action)
        file_menu.addSeparator()
        file_menu.addAction(self.quit_action)

        view_menu = bar.addMenu("&View")
        for action in (self.zoom_in_action, self.zoom_out_action, self.actual_size_action,
                       self.fit_width_action, self.fit_page_action):
            view_menu.addAction(action)
        view_menu.addSeparator()
        view_menu.addAction(self.thumbnails_action)

        go_menu = bar.addMenu("&Go")
        for action in (self.first_page_action, self.prev_page_action, self.next_page_action,
                       self.last_page_action):
            go_menu.addAction(action)
        go_menu.addSeparator()
        go_menu.addAction(self.go_to_action)

        self._rebuild_recent_menu()

    def _build_toolbar(self) -> None:
        tb = self.addToolBar("Main")
        tb.setObjectName("main-toolbar")
        tb.setMovable(False)
        tb.addAction(self.open_action)
        tb.addSeparator()
        tb.addAction(self.prev_page_action)

        self.page_box = QSpinBox()
        self.page_box.setMinimum(1)
        self.page_box.setKeyboardTracking(False)  # jump on Enter, not per keystroke
        self.page_box.setAccelerated(True)
        tb.addWidget(self.page_box)
        self.page_count_label = QLabel(" of 0 ")
        tb.addWidget(self.page_count_label)
        tb.addAction(self.next_page_action)
        tb.addSeparator()

        tb.addAction(self.zoom_out_action)
        self.zoom_box = QComboBox()
        self.zoom_box.setEditable(True)
        self.zoom_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.zoom_box.addItems([FIT_WIDTH_TEXT, FIT_PAGE_TEXT] + [f"{z}%" for z in ZOOM_PRESETS])
        self.zoom_box.setMinimumContentsLength(8)
        tb.addWidget(self.zoom_box)
        tb.addAction(self.zoom_in_action)
        tb.addAction(self.fit_width_action)
        tb.addAction(self.fit_page_action)

    def _build_statusbar(self) -> None:
        self.status_label = QLabel()
        self.statusBar().addPermanentWidget(self.status_label)

    def _connect(self) -> None:
        self.page_view.currentPageChanged.connect(self._on_current_page_changed)
        self.page_view.zoomChanged.connect(lambda _z: self._update_zoom_box())
        self.thumbnails.pageActivated.connect(self.page_view.go_to_page)
        self.page_box.valueChanged.connect(lambda v: self.page_view.go_to_page(v - 1))
        self.zoom_box.textActivated.connect(self._on_zoom_text)
        self.zoom_box.lineEdit().editingFinished.connect(
            lambda: self._on_zoom_text(self.zoom_box.currentText()))

    # ------------------------------------------------------------- documents

    @property
    def session(self) -> DocumentSession | None:
        return self._session

    def open_dialog(self) -> None:
        start = str(Path(self._recent_files()[0]).parent) if self._recent_files() else ""
        path, _ = QFileDialog.getOpenFileName(self, "Open PDF", start,
                                              "PDF documents (*.pdf);;All files (*)")
        if path:
            self.open_file(path)

    def open_file(self, path: str | Path) -> bool:
        """Open ``path``, asking for a password if needed. Returns success."""
        path = Path(path).expanduser().resolve()
        password: str | None = None
        for _attempt in range(PASSWORD_ATTEMPTS + 1):
            try:
                session = DocumentSession.open(path, password)
                break
            except PasswordRequired as exc:
                if _attempt == PASSWORD_ATTEMPTS:
                    self._show_error(f"Could not open {path.name}", str(exc))
                    return False
                password = self._ask_password(path, exc.wrong_password)
                if password is None:
                    return False
            except DocumentError as exc:
                self._show_error(f"Could not open {path.name}", str(exc))
                self._remove_recent(path)
                return False

        self.close_document()
        self._session = session
        self.thumbnails.set_session(session)
        self._stack.setCurrentWidget(self._splitter)
        self.page_view.set_session(session)
        self._add_recent(path)
        self._update_ui()
        return True

    def close_document(self) -> None:
        if self._session is None:
            return
        self.page_view.set_session(None)
        self.thumbnails.set_session(None)
        self._session.close()
        self._session = None
        self._stack.setCurrentWidget(self._empty)
        self._update_ui()

    def closeEvent(self, event) -> None:
        self.close_document()
        super().closeEvent(event)

    # Overridable hooks (tests replace these to avoid modal dialogs).

    def _ask_password(self, path: Path, wrong: bool) -> str | None:
        prompt = ("Wrong password. Try again:" if wrong
                  else f"{path.name} is protected. Enter its password:")
        text, ok = QInputDialog.getText(self, "Password required", prompt,
                                        QLineEdit.EchoMode.Password)
        return text if ok else None

    def _show_error(self, title: str, message: str) -> None:
        QMessageBox.critical(self, title, message)

    # ---------------------------------------------------------- recent files

    def _recent_files(self) -> list[str]:
        value = self._settings.value("recentFiles", [])
        if isinstance(value, str):  # QSettings returns a bare string for 1 item
            value = [value]
        return [str(v) for v in value or []]

    def _set_recent_files(self, files: list[str]) -> None:
        self._settings.setValue("recentFiles", files[:MAX_RECENT])
        self._rebuild_recent_menu()

    def _add_recent(self, path: Path) -> None:
        files = [f for f in self._recent_files() if f != str(path)]
        self._set_recent_files([str(path)] + files)

    def _remove_recent(self, path: Path) -> None:
        self._set_recent_files([f for f in self._recent_files() if f != str(path)])

    def _rebuild_recent_menu(self) -> None:
        self.recent_menu.clear()
        files = self._recent_files()
        for n, file in enumerate(files, 1):
            action = self.recent_menu.addAction(f"&{n % 10}  {Path(file).name}")
            action.setToolTip(file)
            action.setStatusTip(file)
            action.triggered.connect(lambda _checked=False, f=file: self.open_file(f))
        if files:
            self.recent_menu.addSeparator()
            self.recent_menu.addAction("Clear List", lambda: self._set_recent_files([]))
        self.recent_menu.setEnabled(bool(files))

    # ---------------------------------------------------------- drag & drop

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if pdf_paths_from_mime(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = pdf_paths_from_mime(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self.open_file(paths[0])

    # -------------------------------------------------------------- UI state

    def _update_ui(self) -> None:
        has_doc = self._session is not None
        for action in self.document_actions:
            action.setEnabled(has_doc)
        self.page_box.setEnabled(has_doc)
        self.zoom_box.setEnabled(has_doc)

        count = self.page_view.page_count
        self.page_box.blockSignals(True)
        self.page_box.setMaximum(max(count, 1))
        self.page_box.blockSignals(False)
        self.page_count_label.setText(f" of {count} ")
        if has_doc:
            self.setWindowTitle(f"{self._session.path.name} — {APP_NAME}")
        else:
            self.setWindowTitle(APP_NAME)
        self._on_current_page_changed(self.page_view.current_page)
        self._update_zoom_box()

    def _on_current_page_changed(self, index: int) -> None:
        count = self.page_view.page_count
        if count and index >= 0:
            self.page_box.blockSignals(True)
            self.page_box.setValue(index + 1)
            self.page_box.blockSignals(False)
            self.thumbnails.set_current_page(index)
        self.prev_page_action.setEnabled(count > 0 and index > 0)
        self.next_page_action.setEnabled(count > 0 and index < count - 1)
        self._update_status()

    def _update_zoom_box(self) -> None:
        mode = self.page_view.fit_mode
        if mode is FitMode.WIDTH:
            text = FIT_WIDTH_TEXT
        elif mode is FitMode.PAGE:
            text = FIT_PAGE_TEXT
        else:
            text = f"{round(self.page_view.zoom * 100)}%"
        self.zoom_box.blockSignals(True)
        self.zoom_box.setCurrentText(text)
        self.zoom_box.blockSignals(False)
        self._update_status()

    def _on_zoom_text(self, text: str) -> None:
        text = text.strip()
        if text == FIT_WIDTH_TEXT:
            self.page_view.set_fit_mode(FitMode.WIDTH)
        elif text == FIT_PAGE_TEXT:
            self.page_view.set_fit_mode(FitMode.PAGE)
        else:
            try:
                percent = float(text.rstrip("%").strip())
            except ValueError:
                self._update_zoom_box()
                return
            self.page_view.set_zoom(percent / 100)
        self._update_zoom_box()

    def _update_status(self) -> None:
        if self._session is None:
            self.status_label.setText("")
            return
        index = self.page_view.current_page
        self.status_label.setText(
            f"Page {index + 1} of {self.page_view.page_count}   "
            f"Zoom {round(self.page_view.zoom * 100)}%")

    def _focus_page_box(self) -> None:
        self.page_box.setFocus()
        self.page_box.selectAll()
