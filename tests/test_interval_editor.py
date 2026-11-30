import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from video_event_logger.application.annotation_service import AnnotationService
from video_event_logger.models.annotation import AnnotationDocument
from video_event_logger.tasks.event_logging.interval_editor import IntervalEditor


class IntervalEditorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.host = Mock()
        self.host.document = AnnotationDocument.empty("clip.mp4")
        self.host.annotation_service = AnnotationService()
        self.host.annotation_service.set_document(self.host.document)
        self.host.has_loaded_video.return_value = True
        self.host.workspace.show_popup_after_interval.return_value = False
        self.host.workspace.event_type_text.return_value = "forklift"
        self.host.saves.checkpoint.return_value = True
        self.editor = IntervalEditor(self.host, None)

    @patch("video_event_logger.tasks.event_logging.interval_editor.QMessageBox.warning")
    def test_end_without_start_notifies_without_a_modal(self, warning: Mock) -> None:
        self.host.video_player.get_time_seconds.return_value = 4.0
        self.editor.set_interval_end()
        warning.assert_not_called()
        self.assertEqual(self.host.document.intervals, [])
        self.host.set_status_text.assert_called_once()

    def test_start_end_then_undo_returns_to_recording(self) -> None:
        self.editor.active_event_type = "forklift"
        self.host.video_player.get_time_seconds.return_value = 2.0
        self.editor.set_interval_start()
        self.host.video_player.get_time_seconds.return_value = 6.5
        self.editor.set_interval_end()
        self.assertEqual([(i.start_time_seconds, i.end_time_seconds, i.event_type) for i in self.host.document.intervals],
                         [(2.0, 6.5, "forklift")])

        self.host.should_ignore_hotkey.return_value = False
        self.editor.undo_interval_edit()

        self.assertEqual(self.host.document.intervals, [])
        self.assertEqual(self.host.annotation_service.pending_start_seconds, 2.0)

    def test_commit_for_export_applies_the_typed_event_type(self) -> None:
        self.editor.commit_event_type_for_export()
        self.assertEqual(self.editor.active_event_type, "forklift")
        self.assertEqual(self.host.document.current_event_type, "forklift")
        self.host.saves.update_runtime_state.assert_called_once_with()
        self.assertFalse(self.editor.event_type_apply_timer.isActive())


if __name__ == "__main__":
    unittest.main()
