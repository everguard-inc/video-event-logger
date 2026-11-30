"""Saving of the working annotation JSON, the save state, export and file reveal."""
from pathlib import Path
from typing import Dict, Optional

from PySide6.QtWidgets import QFileDialog, QMessageBox

from video_event_logger.services.file_manager import show_file_in_folder
from video_event_logger.services.validation import validate_document


class SaveCoordinator:
    """Writes checkpoints of host.document and reports the save state.

    host is the EventLoggingController: it provides the window, workspace, video
    player, ProjectService, the work time monitor and status messages.
    """

    def __init__(self, host) -> None:  # type: ignore[no-untyped-def]
        self.host = host
        self.state = "missing"
        self.last_stable_state = "missing"
        self.last_annotation_path = None  # type: Optional[Path]
        self.export_paths = {}  # type: Dict[Path, Path]

    def file_exists(self) -> bool:
        return self.last_annotation_path is not None and self.last_annotation_path.exists()

    def update_runtime_state(self) -> None:
        host = self.host
        if host.document is None:
            return
        host.project_service.update_runtime_state(
            document=host.document,
            current_event_type=host.intervals.current_event_type(),
            current_position_seconds=host.video_player.get_time_seconds(),
            duration_seconds=host.video_player.get_duration_seconds(),
        )

    def refresh_duration_metadata(self) -> None:
        host = self.host
        if host.document is None:
            return
        host.project_service.update_duration_metadata(
            document=host.document,
            duration_seconds=host.video_player.get_duration_seconds(),
        )

    def checkpoint(self, status_message: str, update_runtime: bool = True, quiet: bool = False) -> bool:
        """Save host.document to its working JSON; False when nothing was written."""
        host = self.host
        if host.document is None:
            return False
        monitor = getattr(host, "work_time_monitor", None)
        if monitor is not None:
            monitor.flush()
        if update_runtime:
            self.update_runtime_state()
        if not quiet:
            self.set_state("saving")
        try:
            errors = validate_document(host.document)
            if errors:
                raise ValueError("\n".join(errors))
            self.last_annotation_path = host.project_service.save(host.document)
        except Exception as exc:
            self.set_state("failed")
            host.set_status_text("Annotation JSON save failed.")
            if not quiet:
                QMessageBox.warning(
                    host.window,
                    "JSON save failed",
                    "Could not save the annotation JSON. The previous valid file was kept.\n\n%s" % exc,
                )
            return False
        if not quiet:
            self.set_state("saved")
            host.set_status_text(status_message)
        return True

    def set_state(self, state: str) -> None:
        window = self.host.window
        self.state = state
        self.host.update_hud_info()
        if state in ("missing", "saved", "failed"):
            self.last_stable_state = state
        if hasattr(window, "set_save_state"):
            window.set_save_state(state)
        if hasattr(window, "set_annotation_file_available"):
            window.set_annotation_file_available(self.file_exists())
        if hasattr(window, "set_api_upload_available"):
            window.set_api_upload_available(self.file_exists())

    def restore_stable_state(self) -> None:
        if self.state == "dirty":
            self.set_state(self.last_stable_state)

    # File > Save Annotations… -------------------------------------------

    def export(self) -> None:
        host = self.host
        window = host.window
        if host.document is None:
            QMessageBox.warning(window, "No video", "Video is not loaded.")
            return
        host.intervals.commit_event_type_for_export()
        errors = validate_document(host.document)
        if errors:
            QMessageBox.warning(window, "Validation failed", "\n".join(errors))
            return
        current = host.current_video_path
        default_dir = str(current.parent) if current else ""
        default_dir = str(window.settings.value("annotations/export_directory", default_dir) or default_dir)
        destination, _ = QFileDialog.getSaveFileName(
            window, "Save Annotations",
            str(Path(default_dir) / (host.document.video_name + ".annotations.json")),
            "Annotations (*.json)",
        )
        if not destination:
            return
        path = Path(destination)
        if not path.suffix:
            path = path.with_suffix(".json")
        if not self.checkpoint("Working annotations saved."):
            return
        try:
            host.project_service.store.export(host.document, path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(window, "Export failed", str(exc))
            return
        window.settings.setValue("annotations/export_directory", str(path.parent))
        self.export_paths[current] = path
        host.set_status_text("Annotations exported to %s" % path)
        label = host.workspace.playlist_panel.annotation_label
        label.setText("Exported snapshot: %s\nUse Save Annotations again after editing." % path.name)
        label.setToolTip(str(path))

    def show_file_in_folder(self) -> None:
        path = self.export_paths.get(self.host.current_video_path) or self.annotation_path_for_ui()
        if path is not None:
            show_file_in_folder(path)

    def annotation_path_for_ui(self) -> Optional[Path]:
        host = self.host
        if self.last_annotation_path is not None:
            return self.last_annotation_path
        missing = (host.window, "No annotations", "No annotation JSON has been saved yet.")
        if host.document is None:
            QMessageBox.warning(*missing)
            return None
        annotation_path = host.project_service.annotation_path_for_video_name(host.document.video_name)
        if not annotation_path.exists():
            QMessageBox.warning(*missing)
            return None
        return annotation_path
