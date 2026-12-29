"""Keyboard shortcuts: defaults, user overrides (in QSettings), conflicts, and the dialog."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QKeySequenceEdit, QLabel,
    QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

SETTINGS_GROUP = "shortcuts"
FMT = QKeySequence.SequenceFormat.PortableText


@dataclass
class Command:
    id: str                  # stable name, the settings key
    label: str               # "File ▸ Save"
    action: QAction
    scope: object            # None: the whole window; else the widget it works in
    default: list[str]       # portable key sequences


def _text(seq: QKeySequence) -> str:
    return seq.toString(FMT)


def plain_label(text: str) -> str:
    return text.replace("&&", "\0").replace("&", "").replace("\0", "&").rstrip("…").strip()


class ShortcutManager:
    """Knows every command's default shortcuts and applies the user's overrides."""

    def __init__(self, settings: QSettings) -> None:
        self._settings = settings
        self.commands: dict[str, Command] = {}

    def register(self, command_id: str, label: str, action: QAction, scope=None) -> None:
        action.setObjectName(command_id)
        default = _unique(_text(s) for s in action.shortcuts() if not s.isEmpty())
        action.setShortcuts([QKeySequence(k, FMT) for k in default])
        self.commands[command_id] = Command(command_id, label, action, scope, default)

    # ---------------------------------------------------------------- state

    def current(self) -> dict[str, list[str]]:
        return {cid: [_text(s) for s in c.action.shortcuts() if not s.isEmpty()]
                for cid, c in self.commands.items()}

    def defaults(self) -> dict[str, list[str]]:
        return {cid: list(c.default) for cid, c in self.commands.items()}

    def load(self) -> None:
        """Apply the overrides saved in the settings (unknown/broken ones are ignored)."""
        mapping = self.current()
        self._settings.beginGroup(SETTINGS_GROUP)
        try:
            for cid in self._settings.childKeys():
                if cid not in self.commands:
                    continue
                value = self._settings.value(cid, "")
                if isinstance(value, (list, tuple)):
                    value = ", ".join(str(v) for v in value)
                mapping[cid] = parse(str(value))
        finally:
            self._settings.endGroup()
        self.apply(mapping)

    def apply(self, mapping: dict[str, list[str]]) -> None:
        for cid, keys in mapping.items():
            command = self.commands.get(cid)
            if command is not None:
                command.action.setShortcuts([QKeySequence(k, FMT) for k in _unique(keys)])

    def save(self, mapping: dict[str, list[str]]) -> None:
        """Store only what differs from the defaults, then apply ``mapping``."""
        self._settings.remove(SETTINGS_GROUP)
        self._settings.beginGroup(SETTINGS_GROUP)
        try:
            for cid, keys in mapping.items():
                command = self.commands.get(cid)
                if command is not None and keys != command.default:
                    self._settings.setValue(cid, format_keys(keys))
        finally:
            self._settings.endGroup()
        self._settings.sync()
        self.apply(mapping)

    def conflicts(self, mapping: dict[str, list[str]]) -> dict[str, list[str]]:
        """Commands whose shortcut is also used where it would be ambiguous.

        A window-wide shortcut clashes with any other use of the same keys; two
        shortcuts local to different widgets (Delete on the page, Delete on the
        thumbnails) don't.
        """
        users: dict[str, list[str]] = {}
        for cid, keys in mapping.items():
            for key in keys:
                users.setdefault(key, []).append(cid)
        clashes: dict[str, list[str]] = {}
        for key, cids in users.items():
            for a in cids:
                for b in cids:
                    if a == b:
                        continue
                    sa, sb = self.commands[a].scope, self.commands[b].scope
                    if sa is None or sb is None or sa is sb:
                        clashes.setdefault(a, []).append(b)
        return clashes


def _unique(keys) -> list[str]:
    return list(dict.fromkeys(keys))


def parse(text: str) -> list[str]:
    """"Ctrl+S, F2" → ["Ctrl+S", "F2"] (empty text: no shortcut)."""
    seq = [s.strip() for s in text.split(", ") if s.strip()]
    keys = []
    for s in seq:
        k = QKeySequence(s, FMT)
        if not k.isEmpty():
            keys.append(_text(k))
    return keys


def format_keys(keys: list[str]) -> str:
    return ", ".join(keys)


def native(keys: list[str]) -> str:
    """Shortcuts as shown to the user ("Ctrl+S" / "⌘S" on macOS)."""
    return ", ".join(QKeySequence(k, FMT).toString(QKeySequence.SequenceFormat.NativeText)
                     for k in keys)


class ShortcutsDialog(QDialog):
    """Lists every command; select one and press keys to change its shortcut."""

    COMMAND, SHORTCUT = range(2)

    def __init__(self, manager: ShortcutManager, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard Shortcuts")
        self.resize(560, 560)
        self.manager = manager
        self.mapping = manager.current()

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Search commands or keys…")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._apply_filter)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Command", "Shortcut"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            self.COMMAND, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(
            self.SHORTCUT, QHeaderView.ResizeMode.ResizeToContents)
        self._ids = list(manager.commands)
        self.table.setRowCount(len(self._ids))
        for row, cid in enumerate(self._ids):
            item = QTableWidgetItem(manager.commands[cid].label)
            item.setData(Qt.ItemDataRole.UserRole, cid)
            icon = manager.commands[cid].action.icon()
            if not icon.isNull():
                item.setIcon(icon)
            self.table.setItem(row, self.COMMAND, item)
            self.table.setItem(row, self.SHORTCUT, QTableWidgetItem())
        self.table.itemSelectionChanged.connect(self._on_row)

        self.editor = QKeySequenceEdit()
        self.editor.setMaximumSequenceLength(1)
        self.editor.setClearButtonEnabled(True)
        self.editor.editingFinished.connect(self._on_keys)
        self.editor.keySequenceChanged.connect(
            lambda seq: self._on_keys() if seq.isEmpty() else None)
        self.reset_button = QPushButton("Default")
        self.reset_button.setToolTip("Use this command's default shortcut")
        self.reset_button.clicked.connect(self._reset_one)
        edit_row = QHBoxLayout()
        edit_row.addWidget(QLabel("Shortcut:"))
        edit_row.addWidget(self.editor, 1)
        edit_row.addWidget(self.reset_button)

        self.message = QLabel()
        self.message.setWordWrap(True)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel
                                        | QDialogButtonBox.StandardButton.RestoreDefaults)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            self.restore_defaults)

        layout = QVBoxLayout(self)
        layout.addWidget(self.filter)
        layout.addWidget(self.table, 1)
        layout.addLayout(edit_row)
        layout.addWidget(self.message)
        layout.addWidget(self.buttons)
        self._refresh()
        self.table.selectRow(0)

    # ---------------------------------------------------------------- editing

    def selected_id(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        return self.table.item(rows[0].row(), self.COMMAND).data(Qt.ItemDataRole.UserRole)

    def set_keys(self, command_id: str, keys: list[str]) -> None:
        """Give ``command_id`` these shortcuts (in the dialog; saved on OK)."""
        self.mapping[command_id] = list(keys)
        self._refresh()

    def restore_defaults(self) -> None:
        self.mapping = self.manager.defaults()
        self._refresh()
        self._on_row()

    def _on_row(self) -> None:
        cid = self.selected_id()
        self.editor.setEnabled(cid is not None)
        self.reset_button.setEnabled(cid is not None)
        if cid is not None:
            keys = self.mapping[cid]
            self.editor.blockSignals(True)
            self.editor.setKeySequence(QKeySequence(keys[0], FMT) if keys else QKeySequence())
            self.editor.blockSignals(False)

    def _on_keys(self) -> None:
        cid = self.selected_id()
        if cid is None:
            return
        seq = self.editor.keySequence()
        keys = [] if seq.isEmpty() else [_text(seq)]
        # Extra (secondary) defaults such as Ctrl+Y for Redo are kept if unchanged.
        old = self.mapping[cid]
        if keys and old and keys[0] == old[0]:
            return
        self.set_keys(cid, keys)

    def _reset_one(self) -> None:
        cid = self.selected_id()
        if cid is not None:
            self.set_keys(cid, self.manager.commands[cid].default)
            self._on_row()

    # ---------------------------------------------------------------- display

    def _refresh(self) -> None:
        clashes = self.manager.conflicts(self.mapping)
        red = QBrush(QColor("#c0392b"))
        for row, cid in enumerate(self._ids):
            item = self.table.item(row, self.SHORTCUT)
            item.setText(native(self.mapping[cid]))
            changed = self.mapping[cid] != self.manager.commands[cid].default
            font = item.font()
            font.setBold(changed)
            item.setFont(font)
            if cid in clashes:
                item.setForeground(red)
                others = ", ".join(self.manager.commands[o].label for o in clashes[cid])
                item.setToolTip("Also used by: " + others)
            else:
                item.setForeground(QBrush())
                item.setToolTip("Changed from the default" if changed else "")
        if clashes:
            first = next(iter(clashes))
            self.message.setText(
                f"⚠ “{self.manager.commands[first].label}” and "
                f"“{self.manager.commands[clashes[first][0]].label}” use the same shortcut. "
                "Change one of them to continue.")
        else:
            self.message.setText("Select a command, then press the new keys. "
                                 "The ✕ button in the box removes the shortcut.")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not clashes)
        self._apply_filter(self.filter.text())

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for row in range(self.table.rowCount()):
            hay = (self.table.item(row, self.COMMAND).text() + " "
                   + self.table.item(row, self.SHORTCUT).text()).lower()
            self.table.setRowHidden(row, bool(needle) and needle not in hay)
