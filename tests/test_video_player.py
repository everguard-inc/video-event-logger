import math
import unittest
from pathlib import Path
from unittest.mock import Mock

from PySide6.QtWidgets import QApplication

from video_event_logger.ui import video_player as video_player_module
from video_event_logger.ui.video_player import VideoPlayer, _vlc_initialization_attempts


class VideoPlayerConfigurationTest(unittest.TestCase):
    def test_linux_uses_vaapi_drm_and_embeddable_x11_output(self) -> None:
        attempts = _vlc_initialization_attempts(
            platform_name="linux",
        )

        self.assertIn("--ignore-config", attempts[0])
        self.assertIn("--avcodec-hw=vaapi_drm", attempts[0])
        self.assertIn("--vout=xcb_x11", attempts[0])
        self.assertIn("--no-osd", attempts[0])
        self.assertIn("--no-spu", attempts[0])
        self.assertFalse(any(option.startswith("--plugin-path=") for option in attempts[0]))

    def test_non_linux_does_not_force_the_x11_output(self) -> None:
        attempts = _vlc_initialization_attempts(platform_name="darwin")

        self.assertNotIn("--vout=xcb_x11", attempts[0])

    def test_decoder_buffers_are_independent_of_video_output_in_every_fallback(self):
        for platform in ("linux", "darwin", "win32"):
            for args in _vlc_initialization_attempts(platform):
                self.assertIn("--no-avcodec-dr", args)
                self.assertFalse(any(arg.startswith("--avcodec-threads") for arg in args))

    def test_loading_stops_previous_input_and_releases_creation_reference(self):
        player = Mock()
        player.is_available.return_value = True
        media = Mock()
        player._create_media.return_value = media
        calls = Mock()
        calls.attach_mock(player.media_player.stop, "stop")
        calls.attach_mock(player.media_player.set_media, "set_media")
        calls.attach_mock(media.release, "release")
        self.assertTrue(VideoPlayer.load_video(player, Path("clip.mp4")))
        self.assertEqual([call[0] for call in calls.mock_calls], ["stop", "set_media", "release"])


class FakeVlcPlayer:
    """Paused VLC as measured on NVIDIA: a seek moves the clock but not the picture,
    next_frame() first reveals a pending seek, then advances exactly one frame."""
    FPS = 301 / 12

    def __init__(self):
        self.time_ms = 0
        self.playing = False
        self.shown = 0
        self.pending_seek = None
        self.calls = []

    def get_fps(self): return self.FPS
    def get_length(self): return 40000
    def get_time(self): return self.time_ms
    def is_playing(self): return self.playing
    def get_state(self):
        return video_player_module.vlc.State.Playing if self.playing else video_player_module.vlc.State.Paused
    def set_pause(self, value):
        self.calls.append("pause"); self.playing = False
    def play(self):
        self.calls.append("play"); self.playing = True
    def set_time(self, ms):
        self.calls.append("set_time"); self.time_ms = ms
        self.pending_seek = math.ceil(ms / 1000 * self.FPS - 1e-9)
    def next_frame(self):
        self.calls.append("next_frame"); self.time_ms += 30
        if self.pending_seek is not None:
            self.shown, self.pending_seek = self.pending_seek, None
        else:
            self.shown += 1


@unittest.skipIf(video_player_module.vlc is None, "python-vlc is not installed")
class FrameStepTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.player = VideoPlayer()
        self.addCleanup(self.player.deleteLater)
        self.vlc = FakeVlcPlayer()
        self.player.media_player = self.vlc
        self.player.is_available = lambda: True
        self.player.set_time_seconds(12.0)
        self.player._show_paused_seek()  # what the timer does after PAUSED_SEEK_SHOW_DELAY_MS

    def test_forward_steps_use_next_frame_and_show_every_frame(self):
        self.assertEqual(self.vlc.shown, 301)
        seen = []
        for _ in range(5):
            self.player.step_forward_frame()
            seen.append(self.vlc.shown)
        self.assertEqual(seen, [302, 303, 304, 305, 306])
        self.assertNotIn("set_time", self.vlc.calls[-10:])
        self.assertAlmostEqual(self.player.get_time_seconds(), 306 * 12 / 301)

    def test_backward_steps_seek_into_previous_frame_then_reveal_it(self):
        seen = []
        for _ in range(5):
            self.player.step_backward_frame()
            self.assertEqual(self.vlc.shown, seen[-1] if seen else 301)  # not on screen until the timer
            self.player._show_paused_seek()
            seen.append(self.vlc.shown)
        self.assertEqual(seen, [300, 299, 298, 297, 296])
        self.assertAlmostEqual(self.player.get_time_seconds(), 296 * 12 / 301)

    def test_rapid_back_clicks_then_forward_before_reveal_lands_on_the_right_frame(self):
        self.player.step_backward_frame()
        self.player.step_backward_frame()
        self.player.step_backward_frame()
        self.player.step_forward_frame()
        self.player._show_paused_seek()
        self.assertEqual(self.vlc.shown, 299)
        self.player.step_forward_frame()
        self.assertEqual(self.vlc.shown, 300)

    def test_mixed_steps_and_plain_seeks_stay_consistent(self):
        self.player.step_forward_frame()
        self.player.step_forward_frame()
        self.player.step_backward_frame()
        self.player._show_paused_seek()
        self.assertEqual(self.vlc.shown, 302)
        self.player.seek_relative(1.0)
        self.player._show_paused_seek()
        expected = self.vlc.shown
        self.player.step_forward_frame()
        self.assertEqual(self.vlc.shown, expected + 1)

    def test_playing_forgets_counted_frames(self):
        self.player.step_forward_frame()
        self.player.play()
        self.vlc.time_ms = 20000
        self.assertAlmostEqual(self.player.get_time_seconds(), 20.0)

    def test_backward_stops_at_first_frame(self):
        self.player.set_time_seconds(0.0)
        self.player._show_paused_seek()
        self.player.step_backward_frame()
        self.assertEqual(self.player.get_time_seconds(), 0.0)


if __name__ == "__main__":
    unittest.main()
