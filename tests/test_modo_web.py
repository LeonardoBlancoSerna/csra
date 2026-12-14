import os
import sys
import unittest
from unittest.mock import Mock, call

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.main import CSRAApp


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


if __name__ == "__main__":
    unittest.main()
