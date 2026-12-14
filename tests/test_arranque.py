import os
import subprocess
import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = PROJECT_ROOT / "python" / "csra"


class StartupTests(unittest.TestCase):
    def test_direct_entry_point_imports_local_package_modules(self):
        code = (
            "import main, csra.sounds; "
            "from pathlib import Path; "
            "expected = Path.cwd().resolve(); "
            "assert Path(main.__file__).resolve().parent == expected; "
            "assert Path(csra.sounds.__file__).resolve().parent == expected"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = str(PROJECT_ROOT / "python")
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=PACKAGE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
