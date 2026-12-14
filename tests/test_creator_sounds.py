import importlib.util
import math
from pathlib import Path
import tempfile
import unittest
import wave


SCRIPT = Path(__file__).resolve().parents[1] / "creator-sounds.py"
SPEC = importlib.util.spec_from_file_location("creator_sounds", SCRIPT)
creator_sounds = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(creator_sounds)


class InstallationSoundTests(unittest.TestCase):
    def test_chime_has_no_long_leading_silence_and_finishes_stereo_centered(self):
        samples = creator_sounds.create_install_chime()
        self.assertEqual(samples.itemsize, 2)
        self.assertEqual(len(samples) % 2, 0)

        early_samples = samples[: int(0.1 * creator_sounds.SAMPLE_RATE) * 2]
        early_rms = math.sqrt(sum(value * value for value in early_samples) / len(early_samples))
        self.assertGreater(early_rms, 100)
        center = int(creator_sounds.PAN_CENTER_SECONDS * creator_sounds.SAMPLE_RATE) * 2
        self.assertEqual(samples[center::2], samples[center + 1::2])

    def test_chime_pans_left_to_right_before_centering(self):
        samples = creator_sounds.create_install_chime()
        rate = creator_sounds.SAMPLE_RATE

        def channel_rms(start, end):
            first = int(start * rate) * 2
            last = int(end * rate) * 2
            window = samples[first:last]
            left = window[::2]
            right = window[1::2]
            return (
                math.sqrt(sum(value * value for value in left) / len(left)),
                math.sqrt(sum(value * value for value in right) / len(right)),
            )

        left_rms = channel_rms(0.10, 0.30)
        right_rms = channel_rms(1.75, 2.05)
        self.assertGreater(left_rms[0], left_rms[1] * 2)
        self.assertGreater(right_rms[1], right_rms[0] * 2)

    def test_lifecycle_chimes_are_short_distinct_stereo_wavs(self):
        start = creator_sounds.create_start_chime()
        exit = creator_sounds.create_exit_chime()
        self.assertNotEqual(start, exit)
        for samples, maximum_duration in ((start, 1.32), (exit, 1.42)):
            duration = len(samples) / 2 / creator_sounds.SAMPLE_RATE
            self.assertGreater(duration, 0.8)
            self.assertLessEqual(duration, maximum_duration)
            self.assertTrue(any(samples))

    def test_all_sounds_can_be_generated_to_requested_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            install_path = root / "install.wav"
            lifecycle_path = root / "lifecycle"
            self.assertEqual(
                creator_sounds.main(
                    [
                        "--output",
                        str(install_path),
                        "--lifecycle-dir",
                        str(lifecycle_path),
                        "--all",
                    ]
                ),
                None,
            )
            for path in (
                install_path,
                lifecycle_path / "csra-start.wav",
                lifecycle_path / "csra-exit.wav",
            ):
                with wave.open(str(path), "rb") as sound_file:
                    self.assertEqual(sound_file.getnchannels(), 2)
                    self.assertEqual(sound_file.getsampwidth(), 2)
                    self.assertEqual(sound_file.getframerate(), 44100)


if __name__ == "__main__":
    unittest.main()
