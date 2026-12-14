import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.sounds import (
    DEFAULT_KEYBOARD_THEME,
    NAVSOUNDS_DIR,
    SOUND_THEMES,
    SoundPlayer,
    calculate_progress_beep,
    default_keyboard_sound_theme,
    default_sound_theme,
    get_keyboard_sound_themes,
    get_sound_themes,
)


class SoundTests(unittest.TestCase):
    def test_progress_beep_clamps_and_rises_with_progress(self):
        start, middle, end = (calculate_progress_beep(n) for n in (0, 50, 100))
        self.assertLess(start[0], middle[0])
        self.assertLess(middle[0], end[0])
        self.assertEqual(start[1], middle[1])
        self.assertEqual(calculate_progress_beep(-1), start)
        self.assertEqual(calculate_progress_beep(101), end)

    def test_builtin_themes_produce_distinct_button_tones(self):
        player = object.__new__(SoundPlayer)
        tones = []
        for theme in SOUND_THEMES:
            player.theme = theme
            with patch("csra.sounds.winsound.Beep") as beep:
                player._tone(("element", "button"))
                tones.append(beep.call_args.args)
        self.assertEqual(len(set(tones)), len(SOUND_THEMES))

    def test_unknown_theme_falls_back_to_classic(self):
        player = object.__new__(SoundPlayer)
        player.theme = "unknown"
        with patch("csra.sounds.winsound.Beep") as beep:
            player._tone(("element", "button"))
        self.assertEqual(beep.call_args.args, (880, 30))

    def test_close_stops_background_worker(self):
        player = SoundPlayer()
        player.close()
        self.assertFalse(player._thread.is_alive())

    def test_custom_theme_manifest_and_wav_are_discovered(self):
        with tempfile.TemporaryDirectory() as directory:
            theme_dir = Path(directory) / "custom"
            theme_dir.mkdir()
            (theme_dir / "manifest.json").write_text(
                json.dumps({"name": "My theme"}), encoding="utf-8"
            )
            (theme_dir / "button.wav").write_bytes(b"RIFF")
            with patch("csra.sounds.SOUNDS_DIR", Path(directory)):
                themes = get_sound_themes()
            self.assertEqual(themes["custom"]["name"], "My theme")
            player = object.__new__(SoundPlayer)
            player.theme = "custom"
            with patch("csra.sounds.SOUNDS_DIR", Path(directory)):
                self.assertEqual(player._event_file(("element", "button")), theme_dir / "button.wav")

    def test_navsounds_becomes_default_when_available(self):
        with tempfile.TemporaryDirectory() as directory:
            nav = Path(directory) / "nav"
            nav.mkdir()
            (nav / "button.wav").write_bytes(b"RIFF")
            with patch("csra.sounds.NAVSOUNDS_DIR", nav):
                self.assertEqual(default_sound_theme(), "navsounds")
                self.assertEqual(get_sound_themes()["navsounds"]["path"], str(nav))

    def test_bundled_navsounds_theme_is_default_and_math_asset_is_omitted(self):
        self.assertEqual(default_sound_theme(), "navsounds")
        self.assertTrue((NAVSOUNDS_DIR / "button.wav").is_file())
        self.assertFalse((NAVSOUNDS_DIR / "math.wav").exists())

    def test_keyboard_theme_defaults_to_1blue_switch_and_maps_letters_and_numbers(self):
        self.assertEqual(default_keyboard_sound_theme(), DEFAULT_KEYBOARD_THEME)
        player = object.__new__(SoundPlayer)
        player.keyboard_theme = DEFAULT_KEYBOARD_THEME
        themes = get_keyboard_sound_themes()
        self.assertEqual(themes[DEFAULT_KEYBOARD_THEME]["path"], str(
            Path(__file__).resolve().parents[1]
            / "python"
            / "csra"
            / "assets"
            / "sounds"
            / "keyboard"
            / DEFAULT_KEYBOARD_THEME
        ))
        self.assertEqual(
            player._event_file(("typing", "letter")).name,
            "letter.wav",
        )
        self.assertEqual(
            player._event_file(("typing", "number")).name,
            "number.wav",
        )
        self.assertEqual(
            player._event_file(("typing", "space")).name,
            "type.wav",
        )


if __name__ == "__main__":
    unittest.main()
