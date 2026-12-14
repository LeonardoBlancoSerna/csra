"""Package the source corresponding to the Windows installer."""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OMIT_DIRS = {".git", "__pycache__", "build", "dist", "target"}
OMIT_SUFFIXES = {".exe", ".lib", ".obj", ".pdb", ".pyc", ".pyd"}


def git_revision(directory: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(directory), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def source_files(directory: Path):
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(directory)
        if any(part in OMIT_DIRS for part in relative.parts):
            continue
        if path.suffix.lower() in OMIT_SUFFIXES:
            continue
        yield path


def build_source_archive(
    espeak_ng_source: Path, expected_espeak_revision: str, output: Path
) -> Path:
    espeak_ng_source = espeak_ng_source.resolve()
    if not (espeak_ng_source / ".git").exists():
        raise RuntimeError(
            "The matching eSpeak NG Git checkout is required to record the source revision"
        )
    required_espeak_files = (
        "src/libespeak-ng/speech.c",
        "src/ucd-tools/CMakeLists.txt",
        "COPYING",
    )
    missing = [
        name for name in required_espeak_files if not (espeak_ng_source / name).is_file()
    ]
    if missing:
        raise RuntimeError(
            "The eSpeak NG checkout is incomplete; missing: " + ", ".join(missing)
        )

    espeak_revision = git_revision(espeak_ng_source)
    if espeak_revision != expected_espeak_revision:
        raise RuntimeError(
            "The eSpeak NG checkout revision does not match "
            f"CSRA_ESPEAK_NG_REVISION ({espeak_revision} != {expected_espeak_revision})"
        )
    bundled_dlls = sorted(
        (ROOT / "python" / "csra" / "tgspeechbox").glob("*/*.dll")
    )
    if not bundled_dlls:
        raise RuntimeError("No bundled TGSpeechBox DLLs were found")
    dll_hashes = []
    for dll in bundled_dlls:
        digest = hashlib.sha256(dll.read_bytes()).hexdigest()
        dll_hashes.append(f"{dll.relative_to(ROOT)}  SHA256 {digest}")

    included_roots = (
        ROOT / "src",
        ROOT / "python" / "csra",
        ROOT / "tests",
        ROOT / "docs",
        ROOT / "packaging",
        ROOT / "TGSpeechBox",
    )
    fixed_files = (
        ROOT / "Cargo.toml",
        ROOT / "Cargo.lock",
        ROOT / "pyproject.toml",
        ROOT / "SConstruct",
        ROOT / "README.md",
        ROOT / "LICENSE-MIT-CSRA.txt",
        ROOT / "creator-sounds.py",
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for root in included_roots:
            if root.exists():
                for path in source_files(root):
                    archive.write(path, path.relative_to(ROOT).as_posix())
        for path in fixed_files:
            if path.is_file():
                archive.write(path, path.relative_to(ROOT).as_posix())
        for path in source_files(espeak_ng_source):
            archive.write(
                path,
                (Path("third_party") / "espeak-ng" / path.relative_to(espeak_ng_source)).as_posix(),
            )
        manifest = [
            "CSRA installer corresponding source",
            "",
            f"eSpeak NG source revision: {espeak_revision}",
            "",
            "Bundled TGSpeechBox DLL checksums:",
            *dll_hashes,
            "",
            "This archive includes the CSRA and TGSpeechBox source trees, the",
            "eSpeak NG source checkout identified above, resource packs, and",
            "installer/build scripts. Component license notices are preserved.",
            "The source publisher must confirm that the recorded eSpeak NG",
            "revision is the one used to build the bundled eSpeak DLL.",
            "",
            "Build requirements and commands are documented in README.md.",
        ]
        archive.writestr("SOURCE-COMPONENTS.txt", "\n".join(manifest) + "\n")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--espeak-ng-source", type=Path, required=True)
    parser.add_argument("--expected-espeak-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = build_source_archive(
        args.espeak_ng_source,
        args.expected_espeak_revision,
        args.output,
    )
    print(f"Created source archive: {result}")


if __name__ == "__main__":
    main()
