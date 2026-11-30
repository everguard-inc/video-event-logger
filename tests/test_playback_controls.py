import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from video_event_logger.tasks.event_logging.playback_controls import PlaybackControls


class PlaybackControlsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.host = Mock()
        self.host.has_loaded_video.return_value = True
        self.player = self.host.video_player
        self.playback = PlaybackControls(self.host, None)

    def test_rejected_speed_keeps_previous_speed_selected(self) -> None:
        self.player.set_rate.return_value = False
        self.playback.set_speed(4.0)
        self.assertEqual(self.playback.current_playback_speed, 1.0)
        self.host.workspace.set_active_speed.assert_called_once_with(1.0)

        self.player.set_rate.return_value = True
        self.playback.set_speed(2.0)
        self.assertEqual(self.playback.current_playback_speed, 2.0)

    @patch("video_event_logger.tasks.event_logging.playback_controls.QTimer.singleShot")
    def test_play_reapplies_selected_speed_and_pause_stops_interval_playback(self, single_shot: Mock) -> None:
        self.playback.current_playback_speed = 8.0
        self.player.is_playing.return_value = False
        self.playback.toggle_play_pause()
        self.player.set_rate.assert_called_with(8.0)
        self.player.play.assert_called_once_with()
        self.assertEqual(single_shot.call_args.args[0], 100)

        self.playback.playback_interval_end_seconds = 12.0
        self.player.is_playing.return_value = True
        self.playback.toggle_play_pause()
        self.player.pause.assert_called_once_with()
        self.assertIsNone(self.playback.playback_interval_end_seconds)

    def test_scrub_seek_applies_only_the_latest_position_once(self) -> None:
        self.playback.pending_scrub_seconds = 42.5
        self.playback.apply_pending_scrub_seek()
        self.playback.apply_pending_scrub_seek()
        self.player.set_time_seconds.assert_called_once_with(42.5)

    def test_interval_playback_stops_at_interval_end(self) -> None:
        self.playback.playback_interval_end_seconds = 20.0
        self.player.is_ended.return_value = False
        self.player.get_time_seconds.return_value = 20.0
        self.playback.stop_interval_playback_if_needed(19.0)
        self.player.pause.assert_not_called()
        self.playback.stop_interval_playback_if_needed(20.0)
        self.player.pause.assert_called()
        self.player.set_time_seconds.assert_called_with(20.0)


if __name__ == "__main__":
    unittest.main()
