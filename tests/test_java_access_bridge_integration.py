import os
import queue
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.java_access_bridge_reader import JavaAccessBridgeReader


JAVA_HOME = Path(os.environ.get("JAVA_HOME", ""))
JAVA = JAVA_HOME / "bin" / "java.exe"
JAVAC = JAVA_HOME / "bin" / "javac.exe"
JAB_DLL = JAVA_HOME / "bin" / "WindowsAccessBridge-64.dll"
RUN_INTEGRATION = os.environ.get("CSRA_RUN_JAB_INTEGRATION_TESTS") == "1"


@unittest.skipUnless(
    os.name == "nt"
    and RUN_INTEGRATION
    and JAVA.is_file()
    and JAVAC.is_file()
    and JAB_DLL.is_file(),
    "Set CSRA_RUN_JAB_INTEGRATION_TESTS=1 and install a JDK with JAB on an interactive Windows desktop",
)
class JavaAccessBridgeIntegrationTests(unittest.TestCase):
    def test_reads_swing_focus_and_protects_password_field(self):
        fixture = (
            Path(__file__).parent / "java" / "CSRAJabFixture.java"
        ).resolve()
        focus_events = queue.Queue()
        java_process = None

        with tempfile.TemporaryDirectory() as directory:
            temp_root = Path(directory)
            classes = temp_root / "classes"
            java_home = temp_root / "home"
            classes.mkdir()
            java_home.mkdir()
            (java_home / ".accessibility.properties").write_text(
                "assistive_technologies=com.sun.java.accessibility.AccessBridge\n"
                "screen_magnifier_present=true\n",
                encoding="ascii",
            )
            compile_result = subprocess.run(
                [str(JAVAC), "-d", str(classes), str(fixture)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(compile_result.returncode, 0, compile_result.stderr)

            with patch(
                "csra.java_access_bridge_reader.is_bridge_enabled",
                return_value=True,
            ):
                reader = JavaAccessBridgeReader(focus_events.put)
                self.assertTrue(reader.start())
            try:
                java_process = subprocess.Popen(
                    [
                        str(JAVA),
                        f"-Duser.home={java_home}",
                        "-cp",
                        str(classes),
                        "CSRAJabFixture",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                foreground_deadline = time.monotonic() + 8
                while time.monotonic() < foreground_deadline:
                    if reader._foreground_window() in reader._java_windows:
                        break
                    time.sleep(0.1)
                if reader._foreground_window() not in reader._java_windows:
                    self.skipTest(
                        "The Java fixture could not become the foreground window; "
                        "run this test from an interactive Windows desktop"
                    )

                seen = []
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    try:
                        event = focus_events.get(timeout=0.25)
                    except queue.Empty:
                        continue
                    seen.append(event)
                    if any(item[1] for item in seen) and any(
                        not item[1] and "Fixture button" in item[0] for item in seen
                    ):
                        break

                self.assertTrue(
                    any(not protected and "Fixture button" in text
                        for text, protected, _role, _editable in seen),
                    f"No JAB button focus event observed; events={seen!r}",
                )
                self.assertTrue(
                    any(protected and text == "protected Java field"
                        for text, protected, _role, _editable in seen),
                    f"No protected JAB field event observed; events={seen!r}",
                )
                self.assertFalse(any("Fixture password" in text for text, *_ in seen))
            finally:
                if java_process and java_process.poll() is None:
                    java_process.terminate()
                    try:
                        java_process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        java_process.kill()
                        java_process.wait(timeout=5)
                reader.stop()


if __name__ == "__main__":
    unittest.main()
