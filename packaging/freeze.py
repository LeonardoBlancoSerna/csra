"""Build the standalone CSRA distribution with py2exe."""

from __future__ import annotations

import sys
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PYTHON_SOURCE = ROOT / "python"
OUTPUT_DIR = ROOT / "build" / "csra-dist"
OUTPUT_DIR.parent.mkdir(parents=True, exist_ok=True)

# The freeze environment must be the system CPython installation, not a venv.
# py2exe and its build-only dependencies live in the project venv.
venv_site_packages = ROOT / "venv" / "Lib" / "site-packages"
if venv_site_packages.is_dir():
    sys.path.insert(0, str(venv_site_packages))
sys.path.insert(0, str(PYTHON_SOURCE))

from py2exe import freeze  # noqa: E402


def collect_data_files(source_dir: Path, destination: str):
    files = [
        str(path)
        for path in source_dir.rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and path.suffix not in {".py", ".pyc"}
    ]
    return [
        (
            str(Path(destination) / Path(filename).relative_to(source_dir).parent),
            [filename],
        )
        for filename in files
    ]


if OUTPUT_DIR.exists():
    if OUTPUT_DIR.parent != ROOT / "build" or OUTPUT_DIR.name != "csra-dist":
        raise RuntimeError(f"Refusing to clean unexpected build path: {OUTPUT_DIR}")
    shutil.rmtree(OUTPUT_DIR)

data_files = []
data_files += collect_data_files(
    PYTHON_SOURCE / "csra" / "locale", "csra/locale"
)
data_files += collect_data_files(
    PYTHON_SOURCE / "csra" / "tgspeechbox", "csra/tgspeechbox"
)
data_files += collect_data_files(
    PYTHON_SOURCE / "csra" / "assets" / "sounds",
    "csra/assets/sounds",
)
data_files.extend(
    [
        (
            "csra/tgspeechbox/licenses",
            [str(ROOT / "TGSpeechBox" / "LICENSE")],
        ),
        (
            "csra/tgspeechbox/licenses",
            [str(ROOT / "TGSpeechBox" / "espeak-phonemizer" / "LICENSE-GPL3.txt")],
        ),
        ("licenses", [str(ROOT / "LICENSE-MIT-CSRA.txt")]),
    ]
)
data_files.append(
    ("csra", [str(PYTHON_SOURCE / "csra" / "sapi4_worker.py")])
)
data_files.append(
    (
        "licenses/source",
        [str(ROOT / "dist" / "CSRA-Source-0.1.0.zip")],
    )
)

freeze(
    windows=[
        {
            "script": str(PYTHON_SOURCE / "csra" / "main.py"),
            "dest_base": "CSRA",
        }
    ],
    console=[
        {
            "script": str(PYTHON_SOURCE / "csra" / "pluginlang.py"),
            "dest_base": "csra-plugin",
        }
    ],
    data_files=data_files,
    options={
        "dist_dir": str(OUTPUT_DIR),
        "bundle_files": 3,
        "compressed": 1,
        "optimize": 0,
        "verbose": 2,
        "includes": ["csra.csra_core"],
        "excludes": ["pyreadline3", "setuptools", "test", "tkinter", "unittest", "wheel"],
    },
    version_info={
        "version": "0.1.0",
        "description": "CSRA Screen Reader",
        "product_name": "CSRA",
        "product_version": "0.1.0",
        "company_name": "CSRA Project",
    },
)
