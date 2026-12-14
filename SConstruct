import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(Dir("#").abspath)
VENV = ROOT / "venv"
VENV_PYTHON = VENV / "Scripts" / "python.exe"
BASE_PYTHON = Path(sys.base_prefix) / "python.exe"
FREEZE_OUTPUT = ROOT / "build" / "csra-dist" / "CSRA.exe"
INSTALLER_OUTPUT = ROOT / "dist" / "CSRA-Setup-0.1.0-GPL-3.0-x64.exe"
SOURCE_ARCHIVE = ROOT / "dist" / "CSRA-Source-0.1.0.zip"
ESPEAK_NG_SOURCE = Path(
    os.environ.get(
        "CSRA_ESPEAK_NG_SOURCE",
        str(ROOT / "build" / "espeak-ng-source-1.52.0"),
    )
)
ESPEAK_NG_REVISION = os.environ.get(
    "CSRA_ESPEAK_NG_REVISION",
    "4870adfa25b1a32b4361592f1be8a40337c58d6c",
)


def project_files(*directories, extra=()):
    files = [ROOT / item for item in extra]
    for directory in directories:
        base = ROOT / directory
        if base.exists():
            files.extend(
                path
                for path in base.rglob("*")
                if path.is_file()
                and "__pycache__" not in path.parts
                and path.suffix not in {".pyc", ".pdb", ".pyd"}
            )
    return [File(str(path)) for path in files]


native_inputs = project_files("src", extra=("Cargo.toml", "Cargo.lock"))


def build_native(target, source, env):
    build_env = os.environ.copy()
    build_env["VIRTUAL_ENV"] = str(VENV)
    build_env["PATH"] = str(VENV / "Scripts") + os.pathsep + build_env.get("PATH", "")
    subprocess.run(
        [str(VENV_PYTHON), "-m", "maturin", "develop", "--skip-install"],
        cwd=ROOT,
        env=build_env,
        check=True,
    )
    Path(str(target[0])).parent.mkdir(parents=True, exist_ok=True)
    Path(str(target[0])).write_text("built\n", encoding="utf-8")


native_stamp = Command(
    "build/native.stamp",
    native_inputs,
    build_native,
)

def create_source_archive(target, source, env):
    subprocess.run(
        [
            str(BASE_PYTHON),
            str(ROOT / "packaging" / "source_release.py"),
            "--espeak-ng-source",
            str(ESPEAK_NG_SOURCE),
            "--expected-espeak-revision",
            ESPEAK_NG_REVISION,
            "--output",
            str(target[0]),
        ],
        cwd=ROOT,
        check=True,
    )


source_inputs = project_files(
    "src",
    "python/csra",
    "tests",
    "docs",
    "packaging",
    "TGSpeechBox",
    extra=(
        "Cargo.toml",
        "Cargo.lock",
        "pyproject.toml",
        "SConstruct",
        "README.md",
        "LICENSE-MIT-CSRA.txt",
        "creator-sounds.py",
    ),
)
if ESPEAK_NG_SOURCE.is_dir():
    source_inputs.extend(
        File(str(path))
        for path in ESPEAK_NG_SOURCE.rglob("*")
        if path.is_file()
        and ".git" not in path.relative_to(ESPEAK_NG_SOURCE).parts
        and path.suffix.lower() not in {".dll", ".exe", ".lib", ".obj", ".pdb", ".pyc"}
    )
source_bundle = Command(
    str(SOURCE_ARCHIVE),
    [*source_inputs, File(str(ROOT / "packaging" / "source_release.py"))],
    create_source_archive,
)
AlwaysBuild(source_bundle)

freeze_inputs = project_files(
    "python/csra",
    "packaging",
    extra=("pyproject.toml",),
)


def freeze_application(target, source, env):
    freeze_env = os.environ.copy()
    freeze_env["PYTHONPATH"] = str(VENV / "Lib" / "site-packages")
    subprocess.run(
        [str(BASE_PYTHON), str(ROOT / "packaging" / "freeze.py")],
        cwd=ROOT,
        env=freeze_env,
        check=True,
    )


frozen = Command(
    str(FREEZE_OUTPUT),
    [native_stamp, source_bundle, *freeze_inputs],
    freeze_application,
)
Alias("freeze", frozen)

inno_candidates = [
    os.environ.get("ISCC"),
    str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 7" / "ISCC.exe"),
    str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe"),
    str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 7" / "ISCC.exe"),
    str(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 7" / "ISCC.exe"),
    str(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe"),
    str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe"),
]
ISCC = next((candidate for candidate in inno_candidates if candidate and Path(candidate).is_file()), None)


def build_installer(target, source, env):
    if not ISCC:
        raise RuntimeError(
            "Inno Setup compiler not found. Install Inno Setup or set ISCC to the full path of ISCC.exe."
        )
    subprocess.run(
        [ISCC, str(ROOT / "packaging" / "CSRA.iss")],
        cwd=ROOT / "packaging",
        check=True,
    )


installer = Command(
    str(INSTALLER_OUTPUT),
    [
        source_bundle,
        frozen,
        File(str(ROOT / "packaging" / "CSRA.iss")),
        File(str(ROOT / "packaging" / "DISTRIBUTION-LICENSE.txt")),
        File(str(ROOT / "packaging" / "assets" / "csra-install.wav")),
        File(str(ROOT / "TGSpeechBox" / "espeak-phonemizer" / "LICENSE-GPL3.txt")),
    ],
    build_installer,
)
Alias("installer", installer)
Default(installer)
