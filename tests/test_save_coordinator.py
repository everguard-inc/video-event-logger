import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from video_event_logger.application.project_service import ProjectService
from video_event_logger.models.annotation import AnnotationDocument
from video_event_logger.models.interval import Interval
from video_event_logger.services.annotation_store import AnnotationStore
from video_event_logger.tasks.event_logging.save_coordinator import SaveCoordinator


class SaveCoordinatorTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patcher = patch("video_event_logger.services.path_utils.RESULTS_DIR", Path(temporary.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.host = Mock()
        self.host.document = AnnotationDocument.empty("clip.mp4")
        self.host.project_service = ProjectService(AnnotationStore())
        self.host.intervals.current_event_type.return_value = "event"
        self.host.video_player.get_time_seconds.return_value = 3.5
        self.host.video_player.get_duration_seconds.return_value = 60.0
        self.saves = SaveCoordinator(self.host)

    def test_checkpoint_writes_json_and_reports_saved(self) -> None:
        self.assertTrue(self.saves.checkpoint("Saved."))

        data = json.loads(self.saves.last_annotation_path.read_text())
        self.assertEqual(data["video_name"], "clip.mp4")
        self.assertEqual(data["last_playback_position_seconds"], 3.5)
        self.assertEqual((self.saves.state, self.saves.last_stable_state), ("saved", "saved"))
        self.assertTrue(self.saves.file_exists())
        self.host.work_time_monitor.flush.assert_called_once_with()
        self.host.window.set_save_state.assert_called_with("saved")
        self.host.set_status_text.assert_called_with("Saved.")

    @patch("video_event_logger.tasks.event_logging.save_coordinator.QMessageBox.warning")
    def test_invalid_document_keeps_previous_file_and_reports_failure(self, warning: Mock) -> None:
        self.assertTrue(self.saves.checkpoint("Saved."))
        previous = self.saves.last_annotation_path.read_text()
        self.host.document.intervals = [Interval.create(1, 5.0, 2.0, "event", "")]

        self.assertFalse(self.saves.checkpoint("Saved."))

        self.assertEqual(self.saves.state, "failed")
        self.assertEqual(self.saves.last_annotation_path.read_text(), previous)
        warning.assert_called_once()

    @patch("video_event_logger.tasks.event_logging.save_coordinator.QMessageBox.warning")
    def test_quiet_checkpoint_shows_no_dialog_and_keeps_visible_state(self, warning: Mock) -> None:
        self.saves.set_state("dirty")
        self.assertTrue(self.saves.checkpoint("Work time saved.", update_runtime=False, quiet=True))
        self.assertEqual(self.saves.state, "dirty")
        warning.assert_not_called()

    def test_dirty_state_returns_to_last_stable_state(self) -> None:
        self.saves.checkpoint("Saved.")
        self.saves.set_state("dirty")
        self.saves.restore_stable_state()
        self.assertEqual(self.saves.state, "saved")

    def test_no_document_writes_nothing(self) -> None:
        self.host.document = None
        self.assertFalse(self.saves.checkpoint("Saved."))
        self.assertIsNone(self.saves.last_annotation_path)


if __name__ == "__main__":
    unittest.main()
