import math
import os
import sys
from ctypes.util import find_library
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from video_event_logger.ui.fullscreen_hud import FullscreenHud


def _detect_linux_libvlc() -> Optional[str]:
    configured_path = os.environ.get("PYTHON_VLC_LIB_PATH", "")
    if configured_path and (not os.path.isabs(configured_path) or os.path.isfile(configured_path)):
        return configured_path

    for candidate in (
        "/usr/lib/x86_64-linux-gnu/libvlc.so.5",
        "/lib/x86_64-linux-gnu/libvlc.so.5",
        "/usr/local/lib/libvlc.so.5",
    ):
        if os.path.isfile(candidate):
            return candidate

    detected = find_library("vlc")
    return detected or None


def _detect_linux_vlc_plugins(libvlc_path: Optional[str]) -> Optional[str]:
    configured_path = os.environ.get("VLC_PLUGIN_PATH", "")
    if configured_path and os.path.isdir(configured_path):
        return configured_path

    candidates = []
    if libvlc_path and os.path.isabs(libvlc_path):
        candidates.append(str(Path(libvlc_path).parent / "vlc" / "plugins"))
    candidates.extend(
        (
            "/usr/lib/x86_64-linux-gnu/vlc/plugins",
            "/usr/lib/vlc/plugins",
            "/usr/local/lib/vlc/plugins",
        )
    )
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return None


def _configure_vlc_environment() -> None:
    if not sys.platform.startswith("linux"):
        return

    libvlc_path = _detect_linux_libvlc()
    plugin_path = _detect_linux_vlc_plugins(libvlc_path)
    if libvlc_path:
        os.environ["PYTHON_VLC_LIB_PATH"] = libvlc_path
    elif os.path.isabs(os.environ.get("PYTHON_VLC_LIB_PATH", "")):
        os.environ.pop("PYTHON_VLC_LIB_PATH", None)
    if plugin_path:
        os.environ["VLC_PLUGIN_PATH"] = plugin_path
    elif os.environ.get("VLC_PLUGIN_PATH"):
        os.environ.pop("VLC_PLUGIN_PATH", None)


def _vlc_initialization_attempts(
    platform_name: Optional[str] = None,
) -> List[List[str]]:
    platform_name = platform_name or sys.platform
    # VLC 3's direct-rendering decoder buffers can be invalidated by a paused
    # seek/flush (get_buffer/thread_get_buffer failures). Let libavcodec own its
    # software frame buffers; keep decoding threads and hardware policy intact.
    if platform_name.startswith("linux"):
        # VLC 3.0.9.2 on Ubuntu 20.04 can render VA-API frames with shifted
        # chroma planes (a green band at the top). The VA-API DRM path avoids
        # the affected decoder/output interop, while plain X11 remains
        # embeddable through libVLC on both Xorg and Ubuntu 24.04's XWayland.
        # Qt owns the application's HUD, so VLC subpictures/OSD are unnecessary
        # and would otherwise trigger repeated YUVA -> VAOP blending errors.
        stable_linux_args = [
            "--ignore-config",
            "--no-avcodec-dr",
            "--avcodec-hw=vaapi_drm",
            "--vout=xcb_x11",
            "--no-osd",
            "--no-spu",
            "--no-video-title-show",
        ]
        return [
            stable_linux_args,
            ["--no-avcodec-dr", "--avcodec-hw=none", "--vout=xcb_x11", "--no-video-title-show"],
            ["--no-avcodec-dr", "--no-video-title-show"],
        ]
    return [
        ["--no-avcodec-dr", "--avcodec-hw=none", "--no-video-title-show"],
        ["--no-avcodec-dr", "--no-video-title-show"],
        ["--no-avcodec-dr"],
    ]


_configure_vlc_environment()

try:
    import vlc
except (ImportError, NotImplementedError, OSError, SystemExit) as exc:
    vlc = None
    VLC_IMPORT_ERROR = exc
else:
    VLC_IMPORT_ERROR = None


class VideoPlayer(QWidget):
    # With some decoders/outputs (e.g. NVIDIA VDPAU + OpenGL) a seek while paused updates
    # VLC's position but not the picture. VLC's next_frame() shows the frame the seek
    # landed on, but only once the seek has finished decoding; 0.5 s covers a 2 s GOP of
    # 2880x1620 HEVC on a GTX/RTX laptop (0.25 s was not enough).
    PAUSED_SEEK_SHOW_DELAY_MS = 500

    fullscreen_toggle_requested = Signal()
    fullscreen_seek_previewed = Signal(float)
    fullscreen_seek_requested = Signal(float)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.instance = None
        self.media_player = None
        self.current_path = None  # type: Optional[Path]
        self.last_error = None  # type: Optional[str]
        self.rotation_degrees = 0
        # Index of the frame on screen after our own frame steps. VLC's get_time() is not
        # reliable after next_frame() or a paused seek, so frame steps count frames here.
        self._frame_index = None  # type: Optional[int]
        self._paused_seek_shown = True
        self._show_paused_seek_timer = QTimer(self)
        self._show_paused_seek_timer.setSingleShot(True)
        self._show_paused_seek_timer.setInterval(self.PAUSED_SEEK_SHOW_DELAY_MS)
        self._show_paused_seek_timer.timeout.connect(self._show_paused_seek)

        self.video_surface = QWidget(self)
        self.video_surface.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.video_surface.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self.video_surface.setMinimumHeight(120)
        self.video_surface.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.video_surface.setStyleSheet("background: #111;")
        self.video_surface.setMouseTracking(True)
        self.video_surface.installEventFilter(self)
        self.fullscreen_hud = FullscreenHud(self.video_surface)
        self.fullscreen_hud.seek_previewed.connect(self.fullscreen_seek_previewed.emit)
        self.fullscreen_hud.seek_requested.connect(self.fullscreen_seek_requested.emit)
        self.fullscreen_hud.seek_relative_requested.connect(self.seek_relative)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.video_surface, 1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        if vlc is None:
            self.last_error = "python-vlc could not be imported: %s" % VLC_IMPORT_ERROR
            self.video_surface.setToolTip(self.last_error)
            return

        self._initialize_vlc()

    def set_fullscreen_hud_active(self, active: bool) -> None:
        self.fullscreen_hud.set_active(active)

    def update_fullscreen_hud_timeline(
        self,
        current_seconds: float,
        duration_seconds: Optional[float],
    ) -> None:
        self.fullscreen_hud.update_timeline(current_seconds, duration_seconds)

    def set_fullscreen_hud_playback_active(self, active: bool) -> None:
        self.fullscreen_hud.set_playback_active(active)

    def set_fullscreen_hud_controls_always_visible(self, enabled: bool) -> None:
        self.fullscreen_hud.set_controls_always_visible(enabled)

    def set_fullscreen_hud_speed(self, speed: float) -> None:
        self.fullscreen_hud.set_speed(speed)

    def set_fullscreen_hud_interval_start(self, start_seconds: Optional[float]) -> None:
        self.fullscreen_hud.set_pending_interval_start(start_seconds)

    def set_fullscreen_hud_interval_state(
        self,
        start_seconds: Optional[float],
        persistent: bool,
    ) -> None:
        self.fullscreen_hud.set_pending_interval_start(start_seconds, persistent)

    def notify_fullscreen_user_activity(self) -> None:
        self.fullscreen_hud.notify_user_activity()

    def show_fullscreen_notification(
        self,
        text: str,
        level: str = "info",
        persistent: bool = False,
    ) -> None:
        self.fullscreen_hud.show_notification(text, level, persistent)

    def eventFilter(self, watched, event) -> bool:  # type: ignore[no-untyped-def]
        if (
            watched is self.video_surface
            and event.type() == QEvent.Type.MouseButtonDblClick
        ):
            self.fullscreen_toggle_requested.emit()
            return True
        return super().eventFilter(watched, event)

    def is_available(self) -> bool:
        return self.media_player is not None and self.instance is not None

    def _initialize_vlc(self) -> bool:
        attempts = _vlc_initialization_attempts()

        rotation_args = self._rotation_vlc_args()
        errors = []
        for args in attempts:
            full_args = args + rotation_args
            try:
                instance = vlc.Instance(*full_args)
                if instance is None:
                    errors.append("vlc.Instance returned None for args: %s" % (full_args or ["<none>"]))
                    continue
                media_player = instance.media_player_new()
                if media_player is None:
                    errors.append("media_player_new returned None for args: %s" % (full_args or ["<none>"]))
                    continue
                self.instance = instance
                self.media_player = media_player
                self.last_error = None
                return True
            except Exception as exc:
                errors.append("%s for args: %s" % (exc, full_args or ["<none>"]))

        self.instance = None
        self.media_player = None
        self.last_error = (
            "Could not initialize VLC. Attempts: %s. "
            "PYTHON_VLC_LIB_PATH=%s VLC_PLUGIN_PATH=%s"
        ) % (
            " | ".join(errors),
            os.environ.get("PYTHON_VLC_LIB_PATH", ""),
            os.environ.get("VLC_PLUGIN_PATH", ""),
        )
        self.video_surface.setToolTip(self.last_error)
        return False

    def _rotation_vlc_args(self) -> List[str]:
        if self.rotation_degrees == 0:
            return []
        return ["--video-filter=transform", "--transform-type=%d" % self.rotation_degrees]

    def load_video(self, path: Path) -> bool:
        if not self.is_available():
            return False
        media = self._create_media(path)
        # Stop the old input/decoder before replacing media. set_media retains
        # its own media reference, so release our creation reference afterwards.
        self.media_player.stop()
        try:
            self.media_player.set_media(media)
        finally:
            media.release()
        self._attach_video_surface()
        self._forget_frame_position()
        self.current_path = path
        self.last_error = None
        self.video_surface.setToolTip("")
        return True

    def play_pause(self) -> None:
        if not self.is_available():
            return
        if self.media_player.is_playing():
            self.pause()
        else:
            if self.is_ended() or self.is_at_end():
                self.restart()
            self._forget_frame_position()
            self.media_player.play()

    def pause(self) -> None:
        if not self.is_available():
            return
        if hasattr(self.media_player, "set_pause"):
            self.media_player.set_pause(1)
        elif self.media_player.is_playing():
            self.media_player.pause()

    def play(self) -> None:
        if self.is_available():
            if self.is_ended() or self.is_at_end():
                self.restart()
            self._forget_frame_position()
            self.media_player.play()

    def is_playing(self) -> bool:
        if not self.is_available():
            return False
        return bool(self.media_player.is_playing())

    def is_ended(self) -> bool:
        if not self.is_available() or vlc is None:
            return False
        return self.media_player.get_state() == vlc.State.Ended

    def restart(self) -> None:
        if not self.is_available():
            return
        self._forget_frame_position()
        self.media_player.stop()
        self.media_player.set_time(0)

    def is_at_end(self) -> bool:
        duration = self.get_duration_seconds()
        if duration is None:
            return False
        return self.get_time_seconds() >= max(0.0, duration - 0.25)

    def seek_relative(self, seconds_delta: float) -> None:
        if not self.is_available():
            return
        current = self.get_time_seconds()
        target = max(0.0, current + seconds_delta)
        duration = self.get_duration_seconds()
        if duration is not None:
            target = min(target, duration)
        self.set_time_seconds(target)

    def set_time_seconds(self, seconds: float) -> None:
        if self.is_available():
            self._frame_index = None
            self._seek_milliseconds(max(0.0, seconds) * 1000)

    def get_time_seconds(self) -> float:
        if not self.is_available():
            return 0.0
        if self._frame_index is not None and not self.media_player.is_playing():
            return self._frame_index * self.get_frame_duration_seconds()
        milliseconds = self.media_player.get_time()
        if milliseconds < 0:
            return 0.0
        return milliseconds / 1000.0

    def get_duration_seconds(self) -> Optional[float]:
        if not self.is_available():
            return None
        milliseconds = self.media_player.get_length()
        if milliseconds <= 0:
            return None
        return milliseconds / 1000.0

    def set_rate(self, rate: float) -> bool:
        if not self.is_available():
            return False
        result = self.media_player.set_rate(rate)
        return result == 0

    def step_forward_frame(self) -> bool:
        if not self.is_available():
            return False
        index = self._current_frame_index()
        self.pause()
        last = self._last_frame_index()
        if last is not None and index >= last:
            return True
        if self._paused_seek_shown:
            # next_frame() decodes exactly one frame; a seek of +1/fps can repeat or skip one.
            self._show_paused_seek_timer.stop()
            self.media_player.next_frame()
            self._frame_index = index + 1
        else:
            # The previous seek is not on screen yet, so next_frame() would only reveal it.
            self._seek_to_frame(index + 1)
        return True

    def step_backward_frame(self) -> bool:
        if not self.is_available():
            return False
        index = self._current_frame_index()
        self.pause()
        if index > 0:
            # VLC has no previous-frame call: seek into the previous frame and show it.
            self._seek_to_frame(index - 1)
        return True

    def _seek_to_frame(self, index: int) -> None:
        # A paused seek shows the first frame at or after the target, so aim inside the gap
        # before the frame instead of at its exact (rounded) timestamp.
        self._seek_milliseconds((index - 0.5) * self.get_frame_duration_seconds() * 1000, paused=True)
        self._frame_index = index

    def _seek_milliseconds(self, milliseconds: float, paused: Optional[bool] = None) -> None:
        self.media_player.set_time(int(max(0.0, milliseconds)))
        if paused is None:
            paused = self._is_paused()
        if paused:
            self._paused_seek_shown = False
            self._show_paused_seek_timer.start()

    def _show_paused_seek(self) -> None:
        if self._paused_seek_shown or not self.is_available() or not self._is_paused():
            return
        if self._frame_index is None:
            # next_frame() moves VLC's clock; remember the frame the seek landed on first.
            self._frame_index = self._current_frame_index()
        self.media_player.next_frame()
        self._paused_seek_shown = True

    def _forget_frame_position(self) -> None:
        self._frame_index = None
        self._paused_seek_shown = True
        self._show_paused_seek_timer.stop()

    def _is_paused(self) -> bool:
        return vlc is not None and self.media_player.get_state() == vlc.State.Paused

    def _current_frame_index(self) -> int:
        if self._frame_index is not None:
            return self._frame_index
        milliseconds = max(0, self.media_player.get_time())
        # A seek to t shows the first frame starting at or after t.
        return max(0, math.ceil(milliseconds / 1000.0 / self.get_frame_duration_seconds() - 0.01))

    def _last_frame_index(self) -> Optional[int]:
        duration = self.get_duration_seconds()
        if duration is None:
            return None
        return max(0, int(duration / self.get_frame_duration_seconds()) - 1)

    def get_frame_duration_seconds(self) -> float:
        fps = self.get_fps()
        if fps is None or fps <= 0:
            return 1.0 / 30.0
        return 1.0 / fps

    def get_fps(self) -> Optional[float]:
        if not self.is_available():
            return None
        try:
            fps = float(self.media_player.get_fps())
        except Exception:
            return None
        if fps <= 0:
            return None
        return fps

    def rotate_clockwise(self) -> int:
        next_rotation = (self.rotation_degrees + 90) % 360
        if not self.set_rotation_degrees(next_rotation):
            return self.rotation_degrees
        return self.rotation_degrees

    def set_rotation_degrees(self, degrees: int) -> bool:
        normalized = degrees % 360
        if normalized not in (0, 90, 180, 270):
            return False
        if self.is_playing():
            return False
        if normalized == self.rotation_degrees:
            return True
        previous_rotation = self.rotation_degrees
        self.rotation_degrees = normalized
        if self.current_path is None:
            return True
        if self._reload_current_media():
            return True
        self.rotation_degrees = previous_rotation
        self._reload_current_media()
        return False

    def _create_media(self, path: Path):
        return self.instance.media_new(str(path))

    def _reload_current_media(self) -> bool:
        if not self.is_available() or self.current_path is None:
            return False
        position_seconds = self.get_time_seconds()
        was_playing = self.is_playing()
        try:
            current_rate = self.media_player.get_rate()
        except Exception:
            current_rate = 1.0

        path = self.current_path
        self.media_player.stop()
        if not self._initialize_vlc():
            return False
        self.load_video(path)
        self.media_player.play()
        QTimer.singleShot(100, lambda: self.set_rate(current_rate))
        QTimer.singleShot(180, lambda: self.set_time_seconds(position_seconds))
        if not was_playing:
            QTimer.singleShot(360, self.pause)
        return True

    def _attach_video_surface(self) -> None:
        if not self.is_available():
            return
        window_id = int(self.video_surface.winId())
        if sys.platform.startswith("linux"):
            self.media_player.set_xwindow(window_id)
        elif sys.platform == "darwin":
            self.media_player.set_nsobject(window_id)
        elif sys.platform.startswith("win"):
            self.media_player.set_hwnd(window_id)
        try:
            self.media_player.video_set_mouse_input(False)
            self.media_player.video_set_key_input(False)
        except (AttributeError, TypeError):
            pass
