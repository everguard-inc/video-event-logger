import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from video_event_logger.tasks.event_logging.video_session import VideoSession


class VideoSessionTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.host = Mock()
        self.session = VideoSession(self.host)

    def test_file_being_downloaded_is_not_opened_and_nothing_is_saved(self) -> None:
        target = self.root / "queued.mp4"
        target.touch()
        self.host.download_queue.reserves_path.return_value = True
        with patch.object(self.session, "save_before_switch") as save:
            self.assertFalse(self.session.open_video_path(target))
        save.assert_not_called()
        self.host.download_queue.reserves_path.assert_called_once_with(target)
        self.assertIsNone(self.session.current_video_path)

    @patch("video_event_logger.tasks.event_logging.video_session.QMessageBox.warning")
    def test_unsupported_file_is_rejected(self, warning: Mock) -> None:
        self.host.download_queue.reserves_path.return_value = False
        notes = self.root / "notes.txt"
        notes.touch()
        self.assertFalse(self.session.open_video_path(notes))
        warning.assert_called_once()

    def test_playlist_steps_stay_within_the_list(self) -> None:
        paths = [self.root / name for name in ("a.mp4", "b.mp4", "c.mp4")]
        self.host.workspace.playlist_panel.paths = paths
        self.session.current_video_path = paths[2]
        with patch.object(self.session, "open_video_path", return_value=True) as open_path:
            self.session.step_playlist(1)
            open_path.assert_not_called()
            self.session.step_playlist(-1)
            open_path.assert_called_once_with(paths[1], autoplay=False)

    def test_failed_switch_keeps_current_video_selected(self) -> None:
        paths = [self.root / "a.mp4", self.root / "b.mp4"]
        self.host.workspace.playlist_panel.paths = paths
        self.session.current_video_path = paths[0]
        with patch.object(self.session, "open_video_path", return_value=False):
            self.session.activate_playlist_row(1)
        self.host.workspace.playlist_panel.set_current.assert_called_once_with(paths[0])


if __name__ == "__main__":
    unittest.main()
