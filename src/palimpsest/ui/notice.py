"""A dismissible notice bar shown above the page, for things about the open document
the user should know (e.g. that it is digitally signed)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QToolButton


class NoticeBar(QFrame):
    actionClicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("notice")
        self.setStyleSheet("#notice { background: #fff6d5; border-bottom: 1px solid #d9c27a; }"
                           " #notice QLabel { color: #3b3420; }")
        self.icon = QLabel("⚠")
        self.icon.setStyleSheet("font-size: 16pt; color: #a07a12;")
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.action = QPushButton()
        self.action.clicked.connect(self.actionClicked)
        self.close_button = QToolButton()
        self.close_button.setText("✕")
        self.close_button.setToolTip("Hide this message")
        self.close_button.setAutoRaise(True)
        self.close_button.clicked.connect(self.hide)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 6, 6)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.action, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)
        self.hide()

    def show_notice(self, html: str, action: str = "") -> None:
        self.label.setText(html)
        self.action.setText(action)
        self.action.setVisible(bool(action))
        self.show()

    @property
    def text(self) -> str:
        return self.label.text()
