"""Main application window."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import json
from dataclasses import dataclass

from PySide6.QtCore import (
    QBuffer, QByteArray, QEvent, QIODevice, QMimeData, QObject, QSettings, Qt, QTimer,
)
from PySide6.QtGui import (
    QAction, QActionGroup, QCloseEvent, QDragEnterEvent, QDropEvent, QIcon, QImage,
    QImageReader, QKeySequence, QPixmap,
)
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QInputDialog, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QProgressDialog, QSpinBox, QSplitter, QStackedWidget,
    QToolTip, QVBoxLayout, QWidget,
)

from palimpsest import __version__
from palimpsest.core import (
    drawing, objects, pages, paragraph, placement, text_edit, watermarks,
)
from palimpsest.core import new_text
from palimpsest.core import shapes as S
from palimpsest.core.formatting import Format
from palimpsest.core.paragraph import Align
from palimpsest.core.objects import Kind, ObjectError, PageObject
from palimpsest.core.pages import PageError
from palimpsest.core.session import DocumentError, DocumentSession, PasswordRequired, SaveError
from palimpsest.ui.page_view import FitMode, PageView
from palimpsest.ui.shape_tools import TOOLS, ShapeStyleDialog, StyleControls, tool_icon
from palimpsest.ui.dialogs.image import ImageSizeDialog, OpacityDialog
from palimpsest.ui.dialogs.watermarks import WatermarkDialog
from palimpsest.ui import errors
from palimpsest.ui.preferences import MB, Preferences, PreferencesDialog
from palimpsest.ui.shortcuts import ShortcutManager, ShortcutsDialog, plain_label
from palimpsest.ui.notice import NoticeBar
from palimpsest.ui.thumbnails import ThumbnailPanel


DEFAULT_TEXT_FORMAT = Format(family="Helvetica", size=12.0)


def text_style_from_json(raw: str) -> tuple[Format, Align]:
    """The format and alignment saved by ``text_style_json`` (defaults for anything
    missing or broken: Helvetica 12 pt black, left)."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    d = DEFAULT_TEXT_FORMAT
    try:
        family = str(data.get("family") or d.family)
        size = min(999.0, max(1.0, float(data.get("size", d.size))))
        color = int(data.get("color", d.color)) & 0xFFFFFF
        fmt = Format(family=family, size=size, color=color,
                     **{k: bool(data.get(k, False))
                        for k in ("bold", "italic", "underline", "strike")})
    except (TypeError, ValueError):
        fmt = d
    try:
        align = Align(data.get("align", "left"))
    except ValueError:
        align = Align.LEFT
    return fmt, align


def text_style_json(fmt: Format, align: Align) -> str:
    return json.dumps({"family": fmt.family, "size": fmt.size, "color": fmt.color,
                       "bold": fmt.bold, "italic": fmt.italic, "underline": fmt.underline,
                       "strike": fmt.strike, "align": align.value})


@dataclass
class NewText:
    """Where the editor for new text was opened (what ``_editing`` holds for it)."""
    page: int
    at: tuple[float, float]       # displayed top-left
    width: float | None           # None: lines as typed
    align: Align = Align.LEFT

APP_NAME = "Palimpsest"
MAX_RECENT = 10
PASSWORD_ATTEMPTS = 3
ZOOM_PRESETS = [50, 75, 100, 125, 150, 200, 300, 400]
FIT_WIDTH_TEXT = "Fit Width"
FIT_PAGE_TEXT = "Fit Page"
PDF_FILTER = "PDF documents (*.pdf);;All files (*)"
# What MuPDF reads directly; anything else Qt reads (WebP, …) is converted to PNG.
MUPDF_IMAGES = {"png", "jpg", "jpeg", "tif", "tiff", "bmp", "gif", "jp2", "jpx", "pnm",
                "pbm", "pgm", "ppm", "pam", "jxr", "psd"}
DROP_STEP = 16.0        # points between images dropped together


def image_suffixes() -> set[str]:
    return MUPDF_IMAGES | {bytes(f).decode().lower()
                           for f in QImageReader.supportedImageFormats()} - {"pdf", "svg"}


def image_filter() -> str:
    patterns = " ".join(f"*.{s}" for s in sorted(image_suffixes()))
    return f"Images ({patterns});;All files (*)"


def pdf_paths_from_mime(mime: QMimeData) -> list[Path]:
    """Local .pdf files in a drag-and-drop payload."""
    if not mime.hasUrls():
        return []
    return [Path(url.toLocalFile()) for url in mime.urls()
            if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf")]


def image_paths_from_mime(mime: QMimeData) -> list[Path]:
    """Local image files in a drag-and-drop payload."""
    if not mime.hasUrls():
        return []
    suffixes = image_suffixes()
    return [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()
            and Path(url.toLocalFile()).suffix.lower().lstrip(".") in suffixes]


def readable_image(data: bytes) -> bytes | None:
    """``data`` if MuPDF can read it, else the image converted to PNG by Qt (WebP and
    other formats MuPDF lacks); None if neither can."""
    import pymupdf
    try:
        pymupdf.Pixmap(data)
        return data
    except Exception:  # noqa: BLE001 - any decoding failure
        pass
    image = QImage.fromData(data)
    if image.isNull():
        return None
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data().data())


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings if settings is not None else QSettings()
        self._session: DocumentSession | None = None
        self.prefs = Preferences.load(self._settings)

        self.setWindowTitle(APP_NAME)
        self.resize(1200, 800)
        self.setAcceptDrops(True)

        self.page_view = PageView()
        self.thumbnails = ThumbnailPanel()
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.addWidget(self.thumbnails)
        self.notice = NoticeBar()
        self.notice.actionClicked.connect(self.save_as)
        viewer = QWidget()
        viewer_layout = QVBoxLayout(viewer)
        viewer_layout.setContentsMargins(0, 0, 0, 0)
        viewer_layout.setSpacing(0)
        viewer_layout.addWidget(self.notice)
        viewer_layout.addWidget(self.page_view, 1)
        self._splitter.addWidget(viewer)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([180, 1020])

        self._empty = QLabel("No document open\n\nFile ▸ Open… (Ctrl+O), or drop a PDF here")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._stack = QStackedWidget()
        self._stack.addWidget(self._empty)
        self._stack.addWidget(self._splitter)
        self.setCentralWidget(self._stack)

        self._tool_clicks = self._ToolClicks(self)
        self._create_actions()
        self._build_menus()
        self.shortcuts = ShortcutManager(self._settings)
        self._register_commands()
        self.shortcuts.load()
        self._build_toolbar()
        self._build_statusbar()
        self._connect()
        self.thumbnails_action.setChecked(self.prefs.view_thumbnails)
        self.thumbnails.setVisible(self.prefs.view_thumbnails)
        self.apply_preferences(self.prefs)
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
        # First apply a pending nudge (slots run in connection order), so every
        # command sees the objects where they are shown.
        action.triggered.connect(self._apply_pending_move)
        action.triggered.connect(slot)
        self.addAction(action)  # shortcuts work even when the toolbar is hidden
        return action

    def _local_action(self, widget, text: str, slot, shortcut=None,
                      icon: str | None = None) -> QAction:
        """An action whose shortcut only works while ``widget`` has focus."""
        action = self._action(text, slot, shortcut, icon)
        self.removeAction(action)
        action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        widget.addAction(action)
        return action

    def _create_actions(self) -> None:
        SK = QKeySequence.StandardKey
        # File
        self.open_action = self._action("&Open…", self.open_dialog, SK.Open, "document-open")
        self.save_action = self._action("&Save", self.save, SK.Save, "document-save")
        self.save_as_action = self._action("Save &As…", self.save_as, SK.SaveAs,
                                           "document-save-as")
        self.close_action = self._action("&Close", self.close_document, SK.Close,
                                         "document-close")
        self.quit_action = self._action(
            "&Quit", self.close,
            SK.Quit if QKeySequence.keyBindings(SK.Quit) else "Ctrl+Q",
            "application-exit")
        self.preferences_action = self._action(
            "&Preferences…", self.preferences_dialog, "Ctrl+,", "preferences-system")
        self.shortcuts_action = self._action(
            "&Keyboard Shortcuts…", self.shortcuts_dialog, None, "preferences-desktop-keyboard")
        # Help
        self.about_action = self._action("&About Palimpsest", self.about_dialog, None,
                                         "help-about")
        self.log_folder_action = self._action("Open &Log Folder", errors.open_log_folder)

        # Edit
        self.undo_action = self._action("&Undo", self.undo, SK.Undo, "edit-undo")
        self.redo_action = self._action("&Redo", self.redo,
                                        [QKeySequence(SK.Redo), QKeySequence("Ctrl+Y")],
                                        "edit-redo")

        # Objects on the page (shortcuts only while the page view has focus)
        self.delete_selection_action = self._local_action(
            self.page_view, "&Delete", self.delete_selection, SK.Delete, "edit-delete")
        self.delete_everywhere_action = self._local_action(
            self.page_view, "Delete on &All Pages", self.delete_everywhere, "Shift+Del")
        self.select_all_action = self._local_action(
            self.page_view, "Select &All on Page", lambda: self.page_view.select_all_on_page(),
            SK.SelectAll, "edit-select-all")
        self.deselect_action = self._local_action(
            self.page_view, "Dese&lect", self.page_view.clear_selection, None)
        self.edit_text_action = self._local_action(
            self.page_view, "&Edit Text", lambda: self.edit_text(), "F2", "edit-rename")
        self.edit_paragraph_action = self._local_action(
            self.page_view, "Edit &Paragraph", lambda: self.edit_paragraph(), "Shift+F2",
            "format-justify-fill")
        # Format (while editing text: the selection in the editor)
        self.bold_action = self._local_action(
            self.page_view, "&Bold", lambda: self._format("bold"), SK.Bold, "format-text-bold")
        self.italic_action = self._local_action(
            self.page_view, "&Italic", lambda: self._format("italic"), SK.Italic,
            "format-text-italic")
        self.underline_action = self._local_action(
            self.page_view, "&Underline", lambda: self._format("underline"), SK.Underline,
            "format-text-underline")
        self.strike_action = self._local_action(
            self.page_view, "&Strikethrough", lambda: self._format("strike"), None,
            "format-text-strikethrough")
        self.text_color_action = self._local_action(
            self.page_view, "Text &Colour…", lambda: self._format("color"), None,
            "format-text-color")
        self.format_actions = [self.bold_action, self.italic_action, self.underline_action,
                               self.strike_action, self.text_color_action]
        self.page_view.format_actions = self.format_actions
        self.cut_action = self._local_action(
            self.page_view, "Cu&t", self.cut_selection, SK.Cut, "edit-cut")
        self.copy_action = self._local_action(
            self.page_view, "&Copy", self.copy_selection, SK.Copy, "edit-copy")
        self.paste_action = self._local_action(
            self.page_view, "&Paste", lambda: self.paste(), SK.Paste, "edit-paste")
        self.insert_image_action = self._local_action(
            self.page_view, "Insert &Image…", lambda: self.insert_image(), None,
            "insert-image")
        self.add_text_here_action = self._local_action(
            self.page_view, "Add Te&xt Here", self.add_text_here, None)
        # Shapes: the tools (checkable, one at a time) and their style.
        self._shape_style = S.Style.from_json(str(self._settings.value("shape_style", "")))
        try:
            recent = json.loads(str(self._settings.value("shape_recent_colors", "[]")))
        except ValueError:
            recent = []
        self._recent_colors: list[str] = [c for c in recent if isinstance(c, str)]
        self._sticky_tool = False      # keep the tool after drawing (double-clicked)
        self._keep_text_tool = False   # ... the text tool, while its editor is open
        self.tool_actions: dict[str, QAction] = {}
        tools_group = QActionGroup(self)
        tools = [("", "&Select"), ("text", "&Text"),
                 *[(t, lbl) for t, (_k, lbl) in TOOLS.items()]]
        for tool, label in tools:
            action = self._action(label, lambda _c=False, t=tool: self.set_tool(t),
                                  "Ctrl+Shift+T" if tool == "text" else None)
            action.setCheckable(True)
            action.setIcon(tool_icon(tool or "select"))
            action.setToolTip({
                "": "Select and move objects (Esc)",
                "text": "Add text: click for a line, drag for a box that wraps "
                        "(Ctrl+Shift+T; double-click: keep the tool)",
            }.get(tool, f"Draw {plain_label(label).lower()} (double-click: keep the tool)"))
            tools_group.addAction(action)
            self.tool_actions[tool] = action
        self.tool_actions[""].setChecked(True)
        (self.select_tool_action, self.text_tool_action, self.line_tool_action,
         self.arrow_tool_action, self.rect_tool_action, self.rounded_tool_action,
         self.ellipse_tool_action) = self.tool_actions.values()
        # The style of the next new text: the last one used (kept in the settings).
        self._text_format, self._text_align = text_style_from_json(
            str(self._settings.value("text_style", "")))
        self.shape_style_action = self._local_action(
            self.page_view, "Shape St&yle…", self.shape_style_dialog, None)
        # Objects: size, opacity, stacking order.
        self.image_size_action = self._local_action(
            self.page_view, "&Size…", self.image_size, None)
        self.opacity_action = self._local_action(
            self.page_view, "&Opacity…", self.change_opacity, None)
        self.arrange_actions = {
            placement.Arrange.FRONT: self._local_action(
                self.page_view, "Bring to &Front", lambda: self.arrange("front"),
                "Ctrl+Shift+]", "go-top"),
            placement.Arrange.FORWARD: self._local_action(
                self.page_view, "Bring &Forward", lambda: self.arrange("forward"),
                "Ctrl+]", "go-up"),
            placement.Arrange.BACKWARD: self._local_action(
                self.page_view, "Send &Backward", lambda: self.arrange("backward"),
                "Ctrl+[", "go-down"),
            placement.Arrange.BACK: self._local_action(
                self.page_view, "Send to Bac&k", lambda: self.arrange("back"),
                "Ctrl+Shift+[", "go-bottom"),
        }
        (self.bring_to_front_action, self.bring_forward_action, self.send_backward_action,
         self.send_to_back_action) = self.arrange_actions.values()
        self._clipboard_fragment: placement.Fragment | None = None
        self._signed_save_confirmed = False   # asked once per opened signed document
        self.fit_actions: dict[text_edit.Fit, QAction] = {}
        group = QActionGroup(self)
        labels = {text_edit.Fit.KEEP: "&Keep Length (May Run Over)",
                  text_edit.Fit.SHRINK: "&Shrink Font to Fit",
                  text_edit.Fit.CONDENSE: "&Condense to Fit"}
        saved = self.prefs.edit_fit
        for fit, label in labels.items():
            action = QAction(label, self, checkable=True)
            action.setChecked(fit.value == saved)
            action.triggered.connect(lambda _c=False, f=fit: self._set_fit(f))
            group.addAction(action)
            self.fit_actions[fit] = action
        if not any(a.isChecked() for a in self.fit_actions.values()):
            self.fit_actions[text_edit.Fit.KEEP].setChecked(True)
        # (object, Line) for a line edit, (object, Paragraph) for a paragraph edit.
        self._editing: tuple[PageObject, text_edit.Line | paragraph.Paragraph] | None = None
        self._plan_timer = QTimer(self)
        self._plan_timer.setSingleShot(True)
        self._plan_timer.setInterval(150)
        self._plan_timer.timeout.connect(self._update_edit_plan)

        # Pages (Delete key only while the thumbnails have focus)
        self.delete_pages_action = self._local_action(
            self.thumbnails, "&Delete Pages", self.delete_pages, SK.Delete, "edit-delete")
        self.rotate_left_action = self._action(
            "Rotate &Left", lambda: self.rotate_pages(-90), "Ctrl+Left", "object-rotate-left")
        self.rotate_right_action = self._action(
            "Rotate &Right", lambda: self.rotate_pages(90), "Ctrl+Right", "object-rotate-right")
        self.rotate_180_action = self._action("Rotate &180°", lambda: self.rotate_pages(180))
        self.move_up_action = self._action("Move &Up", lambda: self.move_pages_by(-1),
                                           "Ctrl+Shift+Up", "go-up")
        self.move_down_action = self._action("Move Do&wn", lambda: self.move_pages_by(1),
                                             "Ctrl+Shift+Down", "go-down")
        self.insert_pages_action = self._action("&Insert Pages from File…",
                                                self.insert_pages_dialog, "Ctrl+Shift+I",
                                                "list-add")
        self.extract_pages_action = self._action("E&xtract Pages…", self.extract_pages_dialog,
                                                 "Ctrl+Shift+E", "document-export")

        # Tools
        self.remove_watermarks_action = self._action(
            "Remove &Watermarks…", self.remove_watermarks, "Ctrl+Shift+W", "edit-clear")

        # View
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
        self.thumbnails_action = self._action(
            "&Thumbnails", lambda checked: self.thumbnails.setVisible(checked), "F4")
        self.thumbnails_action.setCheckable(True)
        self.thumbnails_action.setChecked(True)

        # Go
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

        self.page_actions = [
            self.delete_pages_action, self.rotate_left_action, self.rotate_right_action,
            self.rotate_180_action, self.move_up_action, self.move_down_action,
            self.insert_pages_action, self.extract_pages_action,
        ]
        self.document_actions = [
            self.save_as_action, self.close_action, self.zoom_in_action,
            self.zoom_out_action, self.actual_size_action, self.fit_width_action,
            self.fit_page_action, self.first_page_action, self.last_page_action,
            self.go_to_action, self.select_all_action, self.remove_watermarks_action,
            *self.page_actions,
        ]
        self.selection_actions = [self.delete_selection_action, self.delete_everywhere_action,
                                  self.deselect_action, self.cut_action, self.copy_action]
        # Enabled by _update_object_actions (they depend on what is selected).
        self.object_actions = [self.image_size_action, self.opacity_action,
                               *self.arrange_actions.values()]
        self.draw_actions = [*self.tool_actions.values(), self.shape_style_action]

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("&File")
        file_menu.addAction(self.open_action)
        self.recent_menu = file_menu.addMenu("Open &Recent")
        file_menu.addSeparator()
        file_menu.addAction(self.save_action)
        file_menu.addAction(self.save_as_action)
        file_menu.addSeparator()
        file_menu.addAction(self.close_action)
        file_menu.addSeparator()
        file_menu.addAction(self.quit_action)

        edit_menu = bar.addMenu("&Edit")
        edit_menu.addAction(self.undo_action)
        edit_menu.addAction(self.redo_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.cut_action)
        edit_menu.addAction(self.copy_action)
        edit_menu.addAction(self.paste_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.edit_text_action)
        edit_menu.addAction(self.edit_paragraph_action)
        fit_menu = edit_menu.addMenu("When Edited Text Is &Longer")
        for action in self.fit_actions.values():
            fit_menu.addAction(action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.delete_selection_action)
        edit_menu.addAction(self.delete_everywhere_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.select_all_action)
        edit_menu.addAction(self.deselect_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.preferences_action)
        edit_menu.addAction(self.shortcuts_action)

        format_menu = bar.addMenu("F&ormat")
        for action in self.format_actions:
            if action is self.text_color_action:
                format_menu.addSeparator()
            format_menu.addAction(action)
        format_menu.addSeparator()
        format_menu.addAction(self.shape_style_action)
        format_menu.addAction(self.image_size_action)
        format_menu.addAction(self.opacity_action)

        insert_menu = bar.addMenu("&Insert")
        insert_menu.addAction(self.text_tool_action)
        insert_menu.addAction(self.insert_image_action)
        self.shape_menu = insert_menu.addMenu("S&hape")
        for tool, action in self.tool_actions.items():
            if tool in TOOLS:
                self.shape_menu.addAction(action)

        self.arrange_menu = bar.addMenu("&Arrange")
        for action in self.arrange_actions.values():
            self.arrange_menu.addAction(action)
        self.arrange_menu.aboutToShow.connect(self._update_arrange_actions)

        pages_menu = bar.addMenu("&Pages")
        for group in ((self.delete_pages_action,),
                      (self.rotate_left_action, self.rotate_right_action, self.rotate_180_action),
                      (self.move_up_action, self.move_down_action),
                      (self.insert_pages_action, self.extract_pages_action)):
            for action in group:
                pages_menu.addAction(action)
            pages_menu.addSeparator()

        tools_menu = bar.addMenu("&Tools")
        tools_menu.addAction(self.remove_watermarks_action)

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

        help_menu = bar.addMenu("&Help")
        help_menu.addAction(self.shortcuts_action)
        help_menu.addAction(self.log_folder_action)
        help_menu.addSeparator()
        help_menu.addAction(self.about_action)

        # Right-click menu on the thumbnails (delete_pages_action is already there).
        for action in (self.rotate_left_action,
                       self.rotate_right_action, self.move_up_action, self.move_down_action,
                       self.insert_pages_action, self.extract_pages_action):
            self.thumbnails.addAction(action)
        # Right-click menu on the page.
        self.page_view.set_context_actions([
            self.edit_text_action, self.edit_paragraph_action, None,
            self.cut_action, self.copy_action, self.paste_action,
            self.add_text_here_action, self.insert_image_action, self.shape_menu, None,
            self.shape_style_action, self.image_size_action, self.opacity_action,
            self.arrange_menu, None,
            self.delete_selection_action, self.delete_everywhere_action, None,
            self.select_all_action])
        self.page_view.before_context_menu = self._update_arrange_actions

        self._rebuild_recent_menu()

    def _register_commands(self) -> None:
        """Every named action, labelled by its menu, for the shortcuts dialog."""
        names = {id(v): k.removesuffix("_action") for k, v in vars(self).items()
                 if k.endswith("_action") and isinstance(v, QAction)}
        labels: dict[int, str] = {}

        def walk(menu, path):
            for action in menu.actions():
                if action.menu() is not None:
                    walk(action.menu(), path + [plain_label(action.text())])
                elif id(action) in names and id(action) not in labels:
                    labels[id(action)] = " ▸ ".join(path + [plain_label(action.text())])

        for top in self.menuBar().actions():
            if top.menu() is not None:
                walk(top.menu(), [plain_label(top.text())])
        for key, value in vars(self).items():
            if id(value) not in names:
                continue
            local = value.shortcutContext() == Qt.ShortcutContext.WidgetWithChildrenShortcut
            scope = None
            if local:
                scope = self.page_view if value in self.page_view.actions() else self.thumbnails
            self.shortcuts.register(names[id(value)],
                                    labels.get(id(value), plain_label(value.text())),
                                    value, scope)

    def shortcuts_dialog(self) -> bool:
        dialog = ShortcutsDialog(self.shortcuts, self)
        if not self._run_dialog(dialog):
            return False
        self.shortcuts.save(dialog.mapping)
        return True

    def _build_toolbar(self) -> None:
        tb = self.addToolBar("Main")
        tb.setObjectName("main-toolbar")
        tb.setMovable(False)
        tb.addAction(self.open_action)
        tb.addAction(self.save_action)
        tb.addSeparator()
        tb.addAction(self.undo_action)
        tb.addAction(self.redo_action)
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
        tb.addSeparator()
        tb.addAction(self.rotate_left_action)
        tb.addAction(self.rotate_right_action)
        tb.addAction(self.delete_pages_action)

        self.addToolBarBreak()          # the shape tools and their style get a row
        self.shapes_toolbar = self.addToolBar("Shapes")
        self.shapes_toolbar.setObjectName("shapes-toolbar")
        self.shapes_toolbar.setMovable(False)
        for action in self.tool_actions.values():
            self.shapes_toolbar.addAction(action)
            button = self.shapes_toolbar.widgetForAction(action)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.installEventFilter(self._tool_clicks)
        self.shapes_toolbar.addSeparator()
        self.style_controls = StyleControls(self._recent_colors)
        self.style_controls.set_style(self._shape_style)
        self.shapes_toolbar.addWidget(self.style_controls)

    class _ToolClicks(QObject):
        """Double-clicking a tool button keeps the tool for several shapes."""

        def __init__(self, window) -> None:
            super().__init__(window)
            self.window = window

        def eventFilter(self, watched, event) -> bool:   # noqa: N802 (Qt naming)
            if event.type() == QEvent.Type.MouseButtonDblClick:
                action = watched.defaultAction()
                tool = next((t for t, a in self.window.tool_actions.items() if a is action),
                            None)
                if tool:
                    self.window.set_tool(tool, sticky=True)
                    return True
            return False

    def _build_statusbar(self) -> None:
        self.status_label = QLabel()
        self.statusBar().addPermanentWidget(self.status_label)

    def _connect(self) -> None:
        self.page_view.currentPageChanged.connect(self._on_current_page_changed)
        self.page_view.zoomChanged.connect(lambda _z: self._update_zoom_box())
        self.page_view.selectionChanged.connect(self._on_selection_changed)
        self.page_view.textEditRequested.connect(self.edit_text)
        self.page_view.paragraphEditRequested.connect(self.edit_paragraph)
        self.page_view.moveRequested.connect(self.move_objects)
        self.page_view.resizeRequested.connect(self.resize_objects)
        self.page_view.resizing.connect(
            lambda w, h: self.statusBar().showMessage(f"Size: {_size_text(w, h)}"))
        self.page_view.overlayClicked.connect(self._explain_overlay)
        self.page_view.shape_for_tool = self._shape_for_tool
        self.page_view.shapeDrawn.connect(self.draw_shape)
        self.page_view.textPlaced.connect(self.add_text)
        self.page_view.shapeEndsRequested.connect(self.move_shape_ends)
        self.page_view.toolChanged.connect(self._on_tool_changed)
        self.style_controls.edited.connect(self._style_edited)
        self.page_view.movePendingChanged.connect(lambda _pending: self._update_ui())
        self.page_view.moveFailed.connect(lambda msg: self._show_error("Can't move", msg))
        QApplication.clipboard().dataChanged.connect(self._update_paste_action)
        self.thumbnails.pageActivated.connect(self.page_view.go_to_page)
        model = self.thumbnails.thumbnail_model
        model.movePagesRequested.connect(self.move_pages_to)
        model.filesDropped.connect(lambda paths, at: self.insert_pages_from(paths, at))
        self.page_box.valueChanged.connect(lambda v: self.page_view.go_to_page(v - 1))
        self.zoom_box.textActivated.connect(self._on_zoom_text)
        self.zoom_box.lineEdit().editingFinished.connect(
            lambda: self._on_zoom_text(self.zoom_box.currentText()))

    # ------------------------------------------------------------- documents

    @property
    def session(self) -> DocumentSession | None:
        return self._session

    def open_dialog(self) -> None:
        path = self._ask_open_path("Open PDF")
        if path:
            self.open_file(path)

    def open_file(self, path: str | Path) -> bool:
        """Open ``path``, asking for a password if needed. Returns success."""
        path = Path(path).expanduser().resolve()
        if not self.maybe_save():
            return False
        opened = self._open_with_password(path, lambda pw: DocumentSession.open(path, pw))
        if opened is None:
            return False

        self._discard_document()
        self._session = opened
        self.thumbnails.set_session(opened)
        self._stack.setCurrentWidget(self._splitter)
        opened.set_undo_limits(self.prefs.memory_undoSteps, self.prefs.memory_undoMB * MB)
        self.page_view.set_session(opened)
        self._apply_open_zoom()
        self._add_recent(path)
        self._update_ui()
        self._signed_save_confirmed = False
        if opened.is_signed:
            self.notice.show_notice(
                "<b>This document is digitally signed.</b> The signature's stamp is drawn "
                "on top of the page, so it can't be selected or edited. You can still "
                "change the page itself, but saving any change makes the signature "
                "invalid: the document will no longer verify as signed. Use Save As to "
                "keep the signed original.", "Save a Copy…")
        else:
            self.notice.hide()
        return True

    def _open_with_password(self, path: Path, opener: Callable[[str | None], object]):
        """Call ``opener(password)``, prompting for passwords. None on failure/cancel."""
        password: str | None = None
        for attempt in range(PASSWORD_ATTEMPTS + 1):
            try:
                return opener(password)
            except PasswordRequired as exc:
                if attempt == PASSWORD_ATTEMPTS:
                    self._show_error(f"Could not open {path.name}", str(exc))
                    return None
                password = self._ask_password(path, exc.wrong_password)
                if password is None:
                    return None
            except DocumentError as exc:
                self._show_error(f"Could not open {path.name}", str(exc))
                self._remove_recent(path)
                return None
        return None

    def close_document(self) -> bool:
        """Close the document, asking about unsaved changes. False if cancelled."""
        if self._session is None:
            return True
        self.commit_text_edit()
        if not self.maybe_save():
            return False
        self._discard_document()
        return True

    def _discard_document(self) -> None:
        if self._session is None:
            return
        self.page_view.set_session(None)
        self.thumbnails.set_session(None)
        self._session.close()
        self._session = None
        self.notice.hide()
        self._stack.setCurrentWidget(self._empty)
        self._update_ui()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.close_document():
            event.ignore()
            return
        super().closeEvent(event)

    # ----------------------------------------------------------------- saving

    def maybe_save(self) -> bool:
        """If there are unsaved changes, ask what to do. False means cancel."""
        if self._session is None or not self._session.modified:
            return True
        choice = self._ask_save_changes(self._session.path.name)
        if choice == "save":
            return self.save()
        return choice == "discard"

    def save(self) -> bool:
        if self._session is None:
            return False
        return self._save_to(None)

    def save_as(self) -> bool:
        if self._session is None:
            return False
        path = self._ask_save_path("Save As", self._session.path)
        if not path:
            return False
        return self._save_to(Path(path))

    def _save_to(self, path: Path | None) -> bool:
        self.commit_text_edit()
        if self._session.is_signed and not self._signed_save_confirmed:
            if not self._ask_save_signed(self._session.path.name, path is None):
                return False
            self._signed_save_confirmed = True
        try:
            self._session.save(path, backup=self.prefs.save_backup,
                               compact=self.prefs.save_compact)
        except SaveError as exc:
            self._show_error("Save failed", str(exc))
            return False
        self._add_recent(self._session.path)
        # The live document was reopened from the saved file.
        self.page_view.reload(None)
        self.thumbnails.reload()
        self._update_ui()
        self.statusBar().showMessage(f"Saved {self._session.path.name}", 3000)
        return True

    # ------------------------------------------------------------ preferences

    def preferences_dialog(self) -> bool:
        dialog = PreferencesDialog(self.prefs, self)
        if not self._run_dialog(dialog):
            return False
        prefs = dialog.preferences
        prefs.save(self._settings)
        self.apply_preferences(prefs)
        return True

    def about_dialog(self) -> None:
        report = errors.environment_report()
        box = QMessageBox(QMessageBox.Icon.NoIcon, f"About {APP_NAME}", "", parent=self)
        box.setIconPixmap(QApplication.windowIcon().pixmap(64, 64))
        box.setText(f"<h3>{APP_NAME} {__version__}</h3>"
                    "<p>Edit text in place, delete images and pages, and remove "
                    "watermarks in PDF files.</p>"
                    "<p>Free software under the GNU Affero General Public License, "
                    "version 3 or later.</p>")
        box.setInformativeText(report.replace("\n", "<br>"))
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.setDetailedText(report)   # selectable, for copying into a bug report
        box.addButton(QMessageBox.StandardButton.Close)
        self._run_dialog(box)

    def _run_dialog(self, dialog: QDialog) -> bool:
        """Show a modal dialog; True if accepted (tests replace this)."""
        return dialog.exec() == QDialog.DialogCode.Accepted

    def apply_preferences(self, prefs: Preferences) -> None:
        """Use ``prefs`` from now on (the zoom and thumbnail ones apply on open/start)."""
        self.prefs = prefs
        self.page_view.set_background(prefs.view_background)
        self.page_view.set_cache_budget(prefs.memory_cacheMB * MB)
        self.page_view.show_edit_info = prefs.edit_showInfo
        self.page_view.nudge_step = prefs.edit_nudge
        self.page_view.fine_nudge_step = prefs.edit_fineNudge
        fit = text_edit.Fit(prefs.edit_fit)
        self.fit_actions[fit].setChecked(True)
        if self._session is not None:
            self._session.set_undo_limits(prefs.memory_undoSteps, prefs.memory_undoMB * MB)
            self._update_ui()  # undo steps may have been dropped

    def _apply_open_zoom(self) -> None:
        if self.prefs.view_zoom == "page":
            self.page_view.set_fit_mode(FitMode.PAGE)
        elif self.prefs.view_zoom == "actual":
            self.page_view.set_zoom(1.0)
        else:
            self.page_view.set_fit_mode(FitMode.WIDTH)

    # ---------------------------------------------------------------- editing

    def undo(self) -> None:
        self.commit_text_edit()
        if self._session and self._session.can_undo:
            label = self._session.undo_label
            self._session.undo()
            self._after_edit(None)
            self.statusBar().showMessage(f"Undid: {label}", 3000)

    def redo(self) -> None:
        self.commit_text_edit()
        if self._session and self._session.can_redo:
            label = self._session.redo_label
            self._session.redo()
            self._after_edit(None)
            self.statusBar().showMessage(f"Redid: {label}", 3000)

    # ----------------------------------------------------------- text editing

    @property
    def fit_mode(self) -> text_edit.Fit:
        return next(f for f, a in self.fit_actions.items() if a.isChecked())

    def _set_fit(self, fit: text_edit.Fit) -> None:
        self.prefs.edit_fit = fit.value
        self._settings.setValue(Preferences.key("edit_fit"), fit.value)
        self.fit_actions[fit].setChecked(True)
        if self._editing is not None:
            self._update_edit_plan()

    @property
    def is_editing_text(self) -> bool:
        return self._editing is not None

    def edit_text(self, obj: PageObject | None = None, point=None) -> bool:
        """Open the inline editor on a text line (default: the selected one)."""
        if self._session is None:
            return False
        self.commit_text_edit()
        if obj is None:
            selection = self.page_view.selection
            if len(selection) != 1 or selection[0].kind is not Kind.TEXT:
                return False
            obj = selection[0]
        problem = text_edit.check_editable(self._session, obj)
        if problem:
            self._show_info("This text can't be edited", problem)
            return False
        line = text_edit.read_line(self._session, obj)
        cursor = text_edit.cursor_index(line, point) if point is not None else None
        overlay = self.page_view.start_text_edit(obj, line, cursor)
        overlay.committed.connect(lambda _text: QTimer.singleShot(0, self.commit_text_edit))
        overlay.cancelled.connect(lambda: QTimer.singleShot(0, self.cancel_text_edit))
        overlay.textChanged.connect(lambda _text: self._plan_timer.start())
        self._editing = (obj, line)
        self._update_edit_plan()
        self._update_ui()
        self.statusBar().showMessage("Editing text — Enter to apply, Esc to cancel")
        return True

    def edit_paragraph(self, obj: PageObject | None = None, point=None) -> bool:
        """Open the multi-line editor on the paragraph of a text line (default: the
        selected one)."""
        if self._session is None:
            return False
        self.commit_text_edit()
        if obj is None:
            selection = self.page_view.selection
            if not selection or any(o.kind is not Kind.TEXT for o in selection):
                return False
            obj = selection[0]
        try:
            para = paragraph.read_paragraph(self._session, obj)
        except text_edit.TextEditError as exc:
            self._show_info("This text can't be edited", str(exc))
            return False
        cursor = paragraph.cursor_index(para, point) if point is not None else None
        overlay = self.page_view.start_paragraph_edit(obj, para, cursor)
        overlay.committed.connect(lambda _text: QTimer.singleShot(0, self.commit_text_edit))
        overlay.cancelled.connect(lambda: QTimer.singleShot(0, self.cancel_text_edit))
        overlay.textChanged.connect(lambda _text: self._plan_timer.start())
        self._editing = (obj, para)
        self._update_edit_plan()
        self._update_ui()
        self.statusBar().showMessage(
            f"Editing a paragraph of {len(para.lines)} lines — Ctrl+Enter to apply, "
            "Enter for a new paragraph, Esc to cancel")
        return True

    def _format(self, kind: str) -> None:
        """Bold, italic, underline, strike or colour for the text being edited."""
        overlay = self.page_view.text_overlay
        if overlay is None or self._editing is None:
            return
        if kind == "color":
            overlay.choose_color()
        else:
            overlay.toggle(kind)

    @staticmethod
    def _edit_formats(overlay):
        """The editor's formats, or None when they are as they were (keep the styles)."""
        if overlay is None or not overlay.formats_changed:
            return None
        return overlay.formats

    def _update_edit_plan(self) -> None:
        overlay = self.page_view.text_overlay
        if self._editing is None or overlay is None:
            return
        obj, target = self._editing
        if isinstance(target, NewText):
            target.align = Align(overlay.align)
            try:
                overlay.show_plan(new_text.plan_text(
                    self._session, target.page, overlay.text, overlay.text_formats,
                    width=target.width, align=target.align))
            except text_edit.TextEditError as exc:
                overlay.show_plan(None, str(exc))
            return
        formats = self._edit_formats(overlay)
        if isinstance(target, paragraph.Paragraph):
            try:
                overlay.show_plan(paragraph.plan_paragraph_edit(
                    target, overlay.text, formats, self._session))
            except text_edit.TextEditError as exc:
                overlay.show_plan(None, str(exc))
            return
        try:
            overlay.show_plan(text_edit.plan_edit(self._session, obj, overlay.text,
                                                  self.fit_mode, formats))
        except text_edit.TextEditError as exc:
            overlay.show_plan(None, str(exc))

    def cancel_text_edit(self) -> None:
        if self._editing is None:
            return
        self._editing = None
        self._keep_text_tool = False
        self._plan_timer.stop()
        self.page_view.finish_text_edit()
        self.statusBar().clearMessage()
        self._update_ui()

    def commit_text_edit(self) -> bool:
        """Apply the open editor's text (if any). False if the edit failed."""
        self.page_view.commit_pending_move()
        if self._editing is None:
            return True
        obj, line = self._editing
        overlay = self.page_view.text_overlay
        if isinstance(line, NewText):
            return self._commit_new_text(line, overlay)
        text = overlay.text if overlay is not None else line.text
        formats = self._edit_formats(overlay)
        self._editing = None
        self._plan_timer.stop()
        self.page_view.finish_text_edit()
        self.statusBar().clearMessage()
        if isinstance(line, paragraph.Paragraph):
            return self._commit_paragraph(obj, line, text, formats)
        if text.strip() == line.text and formats is None:
            self._update_ui()
            return True
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            plan = text_edit.replace_text(self._session, obj, text, self.fit_mode, formats)
        except text_edit.TextEditError as exc:
            QApplication.restoreOverrideCursor()
            self._show_error("Could not edit text", str(exc))
            self._update_ui()
            return False
        except BaseException:
            QApplication.restoreOverrideCursor()
            self._update_ui()
            raise
        QApplication.restoreOverrideCursor()
        self._after_edit(None)
        edited = self._line_at(obj.page, line)
        if edited is not None:
            self.page_view.set_selection([edited])
        message = "Text edited" if text.strip() != line.text else "Text formatted"
        if plan.substitutes:
            message += " — font substituted: " + ", ".join(plan.substitutes)
        self.statusBar().showMessage(message, 6000)
        return True

    # ------------------------------------------------------------------ new text

    def add_text(self, index: int, at, width: float | None = None) -> bool:
        """Open an editor for new text on page ``index``: its top-left at ``at``
        (displayed points), wrapping at ``width`` points if given. Ctrl+Enter or a click
        elsewhere adds the text (``_commit_new_text``), Esc cancels."""
        if self._session is None:
            return False
        self.commit_text_edit()
        keep = self._sticky_tool and self.page_view.tool == "text"
        self.set_tool("")
        self._keep_text_tool = keep
        overlay = self.page_view.start_new_text(index, at, width, self._text_format,
                                                self._text_align.value)
        overlay.committed.connect(lambda _text: QTimer.singleShot(0, self.commit_text_edit))
        overlay.cancelled.connect(lambda: QTimer.singleShot(0, self.cancel_text_edit))
        overlay.textChanged.connect(lambda _text: self._plan_timer.start())
        self._editing = (None, NewText(index, (float(at[0]), float(at[1])), width,
                                       self._text_align))
        self._update_ui()
        self.statusBar().showMessage(
            "Adding text — Ctrl+Enter or click elsewhere to add, Enter for a new line, "
            "Esc to cancel")
        return True

    def add_text_here(self) -> bool:
        """Open the editor for new text at the right-clicked point (else at the middle
        of what the view shows of the current page)."""
        if self._session is None:
            return False
        point = self.page_view.context_point
        if point is not None:
            index, at = point[0], (point[1].x(), point[1].y())
        else:
            index = self.page_view.current_page
            at = self.page_view.visible_centre(index)
            if at is None:
                w, h = self._session.page_size(index)
                at = (w / 2, h / 2)
        return self.add_text(index, at)

    def _commit_new_text(self, target: NewText, overlay) -> bool:
        text = overlay.text if overlay is not None else ""
        formats = overlay.text_formats if overlay is not None else None
        if overlay is not None:
            target.align = Align(overlay.align)
        self._editing = None
        self._plan_timer.stop()
        self.page_view.finish_text_edit()
        self.statusBar().clearMessage()
        keep, self._keep_text_tool = self._keep_text_tool, False
        if not text.strip():
            self._update_ui()
            if keep:
                self.set_tool("text", sticky=True)
            return True
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            plan = new_text.plan_text(self._session, target.page, text, formats,
                                      width=target.width, align=target.align)
            added = new_text.insert_text(self._session, target.page, target.at, text,
                                         formats, width=target.width, align=target.align)
        except text_edit.TextEditError as exc:
            QApplication.restoreOverrideCursor()
            self._show_error("Could not add the text", str(exc))
            self._update_ui()
            return False
        except BaseException:
            QApplication.restoreOverrideCursor()
            self._update_ui()
            raise
        QApplication.restoreOverrideCursor()
        # The next new text starts as this one ended.
        self._text_format = formats[-1] if formats else self._text_format
        self._text_align = target.align
        self._settings.setValue("text_style",
                                text_style_json(self._text_format, self._text_align))
        self._after_edit(None)
        self.page_view.set_selection(added)
        message = "Text added"
        if plan.substitutes:
            message += " — font substituted: " + ", ".join(plan.substitutes)
        self.statusBar().showMessage(message, 6000)
        if keep:
            self.set_tool("text", sticky=True)
        return True

    def _commit_paragraph(self, obj: PageObject, para: paragraph.Paragraph,
                          text: str, formats=None) -> bool:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            plan = paragraph.replace_paragraph(self._session, obj, text, formats)
        except text_edit.TextEditError as exc:
            QApplication.restoreOverrideCursor()
            self._show_error("Could not edit the paragraph", str(exc))
            self._update_ui()
            return False
        except BaseException:
            QApplication.restoreOverrideCursor()
            self._update_ui()
            raise
        QApplication.restoreOverrideCursor()
        if not plan.rewritten:
            self._update_ui()
            return True
        self._after_edit(None)
        self.page_view.set_selection(
            paragraph.paragraph_lines(self._session, para.page, para, plan))
        message = "Paragraph edited"
        if plan.new_lines != plan.old_lines:
            message += f" — now {plan.new_lines} lines (was {plan.old_lines})"
        if plan.substitutes:
            message += " — font substituted: " + ", ".join(plan.substitutes)
        self.statusBar().showMessage(message, 6000)
        return True

    def _line_at(self, index: int, line: text_edit.Line) -> PageObject | None:
        """The text object that now starts where ``line`` started."""
        for obj in objects.text_objects(self._session, index):
            if obj.origins and abs(obj.origins[0][0] - line.origin.x) < 1 \
                    and abs(obj.origins[0][1] - line.origin.y) < 1:
                return obj
        return None

    def _explain_overlay(self, kind: str, global_pos) -> None:
        """A click on something drawn on top of the page (signature stamp, form field,
        annotation): say why it can't be selected."""
        message = objects.OVERLAY_EXPLANATIONS.get(kind, "")
        if not message:
            return
        self.statusBar().showMessage(message, 10000)
        QToolTip.showText(global_pos, message, self.page_view)

    # -------------------------------------------------- move, cut, copy, paste

    def _apply_pending_move(self) -> None:
        self.page_view.commit_pending_move()

    def move_objects(self, targets: list, dx: float, dy: float) -> bool:
        """Move objects by a displayed offset (from a drag or nudges) and select them."""
        if self._session is None or not targets:
            return False
        try:
            moved = placement.move_objects(self._session, targets, dx, dy)
        except ObjectError as exc:
            self._show_error("Can't move", str(exc))
            self.page_view.reload(None)
            return False
        self._after_edit(None)
        self.page_view.set_selection(moved)
        self.statusBar().showMessage(
            f"{self._session.undo_label} by {dx:+.1f}, {dy:+.1f} pt", 3000)
        return True

    # ------------------------------------------------- images, size, opacity, order

    def insert_image(self, path: str | Path | None = None, at=None,
                     index: int | None = None) -> bool:
        """Insert an image file: on the right-clicked point, ``at`` (a displayed point on
        page ``index``), or the middle of the current page. Asks for the file if not
        given. The image is selected afterwards."""
        if self._session is None:
            return False
        self.commit_text_edit()
        self.page_view.commit_pending_move()
        if path is None:
            path = self._ask_image_path()
            if path is None:
                return False
        point = self.page_view.context_point
        if index is None:
            index = self.page_view.current_page
            if at is None and point is not None:
                index, at = point[0], (point[1].x(), point[1].y())
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            self._show_error("Can't insert image", f"{Path(path).name} could not be "
                             f"read: {exc.strerror or exc}")
            return False
        data = readable_image(data)
        try:
            if data is None:
                raise ObjectError(f"{Path(path).name} isn't an image Palimpsest can read.")
            inserted = placement.insert_image(self._session, index, data, at)
        except ObjectError as exc:
            self._show_error("Can't insert image", str(exc))
            return False
        self._after_edit(None)
        self.page_view.set_selection(inserted)
        if inserted:
            box = inserted[0].display_bbox
            self.statusBar().showMessage(
                f"Inserted {Path(path).name}: {_size_text(box[2] - box[0], box[3] - box[1])}",
                4000)
        return True

    def _insert_dropped_images(self, paths: list[Path], pos) -> None:
        """Images dropped on the window: on the page under the drop point."""
        view_pos = self.page_view.viewport().mapFrom(self, pos)
        hit = self.page_view.page_at(view_pos)
        index = hit[0] if hit else self.page_view.current_page
        at = (hit[1].x(), hit[1].y()) if hit else None
        for k, path in enumerate(paths):
            here = (at[0] + k * DROP_STEP, at[1] + k * DROP_STEP) if at else None
            if not self.insert_image(path, here, index):
                break

    def resize_objects(self, targets: list, box) -> bool:
        """Resize objects to fill ``box`` (displayed coordinates) and select them. A
        shape is drawn again at the new size (its line width stays)."""
        if self._session is None or not targets:
            return False
        try:
            if len(targets) == 1 and targets[0].shape is not None:
                resized = drawing.resize_shape(self._session, targets[0], box)
            else:
                resized = placement.resize_objects(self._session, targets, box)
        except ObjectError as exc:
            self._show_error("Can't resize", str(exc))
            self.page_view.reload(None)
            return False
        self._after_edit(None)
        self.page_view.set_selection(resized)
        self.statusBar().showMessage(
            f"{self._session.undo_label} to {_size_text(box[2] - box[0], box[3] - box[1])}",
            4000)
        return True

    def image_size(self) -> bool:
        """Format ▸ Size: type the selected image's or shape's width and height."""
        obj = self.page_view.resizable
        if self._session is None or obj is None:
            return False
        self.page_view.commit_pending_move()
        obj = self.page_view.resizable
        if obj is None:
            return False
        x0, y0, x1, y1 = obj.display_bbox
        size = self._ask_image_size(x1 - x0, y1 - y0)
        if size is None:
            return False
        width, height = size
        if abs(width - (x1 - x0)) < 1e-3 and abs(height - (y1 - y0)) < 1e-3:
            return False
        return self.resize_objects([obj], (x0, y0, x0 + width, y0 + height))

    def change_opacity(self) -> bool:
        """Format ▸ Opacity: choose the selection's opacity, previewed on the page."""
        selection = self.page_view.selection
        if self._session is None or not self._one_page(selection):
            return False
        self.page_view.commit_pending_move()
        selection = self.page_view.selection
        if not self._one_page(selection):
            return False
        index = selection[0].page
        current = placement.opacity_of(self._session, selection)

        def preview(opacity: float) -> None:
            try:
                pix = placement.opacity_preview(self._session, selection, opacity,
                                                self.page_view.render_scale)
            except ObjectError:
                return
            image = QImage(pix.samples, pix.width, pix.height, pix.stride,
                           QImage.Format.Format_RGB888)
            self.page_view.show_page_preview(index, QPixmap.fromImage(image))

        try:
            opacity = self._ask_opacity(current, preview)
        finally:
            self.page_view.clear_page_preview()
        if opacity is None or abs(opacity - current) < 1e-4:
            return False
        try:
            changed = placement.set_opacity(self._session, selection, opacity)
        except ObjectError as exc:
            self._show_error("Can't change the opacity", str(exc))
            return False
        self._after_edit(None)
        self.page_view.set_selection(changed)
        self.statusBar().showMessage(f"Opacity {round(opacity * 100)}%", 4000)
        return True

    def arrange(self, where: str) -> bool:
        """Arrange ▸ Bring to Front / Forward, Send Backward / to Back."""
        selection = self.page_view.selection
        if self._session is None or not self._one_page(selection):
            return False
        self.page_view.commit_pending_move()
        selection = self.page_view.selection
        try:
            arranged = placement.arrange(self._session, selection, where)
        except ObjectError as exc:
            self.statusBar().showMessage(str(exc), 4000)
            return False
        self._after_edit(None)
        self.page_view.set_selection(arranged)
        self.statusBar().showMessage(self._session.undo_label, 3000)
        return True

    # ----------------------------------------------------------------- shapes

    def set_tool(self, tool: str, sticky: bool = False) -> None:
        """Choose a shape tool ("" to select objects). ``sticky``: keep it after a
        shape is drawn (until Esc or another tool)."""
        if tool and (self._session is None or self._editing is not None):
            tool = ""
        self.page_view.commit_pending_move()
        self._sticky_tool = bool(tool) and sticky
        self.page_view.set_tool(tool)
        self._on_tool_changed(tool)

    def _on_tool_changed(self, tool: str) -> None:
        if not tool:
            self._sticky_tool = False
        self.tool_actions.get(tool, self.select_tool_action).setChecked(True)
        self._update_style_controls()
        if tool:
            kept = " (kept: double-clicked)" if self._sticky_tool else ""
            if tool == "text":
                self.statusBar().showMessage(
                    f"Click on the page for a line of text, or drag a box for text that "
                    f"wraps; Esc to stop{kept}")
            else:
                self.statusBar().showMessage(
                    f"Drag on the page to draw: Shift for a square, circle or 15° steps, "
                    f"Alt from the centre, Esc to stop{kept}")

    def _shape_for_tool(self, tool: str, p0, p1) -> S.Shape:
        """The shape ``tool`` draws between two displayed points, in the current style."""
        kind = TOOLS[tool][0]
        style = self._shape_style
        if kind == S.LINE:
            heads = (style.heads if style.heads != "none" else "end") \
                if tool == "arrow" else "none"
            style = S.Style(stroke=style.stroke or (0.0, 0.0, 0.0), fill=None,
                            width=style.width, dash=style.dash, radius=style.radius,
                            heads=heads)
        else:
            if style.stroke is None and style.fill is None:
                style = S.Style(**{**style.__dict__, "stroke": (0.0, 0.0, 0.0)})
            style = S.Style(**{**style.__dict__, "heads": "none"})
        return S.Shape(kind, tuple(p0), tuple(p1), style)

    def draw_shape(self, index: int, tool: str, p0, p1) -> bool:
        """Draw the shape the page view's tool made, select it, and go back to
        selecting (unless the tool is kept)."""
        if self._session is None or tool not in TOOLS:
            return False
        shape = self._shape_for_tool(tool, p0, p1)
        try:
            drawn = drawing.draw_shape(self._session, index, shape)
        except ObjectError as exc:
            self._show_error("Can't draw the shape", str(exc))
            return False
        if not self._sticky_tool:
            self.set_tool("")
        self._after_edit(None)
        self.page_view.set_selection(drawn)
        box = shape.box
        self.statusBar().showMessage(
            f"{self._session.undo_label}: {_size_text(box.width, box.height)}", 4000)
        return True

    def move_shape_ends(self, target: PageObject, p0, p1) -> bool:
        """A line's end handle was dragged."""
        if self._session is None:
            return False
        try:
            moved = drawing.move_ends(self._session, target, tuple(p0), tuple(p1))
        except ObjectError as exc:
            self._show_error("Can't change the line", str(exc))
            self.page_view.reload(None)
            return False
        self._after_edit(None)
        self.page_view.set_selection(moved)
        return True

    def _selected_shapes(self) -> list[PageObject]:
        return [o for o in self.page_view.selection if o.shape is not None]

    def _update_style_controls(self) -> None:
        """Show the selected shape's style, or the style of the next shape."""
        shapes = self._selected_shapes() if self._session is not None else []
        if shapes:
            self.style_controls.set_style(shapes[0].shape.style)
            self.style_controls.set_context({o.shape.kind for o in shapes})
            return
        tool = self.page_view.tool
        self.style_controls.set_style(self._shape_style)
        self.style_controls.set_context({TOOLS[tool][0]} if tool in TOOLS else set())

    def _style_edited(self, name: str, value) -> None:
        """A style control changed: restyle the selected shapes, or set the style of
        the next shape (remembered)."""
        self._apply_style({name: value})

    def _apply_style(self, changes: dict) -> bool:
        if not changes:
            return False
        shapes = self._selected_shapes() if self._session is not None else []
        if shapes and self._editing is None:
            self.page_view.commit_pending_move()
            shapes = self._selected_shapes()
            others = [o for o in self.page_view.selection if o.shape is None]
            try:
                changed = drawing.restyle(self._session, shapes, **changes)
            except ObjectError as exc:
                self._show_error("Can't change the shape", str(exc))
                self._update_style_controls()
                return False
            self._after_edit(None)
            self.page_view.set_selection(others + changed)
            self.statusBar().showMessage(self._session.undo_label, 3000)
            return True
        style = self._shape_style.__dict__ | changes
        self._shape_style = S.Style.from_dict(style)
        self._settings.setValue("shape_style", self._shape_style.to_json())
        self._settings.setValue("shape_recent_colors", json.dumps(self._recent_colors))
        self._update_style_controls()
        self.statusBar().showMessage("Style of the next shape changed", 3000)
        return True

    def shape_style_dialog(self) -> bool:
        """Format ▸ Shape Style: the selected shapes' style, or the next shape's."""
        if self._session is None:
            return False
        self.page_view.commit_pending_move()
        shapes = self._selected_shapes()
        style = shapes[0].shape.style if shapes else self._shape_style
        changes = self._ask_shape_style(style, {o.shape.kind for o in shapes})
        if not changes:
            return False
        return self._apply_style(changes)

    def _ask_shape_style(self, style: S.Style, kinds: set[str]) -> dict | None:
        dialog = ShapeStyleDialog(style, kinds, self._recent_colors, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.changes

    @staticmethod
    def _one_page(selection) -> bool:
        return bool(selection) and len({o.page for o in selection}) == 1

    def _update_object_actions(self) -> None:
        selection = self.page_view.selection if self._session is not None else []
        free = self._editing is None
        self.image_size_action.setEnabled(free and self.page_view.resizable is not None)
        self.opacity_action.setEnabled(free and self._one_page(selection))
        for action in self.arrange_actions.values():
            action.setEnabled(free and self._one_page(selection))

    def _update_arrange_actions(self) -> None:
        """Grey out the moves that wouldn't change anything (when a menu opens)."""
        self._update_object_actions()
        selection = self.page_view.selection
        if self._session is None or self._editing is not None or \
                not self._one_page(selection):
            return
        try:
            possible = placement.arrange_options(self._session, selection)
        except ObjectError:
            possible = set()
        for where, action in self.arrange_actions.items():
            action.setEnabled(where in possible)

    def copy_selection(self) -> bool:
        selection = self.page_view.selection
        if not selection or self._session is None:
            return False
        try:
            fragment = placement.copy_objects(self._session, selection)
        except ObjectError as exc:
            self._show_error("Can't copy", str(exc))
            return False
        self._put_on_clipboard(fragment)
        self.statusBar().showMessage(
            f"Copied {objects.delete_label(selection).removeprefix('Delete ')}", 3000)
        return True

    def cut_selection(self) -> bool:
        selection = self.page_view.selection
        if not selection or self._session is None:
            return False
        try:
            fragment = placement.cut_objects(self._session, selection)
        except ObjectError as exc:
            self._show_error("Can't cut", str(exc))
            return False
        self._put_on_clipboard(fragment)
        self._after_edit(None)
        self.statusBar().showMessage(self._session.undo_label.replace("Cut", "Cut", 1), 3000)
        return True

    def _put_on_clipboard(self, fragment: placement.Fragment) -> None:
        """Our own format (for pasting here or in another Palimpsest window), the text
        and a picture of the objects (for other applications)."""
        mime = QMimeData()
        data = fragment.to_bytes()
        mime.setData(placement.MIME_TYPE, QByteArray(data))
        if fragment.text:
            mime.setText(fragment.text)
        picture = placement.fragment_image(fragment)
        if picture is not None:
            mime.setData("image/png", QByteArray(picture))
        self._clipboard_fragment = fragment
        self._clipboard_bytes = data
        QApplication.clipboard().setMimeData(mime)
        self._update_paste_action()

    def _clipboard_content(self):
        """("fragment", Fragment) / ("image", png bytes) / ("text", str) / None."""
        mime = QApplication.clipboard().mimeData()
        if mime is None:
            return None
        if mime.hasFormat(placement.MIME_TYPE):
            data = bytes(mime.data(placement.MIME_TYPE).data())
            if self._clipboard_fragment is not None and data == getattr(
                    self, "_clipboard_bytes", None):
                return "fragment", self._clipboard_fragment   # keeps the paste count
            try:
                return "fragment", placement.Fragment.from_bytes(data)
            except (ValueError, KeyError, TypeError):
                return None
        if mime.hasImage():
            image = mime.imageData()
            if image is not None and not image.isNull():
                buffer = QBuffer()
                buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                image.save(buffer, "PNG")
                return "image", bytes(buffer.data().data())
        if mime.hasText() and mime.text().strip():
            return "text", mime.text()
        return None

    def paste(self, at=None) -> bool:
        """Paste onto the current page: at ``at`` or the right-clicked point if given,
        else where the objects were copied from (stepped aside over the originals)."""
        if self._session is None:
            return False
        content = self._clipboard_content()
        if content is None:
            self.statusBar().showMessage("Nothing to paste: copy objects, an image or "
                                         "text first", 4000)
            return False
        index = self.page_view.current_page
        point = self.page_view.context_point
        if at is None and point is not None:
            index, at = point[0], (point[1].x(), point[1].y())
        kind, value = content
        if kind == "text":
            return self._paste_text(index, value, at)
        try:
            if kind == "fragment":
                offset = placement.paste_offset(self._session, index, value, at)
                pasted = placement.paste(self._session, index, value, offset)
            else:
                pasted = placement.paste_image(self._session, index, value, at)
        except ObjectError as exc:
            self._show_error("Can't paste", str(exc))
            return False
        self._after_edit(None)
        self.page_view.set_selection(pasted)
        self.statusBar().showMessage(self._session.undo_label, 3000)
        return True

    def _paste_text(self, index: int, text: str, at=None) -> bool:
        """Plain text from another application: new text in the last-used style,
        centred on ``at`` or on the middle of what the view shows of the page."""
        if at is None:
            at = self.page_view.visible_centre(index)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            pasted = new_text.paste_text(self._session, index, text, self._text_format,
                                         align=self._text_align, centre=at)
        except text_edit.TextEditError as exc:
            QApplication.restoreOverrideCursor()
            self._show_error("Can't paste", str(exc))
            return False
        except BaseException:
            QApplication.restoreOverrideCursor()
            raise
        QApplication.restoreOverrideCursor()
        self._after_edit(None)
        self.page_view.set_selection(pasted)
        self.statusBar().showMessage(self._session.undo_label, 3000)
        return True

    def _update_paste_action(self) -> None:
        mime = QApplication.clipboard().mimeData()
        can = bool(mime is not None and (mime.hasFormat(placement.MIME_TYPE)
                                         or mime.hasImage() or mime.hasText()))
        self.paste_action.setEnabled(self._session is not None and can
                                     and self._editing is None)

    def delete_selection(self) -> None:
        selection = self.page_view.selection
        if not selection or self._session is None:
            return
        label = objects.delete_label(selection)
        try:
            objects.delete_objects(self._session, selection)
        except ObjectError as exc:
            self._show_error("Can't delete", str(exc))
            return
        self._after_edit(None)
        self.statusBar().showMessage(label.replace("Delete", "Deleted", 1), 3000)

    def delete_everywhere(self) -> None:
        """Delete the selected objects and identical ones on every other page."""
        selection = self.page_view.selection
        if not selection or self._session is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            matches: list[objects.PageObject] = []
            for obj in selection:
                matches += [m for m in objects.matching_objects(self._session, obj)
                            if m not in matches]
            page_count = len({m.page for m in matches})
            label = f"Delete {len(matches)} objects on {pages.pages_label(page_count)}"
            if len(selection) == 1:
                label = (f"Delete {selection[0].kind.value} on "
                         f"{pages.pages_label(page_count)}")
            objects.delete_objects(self._session, matches, label)
        except ObjectError as exc:
            QApplication.restoreOverrideCursor()
            self._show_error("Can't delete", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self._after_edit(None)
        self.statusBar().showMessage(label.replace("Delete", "Deleted", 1), 3000)

    def remove_watermarks(self) -> None:
        """Detect watermarks, let the user review them, remove the chosen ones."""
        if self._session is None:
            return
        candidates = self._detect_watermarks()
        if candidates is None:
            return
        if not candidates:
            self._show_info(
                "No watermarks found",
                "No watermarks were detected.\n\nTip: select a watermark on the page and "
                "use Edit ▸ Delete on All Pages (Shift+Del).")
            return
        chosen = self._review_watermarks(candidates)
        if not chosen:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            report = watermarks.remove(self._session, chosen)
        finally:
            QApplication.restoreOverrideCursor()
        self._after_edit(None)
        noun = "watermark" if report.removed == 1 else "watermarks"
        self.statusBar().showMessage(f"Removed {report.removed} {noun}", 5000)
        if report.skipped:
            self._show_info("Some watermarks were left in place", "\n".join(report.skipped))

    def _detect_watermarks(self) -> list[watermarks.Candidate] | None:
        """Run detection with a progress dialog. None if cancelled."""
        count = self._session.page_count
        dialog = QProgressDialog("Looking for watermarks…", "Cancel", 0, count, self)
        dialog.setWindowTitle("Remove Watermarks")
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(400)

        class Cancelled(Exception):
            pass

        def progress(done: int, total: int) -> None:
            dialog.setValue(done)
            QApplication.processEvents()
            if dialog.wasCanceled():
                raise Cancelled

        try:
            return watermarks.detect(self._session, progress)
        except Cancelled:
            return None
        finally:
            dialog.reset()
            dialog.deleteLater()

    def _review_watermarks(self, candidates: list[watermarks.Candidate]
                           ) -> list[watermarks.Candidate] | None:
        dialog = WatermarkDialog(self._session, candidates, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.chosen()

    def _on_selection_changed(self) -> None:
        selection = self.page_view.selection
        editing = self._editing is not None
        for action in self.selection_actions:
            action.setEnabled(bool(selection) and not editing)
        self.edit_text_action.setEnabled(not editing and len(selection) == 1
                                         and selection[0].kind is Kind.TEXT)
        self.edit_paragraph_action.setEnabled(
            not editing and bool(selection) and all(o.kind is Kind.TEXT for o in selection))
        self._update_object_actions()
        self._update_style_controls()
        if not selection:
            if not self.page_view.tool:
                self.statusBar().clearMessage()
            return
        if len(selection) == 1:
            obj = selection[0]
            message = obj.description
            if obj.kind is Kind.IMAGE and obj.xref:
                count = len({m.page for m in objects.matching_objects(self._session, obj)})
                if count > 1:
                    message += f" — appears on {count} pages"
        else:
            message = f"{len(selection)} objects selected"
        self.statusBar().showMessage(message)

    def target_pages(self) -> list[int]:
        """Pages an action applies to: the thumbnail selection, else the current page."""
        selected = self.thumbnails.selected_pages()
        if selected:
            return selected
        current = self.page_view.current_page
        return [current] if current >= 0 else []

    def delete_pages(self) -> None:
        targets = self.target_pages()
        if not self._run(lambda: pages.delete_pages(self._session, targets)):
            return
        self._after_edit(min(targets[0], self._session.page_count - 1))

    def rotate_pages(self, degrees: int) -> None:
        targets = self.target_pages()
        if self._run(lambda: pages.rotate_pages(self._session, targets, degrees)):
            self._after_edit(None, select=targets)

    def move_pages_to(self, rows: list[int], target: int) -> None:
        result: list[int] = []
        if self._run(lambda: result.extend(pages.move_pages(self._session, rows, target))):
            self._after_edit(result[0], select=result)

    def move_pages_by(self, step: int) -> None:
        """Move the target pages one position up (-1) or down (+1)."""
        targets = self.target_pages()
        if not targets:
            return
        if step < 0:
            insertion = max(0, targets[0] - 1)
        else:
            insertion = min(self._session.page_count, targets[-1] + 2)
        self.move_pages_to(targets, insertion)

    def insert_pages_dialog(self) -> None:
        path = self._ask_open_path("Insert Pages from File")
        if not path:
            return
        targets = self.target_pages()
        at = targets[-1] + 1 if targets else self._session.page_count
        self.insert_pages_from([Path(path)], at)

    def insert_pages_from(self, paths: list[Path], at: int) -> None:
        """Insert all pages of each PDF in ``paths``, in order, before position ``at``."""
        if self._session is None:
            return
        inserted: list[int] = []
        for path in paths:
            position = at + len(inserted)
            result = self._open_with_password(
                path, lambda pw, p=path, pos=position:
                    pages.insert_from_file(self._session, p, pos, pw))
            if result is None:
                break
            inserted.extend(result)
        if inserted:
            self._after_edit(inserted[0], select=inserted)

    def extract_pages_dialog(self) -> None:
        targets = self.target_pages()
        if not targets:
            return
        stem = self._session.path.stem
        suggestion = self._session.path.with_name(f"{stem} (pages).pdf")
        path = self._ask_save_path(f"Extract {pages.pages_label(len(targets))}", suggestion)
        if not path:
            return
        try:
            pages.extract_pages(self._session, targets, path)
        except (SaveError, PageError) as exc:
            self._show_error("Extract failed", str(exc))
            return
        self.statusBar().showMessage(
            f"Extracted {pages.pages_label(len(targets))} to {Path(path).name}", 3000)

    def _run(self, operation: Callable[[], object]) -> bool:
        """Run a page operation, reporting PageErrors. True on success."""
        if self._session is None:
            return False
        try:
            operation()
        except PageError as exc:
            self._show_error("Can't do that", str(exc))
            return False
        return True

    def _after_edit(self, focus_page: int | None, select: list[int] | None = None) -> None:
        """Refresh views after the document changed."""
        self.thumbnails.reload()
        self.page_view.reload(focus_page)
        if select:
            current = focus_page if focus_page is not None else select[0]
            self.thumbnails.select_pages(select, current)
        self._update_ui()

    # Overridable hooks (tests replace these to avoid modal dialogs).

    def _ask_password(self, path: Path, wrong: bool) -> str | None:
        prompt = ("Wrong password. Try again:" if wrong
                  else f"{path.name} is protected. Enter its password:")
        text, ok = QInputDialog.getText(self, "Password required", prompt,
                                        QLineEdit.EchoMode.Password)
        return text if ok else None

    def _ask_image_path(self) -> str | None:
        recent = self._recent_files()
        start = str(Path(recent[0]).parent) if recent else ""
        path, _ = QFileDialog.getOpenFileName(self, "Insert Image", start, image_filter())
        return path or None

    def _ask_image_size(self, width: float, height: float) -> tuple[float, float] | None:
        dialog = ImageSizeDialog(width, height,
                                 str(self._settings.value("image_size_unit", "mm")), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        self._settings.setValue("image_size_unit", dialog.unit)
        return dialog.size

    def _ask_opacity(self, opacity: float, preview) -> float | None:
        dialog = OpacityDialog(opacity, preview, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.opacity

    def _ask_open_path(self, title: str) -> str | None:
        recent = self._recent_files()
        start = str(Path(recent[0]).parent) if recent else ""
        path, _ = QFileDialog.getOpenFileName(self, title, start, PDF_FILTER)
        return path or None

    def _ask_save_path(self, title: str, suggestion: Path) -> str | None:
        path, _ = QFileDialog.getSaveFileName(self, title, str(suggestion), PDF_FILTER)
        if path and not path.lower().endswith(".pdf"):
            path += ".pdf"
        return path or None

    def _ask_save_signed(self, name: str, overwriting: bool) -> bool:
        text = (f"“{name}” is digitally signed. Saving changes makes its signature "
                "invalid: the document will no longer verify as signed.")
        if overwriting:
            text += "\n\nTo keep the signed original, cancel and use File ▸ Save As."
        box = QMessageBox(QMessageBox.Icon.Warning, "Signed document", text,
                          QMessageBox.StandardButton.Save
                          | QMessageBox.StandardButton.Cancel, self)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Save

    def _ask_save_changes(self, name: str) -> str:
        """Return "save", "discard" or "cancel"."""
        box = QMessageBox(QMessageBox.Icon.Warning, "Unsaved changes",
                          f"Save changes to {name} before closing?",
                          QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                          | QMessageBox.StandardButton.Cancel, self)
        box.setDefaultButton(QMessageBox.StandardButton.Save)
        answer = box.exec()
        return {QMessageBox.StandardButton.Save: "save",
                QMessageBox.StandardButton.Discard: "discard"}.get(
                    QMessageBox.StandardButton(answer), "cancel")

    def _show_info(self, title: str, message: str) -> None:
        QMessageBox.information(self, title, message)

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
        mime = event.mimeData()
        if pdf_paths_from_mime(mime) or (self._session is not None
                                         and image_paths_from_mime(mime)):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = pdf_paths_from_mime(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self.open_file(paths[0])
            return
        images = image_paths_from_mime(event.mimeData())
        if images and self._session is not None:
            event.acceptProposedAction()
            self._insert_dropped_images(images, event.position().toPoint())

    # -------------------------------------------------------------- UI state

    def _update_ui(self) -> None:
        session = self._session
        has_doc = session is not None
        for action in self.document_actions:
            action.setEnabled(has_doc)
        self.page_box.setEnabled(has_doc)
        self.zoom_box.setEnabled(has_doc)

        self.save_action.setEnabled(has_doc and session.modified)
        self.undo_action.setEnabled(has_doc and (session.can_undo
                                                 or self.page_view.is_moving))
        self.redo_action.setEnabled(has_doc and session.can_redo)
        self.undo_action.setText(f"&Undo {session.undo_label}" if has_doc and session.can_undo
                                 else "&Undo")
        self.redo_action.setText(f"&Redo {session.redo_label}" if has_doc and session.can_redo
                                 else "&Redo")
        self.delete_pages_action.setEnabled(has_doc and session.page_count > 1)
        for action in self.selection_actions:
            action.setEnabled(has_doc and bool(self.page_view.selection))
        selection = self.page_view.selection if has_doc else []
        self.edit_text_action.setEnabled(len(selection) == 1
                                         and selection[0].kind is Kind.TEXT)
        self.edit_paragraph_action.setEnabled(
            bool(selection) and all(o.kind is Kind.TEXT for o in selection))
        self._update_paste_action()
        self._update_object_actions()
        self.insert_image_action.setEnabled(has_doc and self._editing is None)
        self.add_text_here_action.setEnabled(has_doc and self._editing is None)
        for action in self.draw_actions:
            action.setEnabled(has_doc and self._editing is None)
        self.style_controls.setEnabled(has_doc and self._editing is None)
        if (not has_doc or self._editing is not None) and self.page_view.tool:
            self.set_tool("")
        for action in self.format_actions:
            action.setEnabled(self._editing is not None)
        if self._editing is not None:
            # Keys belong to the editor: Del, Ctrl+A, Ctrl+Z, Ctrl+V work on the text.
            for action in (*self.selection_actions, self.select_all_action,
                           self.undo_action, self.redo_action, self.edit_text_action,
                           self.edit_paragraph_action, self.paste_action):
                action.setEnabled(False)

        count = self.page_view.page_count
        self.page_box.blockSignals(True)
        self.page_box.setMaximum(max(count, 1))
        self.page_box.blockSignals(False)
        self.page_count_label.setText(f" of {count} ")
        if has_doc:
            self.setWindowTitle(f"{session.path.name}[*] — {APP_NAME}")
            self.setWindowModified(session.modified)
        else:
            self.setWindowTitle(APP_NAME)
            self.setWindowModified(False)
        self._update_page_controls(self.page_view.current_page)
        self._update_zoom_box()

    def _on_current_page_changed(self, index: int) -> None:
        if self.page_view.page_count and index >= 0:
            self.thumbnails.set_current_page(index)
        self._update_page_controls(index)

    def _update_page_controls(self, index: int) -> None:
        count = self.page_view.page_count
        if count and index >= 0:
            self.page_box.blockSignals(True)
            self.page_box.setValue(index + 1)
            self.page_box.blockSignals(False)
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


def _size_text(width: float, height: float) -> str:
    """A size in points and millimetres, for the status bar."""
    mm = 25.4 / 72
    return f"{width:.1f} × {height:.1f} pt ({width * mm:.1f} × {height * mm:.1f} mm)"
