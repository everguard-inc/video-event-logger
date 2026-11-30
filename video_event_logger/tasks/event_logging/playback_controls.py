"""Playback, speed, frame steps, rotation, scrubbing and playing one interval."""
import time

from PySide6.QtCore import QTimer


class PlaybackControls:
    """Drives host.video_player and keeps the playback state of the event logger.

    host is the EventLoggingController: it provides the window, workspace, video
    player, the current document and video, and status messages.
    """

    def __init__(self, host, timer_parent) -> None:  # type: ignore[no-untyped-def]
        self.host = host
        self.current_playback_speed = 1.0
        self.pending_interval_playback = None
        self.playback_interval_end_seconds = None
        self.preview_generation = 0
        self.pending_scrub_seconds = None
        self.scrub_seek_timer = QTimer(timer_parent)
        self.scrub_seek_timer.setSingleShot(True)
        self.scrub_seek_timer.setInterval(90)
        self.scrub_seek_timer.timeout.connect(self.apply_pending_scrub_seek)
        self.interval_start_timer = QTimer(timer_parent)
        self.interval_start_timer.setInterval(25)
        self.interval_start_timer.timeout.connect(self.try_start_interval_playback)

    def cancel_interval_playback(self) -> None:
        pending = self.pending_interval_playback
        if pending and pending["temporary_rate"]:
            self.host.video_player.set_rate(self.current_playback_speed)
        self.playback_interval_end_seconds = None
        self.pending_interval_playback = None
        timer = self.interval_start_timer
        if timer is not None:
            timer.stop()

    def play_interval_at_row(self, row: int) -> None:
        interval = self.host.interval_at_row(row)
        if interval is not None:
            self.position_interval(interval.start_time_seconds, interval.end_time_seconds, row, play=True)

    def position_interval(self, start: float, end: float, row: int, play: bool) -> None:
        self.cancel_interval_playback()
        self.preview_generation = self.preview_generation + 1
        ended = self.host.video_player.is_ended()
        self.pending_interval_playback = {
            "document": self.host.document, "row": row, "start": start, "end": end,
            "deadline": time.monotonic() + 2.0, "play": play,
            "phase": "opening" if ended else "seeking", "temporary_rate": ended,
        }
        if ended:
            # Ended inputs ignore seeks. Reopen at normal speed so even a short
            # clip cannot reach EOF again before the input is ready to pause.
            self.host.video_player.play()
            self.host.video_player.set_rate(1.0)
        else:
            self.host.video_player.pause()
            self.host.video_player.set_time_seconds(start)
        self.try_start_interval_playback()
        if self.pending_interval_playback is not None:
            self.interval_start_timer.start()

    def try_start_interval_playback(self) -> None:
        request = self.pending_interval_playback
        if request is None:
            self.interval_start_timer.stop()
            return
        if request["document"] is not self.host.document:
            self.cancel_interval_playback()
            return
        if time.monotonic() >= request["deadline"]:
            self.host.video_player.pause()
            self.cancel_interval_playback()
            self.host.set_status_text("Could not seek to the interval boundary. Try Play again.")
            return
        if request["phase"] == "opening":
            if self.host.video_player.is_playing():
                self.host.video_player.pause()
                self.host.video_player.set_time_seconds(request["start"])
                request["phase"] = "seeking"
            return
        # libVLC seeks asynchronously. Do not arm the end check against the
        # previous playback position while the start seek is still pending.
        actual = self.host.video_player.get_time_seconds()
        span = request["end"] - request["start"]
        tolerance = min(0.05, span / 2) if span > 0 else 0.05
        if abs(actual - request["start"]) <= tolerance:
            self.interval_start_timer.stop()
            self.pending_interval_playback = None
            if request["temporary_rate"]:
                self.host.video_player.set_rate(self.current_playback_speed)
            self.update_timeline(request["start"])
            if request["play"]:
                self.playback_interval_end_seconds = request["end"]
                self.host.video_player.play()
                self.host.workspace.set_playback_active(True)
                self.host.set_status_text("playing interval %d" % (request["row"] + 1))
            else:
                self.host.workspace.set_playback_active(False)
                self.host.set_status_text("interval playback finished")

    def jump_to_interval_start(self, row: int) -> None:
        interval = self.host.interval_at_row(row)
        if interval is None:
            return
        self.cancel_interval_playback()
        self.host.video_player.set_time_seconds(interval.start_time_seconds)
        self.host.set_status_text("jumped to interval %d start" % interval.interval_id)

    def set_speed(self, speed: float) -> None:
        self.host.workspace.notify_fullscreen_user_activity()
        if not self.host.video_player.set_rate(speed):
            self.host.set_status_text("Could not set speed x%s" % speed)
            self.host.workspace.set_active_speed(self.current_playback_speed)
        else:
            self.current_playback_speed = speed
            self.host.workspace.set_active_speed(speed)

    def set_video_rotation(self, degrees: int) -> None:
        if not self.host.has_loaded_video(silent=True):
            return
        if self.host.video_player.is_playing():
            self.host.set_status_text("pause video before rotation")
            self.refresh_rotation_enabled()
            return
        if self.host.video_player.set_rotation_degrees(degrees):
            self.host.window.set_video_rotation_degrees(self.host.video_player.rotation_degrees)
            self.host.set_status_text("rotation %ddeg" % self.host.video_player.rotation_degrees)
        else:
            self.host.window.set_video_rotation_degrees(self.host.video_player.rotation_degrees)
            self.host.set_status_text("could not change video rotation")

    def step_backward_frame(self) -> None:
        if not self.host.has_loaded_video(silent=True):
            return
        self.host.workspace.notify_fullscreen_user_activity()
        self.cancel_interval_playback()
        if self.host.video_player.step_backward_frame():
            self.host.set_status_text("previous frame")
            self.refresh_rotation_enabled()

    def step_forward_frame(self) -> None:
        if not self.host.has_loaded_video(silent=True):
            return
        self.host.workspace.notify_fullscreen_user_activity()
        self.cancel_interval_playback()
        if self.host.video_player.step_forward_frame():
            self.host.set_status_text("next frame")
            self.refresh_rotation_enabled()

    def toggle_play_pause(self) -> None:
        self.cancel_interval_playback()
        self.host.workspace.notify_fullscreen_user_activity()
        if self.host.video_player.is_playing():
            self.host.video_player.pause()
            self.host.workspace.set_playback_active(False)
            self.cancel_interval_playback()
            self.refresh_rotation_enabled()
            return
        self.apply_current_speed()
        self.host.video_player.play()
        self.host.workspace.set_playback_active(True)
        self.refresh_rotation_enabled()
        QTimer.singleShot(100, self.apply_current_speed)

    def apply_current_speed(self) -> None:
        self.host.video_player.set_rate(self.current_playback_speed)
        self.host.workspace.set_active_speed(self.current_playback_speed)

    def refresh_rotation_enabled(self) -> None:
        self.host.window.set_video_rotation_available(
            self.host.document is not None
            and self.host.current_video_path is not None
            and not self.host.video_player.is_playing()
        )

    def begin_slider_drag(self) -> None:
        self.cancel_interval_playback()
        self.pending_scrub_seconds = None
        self.host.workspace.begin_slider_drag()

    def finish_slider_drag(self) -> None:
        self.pending_scrub_seconds = None
        self.scrub_seek_timer.stop()
        self.host.video_player.set_time_seconds(self.host.workspace.finish_slider_drag())

    def preview_slider_position(self, value: int) -> None:
        self.host.workspace.preview_slider_position(value)
        if self.host.has_loaded_video(silent=True):
            self.pending_scrub_seconds = value / 1000.0
            if not self.scrub_seek_timer.isActive():
                self.scrub_seek_timer.start()

    def preview_fullscreen_slider_position(self, seconds: float) -> None:
        if not self.host.has_loaded_video(silent=True):
            return
        self.pending_scrub_seconds = seconds
        if not self.scrub_seek_timer.isActive():
            self.scrub_seek_timer.start()

    def finish_fullscreen_slider_seek(self, seconds: float) -> None:
        if not self.host.has_loaded_video(silent=True):
            return
        self.pending_scrub_seconds = None
        self.scrub_seek_timer.stop()
        self.cancel_interval_playback()
        self.host.video_player.set_time_seconds(seconds)

    def update_timeline(self, current_seconds: float) -> None:
        self.host.workspace.update_timeline(current_seconds, self.host.video_player.get_duration_seconds())

    def apply_pending_scrub_seek(self) -> None:
        if self.pending_scrub_seconds is None or not self.host.has_loaded_video(silent=True):
            return
        seconds = self.pending_scrub_seconds
        self.pending_scrub_seconds = None
        self.host.video_player.set_time_seconds(seconds)

    def stop_interval_playback_if_needed(self, current_seconds: float) -> None:
        if self.playback_interval_end_seconds is None:
            return
        ended = self.host.video_player.is_ended()
        if current_seconds >= self.playback_interval_end_seconds or ended:
            end_seconds = self.playback_interval_end_seconds
            self.position_interval(end_seconds, end_seconds, -1, play=False)
            self.update_timeline(end_seconds)

    def prepare_video_preview(self, position_seconds: float, autoplay=False) -> None:
        self.preview_generation = self.preview_generation + 1
        generation = self.preview_generation
        def still_current():
            return generation == self.preview_generation
        self.host.video_player.play()
        if position_seconds > 0.001:
            QTimer.singleShot(700, lambda: self.host.video_player.set_time_seconds(position_seconds) if still_current() else None)
        if not autoplay:
            QTimer.singleShot(950, lambda: self.host.video_player.pause() if still_current() else None)
