"""Interval editing: Start / End / Cancel, keep recording, undo, bounds and event types."""
import copy

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QMessageBox

from video_event_logger.app_config import DEFAULT_EVENT_TYPE
from video_event_logger.domain.errors import (
    InvalidIntervalError,
    InvalidIntervalIndexError,
    MissingIntervalStartError,
)
from video_event_logger.services.time_utils import seconds_to_hhmmss
from video_event_logger.ui.interval_dialog import IntervalDialog


class IntervalEditor:
    """Edits the intervals of host.document and owns the event type for new intervals.

    host is the EventLoggingController: it provides the window, workspace, video
    player, AnnotationService, saving, playback and table refreshes.
    """

    def __init__(self, host, timer_parent) -> None:  # type: ignore[no-untyped-def]
        self.host = host
        self.active_event_type = DEFAULT_EVENT_TYPE
        self.is_applying_event_type = False
        self.is_completing_interval = False
        self.interval_undo = []
        self.end_undo_entry = None
        self.event_type_apply_timer = QTimer(timer_parent)
        self.event_type_apply_timer.setSingleShot(True)
        self.event_type_apply_timer.setInterval(2000)

    def apply_event_type(self) -> None:
        if self.is_applying_event_type:
            return
        self.is_applying_event_type = True
        try:
            self.event_type_apply_timer.stop()
            self.active_event_type = self.host.workspace.event_type_text().strip() or DEFAULT_EVENT_TYPE
            self.set_event_type_lamp("active")
            self.clear_event_type_focus()
            QTimer.singleShot(0, self.clear_event_type_focus)
            if self.host.document is not None:
                self.host.document.current_event_type = self.active_event_type
                self.host.saves.checkpoint("Event type saved.")
                self.refresh_recent_event_types()
        finally:
            self.is_applying_event_type = False

    def choose_event_type(self, event_type: str) -> None:
        self.host.workspace.set_event_type(event_type)
        self.apply_event_type()
        self.host.refresh_counts()

    def apply_interval_details(self, row: int, start: float, end: float, event_type: str, comment: str) -> None:
        interval = self.host.interval_at_row(row)
        if interval is None:
            return
        self.host.playback.cancel_interval_playback()
        previous = copy.deepcopy(self.host.document.intervals)
        try:
            self.host.annotation_service.update_interval_bounds(row, start, end)
            self.host.annotation_service.update_interval_details(row, event_type or DEFAULT_EVENT_TYPE, comment)
        except (InvalidIntervalIndexError, InvalidIntervalError) as exc:
            self.host.document.intervals = previous
            self.notify(str(exc) or "Start must be before End.", "error")
            self.host.refresh_table()
            return
        self.interval_undo.append(previous)
        self.interval_undo = self.interval_undo[-50:]
        self.end_undo_entry = None
        self.host.refresh_table()
        self.host.refresh_counts()
        self.host.workspace.intervals_panel.interval_table.selectRow(row)
        self.host.saves.checkpoint("Interval #%d updated and saved. Ctrl+Z undoes it." % (row + 1))

    def commit_event_type_for_export(self) -> None:
        """Apply the typed event_type now and refresh runtime fields before a save or upload."""
        self.event_type_apply_timer.stop()
        self.active_event_type = self.host.workspace.event_type_text().strip() or DEFAULT_EVENT_TYPE
        self.host.document.current_event_type = self.active_event_type
        self.set_event_type_lamp("active")
        self.host.saves.update_runtime_state()

    def mark_event_type_pending(self) -> None:
        typed_value = self.host.workspace.event_type_text().strip() or DEFAULT_EVENT_TYPE
        if typed_value != self.active_event_type:
            self.set_event_type_lamp("pending")
            self.host.saves.set_state("dirty")
            self.event_type_apply_timer.start()
        else:
            self.set_event_type_lamp("active")
            self.event_type_apply_timer.stop()
            self.host.saves.restore_stable_state()

    def set_interval_start(self) -> None:
        if not self.host.has_loaded_video():
            return
        if self.host.annotation_service.has_pending_interval():
            self.host.set_status_text(
                "Interval is already active. Press End or D to finish, or Q to cancel."
            )
            return
        start_seconds = self.host.video_player.get_time_seconds()
        self.host.annotation_service.start_interval(start_seconds)
        self.host.workspace.set_pending_interval_start(start_seconds)
        self.host.set_status_text("Interval start set. Press End or D to finish.")

    def set_interval_end(self) -> None:
        if not self.host.has_loaded_video():
            return
        self.complete_pending_interval(self.host.video_player.get_time_seconds())

    def notify(self, text: str, level: str = "info") -> None:
        """Non-blocking feedback in both the status bar and the fullscreen HUD."""
        self.host.set_status_text(text)
        self.host.workspace.show_fullscreen_notification(text, level, False)

    def complete_pending_interval(self, end_seconds: float, automatic: bool = False) -> None:
        if self.is_completing_interval:
            return
        start_seconds = self.host.annotation_service.pending_start_seconds
        if not self.host.annotation_service.has_pending_interval() or start_seconds is None:
            self.notify("No interval is active. Press A (Start) first.", "error")
            return
        if start_seconds >= end_seconds:
            self.notify(
                "End must be after Start (%s). Move forward and press D again."
                % seconds_to_hhmmss(start_seconds),
                "error",
            )
            return

        self.is_completing_interval = True
        try:
            event_type = self.current_event_type()
            comment = ""
            popup_enabled = self.host.workspace.show_popup_after_interval()
            if popup_enabled:
                was_playing = self.host.video_player.is_playing()
                self.host.video_player.pause()
                dialog = IntervalDialog(
                    start_seconds, end_seconds, event_type, self.host.window,
                    keep_recording_option=not automatic,
                )
                result = dialog.exec()
                if result != QDialog.DialogCode.Accepted:
                    if result == IntervalDialog.DISCARD or automatic:
                        self.host.annotation_service.cancel_pending_interval()
                        self.host.workspace.set_pending_interval_start(None)
                        self.notify("Interval discarded")
                    else:
                        # Keep recording: the start stays, nothing is saved yet.
                        self.notify(
                            "Still recording from %s. Press D at the real end."
                            % seconds_to_hhmmss(start_seconds),
                            "info",
                        )
                    if was_playing:
                        self.host.video_player.play()
                    return
                event_type, comment = dialog.values()

            try:
                remembered = self.remember_interval_edit()
                self.host.annotation_service.end_interval(end_seconds, event_type, comment)
            except (MissingIntervalStartError, InvalidIntervalError):
                if remembered:
                    self.interval_undo.pop()
                self.notify("The interval could not be saved. Check Start and End.", "error")
                return
            if remembered:
                # Ctrl+Z right after End reopens this interval instead of deleting it.
                self.end_undo_entry = (self.interval_undo[-1], start_seconds)

            self.host.workspace.set_pending_interval_start(None)
            self.host.refresh_table()
            self.host.refresh_counts()
            if automatic:
                saved = self.host.saves.checkpoint(
                    "Interval reached the end of the video and was saved."
                )
            else:
                saved = self.host.saves.checkpoint(
                    "Interval added and saved. Ended too early? Ctrl+Z keeps recording."
                )
            if saved:
                self.host.workspace.show_fullscreen_notification(
                    "Interval added" if automatic else "Interval added · Ctrl+Z keeps recording",
                    "success",
                    False,
                )
        finally:
            self.is_completing_interval = False

    def delete_interval_at_row(self, row: int) -> None:
        if self.host.document is None:
            return
        try:
            self.remember_interval_edit()
            self.host.annotation_service.delete_interval_at(row)
        except InvalidIntervalIndexError:
            return
        self.host.refresh_table()
        self.host.refresh_counts()
        self.host.saves.checkpoint("Interval deleted and annotations saved.")

    def edit_interval_at_row(self, row: int) -> None:
        interval = self.host.interval_at_row(row)
        if interval is None:
            return
        dialog = IntervalDialog(
            interval.start_time_seconds,
            interval.end_time_seconds,
            interval.event_type,
            self.host.window,
            comment=interval.comment,
            title="Edit interval",
            editable_times=True,
            duration_seconds=self.host.document.video_metadata.duration_seconds,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        event_type, comment = dialog.values()
        self.host.playback.cancel_interval_playback()
        try:
            self.remember_interval_edit()
            start, end = dialog.time_values()
            self.host.annotation_service.update_interval_bounds(row, start, end)
            self.host.annotation_service.update_interval_details(row, event_type, comment)
        except (InvalidIntervalIndexError, InvalidIntervalError):
            return
        self.host.refresh_table()
        self.host.refresh_counts()
        self.host.saves.checkpoint("Interval edited and annotations saved.")

    def remember_interval_edit(self) -> bool:
        """Push an undo snapshot of the intervals; False when no document is open."""
        document = self.host.document
        if document is None:
            return False
        self.interval_undo.append(copy.deepcopy(document.intervals))
        self.interval_undo = self.interval_undo[-50:]
        self.end_undo_entry = None
        return True

    def edit_interval_bounds(self, row: int, start: float, end: float) -> None:
        if self.host.interval_at_row(row) is None:
            return
        previous = copy.deepcopy(self.host.document.intervals)
        try:
            self.host.annotation_service.update_interval_bounds(row, start, end)
        except InvalidIntervalError as exc:
            QMessageBox.warning(self.host.window, "Invalid interval", str(exc))
            self.host.refresh_table()
            return
        self.interval_undo.append(previous)
        self.interval_undo = self.interval_undo[-50:]
        self.end_undo_entry = None
        self.host.playback.cancel_interval_playback()
        self.host.refresh_table()
        self.host.workspace.intervals_panel.interval_table.selectRow(row)
        self.host.saves.checkpoint("Interval boundaries saved.")

    def undo_interval_edit(self) -> None:
        if self.host.should_ignore_hotkey() or self.host.document is None or not self.interval_undo:
            return
        snapshot = self.interval_undo.pop()
        end_entry = getattr(self, "end_undo_entry", None)
        self.end_undo_entry = None
        if (
            end_entry is not None
            and end_entry[0] is snapshot
            and not self.host.annotation_service.has_pending_interval()
        ):
            # Undo of End: back to recording with the same start.
            start_seconds = end_entry[1]
            self.host.document.intervals = snapshot
            self.host.annotation_service.start_interval(start_seconds)
            self.host.workspace.set_pending_interval_start(start_seconds)
            self.host.playback.cancel_interval_playback()
            self.host.refresh_table()
            self.host.refresh_counts()
            self.host.saves.checkpoint(
                "Back to recording from %s. Press D at the real end."
                % seconds_to_hhmmss(start_seconds)
            )
            self.host.workspace.show_fullscreen_notification(
                "Back to recording from %s" % seconds_to_hhmmss(start_seconds),
                "info",
                False,
            )
            return
        self.host.document.intervals = snapshot
        self.host.playback.cancel_interval_playback()
        self.host.refresh_table()
        self.host.refresh_counts()
        self.host.saves.checkpoint("Interval change undone and saved.")

    def cancel_pending_interval(self) -> None:
        if not self.host.annotation_service.has_pending_interval():
            return
        self.host.annotation_service.cancel_pending_interval()
        self.host.workspace.set_pending_interval_start(None)
        self.host.workspace.show_fullscreen_notification(
            "Interval canceled",
            "info",
            False,
        )
        self.host.set_status_text("Interval canceled")

    def finish_pending_interval_at_video_end(self, current_seconds: float) -> None:
        if self.is_completing_interval or not self.host.annotation_service.has_pending_interval():
            return
        duration_seconds = self.host.video_player.get_duration_seconds()
        start_seconds = self.host.annotation_service.pending_start_seconds
        if duration_seconds is None or duration_seconds <= 0:
            return
        if start_seconds is None or start_seconds >= duration_seconds:
            return

        reached_end = self.host.video_player.is_ended()
        if not reached_end and not self.host.video_player.is_playing():
            reached_end = current_seconds >= max(0.0, duration_seconds - 0.05)
        if reached_end:
            self.complete_pending_interval(duration_seconds, automatic=True)

    def refresh_recent_event_types(self) -> None:
        counts = {}
        for interval in self.host.document.intervals if self.host.document is not None else []:
            counts[interval.event_type] = counts.get(interval.event_type, 0) + 1
        ordered = sorted(counts, key=lambda name: (-counts[name], name))
        active = self.active_event_type
        types = [active] + [name for name in ordered if name != active]
        types = [name for name in types if name and name != DEFAULT_EVENT_TYPE] or [active]
        self.host.workspace.player_panel.set_recent_event_types(types[:4], active)
    def current_event_type(self) -> str:
        return self.active_event_type.strip() or DEFAULT_EVENT_TYPE

    def set_event_type_lamp(self, state: str) -> None:
        self.host.workspace.set_event_type_lamp(state)

    def clear_event_type_focus(self) -> None:
        self.host.workspace.clear_event_type_focus()
        central = self.host.window.centralWidget()
        if central is not None:
            central.setFocus(Qt.FocusReason.OtherFocusReason)
