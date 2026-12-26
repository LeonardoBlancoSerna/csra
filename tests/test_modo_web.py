import os
import sys
import unittest
from unittest.mock import Mock, call

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.main import CSRAApp, UIAWorker


class WebModeTests(unittest.TestCase):
    def _app(self):
        app = object.__new__(CSRAApp)
        app.web_mode = True
        app.list_numbers = False
        app.core = Mock()
        app._closing = False
        app.sounds = Mock()
        app.navigation_sounds = True
        app.progress_sounds = True
        app.progress_report = "beep"
        app._last_progress = None
        app.tts = Mock()
        return app

    def test_shortcut_searches_requested_role_in_reverse(self):
        app = self._app()
        app._navigate_web("u", True)
        app.core.navigate_web.assert_called_once_with("link", None, True)

    def test_digit_selects_list_position_when_enabled(self):
        app = self._app()
        app.list_numbers = True
        app._navigate_web("3")
        app.core.navigate_web.assert_called_once_with("listitem", 3, False)

    def test_digit_selects_heading_level_by_default(self):
        app = self._app()
        app._navigate_web("2")
        app.core.navigate_web.assert_called_once_with("heading", 2, False)

    def test_progress_sound_is_emitted_once_per_percentage(self):
        app = self._app()
        app._on_progress(40)
        app._on_progress(40)
        app._on_progress(101)
        self.assertEqual(app.sounds.play_progress.call_args_list, [call(40), call(100)])

    def test_progress_report_off_suppresses_output(self):
        app = self._app()
        app.progress_report = "off"
        app._on_progress(25)
        app.sounds.play_progress.assert_not_called()
        app.tts.speak.assert_not_called()

    def test_progress_report_speak_announces_percentage(self):
        app = self._app()
        app.progress_report = "speak"
        app._on_progress(25)
        app.sounds.play_progress.assert_not_called()
        app.tts.speak.assert_called_once()
        self.assertIn("25", app.tts.speak.call_args.args[0])

    def test_progress_report_both_beeps_and_speaks(self):
        app = self._app()
        app.progress_report = "both"
        app._on_progress(60)
        app.sounds.play_progress.assert_called_once_with(60)
        app.tts.speak.assert_called_once()

    def test_screen_review_directions_use_the_review_cursor(self):
        worker = UIAWorker(Mock(), Mock(), Mock())
        worker.screen_review_active = True

        worker.navigate("parent")
        worker.navigate("next")

        self.assertEqual(
            worker._queue.get_nowait()[0:2],
            ("navigate_screen_review", ("parent",)),
        )
        self.assertEqual(
            worker._queue.get_nowait()[0:2],
            ("navigate_screen_review", ("next",)),
        )

    def test_toggle_screen_review_requests_the_core_and_reports_state(self):
        app = self._app()
        app.screen_review_mode = False

        app._toggle_screen_review()

        app.core.set_screen_review.assert_called_once_with(
            True, app._on_screen_review_changed
        )
        self.assertTrue(app.screen_review_mode)

    def test_empty_screen_review_returns_to_normal_navigation(self):
        app = self._app()
        app.screen_review_mode = True

        app._on_screen_review_changed(None, None, True)

        self.assertFalse(app.screen_review_mode)
        app.tts.speak.assert_called_once()


if __name__ == "__main__":
    unittest.main()
