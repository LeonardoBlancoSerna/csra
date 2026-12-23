"""Discovery and lifecycle management for installed speech drivers."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from csra.api.v1 import (
    API_VERSION,
    SpeechDriver,
    SpeechDriverInfo,
    validate_speech_driver,
)


DRIVERS_DIR = Path(os.environ.get("APPDATA", Path.home())) / "CSRA" / "drivers"
MANIFEST_NAME = "driver.json"
MAX_MANIFEST_SIZE = 64 * 1024
MAX_DRIVER_FILES = 256
MAX_DRIVER_SIZE = 100 * 1024 * 1024
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class SpeechDriverPackage:
    """Validated metadata for a locally installed speech driver."""

    info: SpeechDriverInfo
    directory: Path
    entry: Path


def _compatible_version(version: str) -> bool:
    try:
        parts = version.split(".")
        if len(parts) != 2 or any(not part.isdecimal() for part in parts):
            return False
        major, minor = map(int, parts)
        supported_major, supported_minor = map(int, API_VERSION.split("."))
        return major == supported_major and minor <= supported_minor
    except (AttributeError, TypeError, ValueError):
        return False


def _read_driver_package(directory: Path) -> SpeechDriverPackage:
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Driver package must be a regular directory")
    manifest_path = directory / MANIFEST_NAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError(f"Driver package is missing {MANIFEST_NAME}")
    if manifest_path.stat().st_size > MAX_MANIFEST_SIZE:
        raise ValueError(f"{MANIFEST_NAME} exceeds the allowed size")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid {MANIFEST_NAME}: {error}") from error
    if not isinstance(manifest, dict):
        raise ValueError(f"{MANIFEST_NAME} must contain a JSON object")
    if type(manifest.get("format_version")) is not int or manifest["format_version"] != 1:
        raise ValueError("Unsupported speech driver package format")
    driver_id = manifest.get("id")
    if not isinstance(driver_id, str) or not _ID_RE.fullmatch(driver_id):
        raise ValueError("Invalid speech driver ID")
    if driver_id in {"tgspeechbox", "sapi4", "sapi5"}:
        raise ValueError("Speech driver ID is reserved for a built-in synthesizer")
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise ValueError("Speech driver name must contain 1 to 100 characters")
    api_version = manifest.get("api_version")
    if not isinstance(api_version, str) or not _compatible_version(api_version):
        raise ValueError(
            f"Unsupported speech driver API version {api_version!r}; "
            f"CSRA supports {API_VERSION!r}"
        )
    architecture = manifest.get("architecture", "native")
    if not isinstance(architecture, str) or architecture not in {"native", "x86"}:
        raise ValueError(f"Unsupported speech driver architecture {architecture!r}")
    entry_name = manifest.get("entry", "driver.py")
    if entry_name != "driver.py":
        raise ValueError("Speech driver entry must be driver.py")
    entry = directory / entry_name
    if entry.is_symlink() or not entry.is_file():
        raise ValueError("Speech driver entry file is missing or is a symbolic link")
    capabilities = manifest.get("capabilities", [])
    if not isinstance(capabilities, list):
        raise ValueError("Speech driver capabilities must be a list")
    info = SpeechDriverInfo(
        id=driver_id,
        name=name,
        api_version=api_version,
        architecture=architecture,
        capabilities=frozenset(capabilities),
    )
    return SpeechDriverPackage(info=info, directory=directory, entry=entry)


class SpeechDriverRegistry:
    """Discover and load trusted Python driver packages from a driver folder.

    A package contains ``driver.json``, ``driver.py``, and optional helper
    modules or native dependencies. Its ``create_driver()`` factory returns an
    object implementing ``csra.api.v1.SpeechDriver``.
    """

    def __init__(self, root: str | os.PathLike | None = None):
        self.root = Path(root) if root is not None else DRIVERS_DIR
        self._packages: dict[str, SpeechDriverPackage] = {}
        self._loaded: dict[str, tuple[SpeechDriver, ModuleType, str]] = {}

    def discover(self) -> list[SpeechDriverPackage]:
        """Return valid installed drivers without executing their code."""
        if not self.root.is_dir():
            return []
        packages = []
        for directory in sorted(self.root.iterdir(), key=lambda item: item.name.casefold()):
            if directory.is_symlink() or not directory.is_dir():
                continue
            try:
                package = _read_driver_package(directory)
                if package.info.id != directory.name:
                    raise ValueError("Driver directory name must match its manifest ID")
                file_count = 0
                total_size = 0
                for path in directory.rglob("*"):
                    if path.is_symlink():
                        raise ValueError("Driver packages cannot contain symbolic links")
                    if path.is_file():
                        file_count += 1
                        total_size += path.stat().st_size
                        if file_count > MAX_DRIVER_FILES or total_size > MAX_DRIVER_SIZE:
                            raise ValueError("Driver package exceeds its size limits")
                packages.append(package)
            except (OSError, TypeError, ValueError) as error:
                _LOGGER.warning("Ignoring invalid speech driver at %s: %s", directory, error)
        self._packages = {package.info.id: package for package in packages}
        return packages

    def available(self) -> tuple[SpeechDriverInfo, ...]:
        """Return metadata for installed drivers, without importing them."""
        return tuple(package.info for package in self.discover())

    def load(self, driver_id: str) -> SpeechDriver:
        """Load and validate an installed driver, executing trusted Python code."""
        if driver_id in self._loaded:
            return self._loaded[driver_id][0]
        if not self._packages:
            self.discover()
        package = self._packages.get(driver_id)
        if package is None:
            raise LookupError(f"Speech driver {driver_id!r} is not installed or valid")
        package = _read_driver_package(package.directory)
        if package.info.id != package.directory.name:
            raise ValueError("Driver directory name must match its manifest ID")
        if package.info.architecture == "x86":
            raise RuntimeError(
                "32-bit speech drivers require the not-yet-available driver worker"
            )
        module_name = "_csra_driver_" + hashlib.sha256(
            str(package.directory.resolve()).encode("utf-8")
        ).hexdigest()[:24]
        spec = importlib.util.spec_from_file_location(
            module_name,
            package.entry,
            submodule_search_locations=[str(package.directory)],
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not load speech driver {driver_id!r}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        driver = None
        try:
            spec.loader.exec_module(module)
            factory = getattr(module, "create_driver", None)
            if not callable(factory):
                raise TypeError("driver.py must define create_driver()")
            driver = validate_speech_driver(factory())
            if driver.info.id != package.info.id:
                raise ValueError("Loaded driver's ID does not match its manifest")
            if driver.info.name != package.info.name:
                raise ValueError("Loaded driver's name does not match its manifest")
            if driver.info.api_version != package.info.api_version:
                raise ValueError("Loaded driver's API version does not match its manifest")
            if driver.info.architecture != package.info.architecture:
                raise ValueError("Loaded driver's architecture does not match its manifest")
            if driver.info.capabilities != package.info.capabilities:
                raise ValueError("Loaded driver's capabilities do not match its manifest")
        except Exception:
            if driver is not None:
                try:
                    driver.close()
                except Exception:
                    _LOGGER.exception("Could not close rejected speech driver %s", driver_id)
            for name in tuple(sys.modules):
                if name == module_name or name.startswith(module_name + "."):
                    sys.modules.pop(name, None)
            raise
        self._loaded[driver_id] = (driver, module, module_name)
        return driver

    def unload(self, driver_id: str) -> None:
        """Close a loaded driver and remove its private import package."""
        loaded = self._loaded.pop(driver_id, None)
        if loaded is None:
            return
        driver, _module, module_name = loaded
        try:
            driver.close()
        finally:
            for name in tuple(sys.modules):
                if name == module_name or name.startswith(module_name + "."):
                    sys.modules.pop(name, None)

    def close(self) -> None:
        """Unload all drivers, preserving an error if any close operation fails."""
        errors = []
        for driver_id in tuple(self._loaded):
            try:
                self.unload(driver_id)
            except Exception as error:
                errors.append(f"{driver_id}: {error}")
        if errors:
            raise RuntimeError("Could not close speech drivers: " + "; ".join(errors))


def install_driver_directory(source: str | os.PathLike, root=None) -> SpeechDriverPackage:
    """Copy one validated driver package directory into the installed driver root."""
    source = Path(source)
    package = _read_driver_package(source)
    if any(path.is_symlink() for path in source.rglob("*")):
        raise ValueError("Driver packages cannot contain symbolic links")
    file_count = sum(path.is_file() for path in source.rglob("*"))
    total_size = sum(path.stat().st_size for path in source.rglob("*") if path.is_file())
    if file_count > MAX_DRIVER_FILES or total_size > MAX_DRIVER_SIZE:
        raise ValueError("Driver package exceeds its size limits")
    root = Path(root) if root is not None else DRIVERS_DIR
    if root.is_symlink():
        raise ValueError("Speech driver root cannot be a symbolic link")
    destination = root / package.info.id
    if destination.exists():
        raise FileExistsError(f"Speech driver {package.info.id!r} is already installed")
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".installing-driver-", dir=root))
    try:
        shutil.copytree(source, staging, dirs_exist_ok=True)
        os.replace(staging, destination)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return _read_driver_package(destination)
