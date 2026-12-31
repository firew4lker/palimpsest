"""Inline editors placed exactly over PDF text.

``TextOverlay`` edits one line: a borderless single-line QTextEdit inside a
QGraphicsProxyWidget, a child of the page item, so it scrolls and zooms with the page.
It is rotated to the line's direction and uses the closest Qt font at the line's size,
colour, spacing and horizontal scale. Its background is slightly see-through, so the
original text shows faintly beneath. Enter or clicking elsewhere commits; Escape
cancels.

``ParagraphOverlay`` does the same for a whole paragraph, with an editor that wraps at
the paragraph's width and honours its alignment, first-line indent and line height.
Enter: new paragraph, Ctrl+Enter: apply.

Both editors are rich text: each character shows its own font, size, colour, bold,
italic, underline and strikethrough, and ``formats`` reports them for the edit
(``formatting.Format``). A formatting bar above the editor changes the selection (or
the format of the text typed next). A small label above the editor tells which fonts
the edit will use and whether the line got longer.
"""

from __future__ import annotations

import math
import sys

import pymupdf
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction, QColor, QFont, QFontMetricsF, QKeyEvent, QKeySequence, QTextBlockFormat,
    QTextCharFormat, QTextCursor, QTextFormat, QTransform,
)
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QGraphicsItem, QGraphicsObject, QGraphicsProxyWidget, QLabel,
    QTextEdit,
)

from palimpsest.core import fonts
from palimpsest.core.formatting import Format, describe, line_formats, paragraph_formats
from palimpsest.core.paragraph import Paragraph, ParagraphPlan
from palimpsest.core.text_edit import Line, Plan
from palimpsest.ui.format_bar import FormatBar

EDITOR_BACKGROUND = QColor(255, 255, 255, 215)
FRAME = QColor(30, 120, 255)
INFO_SIZE = 8.0           # points

_USER = int(QTextFormat.Property.UserProperty.value)
PROP_FAMILY, PROP_SIZE, PROP_COLOR = _USER + 1, _USER + 2, _USER + 3


def qt_font(line: Line, style_index: int, logical_dpi: float) -> QFont:
    st = line.styles[style_index]
    look = fonts.style_of(st.font_name, st.flags)
    font = QFont(fonts.family_of(st.font_name))
    if look.mono:
        font.setStyleHint(QFont.StyleHint.Monospace)
    elif look.serif and "sans" not in st.font_name.lower():
        font.setStyleHint(QFont.StyleHint.Serif)
    else:
        font.setStyleHint(QFont.StyleHint.SansSerif)
    font.setBold(look.bold or st.render == 2)
    font.setItalic(look.italic or st.slant > 0)
    # The widget is drawn 1 px = 1 point; Qt turns points into pixels with the DPI.
    font.setPointSizeF(max(1.0, st.size) * 72 / logical_dpi)
    if abs(st.hscale - 1) > 0.01:
        font.setStretch(max(1, min(4000, round(st.hscale * 100))))
    if st.spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, st.spacing)
    if st.word_spacing:
        font.setWordSpacing(st.word_spacing)
    font.setKerning(False)
    if sys.platform == "win32":
        # Hinting there rounds letter widths to whole pixels, which shows as uneven gaps.
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return font


# ============================================================ character formats

def _rgb(value: int) -> QColor:
    return QColor((value >> 16) & 255, (value >> 8) & 255, value & 255)


def char_format(fmt: Format, base: QFont, dpi: float) -> QTextCharFormat:
    """A Qt character format showing ``fmt``; ``base`` carries the style's spacing."""
    font = QFont(base)
    font.setFamilies([fmt.family])
    font.setBold(fmt.bold)
    font.setItalic(fmt.italic)
    font.setPointSizeF(max(1.0, fmt.size) * 72 / dpi)
    font.setUnderline(fmt.underline)
    font.setStrikeOut(fmt.strike)
    cf = QTextCharFormat()
    cf.setFont(font)
    cf.setForeground(_rgb(fmt.color))
    cf.setProperty(PROP_FAMILY, fmt.family)
    cf.setProperty(PROP_SIZE, float(fmt.size))
    cf.setProperty(PROP_COLOR, int(fmt.color))
    return cf


def format_of(cf: QTextCharFormat) -> Format | None:
    """The PDF format a Qt character format shows (None: plain text put in by code)."""
    if not cf.hasProperty(PROP_FAMILY):
        return None
    weight = cf.fontWeight()
    weight = weight if isinstance(weight, int) else weight.value
    return Format(family=str(cf.property(PROP_FAMILY)), bold=weight >= 600,
                  italic=cf.fontItalic(), size=round(float(cf.property(PROP_SIZE)), 2),
                  color=int(cf.property(PROP_COLOR)), underline=cf.fontUnderline(),
                  strike=cf.fontStrikeOut())


def _changed(cf: QTextCharFormat, fallback: Format, dpi: float, **changes) -> QTextCharFormat:
    """``cf`` with ``changes`` (Format fields) applied."""
    new = QTextCharFormat(cf)
    fmt = format_of(cf) or fallback
    if "family" in changes:
        new.setFontFamilies([changes["family"]])
        new.setProperty(PROP_FAMILY, changes["family"])
    elif not new.hasProperty(PROP_FAMILY):
        new.setProperty(PROP_FAMILY, fmt.family)
    if "size" in changes:
        new.setFontPointSize(max(1.0, changes["size"]) * 72 / dpi)
        new.setProperty(PROP_SIZE, float(changes["size"]))
    elif not new.hasProperty(PROP_SIZE):
        new.setProperty(PROP_SIZE, float(fmt.size))
    if "color" in changes:
        new.setForeground(_rgb(changes["color"]))
        new.setProperty(PROP_COLOR, int(changes["color"]))
    elif not new.hasProperty(PROP_COLOR):
        new.setProperty(PROP_COLOR, int(fmt.color))
    if "bold" in changes:
        new.setFontWeight(QFont.Weight.Bold if changes["bold"] else QFont.Weight.Normal)
    if "italic" in changes:
        new.setFontItalic(changes["italic"])
    if "underline" in changes:
        new.setFontUnderline(changes["underline"])
    if "strike" in changes:
        new.setFontStrikeOut(changes["strike"])
    return new


class _Formatting:
    """Rich-text editing shared by the overlays: needs ``editor`` (a QTextEdit),
    ``_dpi``, ``_fallback`` (format for unformatted text) and ``bar``."""

    editor: QTextEdit
    bar: FormatBar | None = None
    _dpi: float
    _fallback: Format
    _initial: list

    def _fill(self, runs) -> None:
        """Put ``runs`` [(text, Format, base QFont)] in the editor."""
        document = self.editor.document()
        document.blockSignals(True)
        self.editor.clear()
        cursor = QTextCursor(document)
        for text, fmt, base in runs:
            cf = char_format(fmt, base, self._dpi)
            parts = text.split("\n")
            for k, part in enumerate(parts):
                if k:
                    cursor.insertBlock(QTextBlockFormat(), cf)
                if part:
                    cursor.insertText(part, cf)
        if runs:
            self.editor.setCurrentCharFormat(char_format(runs[0][1], runs[0][2], self._dpi))
        document.blockSignals(False)
        self._initial = self.formats

    @property
    def formats(self) -> list[Format | None]:
        """One format per character of ``text`` (None for line breaks, and for text put
        in by code without a format)."""
        out: list[Format | None] = []
        block = self.editor.document().begin()
        first = True
        while block.isValid():
            if not first:
                out.append(None)
            first = False
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                if fragment.isValid():
                    out += [format_of(fragment.charFormat())] * len(fragment.text())
                it += 1
            block = block.next()
        return out

    @property
    def formats_changed(self) -> bool:
        return self.formats != self._initial

    def format_at_cursor(self) -> Format | None:
        return format_of(self.editor.currentCharFormat()) or self._fallback

    def _selection_formats(self) -> list[Format]:
        cursor = self.editor.textCursor()
        if not cursor.hasSelection():
            return [self.format_at_cursor()]
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        formats = self.formats
        text = self.editor.toPlainText()
        chosen = [formats[i] or self._fallback for i in range(start, min(end, len(formats)))
                  if text[i] != "\n"]
        return chosen or [self.format_at_cursor()]

    def toggle(self, kind: str) -> None:
        """Bold, italic, underline or strike on the selection: off if all of it has it."""
        on = not all(getattr(f, kind) for f in self._selection_formats())
        self.apply(**{kind: on})

    def apply(self, **changes) -> None:
        """Change the selected text (or the format typed next) by Format fields."""
        cursor = self.editor.textCursor()
        if not cursor.hasSelection():
            self.editor.setCurrentCharFormat(
                _changed(self.editor.currentCharFormat(), self._fallback, self._dpi,
                         **changes))
        else:
            start, end = cursor.selectionStart(), cursor.selectionEnd()
            pos = start
            edit = QTextCursor(self.editor.document())
            edit.beginEditBlock()
            while pos < end:
                edit.setPosition(pos)
                edit.setPosition(pos + 1, QTextCursor.MoveMode.KeepAnchor)
                cf = edit.charFormat()
                # Extend over characters with the same format.
                stop = pos + 1
                probe = QTextCursor(self.editor.document())
                while stop < end:
                    probe.setPosition(stop)
                    probe.setPosition(stop + 1, QTextCursor.MoveMode.KeepAnchor)
                    if probe.charFormat() != cf:
                        break
                    stop += 1
                edit.setPosition(pos)
                edit.setPosition(stop, QTextCursor.MoveMode.KeepAnchor)
                edit.setCharFormat(_changed(cf, self._fallback, self._dpi, **changes))
                pos = stop
            edit.endEditBlock()
            # Typing next continues in the new format.
            self.editor.setCurrentCharFormat(
                _changed(self.editor.currentCharFormat(), self._fallback, self._dpi,
                         **changes))
        self._sync_bar()
        self._format_applied()

    def _format_applied(self) -> None:
        """After a format change (the overlays refit and report it)."""

    def choose_color(self) -> None:
        current = self.format_at_cursor()
        color = self.ask_color(_rgb(current.color))
        if color is not None and color.isValid():
            self.apply(color=(color.red() << 16) | (color.green() << 8) | color.blue())
        self.focus()

    def ask_color(self, initial: QColor) -> QColor | None:
        """The colour dialog (tests replace this)."""
        return QColorDialog.getColor(initial, QApplication.activeWindow(), "Text Colour")

    # ---------------------------------------------------------------- the bar

    def _make_bar(self, families, alignment: bool = False) -> None:
        if families is None:
            return
        self.bar = FormatBar(*families, alignment=alignment)
        self._bar_proxy = QGraphicsProxyWidget(self)  # type: ignore[arg-type]
        self._bar_proxy.setWidget(self.bar)
        self._bar_proxy.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self._bar_proxy.setZValue(5)
        self.bar.toggled.connect(lambda kind, _on: (self.toggle(kind), self.focus()))
        self.bar.familyChosen.connect(lambda name: (self.apply(family=name), self.focus()))
        self.bar.sizeChosen.connect(lambda size: (self.apply(size=size), self.focus()))
        self.bar.colorRequested.connect(self.choose_color)
        self.editor.cursorPositionChanged.connect(self._sync_bar)
        self.editor.selectionChanged.connect(self._sync_bar)
        self._sync_bar()

    def _place_bar(self) -> None:
        """Put the bar just above the editor and its note as they appear on screen.

        The bar is never rotated or scaled (it ignores transformations), while the
        editor follows the line's direction. So it goes above the top-left of the
        editor's on-screen bounds: for a straight line that is the editor's own corner;
        for a slanted one, a corner in the editor's own (rotated) frame would put the
        level bar across the text."""
        if self.bar is None:
            return
        self.bar.adjustSize()
        box = self.proxy.mapRectToScene(self.proxy.boundingRect())
        if self.info.isVisible():
            box |= self.info_proxy.mapRectToScene(self.info_proxy.boundingRect())
        self._bar_proxy.setPos(self.mapFromScene(box.topLeft()))
        self._bar_proxy.setTransform(QTransform.fromTranslate(0, -self.bar.height() - 3))

    def _sync_bar(self) -> None:
        if self.bar is not None:
            formats = self._selection_formats()
            shown = formats[0]
            for kind in ("bold", "italic", "underline", "strike"):
                shown = _with(shown, kind, all(getattr(f, kind) for f in formats))
            self.bar.show_format(shown)

    def bar_has_focus(self) -> bool:
        """Whether focus went to the bar (the size field, or the bar's proxy itself when
        a button is pressed: the buttons take no focus, but the proxy does). Then the edit
        goes on; for a button, the editor gets the focus back."""
        if self.bar is None:
            return False
        focus = QApplication.focusWidget()
        if focus is not None and (focus is self.bar or self.bar.isAncestorOf(focus)):
            return True
        scene = self._bar_proxy.scene()
        if scene is not None and scene.focusItem() is self._bar_proxy:
            QTimer.singleShot(0, self._refocus)
            return True
        return False

    def _refocus(self) -> None:
        """Give the editor focus back after a click on one of the bar's buttons."""
        if self._done:
            return
        focus = QApplication.focusWidget()
        if focus is None or not (focus is self.bar or self.bar.isAncestorOf(focus)):
            self.focus()


def _with(fmt: Format, kind: str, value: bool) -> Format:
    from dataclasses import replace
    return replace(fmt, **{kind: value})


# ===================================================================== a line

FORMAT_KEYS = {Qt.Key.Key_B: "bold", Qt.Key.Key_I: "italic", Qt.Key.Key_U: "underline"}

def format_key(event: QKeyEvent, format_actions) -> str | QAction | None:
    """The Format action this key press is for, or with no actions (no window) the format
    Ctrl+B, Ctrl+I or Ctrl+U toggles. The editors sit in graphics proxies, outside the
    window's widgets, so the window's shortcuts don't reach them: the editors trigger the
    actions themselves, with the shortcuts the user chose."""
    if format_actions:
        combo = QKeySequence(event.keyCombination())
        for action in format_actions:
            if action.isEnabled() and any(
                    seq.matches(combo) == QKeySequence.SequenceMatch.ExactMatch
                    for seq in action.shortcuts()):
                return action
        return None
    if event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier == \
            Qt.KeyboardModifier.ControlModifier:
        return FORMAT_KEYS.get(Qt.Key(event.key()))
    return None


class _LineEdit(QTextEdit):
    """A single-line rich-text editor (QLineEdit-like API: text, setText, cursor)."""
    cancelled = Signal()
    finished = Signal()
    focusLost = Signal(object)        # Qt.FocusReason
    formatKey = Signal(str)
    format_actions: list[QAction] = []      # the window's Format actions (page view sets)

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptRichText(False)          # pasted text arrives as plain text
        self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QTextEdit.Shape.NoFrame)
        self.document().setDocumentMargin(0)
        self.setTabChangesFocus(True)

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        self.setPlainText(text.replace("\n", " "))
        self.setCursorPosition(len(self.toPlainText()))

    def cursorPosition(self) -> int:  # noqa: N802
        return self.textCursor().position()

    def setCursorPosition(self, position: int) -> None:  # noqa: N802
        cursor = self.textCursor()
        cursor.setPosition(max(0, min(position, len(self.toPlainText()))))
        self.setTextCursor(cursor)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        kind = format_key(event, self.format_actions)
        if isinstance(kind, QAction):
            kind.trigger()
            event.accept()
            return
        if kind is not None:
            self.formatKey.emit(kind)
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finished.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def insertFromMimeData(self, source) -> None:  # noqa: N802
        if source.hasText():
            self.textCursor().insertText(" ".join(source.text().split("\n")))

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.focusLost.emit(event.reason())


class TextOverlay(_Formatting, QGraphicsObject):
    """The editor, its formatting bar and info label, placed along the line (a child of
    the page item)."""

    committed = Signal(str)
    cancelled = Signal()
    textChanged = Signal(str)

    def __init__(self, line: Line, page: pymupdf.Page, parent: QGraphicsItem,
                 cursor: int | None = None, families=None) -> None:
        QGraphicsObject.__init__(self, parent)
        self.line = line
        self._done = False
        self.setZValue(20)

        # Place our coordinate system on the baseline, x along the text.
        to_display = page.rotation_matrix
        origin = line.origin * to_display
        tip = (line.origin + line.direction) * to_display
        self.setPos(origin.x, origin.y)
        self.setRotation(math.degrees(math.atan2(tip.y - origin.y, tip.x - origin.x)))

        style = line.styles[line.glyphs[0].style]
        self._size = style.size
        self.editor = _LineEdit()
        self.editor.setContentsMargins(0, 0, 0, 0)
        self._dpi = self.editor.logicalDpiY() or 96
        base_font = qt_font(line, line.glyphs[0].style, self._dpi)
        self.editor.setFont(base_font)
        self.editor.setStyleSheet(
            "QTextEdit { border: none; padding: 0px; margin: 0px;"
            f" background: rgba({EDITOR_BACKGROUND.red()}, {EDITOR_BACKGROUND.green()},"
            f" {EDITOR_BACKGROUND.blue()}, {EDITOR_BACKGROUND.alpha()});"
            f" color: {_rgb(style.color).name()}; selection-background-color: #9cc3ff; }}")
        self._fallback = describe(style)
        formats = line_formats(line)
        runs = []
        for g, fmt in zip(line.glyphs, formats):
            if runs and runs[-1][1] == fmt and runs[-1][3] == g.style:
                runs[-1][0] += g.ch
            else:
                runs.append([g.ch, fmt, qt_font(line, g.style, self._dpi), g.style])
        self._fill([(t, f, b) for t, f, b, _s in runs])
        self.editor.setCursorPosition(len(line.text) if cursor is None else cursor)

        self.proxy = QGraphicsProxyWidget(self)
        self.proxy.setWidget(self.editor)
        metrics = QFontMetricsF(base_font)
        self._min_height = max(metrics.height(), (line.ascent + line.descent) * style.size)
        self._old_width = line.end()
        self._fit()

        self.info = QLabel()
        self.info.setStyleSheet("QLabel { background: #fffbe6; color: #333;"
                                " border: 1px solid #d0b44c; padding: 0px 2px; }")
        info_font = QFont(self.info.font())
        info_font.setPointSizeF(INFO_SIZE * 72 / self._dpi)
        self.info.setFont(info_font)
        self.info_proxy = QGraphicsProxyWidget(self)
        self.info_proxy.setWidget(self.info)
        self._make_bar(families)
        self._place_info()

        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.finished.connect(self._commit)
        self.editor.cancelled.connect(self._cancel)
        self.editor.focusLost.connect(self._on_focus_lost)
        self.editor.formatKey.connect(self.toggle)

    # ------------------------------------------------------------- geometry

    def boundingRect(self) -> QRectF:
        return QRectF()

    def paint(self, painter, option, widget=None) -> None:  # the proxies draw everything
        pass

    def _fit(self) -> None:
        """Size the editor to its text and put its baseline on the PDF baseline."""
        document = self.editor.document()
        document.adjustSize()
        width = max(self._old_width, document.idealWidth()) + self._size * 0.6
        layout = document.firstBlock().layout()
        ascent = layout.lineAt(0).ascent() if layout.lineCount() else \
            QFontMetricsF(self.editor.font()).ascent()
        height = max(self._min_height, document.size().height())
        size = (math.ceil(width), math.ceil(height))
        self.editor.setFixedSize(*size)
        # A text edit's proxy keeps the scroll area's minimum size hint unless told.
        self.proxy.setMinimumSize(*size)
        self.proxy.setMaximumSize(*size)
        self.proxy.resize(*size)
        self.proxy.setPos(0, -ascent)

    def _place_info(self) -> None:
        self.info.adjustSize()
        top = self.proxy.pos().y()
        self.info_proxy.setPos(0, top - self.info.height() - 1)
        self._place_bar()

    # ---------------------------------------------------------------- state

    @property
    def text(self) -> str:
        return self.editor.text()

    def focus(self) -> None:
        self.proxy.setFocus(Qt.FocusReason.OtherFocusReason)
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    show_info = True  # False: only problems are shown above the editor

    def show_plan(self, plan: Plan | None, problem: str = "") -> None:
        if problem:
            message = "⚠ " + problem
        elif plan is None or not self.show_info:
            message = ""
        else:
            parts = []
            if plan.substitutes:
                parts.append("⚠ Font substituted: " + ", ".join(plan.substitutes))
            elif not plan.notes:
                parts.append("Original font")
            parts += plan.notes
            if plan.overflow > 0.5:
                parts.append(f"{plan.overflow:.0f} pt longer than before")
            elif plan.fit_factor < 0.999:
                parts.append(f"fitted to {plan.fit_factor:.0%}")
            message = " · ".join(parts)
        self.info.setText(message)
        self.info.setVisible(bool(message))
        self._place_info()

    def _on_text_changed(self) -> None:
        self._fit()
        self._place_info()
        self.textChanged.emit(self.text)

    def _format_applied(self) -> None:
        self._fit()
        self._place_info()

    def _on_focus_lost(self, reason) -> None:
        if reason in (Qt.FocusReason.PopupFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            return
        QTimer.singleShot(0, self._commit_unless_focused)

    def _commit_unless_focused(self) -> None:
        """Focus left the editor: finish the edit, unless it went to the bar or a dialog."""
        if self._done or self.editor.hasFocus() or self.bar_has_focus():
            return
        if QApplication.activeModalWidget() is not None or \
                QApplication.activePopupWidget() is not None:
            return
        self._commit()

    def _commit(self) -> None:
        if self._done:
            return
        self._done = True
        self.committed.emit(self.editor.text())

    def _cancel(self) -> None:
        if self._done:
            return
        self._done = True
        self.cancelled.emit()

    @property
    def finished(self) -> bool:
        return self._done


# ================================================================ paragraphs

class _ParagraphEdit(QTextEdit):
    cancelled = Signal()
    commit = Signal()
    formatKey = Signal(str)
    format_actions: list[QAction] = []      # the window's Format actions (page view sets)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        kind = format_key(event, self.format_actions)
        if isinstance(kind, QAction):
            kind.trigger()
            event.accept()
            return
        if kind is not None:
            self.formatKey.emit(kind)
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and \
                event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.commit.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ParagraphOverlay(_Formatting, QGraphicsObject):
    """A multi-line editor over a paragraph: wraps at the paragraph's width, with its
    alignment, first-line indent and line pitch. Enter starts a new paragraph;
    Ctrl+Enter or a click elsewhere applies; Escape cancels."""

    committed = Signal(str)
    cancelled = Signal()
    textChanged = Signal(str)
    show_info = True

    def __init__(self, para: Paragraph, page: pymupdf.Page, parent: QGraphicsItem,
                 cursor: int | None = None, families=None) -> None:
        QGraphicsObject.__init__(self, parent)
        self.paragraph = para
        self._done = False
        self.setZValue(20)
        line = para.merged
        to_display = page.rotation_matrix
        origin = line.origin * to_display
        tip = (line.origin + line.direction) * to_display
        self.setPos(origin.x, origin.y)
        self.setRotation(math.degrees(math.atan2(tip.y - origin.y, tip.x - origin.x)))

        first_style = line.styles[line.glyphs[0].style]
        self._size = first_style.size
        self.editor = _ParagraphEdit()
        self.editor.setAcceptRichText(False)      # pasted text arrives as plain text
        self.editor.setFrameShape(QTextEdit.Shape.NoFrame)
        self.editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.editor.document().setDocumentMargin(0)
        self._dpi = self.editor.logicalDpiY() or 96
        font = qt_font(line, line.glyphs[0].style, self._dpi)
        font.setWordSpacing(0)          # justified lines' stretching isn't the font's
        self.editor.setFont(font)
        self.editor.setStyleSheet(
            "QTextEdit { border: none; padding: 0px; margin: 0px;"
            f" background: rgba({EDITOR_BACKGROUND.red()}, {EDITOR_BACKGROUND.green()},"
            f" {EDITOR_BACKGROUND.blue()}, {EDITOR_BACKGROUND.alpha()});"
            f" color: {_rgb(first_style.color).name()}; selection-background-color: #9cc3ff; }}")
        self._fallback = describe(first_style)
        self._fill(self._runs(para))
        self._format_blocks()
        text_cursor = self.editor.textCursor()
        text_cursor.setPosition(len(para.text) if cursor is None
                                else max(0, min(cursor, len(para.text))))
        self.editor.setTextCursor(text_cursor)

        self.proxy = QGraphicsProxyWidget(self)
        self.proxy.setWidget(self.editor)
        metrics = QFontMetricsF(font)
        self._left = min(para.starts)
        # Room for the cursor after the longest line, unless that would move the
        # right edge that justified, centred or right-aligned lines are set against.
        room = self._size * 0.6 if para.align.value == "left" else 1.0
        self._width = para.right - self._left + room
        self._pitch = para.pitch
        # The first baseline on the PDF baseline: line height = pitch, text drawn
        # with the font's ascent below the line top, plus the leading split evenly.
        leading = max(0.0, self._pitch - metrics.height())
        self._ascent = metrics.ascent() + leading / 2
        self.proxy.setPos(self._left, -self._ascent)
        self._fit_height()

        self.info = QLabel()
        self.info.setStyleSheet("QLabel { background: #fffbe6; color: #333;"
                                " border: 1px solid #d0b44c; padding: 0px 2px; }")
        info_font = QFont(self.info.font())
        info_font.setPointSizeF(INFO_SIZE * 72 / self._dpi)
        self.info.setFont(info_font)
        self.info_proxy = QGraphicsProxyWidget(self)
        self.info_proxy.setWidget(self.info)
        self._make_bar(families)
        self._place_info()

        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.commit.connect(self._commit)
        self.editor.cancelled.connect(self._cancel)
        self.editor.formatKey.connect(self.toggle)

    def _runs(self, para: Paragraph):
        line = para.merged
        formats = paragraph_formats(para)
        runs: list[list] = []
        style = line.glyphs[0].style
        for ch, src, fmt in zip(para.text, para.sources, formats):
            if src is not None:
                style = line.glyphs[src].style
            if runs and runs[-1][1] == fmt and runs[-1][3] == style:
                runs[-1][0] += ch
            else:
                base = qt_font(line, style, self._dpi)
                base.setWordSpacing(0)
                runs.append([ch, fmt, base, style])
        return [(t, f, b) for t, f, b, _s in runs]

    def _format_blocks(self) -> None:
        """Alignment, line pitch and first-line indent for every block (paragraph)."""
        para = self.paragraph
        align = {"left": Qt.AlignmentFlag.AlignLeft, "right": Qt.AlignmentFlag.AlignRight,
                 "center": Qt.AlignmentFlag.AlignHCenter,
                 "justify": Qt.AlignmentFlag.AlignJustify}[para.align.value]
        fmt = QTextBlockFormat()
        fmt.setAlignment(align)
        fmt.setLineHeight(para.pitch, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        fmt.setTextIndent(para.indent)
        cursor = QTextCursor(self.editor.document())
        cursor.select(QTextCursor.SelectionType.Document)
        self.editor.document().blockSignals(True)
        cursor.mergeBlockFormat(fmt)
        self.editor.document().blockSignals(False)
        self._block_format = fmt

    # ------------------------------------------------------------- geometry

    def boundingRect(self) -> QRectF:
        return QRectF()

    def paint(self, painter, option, widget=None) -> None:
        pass

    def _fit_height(self) -> None:
        self.editor.setFixedWidth(math.ceil(self._width))
        layout = self.editor.document().documentLayout()
        lines = 0
        block = self.editor.document().begin()
        while block.isValid():
            lines += max(1, block.layout().lineCount())
            block = block.next()
        height = max(layout.documentSize().height(), lines * self._pitch) + 2
        self.editor.setFixedHeight(math.ceil(height))
        if hasattr(self, "proxy"):
            size = (self.editor.width(), self.editor.height())
            self.proxy.setMinimumSize(*size)
            self.proxy.setMaximumSize(*size)
            self.proxy.resize(*size)

    def _place_info(self) -> None:
        self.info.adjustSize()
        top = self.proxy.pos().y()
        self.info_proxy.setPos(self._left, top - self.info.height() - 1)
        self._place_bar()

    # ---------------------------------------------------------------- state

    @property
    def text(self) -> str:
        return self.editor.toPlainText()

    def focus(self) -> None:
        self.proxy.setFocus(Qt.FocusReason.OtherFocusReason)
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_plan(self, plan: ParagraphPlan | None, problem: str = "") -> None:
        if problem:
            message = "⚠ " + problem
        elif plan is None or not self.show_info:
            message = ""
        else:
            parts = ["⚠ Font substituted: " + ", ".join(plan.substitutes)
                     if plan.substitutes else "Original font"] \
                if plan.substitutes or not plan.notes else []
            parts += plan.notes
            if plan.new_lines != plan.old_lines:
                parts.append(f"{plan.new_lines} lines (was {plan.old_lines})")
            parts.append("Ctrl+Enter to apply")
            message = " · ".join(parts)
        self.info.setText(message)
        self.info.setVisible(bool(message))
        self._place_info()

    def _on_text_changed(self) -> None:
        # New blocks (Enter) take the format of the block they were split from.
        self._fit_height()
        self.textChanged.emit(self.text)

    def _format_applied(self) -> None:
        self._fit_height()

    def _commit(self) -> None:
        if self._done:
            return
        self._done = True
        self.committed.emit(self.text)

    def _cancel(self) -> None:
        if self._done:
            return
        self._done = True
        self.cancelled.emit()

    @property
    def finished(self) -> bool:
        return self._done


# ================================================================ new text

class NewTextOverlay(_Formatting, QGraphicsObject):
    """An empty editor for new text (G13), its top-left at a displayed point of the page:
    as wide as its longest line, or wrapping at ``width`` points. The line pitch is
    1.2 × the largest size on each line, as the text will be written. Enter starts a new
    line; Ctrl+Enter or a click elsewhere adds the text; Escape cancels. ``align``
    ("left", "center", "right", "justify") is chosen on the format bar."""

    committed = Signal(str)
    cancelled = Signal()
    textChanged = Signal(str)
    show_info = True

    def __init__(self, at: tuple[float, float], width: float | None, fmt: Format,
                 parent: QGraphicsItem, families=None, align: str = "left") -> None:
        QGraphicsObject.__init__(self, parent)
        from palimpsest.core.new_text import LINE_PITCH
        self._pitch_factor = LINE_PITCH
        self._done = False
        self.setZValue(20)
        self.setPos(*at)
        self.width = width
        self.align = align
        self.editor = _ParagraphEdit()
        self.editor.setAcceptRichText(False)
        self.editor.setFrameShape(QTextEdit.Shape.NoFrame)
        self.editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth if width
                                    else QTextEdit.LineWrapMode.NoWrap)
        self.editor.document().setDocumentMargin(0)
        self._dpi = self.editor.logicalDpiY() or 96
        self._fallback = fmt
        base = QFont(fmt.family)
        base.setKerning(False)
        if sys.platform == "win32":
            base.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self._base = base
        self.editor.setFont(char_format(fmt, base, self._dpi).font())
        self.editor.setStyleSheet(
            "QTextEdit { border: 1px dashed #1e78ff; padding: 0px; margin: 0px;"
            f" background: rgba({EDITOR_BACKGROUND.red()}, {EDITOR_BACKGROUND.green()},"
            f" {EDITOR_BACKGROUND.blue()}, {EDITOR_BACKGROUND.alpha()});"
            " selection-background-color: #9cc3ff; }")
        self._fill([])
        self.editor.setCurrentCharFormat(char_format(fmt, base, self._dpi))

        self.proxy = QGraphicsProxyWidget(self)
        self.proxy.setWidget(self.editor)
        self._fit()

        self.info = QLabel()
        self.info.setStyleSheet("QLabel { background: #fffbe6; color: #333;"
                                " border: 1px solid #d0b44c; padding: 0px 2px; }")
        info_font = QFont(self.info.font())
        info_font.setPointSizeF(INFO_SIZE * 72 / self._dpi)
        self.info.setFont(info_font)
        self.info_proxy = QGraphicsProxyWidget(self)
        self.info_proxy.setWidget(self.info)
        self.info.setVisible(False)
        self._make_bar(families, alignment=True)
        if self.bar is not None:
            self.bar.alignChosen.connect(lambda value: (self.set_align(value), self.focus()))
            self.bar.show_alignment(align)
        self.set_align(align)
        self._place_info()

        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.commit.connect(self._commit)
        self.editor.cancelled.connect(self._cancel)
        self.editor.formatKey.connect(self.toggle)

    # ------------------------------------------------------------- geometry

    def boundingRect(self) -> QRectF:
        return QRectF()

    def paint(self, painter, option, widget=None) -> None:
        pass

    ALIGN_FLAGS = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter,
                   "right": Qt.AlignmentFlag.AlignRight,
                   "justify": Qt.AlignmentFlag.AlignJustify}

    def set_align(self, value: str) -> None:
        """Align every line of the editor (and the lines typed later) as ``value``."""
        self.align = value if value in self.ALIGN_FLAGS else "left"
        document = self.editor.document()
        document.blockSignals(True)
        cursor = QTextCursor(document)
        cursor.select(QTextCursor.SelectionType.Document)
        fmt = QTextBlockFormat()
        fmt.setAlignment(self.ALIGN_FLAGS[self.align])
        cursor.mergeBlockFormat(fmt)
        document.blockSignals(False)
        if self.bar is not None:
            self.bar.show_alignment(self.align)
        self._fit()
        self.textChanged.emit(self.text)

    def _line_pitches(self) -> None:
        """Each block's line height: 1.2 × its largest size (or the size typed next)."""
        document = self.editor.document()
        cursor = QTextCursor(document)
        typing = (format_of(self.editor.currentCharFormat()) or self._fallback).size
        document.blockSignals(True)
        cursor.beginEditBlock()
        block = document.begin()
        while block.isValid():
            sizes = []
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                if fragment.isValid():
                    fmt = format_of(fragment.charFormat())
                    sizes.append(fmt.size if fmt else self._fallback.size)
                it += 1
            pitch = self._pitch_factor * max(sizes or [typing])
            if abs(block.blockFormat().lineHeight() - pitch) > 0.01:
                fmt = QTextBlockFormat(block.blockFormat())
                fmt.setLineHeight(pitch, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
                cursor.setPosition(block.position())
                cursor.setBlockFormat(fmt)
            block = block.next()
        cursor.endEditBlock()
        document.blockSignals(False)

    def _fit(self) -> None:
        self._line_pitches()
        document = self.editor.document()
        typing = (format_of(self.editor.currentCharFormat()) or self._fallback).size
        if self.width:
            width = self.width
        else:
            width = document.idealWidth() + max(4.0, typing * 0.6)  # room for the cursor
        self.editor.setFixedWidth(math.ceil(width) + 2)
        height = document.documentLayout().documentSize().height()
        height = max(height, self._pitch_factor * typing) + 2
        self.editor.setFixedHeight(math.ceil(height))
        size = (self.editor.width(), self.editor.height())
        self.proxy.setMinimumSize(*size)
        self.proxy.setMaximumSize(*size)
        self.proxy.resize(*size)

    def _place_info(self) -> None:
        self.info.adjustSize()
        self.info_proxy.setPos(0, -self.info.height() - 1)
        self._place_bar()

    # ---------------------------------------------------------------- state

    @property
    def text(self) -> str:
        return self.editor.toPlainText()

    @property
    def text_formats(self) -> list[Format]:
        """One format per character of ``text`` (a line break: as the character
        before it)."""
        out: list[Format] = []
        for fmt in self.formats:
            out.append(fmt or (out[-1] if out else self._fallback))
        return out

    def focus(self) -> None:
        self.proxy.setFocus(Qt.FocusReason.OtherFocusReason)
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_plan(self, plan, problem: str = "") -> None:
        """``plan``: a ``new_text.AddPlan`` (None: nothing to say yet)."""
        if problem:
            message = "⚠ " + problem
        elif plan is None or not self.show_info or not plan.lines:
            message = ""
        else:
            parts = ["⚠ Font substituted: " + ", ".join(plan.substitutes)] \
                if plan.substitutes else []
            parts += plan.notes
            if len(plan.lines) > 1:
                parts.append(f"{len(plan.lines)} lines")
            parts.append("Ctrl+Enter to add")
            message = " · ".join(parts)
        self.info.setText(message)
        self.info.setVisible(bool(message))
        self._place_info()

    def _on_text_changed(self) -> None:
        self._fit()
        self.textChanged.emit(self.text)

    def _format_applied(self) -> None:
        self._fit()
        self.textChanged.emit(self.text)

    def _commit(self) -> None:
        if self._done:
            return
        self._done = True
        self.committed.emit(self.text)

    def _cancel(self) -> None:
        if self._done:
            return
        self._done = True
        self.cancelled.emit()

    @property
    def finished(self) -> bool:
        return self._done
