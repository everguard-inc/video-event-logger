"""The current video and its annotation document: opening, switching, imports and Recent."""
import json
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from video_event_logger.app_config import DEFAULT_EVENT_TYPE
from video_event_logger.application.project_service import ProjectService
from video_event_logger.models.annotation import AnnotationDocument
from video_event_logger.services.annotation_store import AnnotationStore, CorruptedAnnotationError
from video_event_logger.services.path_utils import is_supported_video
from video_event_logger.services.validation import validate_document
from video_event_logger.tasks.event_logging.ui.playlist_panel import AnnotationSourceDialog


class VideoSession:
    """Owns the current video and annotation document and moves between videos.

    host is the EventLoggingController: it provides the window, workspace, video
    player, services, saving and the UI refresh after a switch.
    """

    def __init__(self, host) -> None:  # type: ignore[no-untyped-def]
        self.host = host
        self.document = None  # type: Optional[AnnotationDocument]
        self.current_video_path = None  # type: Optional[Path]

    def open_video_file(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self.host.window, "Open Videos", "", "Video files (*.mp4 *.mkv)"
        )
        if paths:
            self.add_videos([Path(path) for path in paths])

    def open_video_folder(self) -> None:
        directory = QFileDialog.getExistingDirectory(self.host.window, "Open Video Folder")
        if not directory:
            return
        self.open_video_folder_path(Path(directory))

    def open_video_folder_path(self, directory: Path) -> None:
        try:
            paths = sorted((p for p in directory.iterdir() if p.is_file() and is_supported_video(p)),
                           key=lambda p: p.name.casefold())
        except OSError as exc:
            QMessageBox.warning(self.host.window, "Cannot open folder", str(exc))
            return
        if not paths:
            QMessageBox.information(self.host.window, "No videos", "This folder contains no MP4 or MKV videos.")
            return
        if self.add_videos(paths):
            self.record_recent("folder", directory)

    def add_videos(self, paths) -> bool:
        paths = [path.resolve() for path in paths if is_supported_video(path)]
        if not paths:
            return False
        dialog = AnnotationSourceDialog(paths[0], self.host.window)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        if not self.open_video_path(paths[0], dialog.annotation_path()):
            return False
        self.host.workspace.playlist_panel.add_paths(paths)
        # All explicitly selected videos belong in history, with the active one first.
        for path in reversed(paths):
            if path.is_file():
                self.record_recent("video", path)
        return True

    def record_recent(self, kind, path, video=None) -> None:
        history = getattr(self.host.window, "recent_files", None)
        if history is not None:
            history.record(kind, path, video)

    def open_recent(self, entry) -> None:
        path = Path(entry["path"])
        if entry["kind"] == "video":
            self.open_video_path(path)
        elif entry["kind"] == "folder":
            self.open_video_folder_path(path)
        elif entry["kind"] == "annotations":
            video = Path(entry["video"])
            if video == self.current_video_path:
                self.open_annotations_path(path)
            else:
                self.open_video_path(video, path)

    def save_before_switch(self) -> bool:
        if self.document is None:
            return True
        if self.host.annotation_service.has_pending_interval():
            QMessageBox.warning(self.host.window, "Interval active", "Finish the interval or cancel it with Q before switching video or annotations.")
            return False
        self.host.intervals.event_type_apply_timer.stop()
        self.host.intervals.active_event_type = self.host.workspace.event_type_text().strip() or DEFAULT_EVENT_TYPE
        return self.host.saves.checkpoint("Current annotations saved.")

    def read_import(self, path: Path, video_path: Path, duration=None):
        # Imported files are read without recovery renames or writes to their source.
        try:
            def reject_constant(value):
                raise ValueError("Invalid number: " + value)
            data = json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant)
            if not isinstance(data, dict) or not isinstance(data.get("intervals"), list):
                raise ValueError("Expected an annotation JSON object with an intervals list.")
            if any(not isinstance(item, dict) or not all(key in item for key in ("start_time_seconds", "end_time_seconds")) for item in data["intervals"]):
                raise ValueError("Every interval must contain start_time_seconds and end_time_seconds.")
            document = AnnotationDocument.from_dict(data)
            original_name = document.video_name
            document.video_name = video_path.name
            if duration is not None:
                document.video_metadata.duration_seconds = duration
            errors = validate_document(document)
            if errors:
                raise ValueError("\n".join(errors))
            if original_name and original_name != video_path.name:
                answer = QMessageBox.question(self.host.window, "Different video name",
                    "These annotations name %s, but the selected video is %s. Use them for this video?" % (original_name, video_path.name),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return None
            return document
        except (OSError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            QMessageBox.warning(self.host.window, "Cannot open annotations", str(exc))
            return None

    def open_video_path(self, video_path: Path, annotation_path: Optional[Path] = None, autoplay=False) -> bool:
        video_path = video_path.resolve()
        if getattr(self.host, "download_queue", None) is not None and self.host.download_queue.reserves_path(video_path):
            self.host.set_status_text("This file is being downloaded. Wait for the download to finish before opening it.")
            return False
        if not video_path.is_file() or not is_supported_video(video_path):
            QMessageBox.warning(self.host.window, "Cannot open video", "Select an existing MP4 or MKV file.\n%s" % video_path)
            return False
        if not self.save_before_switch():
            return False
        project = ProjectService(AnnotationStore(video_path))
        document = project.create_empty_document(video_path.name)
        if annotation_path is not None:
            document = self.read_import(annotation_path, video_path)
            if document is None:
                return False
        else:
            paths = project.existing_paths(video_path.name)
            legacy_paths = {}
            for old_key, source_key in (("legacy_annotation", "annotation"),
                                        ("legacy_backup", "backup"),
                                        ("legacy_autosave", "legacy_autosave")):
                if old_key in paths:
                    legacy_paths[source_key] = paths[old_key]
            legacy = project.existing_sources(legacy_paths)
            sources = project.existing_sources({key: value for key, value in paths.items() if not key.startswith("legacy_")})
            if not sources and legacy:
                answer = QMessageBox.question(self.host.window, "Existing annotations",
                    "Older annotations were found for this filename. Load them for this video?\n\n%s" % legacy[0],
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if answer == QMessageBox.StandardButton.Yes:
                    sources = legacy
            recovered = False
            for source in sources:
                try:
                    document = project.load_document(source, video_path.name)
                    document.video_name = video_path.name
                    if validate_document(document):
                        raise ValueError("Invalid saved annotation data")
                    recovered = True
                    break
                except (OSError, ValueError, TypeError, AttributeError, OverflowError, CorruptedAnnotationError) as exc:
                    QMessageBox.warning(self.host.window, "Cannot load saved annotations", "%s\n%s\nTrying the next recovery file, if available." % (source, exc))
                    document = project.create_empty_document(video_path.name)
            if sources and not recovered:
                return False
        if self.current_video_path == video_path and self.document is not None:
            document.active_work_seconds = max(document.active_work_seconds, self.document.active_work_seconds)
        self.host.playback.preview_generation += 1
        if not self.host.video_player.load_video(video_path):
            QMessageBox.warning(self.host.window, "VLC unavailable", "Could not initialize VLC playback.\n%s" % self.host.video_player.last_error)
            return False
        self.host.intervals.event_type_apply_timer.stop()
        self.host.playback.scrub_seek_timer.stop()
        self.host.playback.pending_scrub_seconds = None
        self.host.playback.cancel_interval_playback()
        self.host.intervals.interval_undo = []
        self.host.auto_advance_handled = False
        self.current_video_path = video_path
        self.host.project_service = project
        self.document = document
        monitor = getattr(self.host, "work_time_monitor", None)
        if monitor is not None:
            monitor.attach(document)
        self.host.annotation_service.set_document(document)
        annotation_file = project.annotation_path_for_video_name(document.video_name)
        self.host.last_annotation_path = annotation_file if annotation_file.exists() else None
        self.host.set_video_loaded(True)
        self.host.window.set_video_rotation_degrees(self.host.video_player.rotation_degrees)
        self.host.workspace.player_panel.annotation_timeline.zoom.setValue(1)
        self.host.workspace.playlist_panel.add_paths([video_path])
        self.host.workspace.playlist_panel.set_current(video_path)
        self.host.workspace.playlist_panel.annotation_label.setText("Autosave in results folder\nUse Save Annotations to export.")
        self.host.workspace.playlist_panel.annotation_label.setToolTip(str(annotation_file))
        self.host.saves.refresh_duration_metadata()
        self.host.refresh_ui_from_document()
        target = document.last_playback_position_seconds
        if self.document.video_metadata.duration_seconds is not None and target >= self.document.video_metadata.duration_seconds:
            target = 0.0
        self.host.saves.checkpoint("Annotation JSON saved.", update_runtime=False)
        self.host.playback.prepare_video_preview(0.0 if autoplay else target, autoplay=autoplay)
        self.host.intervals.clear_event_type_focus()
        self.record_recent("video", video_path)
        if annotation_path is not None:
            self.record_recent("annotations", annotation_path, video_path)
        return True

    def open_annotations(self) -> None:
        if not self.host.has_loaded_video():
            return
        path, _ = QFileDialog.getOpenFileName(self.host.window, "Open Annotations", str(self.current_video_path.parent), "Annotations (*.json)")
        if not path:
            return
        self.open_annotations_path(Path(path))

    def open_annotations_path(self, path: Path) -> None:
        document = self.read_import(path, self.current_video_path, self.host.video_player.get_duration_seconds())
        if document is None or not self.save_before_switch():
            return
        # Reimporting intervals must not erase time already spent on this video
        # or double-count a previously exported copy of its counter.
        document.active_work_seconds = max(document.active_work_seconds, self.document.active_work_seconds)
        self.document = document
        self.host.work_time_monitor.attach(document)
        self.host.annotation_service.set_document(document)
        self.host.intervals.interval_undo = []
        self.host.playback.cancel_interval_playback()
        self.host.saves.refresh_duration_metadata()
        self.host.refresh_ui_from_document()
        self.host.saves.checkpoint("Imported annotations saved to the working file.")
        self.record_recent("annotations", path, self.current_video_path)

    def activate_playlist_row(self, row: int, autoplay=False) -> None:
        paths = self.host.workspace.playlist_panel.paths
        if 0 <= row < len(paths) and paths[row] != self.current_video_path:
            if not self.open_video_path(paths[row], autoplay=autoplay):
                self.host.workspace.playlist_panel.set_current(self.current_video_path)

    def step_playlist(self, delta: int, autoplay=False) -> None:
        paths = self.host.workspace.playlist_panel.paths
        if self.current_video_path in paths:
            self.activate_playlist_row(paths.index(self.current_video_path) + delta, autoplay)
