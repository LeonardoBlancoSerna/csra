import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.security import protected_field_announcement
from csra.tts import TTSManager, _sapi5_error_message, SAPI5Engine


class SecurityTests(unittest.TestCase):
    def test_protected_fields_never_expose_field_contents(self):
        self.assertIsNone(protected_field_announcement(True))
        self.assertEqual(protected_field_announcement(False), "protected field")

    def test_sapi5_unregistered_class_error_is_actionable(self):
        message = _sapi5_error_message(OSError(-2147221164, "Class not registered"))
        self.assertIn("SAPI 5", message)
        self.assertIn("bits", message)

    def test_sapi5_speech_failure_reports_runtime_error_after_retry(self):
        engine = object.__new__(SAPI5Engine)
        engine.voice = Mock()
        engine.voice.Speak.side_effect = OSError("audio unavailable")
        engine.pitch_pct = 50
        with self.assertRaisesRegex(RuntimeError, "SAPI 5"):
            engine.speak("CSRA ready")
        self.assertEqual(engine.voice.Speak.call_count, 2)

    def test_sapi5_pitch_escapes_markup_in_accessible_text(self):
        engine = object.__new__(SAPI5Engine)
        engine.voice = Mock()
        engine.pitch_pct = 100

        engine.speak("Save & <close>")

        engine.voice.Speak.assert_called_once_with(
            "<pitch absmiddle='10'>Save &amp; &lt;close&gt;</pitch>",
            1 | 2 | 8,
        )

    def test_manager_saves_config_to_configured_location(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = object.__new__(TTSManager)
            manager.config = {"general": {"privacy_mode": True}}
            path = Path(directory) / "CSRA" / "config.json"
            with patch("csra.tts.CONFIG_DIR", str(path.parent)):
                with patch("csra.tts.CONFIG_PATH", str(path)):
                    manager.save_config()
            self.assertTrue(json.loads(path.read_text(encoding="utf-8"))["general"]["privacy_mode"])


if __name__ == "__main__":
    unittest.main()
