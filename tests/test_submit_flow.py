import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtNetwork import QNetworkReply

from video_event_logger.models.annotation import AnnotationDocument
from video_event_logger.tasks.event_logging.submit_flow import SubmitFlow


class SubmitFlowTest(unittest.TestCase):
    def make_flow(self, annotation_path: Path) -> SubmitFlow:
        host = Mock()
        host.document = AnnotationDocument.empty("sample.mp4")
        host.current_video_path = Path("sample.mp4")
        host.last_annotation_path = annotation_path
        host.workspace.playlist_panel.paths = [Path("sample.mp4"), Path("next.mp4")]
        host.window.api_connection_settings.return_value = (
            "https://example.org/api/v1/annotations",
            "secret-token",
        )
        host.annotation_service.has_pending_interval.return_value = False
        host.saves.checkpoint.return_value = True
        host.saves.file_exists.return_value = True
        flow = SubmitFlow(host, Mock())
        # Short names used by the assertions below.
        flow.window, flow.saves, flow.annotation_service = host.window, host.saves, host.annotation_service
        flow.set_status_text = host.set_status_text
        return flow

    def finished_reply(self, status, body, error=None):  # type: ignore[no-untyped-def]
        reply = Mock()
        reply.attribute.return_value = status
        reply.readAll.return_value = body
        reply.error.return_value = error or QNetworkReply.NetworkError.NoError
        reply.errorString.return_value = ""
        return reply

    @patch("video_event_logger.tasks.event_logging.submit_flow.SubmitDialog")
    def test_upload_opens_review_then_posts_exact_json_with_token_auth(
        self,
        dialog_type: Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            annotation_path = Path(temporary_directory) / "sample.annotations.json"
            payload = b'{"video_name":"sample.mp4","intervals":[]}\n'
            annotation_path.write_bytes(payload)
            flow = self.make_flow(annotation_path)
            reply = Mock()
            flow.network_manager.post.return_value = reply

            flow.start()
            dialog = dialog_type.return_value
            dialog.open.assert_called_once_with()
            # Nothing is sent before the annotator confirms the review step.
            flow.network_manager.post.assert_not_called()
            self.assertTrue(dialog_type.call_args.args[3])  # has next video
            flow.send()

        request, posted_payload = flow.network_manager.post.call_args.args
        self.assertEqual(
            bytes(request.rawHeader("Authorization")),
            b"TokenAuth secret-token",
        )
        self.assertEqual(bytes(posted_payload), payload)
        flow.saves.checkpoint.assert_called_once_with(
            "Annotations saved and ready to upload.",
            update_runtime=False,
        )
        flow.host.intervals.commit_event_type_for_export.assert_called_once_with()
        flow.window.set_api_upload_available.assert_called_once_with(False)
        reply.finished.connect.assert_called_once()
        dialog.show_sending.assert_called_once_with()

    @patch("video_event_logger.tasks.event_logging.submit_flow.QMessageBox.warning")
    def test_active_interval_must_be_finished_before_upload(
        self,
        warning: Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            annotation_path = Path(temporary_directory) / "sample.annotations.json"
            annotation_path.write_text("{}", encoding="utf-8")
            flow = self.make_flow(annotation_path)
            flow.annotation_service.has_pending_interval.return_value = True

            flow.start()

        warning.assert_called_once_with(
            flow.window,
            "Interval active",
            "Finish or cancel the active interval before uploading annotations.",
        )
        flow.network_manager.post.assert_not_called()

    def test_every_server_answer_reaches_the_result_screen(self) -> None:
        cases = [
            (201, b'{"status":"export_queued","message":"5 clips queued"}', "success", "Submitted", "5 clips queued"),
            (201, b'{"status":"export_pending","message":"already pending"}', "success", "Submitted", "already pending"),
            (201, b'{"status":"unrecognized","message":"no batch group"}', "attention", "Submitted, but not matched", "no batch group"),
            (201, b'{"status":"no_events","message":"marked reviewed"}', "success", "Marked as reviewed \u2014 no events", "marked reviewed"),
            (409, b'{"detail":"Already uploaded"}', "attention", "Already uploaded", "Already uploaded"),
            (400, b'{"error":"intervals[0] is invalid"}', "error", "The server rejected the annotations", "intervals[0] is invalid"),
            (401, b'{"detail":"Invalid token."}', "error", "Access token not accepted", "Invalid token."),
            (502, b'{"error":"Tracker unavailable"}', "error", "Server problem \u2014 try again later", "Tracker unavailable"),
            (503, b"", "error", "Server problem \u2014 try again later", "The server could not process the upload. Try again later."),
        ]
        for status, body, tone, title, message in cases:
            with self.subTest(status=status, body=body):
                flow = self.make_flow(Path("unused.json"))
                flow.dialog = Mock()
                reply = self.finished_reply(status, body)
                flow.reply = reply

                flow.finish(reply)

                outcome = flow.dialog.show_result.call_args.args[0]
                self.assertEqual((outcome.tone, outcome.title, outcome.message), (tone, title, message))
                flow.window.set_api_upload_available.assert_called_once_with(True)
                self.assertIs(flow.results[Path("sample.mp4")], outcome)

    def test_canceled_upload_returns_to_review(self) -> None:
        flow = self.make_flow(Path("unused.json"))
        flow.dialog = Mock()
        reply = self.finished_reply(None, b"", QNetworkReply.NetworkError.OperationCanceledError)
        flow.reply = reply

        flow.finish(reply)

        flow.dialog.show_review.assert_called_once_with()
        flow.dialog.show_result.assert_not_called()
        flow.set_status_text.assert_called_once_with("Annotation upload canceled.")

    @patch("video_event_logger.tasks.event_logging.submit_flow.QMessageBox.warning")
    def test_html_404_uses_friendly_endpoint_message_without_dialog(self, warning: Mock) -> None:
        flow = self.make_flow(Path("unused.json"))
        reply = self.finished_reply(
            404,
            b"<!doctype html><html><body><h1>Not Found</h1></body></html>",
            QNetworkReply.NetworkError.ContentNotFoundError,
        )
        flow.reply = reply

        flow.finish(reply)

        warning.assert_called_once()
        self.assertIn(
            "The upload endpoint was not found. Check the URL in Connection \u2192 Settings\u2026",
            warning.call_args.args[2],
        )


if __name__ == "__main__":
    unittest.main()
