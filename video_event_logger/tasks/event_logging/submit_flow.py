"""Submit flow: checks before upload, the review dialog, the request and the result."""
from pathlib import Path
from typing import Dict, Optional

from PySide6.QtCore import QByteArray
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QMessageBox

from video_event_logger.services.annotation_api import (
    MAX_INTERVALS_PER_UPLOAD,
    SAVED_LOCALLY,
    UploadOutcome,
    build_upload_request,
    classify_upload_response,
    validate_api_settings,
)
from video_event_logger.services.validation import validate_document
from video_event_logger.ui.submit_dialog import SubmitDialog


class SubmitFlow:
    """Owns one upload at a time and the last answer per video.

    host is the EventLoggingController: it provides the window, the workspace,
    the current session, saving and event-type commits.
    """

    def __init__(self, host, network_manager) -> None:  # type: ignore[no-untyped-def]
        self.host = host
        self.network_manager = network_manager
        self.reply = None  # type: Optional[QNetworkReply]
        self.dialog = None  # type: Optional[SubmitDialog]
        self.results = {}  # type: Dict[Path, UploadOutcome]

    # Entry point -------------------------------------------------------

    def start(self) -> None:
        host = self.host
        window = host.window
        if self.reply is not None:
            return
        if host.document is None:
            QMessageBox.warning(window, "No video", "Video is not loaded.")
            return
        if host.annotation_service.has_pending_interval():
            QMessageBox.warning(
                window,
                "Interval active",
                "Finish or cancel the active interval before uploading annotations.",
            )
            return
        endpoint_url, token = window.api_connection_settings()
        settings_error = validate_api_settings(endpoint_url, token)
        if settings_error is not None:
            QMessageBox.warning(
                window,
                "API settings required",
                "%s\n\nOpen Connection → Settings… to configure uploads." % settings_error,
            )
            return

        host.intervals.commit_event_type_for_export()
        errors = validate_document(host.document)
        if len(host.document.intervals) > MAX_INTERVALS_PER_UPLOAD:
            errors.append(
                "The API accepts at most %d intervals per annotation file." % MAX_INTERVALS_PER_UPLOAD
            )
        if errors:
            QMessageBox.warning(window, "Upload validation failed", "\n".join(errors))
            return
        if not host.saves.checkpoint("Annotations saved and ready to upload.", update_runtime=False):
            return

        document = host.document
        dialog = SubmitDialog(
            document.video_name,
            list(document.intervals),
            float(document.active_work_seconds or 0.0),
            self.has_next_video(),
            window,
        )
        dialog.submit_requested.connect(self.send)
        dialog.cancel_upload_requested.connect(self.abort)
        dialog.settings_requested.connect(window.show_connection_settings)
        dialog.next_video_requested.connect(lambda: host.session.step_playlist(1))
        dialog.finished.connect(lambda _result, current=dialog: self._dialog_closed(current))
        self.dialog = dialog
        dialog.open()

    def has_next_video(self) -> bool:
        paths = self.host.workspace.playlist_panel.paths
        current = self.host.current_video_path
        return current in paths and paths.index(current) + 1 < len(paths)

    def _dialog_closed(self, dialog) -> None:  # type: ignore[no-untyped-def]
        if self.dialog is dialog:
            self.dialog = None
        dialog.deleteLater()

    # Request -----------------------------------------------------------

    def abort(self) -> None:
        if self.reply is not None:
            self.reply.abort()

    def send(self) -> None:
        host = self.host
        if self.reply is not None:
            return
        endpoint_url, token = host.window.api_connection_settings()
        settings_error = validate_api_settings(endpoint_url, token)
        annotation_path = host.last_annotation_path
        payload = None
        if settings_error is None and annotation_path is not None:
            try:
                payload = annotation_path.read_bytes()
            except OSError:
                payload = None
        if settings_error is not None or payload is None:
            self.show_outcome(UploadOutcome(
                "error",
                "Connection settings needed" if settings_error else "Annotation file unavailable",
                settings_error or "The annotation JSON could not be read. " + SAVED_LOCALLY,
                "", "", "settings" if settings_error else "close",
                "Annotation upload failed.",
            ))
            return

        reply = self.network_manager.post(build_upload_request(endpoint_url, token), QByteArray(payload))
        self.reply = reply
        host.window.set_api_upload_available(False)
        host.set_status_text("Uploading annotations…")
        reply.finished.connect(lambda current_reply=reply: self.finish(current_reply))
        if self.dialog is not None:
            self.dialog.show_sending()

    def finish(self, reply: QNetworkReply) -> None:
        host = self.host
        if reply is not self.reply:
            reply.deleteLater()
            return
        self.reply = None
        status_value = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        try:
            status_code = int(status_value) if status_value is not None else None
        except (TypeError, ValueError):
            status_code = None
        response_body = bytes(reply.readAll())
        network_error = reply.error()
        network_error_text = reply.errorString().strip()
        reply.deleteLater()

        host.window.set_api_upload_available(host.saves.file_exists())
        canceled = status_code is None and network_error == QNetworkReply.NetworkError.OperationCanceledError
        outcome = classify_upload_response(status_code, response_body, network_error_text, canceled)
        current = host.current_video_path
        if current is not None and outcome.tone != "canceled":
            self.results[current] = outcome
            playlist = host.workspace.playlist_panel
            if hasattr(playlist, "set_upload_state"):
                playlist.set_upload_state(current, outcome)
        self.show_outcome(outcome)

    def show_outcome(self, outcome: UploadOutcome) -> None:
        self.host.set_status_text(outcome.status_text)
        if self.dialog is not None:
            if outcome.tone == "canceled":
                self.dialog.show_review()
            else:
                self.dialog.show_result(outcome)
            return
        # No dialog (closed meanwhile): fall back to a plain message.
        if outcome.tone == "canceled":
            return
        text = outcome.lead + ("\n\n" + outcome.message if outcome.message else "")
        if outcome.tone == "error":
            QMessageBox.warning(self.host.window, outcome.title, text)
        else:
            QMessageBox.information(self.host.window, outcome.title, text)
