import json
import gettext
from html.parser import HTMLParser
import io
import logging
import os
import re
import shutil
import stat
import struct
import tempfile
import wave
import zipfile
from pathlib import Path, PurePosixPath


ADDONS_DIR = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "CSRA",
    "addons",
)
MAX_FILES = 256
MAX_TOTAL_SIZE = 50 * 1024 * 1024
MAX_FILE_SIZE = 10 * 1024 * 1024
MAX_MANIFEST_SIZE = 64 * 1024
MAX_ACTIVE_SCRIPT_ADDONS = 32
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
LOCALE_RE = re.compile(r"^[a-z]{2,3}(?:_[A-Z]{2})?$")
SUPPORTED_PERMISSIONS = {
    "focus.observe",
    "accessibility.value.observe",
    "speech.speak",
    "sound.play",
    "sound.beep",
    "settings.read",
    "settings.write",
    "keyboard.bind",
}
MAX_INSTALL_ANNOUNCEMENTS = 4
MAX_INSTALL_ACTION_SIZE = 4096
SOUND_FILES = {
    "button.wav",
    "checkbox.wav",
    "combobox.wav",
    "delete.wav",
    "editabletext.wav",
    "icon.wav",
    "item.wav",
    "link.wav",
    "list.wav",
    "listitem.wav",
    "progressbar.wav",
    "radiobutton.wav",
    "space.wav",
    "statictext.wav",
    "treeviewitem.wav",
    "typing.wav",
}
CODE_EXTENSIONS = {
    ".dll",
    ".exe",
    ".lua",
    ".py",
    ".pyd",
    ".rs",
    ".so",
}
_LOGGER = logging.getLogger(__name__)


class _DocumentationValidator(HTMLParser):
    _BLOCKED_TAGS = {
        "base",
        "embed",
        "form",
        "frame",
        "iframe",
        "link",
        "object",
        "script",
        "style",
    }
    _URL_ATTRIBUTES = {
        "action",
        "background",
        "codebase",
        "data",
        "formaction",
        "href",
        "manifest",
        "poster",
        "src",
        "srcset",
        "xlink:href",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.error = None

    def handle_starttag(self, tag, attrs):
        if tag.casefold() in self._BLOCKED_TAGS:
            self.error = f"HTML documentation cannot contain <{tag}>"
            return
        if tag.casefold() == "meta" and any(
            name.casefold() == "http-equiv" and (value or "").casefold() == "refresh"
            for name, value in attrs
        ):
            self.error = "HTML documentation cannot redirect the browser"
            return
        for name, value in attrs:
            name = name.casefold()
            if name.startswith("on") or name == "style":
                self.error = f"HTML documentation cannot contain the {name} attribute"
                return
            is_local_fragment = (
                name in {"href", "xlink:href"}
                and isinstance(value, str)
                and value.startswith("#")
            )
            if name in self._URL_ATTRIBUTES and not is_local_fragment:
                self.error = "HTML documentation URLs must stay within the document"
                return

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def _validate_html_document(data, path):
    if len(data) > MAX_FILE_SIZE:
        raise ValueError(f"{path} exceeds the allowed size")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{path} must be UTF-8 HTML") from error
    validator = _DocumentationValidator()
    validator.feed(text)
    if validator.error:
        raise ValueError(f"{path}: {validator.error}")


def _read_manifest(data):
    try:
        manifest = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid JSON manifest: {error}") from error
    if not isinstance(manifest, dict):
        raise ValueError("Manifest must be a JSON object")
    format_version = manifest.get("format_version")
    if type(format_version) is not int or format_version not in {1, 2, 3}:
        raise ValueError("Unsupported add-on format version")
    identifier = manifest.get("id")
    if not isinstance(identifier, str) or not ID_RE.fullmatch(identifier):
        raise ValueError("Invalid add-on identifier")
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise ValueError("Add-on must have a name up to 80 characters")
    version = manifest.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Version must use X.Y.Z format")
    addon_type = manifest.get("type")
    if not isinstance(addon_type, str) or addon_type not in {
        "translation",
        "sound_theme",
        "script",
        "extension",
    }:
        raise ValueError("Unsupported add-on type")
    if format_version == 1 and addon_type not in {"translation", "sound_theme"}:
        raise ValueError("Format version 1 is reserved for resource add-ons")
    if format_version == 2 and addon_type != "script":
        raise ValueError("Format version 2 is reserved for script add-ons")
    if format_version == 3 and addon_type != "extension":
        raise ValueError("Format version 3 is reserved for extension add-ons")
    if addon_type == "script" and manifest.get("entry") != "program.csrb":
        raise ValueError("Script add-on entry must be program.csrb")
    if addon_type == "extension":
        entry = manifest.get("entry")
        if not isinstance(entry, str) or not entry.startswith("addon/") or not entry.endswith(".csras"):
            raise ValueError("Extension entry must be a .csras source file inside addon/")
    return manifest


def _read_permissions(data):
    try:
        permissions_data = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid permisions.json: {error}") from error
    if (
        not isinstance(permissions_data, dict)
        or set(permissions_data) != {"format_version", "permissions"}
        or type(permissions_data["format_version"]) is not int
        or permissions_data["format_version"] != 1
        or not isinstance(permissions_data["permissions"], list)
    ):
        raise ValueError("permisions.json must declare format_version 1 and a permissions list")
    permissions = permissions_data["permissions"]
    if any(not isinstance(item, str) or item not in SUPPORTED_PERMISSIONS for item in permissions):
        raise ValueError("permisions.json contains an unsupported permission")
    if len(set(permissions)) != len(permissions):
        raise ValueError("permisions.json contains duplicate permissions")
    return permissions


def _parse_install_actions(data):
    if len(data) > MAX_INSTALL_ACTION_SIZE:
        raise ValueError("addon/install-actions.csras exceeds 4 KiB")
    try:
        source = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("addon/install-actions.csras must be UTF-8") from error
    actions = []
    for line_number, raw_line in enumerate(source.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("--"):
            continue
        match = re.fullmatch(r'(?:announce|say)\s+["\'](.*)["\']', line)
        if match is None:
            raise ValueError(
                f"addon/install-actions.csras line {line_number}: "
                "only announce \"text\" actions are supported"
            )
        text = match.group(1)
        if not text or len(text) > 256 or "\n" in text or "\r" in text:
            raise ValueError(
                f"addon/install-actions.csras line {line_number}: "
                "announcement must contain 1 to 256 characters"
            )
        actions.append(text)
        if len(actions) > MAX_INSTALL_ANNOUNCEMENTS:
            raise ValueError("Install actions exceed the limit of 4 announcements")
    return actions


def _validate_extension_contents(zip_file, entries, manifest):
    required = {"manifest.json", "permisions.json"}
    entry = manifest["entry"]
    allowed_roots = {"manifest.json", "permisions.json"}
    doc_locales = set()
    script_paths = set()
    install_action_path = "addon/install-actions.csras"
    for path_str, info in entries.items():
        path = PurePosixPath(path_str)
        if path_str in required:
            continue
        if path_str == install_action_path:
            allowed_roots.add(path_str)
            _parse_install_actions(
                _read_zip_limited(zip_file, info, MAX_INSTALL_ACTION_SIZE)
            )
            continue
        if path.parts[0] == "addon" and len(path.parts) == 2 and path.suffix == ".csras":
            script_paths.add(path_str)
            continue
        if (
            len(path.parts) == 3
            and path.parts[0] == "doc"
            and LOCALE_RE.fullmatch(path.parts[1])
            and path.name == "index.html"
        ):
            allowed_roots.add(path_str)
            doc_locales.add(path.parts[1])
            _validate_html_document(
                _read_zip_limited(zip_file, info, MAX_FILE_SIZE), path_str
            )
            continue
        raise ValueError(f"Extension contains a disallowed path: {path_str}")
    if not required.issubset(entries):
        raise ValueError("Extension requires manifest.json and permisions.json")
    if entry not in script_paths:
        raise ValueError("Extension entry source is missing")
    if not doc_locales:
        raise ValueError("Extension must include doc/<locale>/index.html")
    permissions_info = entries["permisions.json"]
    permissions = _read_permissions(
        _read_zip_limited(zip_file, permissions_info, MAX_MANIFEST_SIZE)
    )
    program_bytes = _read_zip_limited(zip_file, entries[entry], MAX_FILE_SIZE)
    try:
        source = program_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(f"{entry} must be UTF-8 source") from error
    from csra.pluginlang import compile_source, decode_program

    program = decode_program(compile_source(source))
    if program.get("script_kind") != "csra-script":
        raise ValueError("CSRA Script compiler did not produce a Script program")
    event_permissions = {
        "focus": "focus.observe",
        "value_change": "accessibility.value.observe",
        "command": "keyboard.bind",
    }
    for event_name, permission in event_permissions.items():
        if event_name in program["handlers"] and permission not in permissions:
            raise ValueError(
                f"Extension handles {event_name} without declaring {permission}"
            )
    required_by_method = {
        "speak": "speech.speak",
        "stop_speech": "speech.speak",
        "play_sound": "sound.play",
        "beep": "sound.beep",
        "get_setting": "settings.read",
        "set_setting": "settings.write",
        "bind_gesture": "keyboard.bind",
    }

    def visit(value):
        if isinstance(value, dict):
            if (
                value.get("type") == "call"
                and value.get("callee", {}).get("type") == "property"
                and value["callee"].get("object", {}).get("type") == "name"
                and value["callee"]["object"].get("name") == "reader"
            ):
                method = value["callee"].get("name")
                permission = required_by_method.get(method)
                if permission and permission not in permissions:
                    raise ValueError(
                        f"Extension uses reader.{method} without declaring {permission}"
                    )
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(program)
    allowed_roots.update(script_paths)
    if set(entries) != allowed_roots:
        raise ValueError("Extension contains unexpected files")
    return permissions


def _validate_zip_path(name):
    if "\\" in name:
        raise ValueError("Package contains a non-portable path")
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or any(
        part in {"", ".", ".."} for part in path.parts
    ):
        raise ValueError("Package contains an unsafe path")
    if path.parts[0].endswith(":"):
        raise ValueError("Package contains an absolute path")
    return path


def _read_zip_limited(zip_file, info, limit):
    parts = []
    total = 0
    with zip_file.open(info) as source:
        while block := source.read(64 * 1024):
            total += len(block)
            if total > limit:
                raise ValueError(f"File {info.filename} exceeds allowed size")
            parts.append(block)
    return b"".join(parts)


def _validate_contents(zip_file, manifest):
    if len(zip_file.infolist()) > MAX_FILES:
        raise ValueError("Package exceeds file count limit")
    names = set()
    files = []
    total = 0
    for info in zip_file.infolist():
        path = _validate_zip_path(info.filename.rstrip("/"))
        if info.is_dir():
            continue
        if path.as_posix() in names:
            raise ValueError("Package contains duplicate paths")
        names.add(path.as_posix())
        if len(names) > MAX_FILES:
            raise ValueError("Package exceeds file count limit")
        if info.file_size > MAX_FILE_SIZE:
            raise ValueError(f"File {info.filename} exceeds allowed size")
        total += info.file_size
        if total > MAX_TOTAL_SIZE:
            raise ValueError("Package exceeds total size limit")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise ValueError("Package cannot include symbolic links")
        if Path(info.filename).suffix.casefold() in CODE_EXTENSIONS:
            raise ValueError("Add-ons cannot include native or general-purpose code")
        files.append((info, path))

    entries = {path.as_posix(): info for info, path in files}
    if "manifest.json" not in entries:
        raise ValueError("manifest.json missing from package")
    if manifest["type"] == "extension":
        return _validate_extension_contents(zip_file, entries, manifest)
    entry = manifest.get("entry")
    if manifest["type"] == "script":
        entry = manifest.get("entry")
        if entry != "program.csrb" or set(entries) != {"manifest.json", entry}:
            raise ValueError("A script add-on must contain only manifest.json and program.csrb")
        from csra.pluginlang import decode_program

        decode_program(
            _read_zip_limited(zip_file, entries[entry], 10 * 1024 * 1024)
        )
    elif manifest["type"] == "translation":
        locale_code = manifest.get("locale")
        if not isinstance(locale_code, str) or not LOCALE_RE.fullmatch(locale_code):
            raise ValueError("Locale must be a code like es or es_ES")
        expected = f"locale/{locale_code}/LC_MESSAGES/csra.mo"
        if entry != expected or set(entries) != {"manifest.json", expected}:
            raise ValueError(
                f"A language add-on may only include its gettext catalog {expected}"
            )
        try:
            gettext.GNUTranslations(
                io.BytesIO(_read_zip_limited(zip_file, entries[expected], MAX_FILE_SIZE))
            )
        except (EOFError, OSError, ValueError, struct.error) as error:
            raise ValueError(f"Invalid gettext catalog: {error}") from error
    else:
        if entry != "sounds" or not names.issubset(
            {"manifest.json"} | {f"sounds/{name}" for name in SOUND_FILES}
        ):
            raise ValueError("Theme contains disallowed sound files")
        if set(entries) == {"manifest.json"}:
            raise ValueError("Sound theme contains no WAV files")
        if not any(name.startswith("sounds/") for name in entries):
            raise ValueError("Theme WAV files must be inside sounds/")
        for path_str, info in entries.items():
            if path_str == "manifest.json":
                continue
            file_name = PurePosixPath(path_str).name
            if file_name not in SOUND_FILES:
                raise ValueError(f"Unsupported sound file: {file_name}")
            try:
                with zip_file.open(info) as source:
                    with wave.open(source, "rb") as wav:
                        if wav.getnchannels() not in (1, 2):
                            raise ValueError(f"Unsupported WAV channels: {file_name}")
                        if wav.getsampwidth() not in (1, 2, 3, 4):
                            raise ValueError(f"Unsupported WAV bit depth: {file_name}")
            except (wave.Error, EOFError) as error:
                raise ValueError(f"Invalid WAV ({file_name}): {error}") from error


def install_addon(package_path, root=None):
    """Install a validated resource or restricted script package."""
    root = Path(root or ADDONS_DIR)
    package_path = Path(package_path)
    if package_path.suffix.casefold() != ".csraplugin":
        raise ValueError("Package extension must be .csraplugin")
    if not zipfile.is_zipfile(package_path):
        raise ValueError("File is not a valid .csraplugin add-on")
    with zipfile.ZipFile(package_path) as package:
        try:
            manifest_info = package.getinfo("manifest.json")
            if manifest_info.file_size > MAX_MANIFEST_SIZE:
                raise ValueError("manifest.json exceeds allowed size")
            manifest = _read_manifest(
                _read_zip_limited(package, manifest_info, MAX_MANIFEST_SIZE)
            )
        except KeyError as error:
            raise ValueError("manifest.json missing from package") from error
        _validate_contents(package, manifest)
        if manifest["type"] == "extension":
            permissions = _read_permissions(
                _read_zip_limited(package, package.getinfo("permisions.json"), MAX_MANIFEST_SIZE)
            )
            install_action = "addon/install-actions.csras"
            if install_action in package.namelist():
                manifest["install_announcements"] = _parse_install_actions(
                    _read_zip_limited(package, package.getinfo(install_action), MAX_INSTALL_ACTION_SIZE)
                )
            manifest["permissions"] = permissions
        destination = root / manifest["id"]
        if destination.exists():
            raise FileExistsError(
                f"Add-on {manifest['id']} already exists; remove it before updating"
            )
        root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".installing-", dir=root))
        total_written = 0
        try:
            for info in package.infolist():
                if info.is_dir():
                    continue
                path = _validate_zip_path(info.filename.rstrip("/"))
                output_path = staging.joinpath(*path.parts)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                read_bytes = 0
                with package.open(info) as source, output_path.open("xb") as output_file:
                    while block := source.read(64 * 1024):
                        read_bytes += len(block)
                        if read_bytes > MAX_FILE_SIZE:
                            raise ValueError(f"File {info.filename} exceeds allowed size")
                        total_written += len(block)
                        if total_written > MAX_TOTAL_SIZE:
                            raise ValueError("Package exceeds total allowed size")
                        output_file.write(block)
            os.replace(staging, destination)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    return manifest


def discover_addons(root=None):
    """List installed add-ons; ignore invalid folders."""
    root = Path(root or ADDONS_DIR)
    if not root.is_dir():
        return []
    results = []
    for folder in sorted(root.iterdir(), key=lambda path: path.name.casefold()):
        if not folder.is_dir():
            continue
        try:
            manifest = _read_manifest((folder / "manifest.json").read_bytes())
            if manifest["id"] != folder.name:
                continue
            if manifest["type"] == "extension":
                permissions_path = folder / "permisions.json"
                if permissions_path.is_symlink() or permissions_path.stat().st_size > MAX_MANIFEST_SIZE:
                    continue
                manifest["permissions"] = _read_permissions(permissions_path.read_bytes())
                install_actions = folder / "addon" / "install-actions.csras"
                if install_actions.is_file() and not install_actions.is_symlink():
                    if install_actions.stat().st_size > MAX_INSTALL_ACTION_SIZE:
                        continue
                    manifest["install_announcements"] = _parse_install_actions(
                        install_actions.read_bytes()
                    )
            results.append({**manifest, "directory": folder})
        except (OSError, ValueError):
            continue
    return results


def addons_of_type(addon_type, root=None):
    return [
        addon
        for addon in discover_addons(root)
        if addon.get("type") == addon_type
    ]


def load_script_addons(root=None):
    """Load validated compiled scripts from installed add-on folders."""
    from csra.pluginlang import decode_program

    programs = []
    addons = addons_of_type("script", root) + addons_of_type("extension", root)
    for addon in addons:
        if len(programs) >= MAX_ACTIVE_SCRIPT_ADDONS:
            _LOGGER.warning(
                "Only the first %s script add-ons will be activated",
                MAX_ACTIVE_SCRIPT_ADDONS,
            )
            break
        try:
            if addon["type"] == "extension":
                source_path = addon["directory"] / addon["entry"]
                if source_path.is_symlink() or source_path.stat().st_size > MAX_FILE_SIZE:
                    raise ValueError("Extension source is missing or oversized")
                from csra.pluginlang import compile_source

                program = decode_program(
                    compile_source(source_path.read_text(encoding="utf-8-sig"))
                )
                permissions = addon["permissions"]
            else:
                bytecode_path = addon["directory"] / addon["entry"]
                if bytecode_path.is_symlink():
                    raise ValueError("Compiled program cannot be a symbolic link")
                if bytecode_path.stat().st_size > 10 * 1024 * 1024:
                    raise ValueError("Compiled program exceeds 10 MiB")
                bytecode = bytecode_path.read_bytes()
                program = decode_program(bytecode)
                permissions = [
                    "focus.observe",
                    "speech.speak",
                    "sound.play",
                    "sound.beep",
                ]
            from csra.script_syntax import ScriptRuntime

            if program.get("script_kind") != "csra-script":
                raise ValueError("Compiled add-on did not produce a CSRA Script program")
            runtime = ScriptRuntime(program)
            programs.append(
                {
                    "id": addon["id"],
                    "name": addon["name"],
                    "program": program,
                    "runtime": runtime,
                    "permissions": permissions,
                }
            )
        except (OSError, ValueError) as error:
            _LOGGER.warning("Could not load script add-on %s: %s", addon["id"], error)
    return programs


def get_addon_documentation(addon, language=None):
    """Resolve local HTML docs using exact locale, base locale, then English."""
    if addon.get("type") != "extension":
        return None
    if language is None:
        from csra.localization import detect_system_language

        language = detect_system_language()
    language = str(language).replace("-", "_")
    candidates = [language]
    base_language = language.split("_", 1)[0].lower()
    if base_language not in candidates:
        candidates.append(base_language)
    if "en" not in candidates:
        candidates.append("en")
    directory = Path(addon["directory"])
    for candidate in candidates:
        if not LOCALE_RE.fullmatch(candidate):
            continue
        document = directory / "doc" / candidate / "index.html"
        if (
            document.is_file()
            and not document.is_symlink()
            and not document.parent.is_symlink()
            and not document.parent.parent.is_symlink()
        ):
            _validate_html_document(document.read_bytes(), str(document))
            return document
    return None


def inspect_addon_package(package_path):
    """Validate a package and return the metadata shown before installation."""
    package_path = Path(package_path)
    if package_path.suffix.casefold() != ".csraplugin" or not zipfile.is_zipfile(package_path):
        raise ValueError("File is not a valid .csraplugin add-on")
    with zipfile.ZipFile(package_path) as package:
        try:
            manifest_info = package.getinfo("manifest.json")
        except KeyError as error:
            raise ValueError("manifest.json missing from package") from error
        if manifest_info.file_size > MAX_MANIFEST_SIZE:
            raise ValueError("manifest.json exceeds allowed size")
        manifest = _read_manifest(
            _read_zip_limited(package, manifest_info, MAX_MANIFEST_SIZE)
        )
        permissions = _validate_contents(package, manifest)
        if permissions is not None:
            manifest["permissions"] = permissions
        return manifest
