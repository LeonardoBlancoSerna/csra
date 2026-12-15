"""Helpers for detecting and enabling the per-user Java Access Bridge setting."""

import os
import tempfile
from pathlib import Path


JAB_PROPERTY = b"com.sun.java.accessibility.AccessBridge"


def properties_path():
    return Path.home() / ".accessibility.properties"


def _read_lines(path):
    try:
        return path.read_bytes().splitlines(keepends=True)
    except FileNotFoundError:
        return []


def _property_line(line):
    content = line.lstrip()
    if not content or content.startswith((b"#", b"!")):
        return None, None
    for separator in (b"=", b":"):
        if separator in content:
            key, value = content.split(separator, 1)
            return key.strip(), value.strip()
    return None, None


def is_bridge_enabled(path=None):
    path = Path(path) if path is not None else properties_path()
    value = None
    for line in _read_lines(path):
        key, current_value = _property_line(line)
        if key == b"assistive_technologies":
            value = current_value
    technologies = (
        [technology.strip() for technology in value.split(b",")]
        if value is not None
        else ()
    )
    return JAB_PROPERTY in technologies


def _append_property_value(line, value, addition, newline):
    separator_index = min(
        (index for index in (line.find(b"="), line.find(b":")) if index >= 0),
        default=-1,
    )
    if separator_index < 0:
        raise ValueError("Invalid assistive_technologies property line")
    prefix = line[: separator_index + 1]
    raw_value = line[separator_index + 1 :]
    line_ending = b""
    if raw_value.endswith(b"\r\n"):
        raw_value, line_ending = raw_value[:-2], b"\r\n"
    elif raw_value.endswith((b"\n", b"\r")):
        raw_value, line_ending = raw_value[:-1], raw_value[-1:]
    leading_whitespace = raw_value[: len(raw_value) - len(raw_value.lstrip())]
    trailing_whitespace = raw_value[len(raw_value.rstrip()) :]
    joined = value + (b"," if value else b"") + addition
    return prefix + leading_whitespace + joined + trailing_whitespace + line_ending


def _append_line(lines, line, newline):
    if lines and not lines[-1].endswith((b"\n", b"\r")):
        lines[-1] += newline
    lines.append(line + newline)


def enable_bridge(path=None):
    """Enable JAB while preserving existing Java accessibility properties."""
    path = Path(path) if path is not None else properties_path()
    lines = _read_lines(path)
    if is_bridge_enabled(path):
        return False

    newline = b"\r\n" if os.name == "nt" else b"\n"
    technology_line = None
    magnifier_line_present = False
    for index, line in enumerate(lines):
        key, value = _property_line(line)
        if key == b"assistive_technologies":
            technology_line = (index, value)
        elif key == b"screen_magnifier_present":
            magnifier_line_present = True

    if technology_line is None:
        _append_line(lines, b"assistive_technologies=" + JAB_PROPERTY, newline)
    else:
        index, value = technology_line
        lines[index] = _append_property_value(lines[index], value, JAB_PROPERTY, newline)

    if not magnifier_line_present:
        _append_line(lines, b"screen_magnifier_present=true", newline)

    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = None
    try:
        existing_mode = path.stat().st_mode
    except FileNotFoundError:
        pass

    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.writelines(lines)
            temporary.flush()
            os.fsync(temporary.fileno())
        if existing_mode is not None:
            os.chmod(temporary_path, existing_mode)
        os.replace(temporary_path, path)
    except OSError:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                pass
        raise
    return True
