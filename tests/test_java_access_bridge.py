import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.java_access_bridge import enable_bridge, is_bridge_enabled


class JavaAccessBridgeConfigTests(unittest.TestCase):
    def test_reads_nvda_style_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".accessibility.properties"
            path.write_bytes(
                b"assistive_technologies=com.sun.java.accessibility.AccessBridge\r\n"
                b"screen_magnifier_present=true\r\n"
            )

            self.assertTrue(is_bridge_enabled(path))
            self.assertFalse(enable_bridge(path))

    def test_enable_merges_existing_assistive_technology_and_preserves_properties(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".accessibility.properties"
            path.write_bytes(
                b"# user settings\r\n"
                b"assistive_technologies=example.Reader\r\n"
                b"custom_property=keep\r\n"
            )

            self.assertTrue(enable_bridge(path))
            content = path.read_bytes()

            self.assertIn(b"# user settings\r\n", content)
            self.assertIn(
                b"assistive_technologies=example.Reader,com.sun.java.accessibility.AccessBridge\r\n",
                content,
            )
            self.assertIn(b"custom_property=keep\r\n", content)
            self.assertIn(b"screen_magnifier_present=true\r\n", content)
            self.assertTrue(is_bridge_enabled(path))
            self.assertFalse(enable_bridge(path))

    def test_enable_preserves_unterminated_existing_line(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".accessibility.properties"
            path.write_bytes(b"custom_property=keep")

            self.assertTrue(enable_bridge(path))
            content = path.read_bytes()

            self.assertIn(b"custom_property=keep" + os.linesep.encode(), content)
            self.assertTrue(is_bridge_enabled(path))

    def test_enable_creates_missing_properties_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".accessibility.properties"

            self.assertTrue(enable_bridge(path))
            self.assertTrue(path.is_file())
            self.assertTrue(is_bridge_enabled(path))


if __name__ == "__main__":
    unittest.main()
