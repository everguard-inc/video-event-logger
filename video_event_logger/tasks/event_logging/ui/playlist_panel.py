import json
from datetime import datetime
from pathlib import Path

from PySide6.QtGui import QColor
from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPushButton, QToolButton, QStyle, QVBoxLayout, QWidget,
)
from video_event_logger.services.annotation_store import AnnotationStore


def describe_saved_work(video_path: Path):
    """Return (found, text) about the work that Open will load when the field is empty."""
    paths = AnnotationStore(video_path).existing_paths(video_path.name)
    current = paths.get("annotation") or paths.get("backup") or paths.get("legacy_autosave")
    if current is None:
        if any(key.startswith("legacy_") for key in paths):
            return True, "Older annotations found for this file name; you will be asked whether to load them"
        return False, "Start empty (no saved work for this video)"
    try:
        stamp = datetime.fromtimestamp(current.stat().st_mtime).strftime("%d.%m %H:%M")
        with current.open("r", encoding="utf-8") as handle:
            intervals = json.load(handle).get("intervals", [])
        count = len(intervals) if isinstance(intervals, list) else 0
        return True, "\u2713 Saved work found: %d interval%s \u00b7 %s" % (count, "" if count == 1 else "s", stamp)
    except (OSError, ValueError, AttributeError):
        return True, "\u2713 Saved work found (could not read details)"


class AnnotationSourceDialog(QDialog):
    """Optional annotation selection before activating the first chosen video."""
    def __init__(self, video_path: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Open video and annotations")
        layout = QVBoxLayout(self)
        name = QLabel(video_path.name)
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setWordWrap(True)
        layout.addWidget(name)
        # Long camera file names have no spaces to wrap at; keep them readable when the dialog shrinks to fit.
        self.setMinimumWidth(min(900, max(540, name.fontMetrics().horizontalAdvance(video_path.name) + 40)))
        self.saved_work_found, text = describe_saved_work(video_path)
        self.saved_work_label = QLabel(text)
        self.saved_work_label.setTextFormat(Qt.TextFormat.PlainText)
        self.saved_work_label.setWordWrap(True)
        if self.saved_work_found:
            self.saved_work_label.setStyleSheet("color: %s; font-weight: 600;" % PlaylistPanel.STATUS_COLORS["success"])
        layout.addWidget(self.saved_work_label)

        # The file picker stays folded away so the usual case (continue saved work) is one click on Open.
        self.load_file_toggle = QToolButton()
        self.load_file_toggle.setAutoRaise(True)
        self.load_file_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.load_file_toggle.setStyleSheet("QToolButton { color: %s; background: transparent; border: none; padding: 0; text-decoration: underline; }"
                                            % PlaylistPanel.STATUS_COLORS["current"])
        self.load_file_toggle.clicked.connect(lambda: self.set_file_choice_visible(self.file_choice.isHidden()))
        layout.addWidget(self.load_file_toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self.file_choice = QWidget()
        choice_layout = QVBoxLayout(self.file_choice)
        choice_layout.setContentsMargins(0, 0, 0, 0)
        if self.saved_work_found:
            warning = QLabel("The chosen file replaces the saved work.")
            warning.setStyleSheet("color: %s;" % PlaylistPanel.STATUS_COLORS["attention"])
            choice_layout.addWidget(warning)
        row = QHBoxLayout()
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Path to annotations JSON")
        row.addWidget(self.path_input)
        browse = QPushButton("Choose JSON…")
        def choose():
            path, _ = QFileDialog.getOpenFileName(self, "Open Annotations", str(video_path.parent), "Annotations (*.json)")
            if path:
                self.path_input.setText(path)
        browse.clicked.connect(choose)
        row.addWidget(browse)
        choice_layout.addLayout(row)
        layout.addWidget(self.file_choice)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.set_file_choice_visible(False)

    def set_file_choice_visible(self, visible: bool) -> None:
        self.file_choice.setVisible(visible)
        if visible:
            self.load_file_toggle.setText("Hide \u25b4")
            self.path_input.setFocus()
        else:
            label = "Load other annotations\u2026" if self.saved_work_found else "Load annotations from file"
            self.load_file_toggle.setText(label + " \u25be")
        self.adjustSize()

    def annotation_path(self):
        # A folded picker means "use saved work or start empty", even if a path was typed before hiding it.
        if self.file_choice.isHidden():
            return None
        value = self.path_input.text().strip()
        return Path(value).expanduser() if value else None


class PlaylistPanel(QWidget):
    close_requested = Signal()
    activated = Signal(int)
    add_videos = Signal()
    add_folder = Signal()
    open_annotations = Signal()
    previous = Signal()
    next_video = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.paths = []
        self.upload_states = {}
        self.current_path = None
        self.setMinimumWidth(240)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 0, 0)
        header = QHBoxLayout()
        header.addWidget(QLabel("Playlist"))
        header.addStretch()
        self.close_button = QToolButton()
        self.close_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_TitleBarCloseButton))
        self.close_button.setToolTip("Hide playlist")
        self.close_button.setAccessibleName("Hide playlist")
        self.close_button.clicked.connect(self.close_requested.emit)
        header.addWidget(self.close_button)
        layout.addLayout(header)
        buttons = QHBoxLayout()
        for text, signal in (("+ Videos", self.add_videos), ("+ Folder", self.add_folder)):
            button = QPushButton(text)
            button.clicked.connect(signal.emit)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.setWordWrap(False)
        self.list.setUniformItemSizes(False)
        self.list.itemActivated.connect(lambda item: self.activated.emit(self.list.row(item)))
        layout.addWidget(self.list, 1)
        nav = QHBoxLayout()
        for text, signal in (("Previous", self.previous), ("Next", self.next_video)):
            button = QPushButton(text)
            button.clicked.connect(signal.emit)
            nav.addWidget(button)
        layout.addLayout(nav)
        self.auto_next = QCheckBox("Play next automatically")
        layout.addWidget(self.auto_next)
        annotations = QPushButton("Open Annotations…")
        annotations.clicked.connect(self.open_annotations.emit)
        layout.addWidget(annotations)
        self.annotation_label = QLabel("No video loaded")
        self.annotation_label.setTextFormat(Qt.TextFormat.PlainText)
        self.annotation_label.setWordWrap(True)
        layout.addWidget(self.annotation_label)

    STATUS_COLORS = {"success": "#3fb06e", "attention": "#d8a62e", "error": "#e0565b", "current": "#4f8ef7"}

    def add_paths(self, paths):
        if not hasattr(self, "upload_states"):
            self.upload_states, self.current_path = {}, None
        for path in paths:
            path = path.resolve()
            if path not in self.paths:
                self.paths.append(path)
                item = QListWidgetItem(path.name)
                item.setToolTip(str(path))
                self.list.addItem(item)
                self._render_item(len(self.paths) - 1)

    def set_current(self, path):
        if not hasattr(self, "upload_states"):
            self.upload_states, self.current_path = {}, None
        self.current_path = path
        if path in self.paths:
            self.list.setCurrentRow(self.paths.index(path))
        for index, item_path in enumerate(self.paths):
            item = self.list.item(index)
            font = item.font()
            font.setBold(item_path == path)
            item.setFont(font)
            self._render_item(index)

    def set_upload_state(self, path, outcome):
        """Remember the last submit answer for a video and show it as a status line."""
        if not hasattr(self, "upload_states"):
            self.upload_states, self.current_path = {}, None
        path = path.resolve() if hasattr(path, "resolve") else path
        self.upload_states[path] = outcome
        if path in self.paths:
            self._render_item(self.paths.index(path))

    def _render_item(self, index):
        path = self.paths[index]
        item = self.list.item(index)
        outcome = getattr(self, "upload_states", {}).get(path)
        if outcome is not None:
            status, tone = outcome.title, outcome.tone
            if tone == "success":
                status = "✓ " + status
            elif tone == "error":
                status = "✗ Submit failed — " + outcome.title
        elif path == getattr(self, "current_path", None):
            status, tone = "In progress", "current"
        else:
            status, tone = "", ""
        item.setText(path.name + ("\n" + status if status else ""))
        item.setToolTip(str(path) + ("\n" + status if status else ""))
        if tone in self.STATUS_COLORS:
            item.setData(Qt.ItemDataRole.UserRole, tone)
            item.setForeground(QColor(self.STATUS_COLORS[tone]) if tone != "current" else self.list.palette().text())
        else:
            item.setData(Qt.ItemDataRole.UserRole, None)
            item.setForeground(self.list.palette().text())
