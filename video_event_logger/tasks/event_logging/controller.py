
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtNetwork import QNetworkAccessManager
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QAbstractSpinBox,
    QTextEdit,
    QMessageBox,
)

from video_event_logger.app_config import DEFAULT_EVENT_TYPE
from video_event_logger.application.annotation_service import AnnotationService
from video_event_logger.application.project_service import ProjectService
from video_event_logger.models.annotation import AnnotationDocument
from video_event_logger.services.annotation_store import AnnotationStore
from video_event_logger.services.time_utils import seconds_to_hhmmss
from video_event_logger.tasks.event_logging.interval_editor import IntervalEditor
from video_event_logger.tasks.event_logging.playback_controls import PlaybackControls
from video_event_logger.tasks.event_logging.save_coordinator import SaveCoordinator
from video_event_logger.tasks.event_logging.submit_flow import SubmitFlow
from video_event_logger.tasks.event_logging.video_session import VideoSession
from video_event_logger.tasks.event_logging.ui.help_dialog import AnnotatorHelpDialog
from video_event_logger.tasks.event_logging.ui.workspace import EventLoggingWorkspace
from video_event_logger.ui.fullscreen_hud import FullscreenHud
from video_event_logger.ui.work_time_monitor import WorkTimeMonitor
from video_event_logger.ui.video_download_dialog import VideoDownloadDialog, auto_playlist_enabled
from video_event_logger.services.download_queue import DownloadQueue


class EventLoggingController:
    def __init__(self, window, workspace: EventLoggingWorkspace) -> None:  # type: ignore[no-untyped-def]
        self.window = window
        self.workspace = workspace
        self.video_player = self.workspace.video_player
        self.project_service = ProjectService(AnnotationStore())
        self.annotation_service = AnnotationService()
        self.session = VideoSession(self)
        self.download_dialog = None
        self.close_after_download = False
        self.download_queue = DownloadQueue(window, lambda: self.current_video_path)
        self.download_queue.completed.connect(self._download_completed)
        self.download_queue.idle.connect(self._download_stopped)
        self.download_queue.changed.connect(self._update_download_status)
        self.saves = SaveCoordinator(self)
        self.intervals = IntervalEditor(self, window)
        self.playback = PlaybackControls(self, window)
        self.submit = SubmitFlow(self, QNetworkAccessManager(window))
        self.shortcuts = []
        self.auto_advance_handled = False

        self._connect_signals()
        self._connect_shortcuts()
        self.set_video_loaded(False)
        self.intervals.set_event_type_lamp("active")
        self.saves.set_state("missing")
        if hasattr(self.window, "set_video_rotation_degrees"):
            self.window.set_video_rotation_degrees(self.video_player.rotation_degrees)
        if hasattr(self.window, "set_video_rotation_available"):
            self.window.set_video_rotation_available(False)
        self.workspace.set_pending_interval_start(None)
        self.workspace.set_active_speed(1.0)
        self.workspace.set_playback_active(False)

        self.timer = QTimer(window)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._update_playback_labels)
        self.timer.start()
        self.work_time_monitor = WorkTimeMonitor(self)
        QTimer.singleShot(0, self.intervals.clear_event_type_focus)

    @property
    def document(self) -> Optional[AnnotationDocument]:
        return self.session.document

    @document.setter
    def document(self, document: Optional[AnnotationDocument]) -> None:
        self.session.document = document

    @property
    def current_video_path(self) -> Optional[Path]:
        return self.session.current_video_path

    @current_video_path.setter
    def current_video_path(self, path: Optional[Path]) -> None:
        self.session.current_video_path = path

    @property
    def last_annotation_path(self) -> Optional[Path]:
        return self.saves.last_annotation_path

    @last_annotation_path.setter
    def last_annotation_path(self, path: Optional[Path]) -> None:
        self.saves.last_annotation_path = path

    def _connect_signals(self) -> None:
        metadata_panel = self.workspace.metadata_panel
        player_panel = self.workspace.player_panel
        intervals_panel = self.workspace.intervals_panel

        metadata_panel.event_type_input.returnPressed.connect(self.intervals.apply_event_type)
        metadata_panel.event_type_input.editingFinished.connect(self.intervals.apply_event_type)
        metadata_panel.event_type_input.textChanged.connect(self.intervals.mark_event_type_pending)
        self.intervals.event_type_apply_timer.timeout.connect(self.intervals.apply_event_type)

        player_panel.timeline_slider.sliderPressed.connect(self.playback.begin_slider_drag)
        player_panel.timeline_slider.sliderReleased.connect(self.playback.finish_slider_drag)
        player_panel.timeline_slider.sliderMoved.connect(self.playback.preview_slider_position)
        self.video_player.fullscreen_seek_previewed.connect(
            self.playback.preview_fullscreen_slider_position
        )
        self.video_player.fullscreen_seek_requested.connect(
            self.playback.finish_fullscreen_slider_seek
        )
        player_panel.play_pause_button.clicked.connect(self.playback.toggle_play_pause)
        player_panel.seek_back_button.clicked.connect(lambda: self.video_player.seek_relative(-1.0))
        player_panel.seek_forward_button.clicked.connect(lambda: self.video_player.seek_relative(1.0))
        player_panel.seek_back_10_button.clicked.connect(lambda: self.video_player.seek_relative(-10.0))
        player_panel.seek_forward_10_button.clicked.connect(lambda: self.video_player.seek_relative(10.0))
        player_panel.frame_back_button.clicked.connect(self.playback.step_backward_frame)
        player_panel.frame_forward_button.clicked.connect(self.playback.step_forward_frame)
        player_panel.speed_1_button.clicked.connect(lambda: self.playback.set_speed(1.0))
        player_panel.speed_2_button.clicked.connect(lambda: self.playback.set_speed(2.0))
        player_panel.speed_4_button.clicked.connect(lambda: self.playback.set_speed(4.0))
        player_panel.speed_8_button.clicked.connect(lambda: self.playback.set_speed(8.0))
        player_panel.set_start_button.clicked.connect(self.intervals.set_interval_start)
        player_panel.set_end_button.clicked.connect(self.intervals.set_interval_end)
        player_panel.cancel_interval_button.clicked.connect(self.intervals.cancel_pending_interval)
        player_panel.event_type_chosen.connect(self.intervals.choose_event_type)
        metadata_panel.submit_button.clicked.connect(self.submit.start)
        metadata_panel.settings_button.clicked.connect(self.window.show_connection_settings)
        details = intervals_panel.details
        details.applied.connect(self.intervals.apply_interval_details)
        details.playhead_provider = self.video_player.get_time_seconds
        details.frame_provider = self.video_player.get_frame_duration_seconds
        hud = getattr(self.video_player, "fullscreen_hud", None)
        if hud is not None:
            hud.play_pause_requested.connect(self.playback.toggle_play_pause)
            hud.frame_step_requested.connect(
                lambda step: self.playback.step_forward_frame() if step > 0 else self.playback.step_backward_frame()
            )
            hud.speed_requested.connect(self.playback.set_speed)
            hud.interval_start_requested.connect(self.intervals.set_interval_start)
            hud.interval_end_requested.connect(self.intervals.set_interval_end)
            hud.interval_cancel_requested.connect(self.intervals.cancel_pending_interval)

        intervals_panel.play_requested.connect(self.playback.play_interval_at_row)
        intervals_panel.edit_requested.connect(self.intervals.edit_interval_at_row)
        intervals_panel.delete_requested.connect(self.intervals.delete_interval_at_row)
        intervals_panel.jump_requested.connect(self.playback.jump_to_interval_start)
        timeline = player_panel.annotation_timeline
        timeline.track.bounds_changed.connect(self.intervals.edit_interval_bounds)
        timeline.track.selected.connect(intervals_panel.interval_table.selectRow)
        timeline.track.seek_requested.connect(self.playback.finish_fullscreen_slider_seek)
        timeline.track.edit_requested.connect(self.intervals.edit_interval_at_row)
        timeline.track.play_requested.connect(self.playback.play_interval_at_row)
        timeline.track.delete_requested.connect(self.intervals.delete_interval_at_row)
        intervals_panel.interval_table.itemSelectionChanged.connect(
            lambda: timeline.select_row(intervals_panel.selected_row())
        )
        playlist = self.workspace.playlist_panel
        playlist.add_videos.connect(self.session.open_video_file)
        playlist.add_folder.connect(self.session.open_video_folder)
        playlist.open_annotations.connect(self.session.open_annotations)
        playlist.activated.connect(self.session.activate_playlist_row)
        playlist.previous.connect(lambda: self.session.step_playlist(-1))
        playlist.next_video.connect(lambda: self.session.step_playlist(1))

    def _connect_shortcuts(self) -> None:
        self._add_shortcut("Space", self._hotkey_toggle_play_pause)
        self._add_shortcut("A", self._hotkey_set_interval_start)
        self._add_shortcut("D", self._hotkey_set_interval_end)
        self._add_shortcut("Delete", self._hotkey_delete_selected_interval)
        self._add_shortcut("Left", lambda: self._hotkey_seek_relative(-1.0))
        self._add_shortcut("Right", lambda: self._hotkey_seek_relative(1.0))
        self._add_shortcut("Shift+Left", lambda: self._hotkey_seek_relative(-10.0))
        self._add_shortcut("Shift+Right", lambda: self._hotkey_seek_relative(10.0))
        self._add_shortcut(",", self._hotkey_step_backward_frame)
        self._add_shortcut(".", self._hotkey_step_forward_frame)
        self._add_shortcut("1", lambda: self._hotkey_set_speed(1.0))
        self._add_shortcut("2", lambda: self._hotkey_set_speed(2.0))
        self._add_shortcut("4", lambda: self._hotkey_set_speed(4.0))
        self._add_shortcut("8", lambda: self._hotkey_set_speed(8.0))
        self._add_shortcut("Escape", self._hotkey_exit_fullscreen)
        self._add_shortcut("Q", self._hotkey_cancel_pending_interval)
        self._add_shortcut("E", self._hotkey_toggle_events_bar)

    def _add_shortcut(self, key_sequence: str, handler) -> None:  # type: ignore[no-untyped-def]
        shortcut = QShortcut(QKeySequence(key_sequence), self.window)
        shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut.activated.connect(handler)
        self.shortcuts.append(shortcut)

    def show_help(self) -> None:
        dialog = AnnotatorHelpDialog(self.window)
        dialog.exec()

    def download_video(self) -> None:
        if self.download_dialog is None:
            dialog = VideoDownloadDialog(self.window.settings, self.download_queue, self.window)
            self.download_dialog = dialog
            dialog.open_requested.connect(self.session.open_video_path)
            dialog.playlist_requested.connect(self._add_download_to_playlist)
        self.download_dialog.show()
        self.download_dialog.raise_()
        self.download_dialog.activateWindow()

    def _add_download_to_playlist(self, path) -> None:
        self.workspace.playlist_panel.add_paths([path])
        self.set_status_text("Added to playlist: %s" % path.name)

    def _download_completed(self, path) -> None:
        if auto_playlist_enabled(self.window.settings):
            self.workspace.playlist_panel.add_paths([path])
            self.set_status_text("Video ready and added to the playlist: %s" % path.name)
            return
        self.set_status_text("Video ready: %s. Open Downloads to open it or add it to the playlist." % path.name)

    def _update_download_status(self) -> None:
        if hasattr(self.window, "download_status_button"):
            self.window.download_status_button.setText(self.download_queue.summary())

    def _download_stopped(self) -> None:
        if self.close_after_download:
            self.close_after_download = False
            QTimer.singleShot(0, self.window.close)

    def close_event(self, event) -> None:  # type: ignore[no-untyped-def]
        downloads = getattr(self, "download_queue", None)
        if downloads is not None and downloads.busy:
            event.ignore()
            if self.close_after_download:
                return
            answer = QMessageBox.question(
                self.window, "Downloads are active",
                "Cancel all active and queued downloads and exit?\n"
                "Choose No to keep annotating and downloading.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.close_after_download = True
                downloads.cancel_all()
            return
        if self.document is not None:
            self.intervals.event_type_apply_timer.stop()
            self.intervals.active_event_type = self.workspace.event_type_text().strip() or DEFAULT_EVENT_TYPE
            if not self.saves.checkpoint("Current position saved."):
                event.ignore()
                return
        event.accept()

    def interval_at_row(self, row: int):
        if self.document is None or row < 0 or row >= len(self.document.intervals):
            return None
        return self.document.intervals[row]

    def _hotkey_toggle_play_pause(self) -> None:
        if self.should_ignore_hotkey() or not self.has_loaded_video(silent=True):
            return
        self.playback.toggle_play_pause()

    def _hotkey_set_interval_start(self) -> None:
        if self.should_ignore_hotkey():
            return
        self.intervals.set_interval_start()

    def _hotkey_set_interval_end(self) -> None:
        if self.should_ignore_hotkey():
            return
        self.intervals.set_interval_end()

    def _hotkey_delete_selected_interval(self) -> None:
        if self.should_ignore_hotkey() or self.document is None:
            return
        row = self.workspace.selected_interval_row()
        if row < 0:
            return
        self.intervals.delete_interval_at_row(row)

    def _hotkey_seek_relative(self, seconds_delta: float) -> None:
        if self.should_ignore_hotkey() or not self.has_loaded_video(silent=True):
            return
        self.workspace.notify_fullscreen_user_activity()
        self.playback.cancel_interval_playback()
        self.video_player.seek_relative(seconds_delta)

    def _hotkey_step_backward_frame(self) -> None:
        if self.should_ignore_hotkey() or not self.has_loaded_video(silent=True):
            return
        self.playback.step_backward_frame()

    def _hotkey_step_forward_frame(self) -> None:
        if self.should_ignore_hotkey() or not self.has_loaded_video(silent=True):
            return
        self.playback.step_forward_frame()

    def _hotkey_set_speed(self, speed: float) -> None:
        if self.should_ignore_hotkey() or not self.has_loaded_video(silent=True):
            return
        self.playback.set_speed(speed)

    def _hotkey_toggle_events_bar(self) -> None:
        if self.should_ignore_hotkey() or not hasattr(self.window, "toggle_events_bar"):
            return
        self.window.toggle_events_bar()

    def _hotkey_cancel_pending_interval(self) -> None:
        if self.should_ignore_hotkey():
            return
        self.intervals.cancel_pending_interval()

    def _hotkey_exit_fullscreen(self) -> None:
        self.workspace.player_panel.annotation_timeline.track.cancel_drag()
        if self.window.video_fullscreen_enabled:
            self.window.set_fullscreen(False)

    def refresh_ui_from_document(self) -> None:
        self.workspace.set_pending_interval_start(None)
        if self.document is None:
            self.workspace.set_video_name("N/A")
            self.workspace.clear_intervals()
            return
        self.workspace.set_video_name(self.document.video_name)
        self.intervals.active_event_type = (self.document.current_event_type or DEFAULT_EVENT_TYPE)[:25]
        self.workspace.set_event_type(self.intervals.active_event_type)
        self.intervals.set_event_type_lamp("active")
        self.intervals.clear_event_type_focus()
        self.refresh_table()
        self.refresh_counts()

    def refresh_table(self) -> None:
        if self.document is None:
            self.workspace.clear_intervals()
            return
        self.document.refresh_interval_ids()
        self.workspace.refresh_intervals(list(self.document.intervals))
        self.workspace.intervals_panel.set_empty_hint_visible(not self.document.intervals)

    def refresh_counts(self) -> None:
        if self.document is None:
            self.workspace.refresh_counts(0, {})
            return
        counts = self.annotation_service.event_counts()
        self.workspace.refresh_counts(len(self.document.intervals), counts)
        self.intervals.refresh_recent_event_types()


    def _update_playback_labels(self) -> None:
        current = self.video_player.get_time_seconds()
        self.playback.update_timeline(current)
        self.playback.stop_interval_playback_if_needed(current)
        interaction_idle = (
            QApplication.activePopupWidget() is None
            and QApplication.activeModalWidget() is None
            and self.playback.pending_interval_playback is None
            and self.workspace.player_panel.annotation_timeline.track.drag is None
        )
        if interaction_idle:
            self.intervals.finish_pending_interval_at_video_end(current)
        if interaction_idle and not self.intervals.is_completing_interval and self.video_player.is_ended() and not self.auto_advance_handled and self.workspace.playlist_panel.auto_next.isChecked():
            self.auto_advance_handled = True
            self.session.step_playlist(1, autoplay=True)
            return
        if self.video_player.is_playing():
            self.auto_advance_handled = False
        self.playback.refresh_rotation_enabled()
        self.workspace.set_playback_active(self.video_player.is_playing())
        if self.document is not None:
            old_duration = self.document.video_metadata.duration_seconds
            self.saves.refresh_duration_metadata()
            if self.document.video_metadata.duration_seconds != old_duration:
                self.playback.update_timeline(current)

    def set_video_loaded(self, loaded: bool) -> None:
        self.workspace.set_video_loaded(loaded)
        if hasattr(self.window, "set_video_fullscreen_available"):
            self.window.set_video_fullscreen_available(loaded)
        if hasattr(self.window, "set_file_actions_video_loaded"):
            self.window.set_file_actions_video_loaded(loaded)
        if hasattr(self.window, "set_annotation_file_available"):
            self.window.set_annotation_file_available(
                loaded
                and self.last_annotation_path is not None
                and self.last_annotation_path.exists()
            )
        if hasattr(self.window, "set_api_upload_available"):
            self.window.set_api_upload_available(
                loaded and self.saves.file_exists()
            )
        if not loaded:
            self.workspace.set_playback_active(False)
            self.playback.current_playback_speed = 1.0
            self.workspace.set_active_speed(1.0)
        self.playback.refresh_rotation_enabled()

    def has_loaded_video(self, silent: bool = False) -> bool:
        if self.document is None or self.current_video_path is None:
            if not silent:
                QMessageBox.warning(self.window, "No video", "Video is not loaded.")
            return False
        return True

    def should_ignore_hotkey(self) -> bool:
        focused_widget = self.window.focusWidget()
        return isinstance(focused_widget, (QLineEdit, QAbstractSpinBox, QTextEdit))

    def update_hud_info(self) -> None:
        hud = getattr(getattr(self, "video_player", None), "fullscreen_hud", None)
        if not isinstance(hud, FullscreenHud):
            return
        current = getattr(self, "current_video_path", None)
        if current is None:
            hud.set_info("")
            return
        parts = [current.name]
        paths = self.workspace.playlist_panel.paths
        if current in paths and len(paths) > 1:
            parts.append("%d / %d" % (paths.index(current) + 1, len(paths)))
        subtitle = list(parts[1:])
        document = getattr(self, "document", None)
        duration = document.video_metadata.duration_seconds if document is not None else None
        if duration:
            subtitle.append(seconds_to_hhmmss(duration).split(".")[0])
        work = document.active_work_seconds if document is not None else 0
        if work:
            subtitle.append("work %s" % seconds_to_hhmmss(float(work)).split(".")[0])
        submit = getattr(self, "submit", None)
        result = submit.results.get(current) if submit is not None else None
        if result is not None:
            subtitle.append(result.title)
        if subtitle and len(parts) > 1:
            subtitle[0] = "Video " + subtitle[0].replace(" / ", " of ")
        self.workspace.metadata_panel.set_video_subtitle("  ·  ".join(subtitle))
        parts.append({
            "saved": "✓ Saved", "saving": "Saving…", "dirty": "Unsaved changes", "failed": "⚠ Save failed",
        }.get(self.saves.state, ""))
        hud.set_info("  ·  ".join(part for part in parts if part))

    def set_status_text(self, text: str) -> None:
        self.workspace.set_status_text(text)
        level, persistent = self._fullscreen_feedback_appearance(text)
        if level == "error":
            self.workspace.show_fullscreen_notification(text, level, persistent)

    @staticmethod
    def _fullscreen_feedback_appearance(text: str):  # type: ignore[no-untyped-def]
        normalized = text.strip().lower()
        if any(word in normalized for word in ("failed", "could not", "error")):
            return "error", True
        if any(
            phrase in normalized
            for phrase in (
                "updated",
                "saved",
                "up to date",
                "interval added",
                "interval edited",
                "interval deleted",
                "validated",
            )
        ):
            return "success", False
        return "info", False

