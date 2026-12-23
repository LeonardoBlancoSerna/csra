"""CSRA Script parser, compiler, and legacy bytecode compatibility helpers."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shlex
import struct
import sys
import zlib
import zipfile
from pathlib import Path


LEGACY_RULE_PROGRAM_VERSION = 1
LEGACY_BYTECODE_MAGIC = b"CSRB\x01"
SCRIPT_BYTECODE_MAGIC = b"CSRB\x02"
MAX_SOURCE_SIZE = 16 * 1024
MAX_BYTECODE_SIZE = 64 * 1024
MAX_PROGRAM_SIZE = 64 * 1024
MAX_GENERAL_SOURCE_SIZE = 10 * 1024 * 1024
MAX_GENERAL_BYTECODE_SIZE = 10 * 1024 * 1024
MAX_GENERAL_PROGRAM_SIZE = 10 * 1024 * 1024
MAX_RULES = 32
MAX_ACTIONS_PER_RULE = 8
MAX_ACTIONS_PER_EVENT = 8
MAX_CONDITIONS_PER_RULE = 4
SOUND_ROLES = {
    "button",
    "checkbox",
    "combobox",
    "default",
    "edit",
    "image",
    "link",
    "list",
    "listitem",
    "progress",
    "radiobutton",
    "slider",
    "tab",
    "text",
}
_HEADER_RE = re.compile(r"^on focus(?: when (.+))?:$")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


class PluginLanguageError(ValueError):
    """Raised when source or compiled program data is invalid."""


def _parse_conditions(expression: str, line_number: int) -> list[dict]:
    expression = expression.strip()
    if expression.startswith("when "):
        expression = expression[5:].strip()
    expression = expression.replace("&&", " and ")
    expression = re.sub(r"\bAND\b", "and", expression, flags=re.IGNORECASE)
    try:
        tokens = shlex.split(expression, posix=True)
    except ValueError as error:
        raise PluginLanguageError(f"Line {line_number}: invalid condition: {error}") from error

    conditions = []
    index = 0
    while index < len(tokens):
        if index + 2 >= len(tokens):
            raise PluginLanguageError(f"Line {line_number}: incomplete condition")
        field, operator, raw_value = tokens[index : index + 3]
        field = {
            "is_editable": "editable",
            "is_protected": "protected",
        }.get(field, field)
        if field not in {"role", "editable", "protected"} or operator not in {"==", "!="}:
            raise PluginLanguageError(f"Line {line_number}: unsupported condition")
        if field == "role":
            value = raw_value
            if not value or len(value) > 64:
                raise PluginLanguageError(f"Line {line_number}: invalid role value")
        else:
            normalized = raw_value.casefold()
            if normalized not in {"true", "false"}:
                raise PluginLanguageError(
                    f"Line {line_number}: {field} must be compared with true or false"
                )
            value = normalized == "true"
        conditions.append({"field": field, "operator": operator, "value": value})
        if len(conditions) > MAX_CONDITIONS_PER_RULE:
            raise PluginLanguageError(f"Line {line_number}: too many conditions")
        index += 3
        if index < len(tokens):
            if tokens[index] != "and":
                raise PluginLanguageError(f"Line {line_number}: only 'and' is supported")
            index += 1
    if not conditions:
        raise PluginLanguageError(f"Line {line_number}: empty condition")
    return conditions


def _strip_source_comment(line: str) -> str:
    quote = None
    escaped = False
    index = 0
    while index < len(line):
        char = line[index]
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif quote:
            if char == quote:
                quote = None
        elif char in {"'", '"'}:
            quote = char
        elif char == "#" or line.startswith("--", index):
            return line[:index]
        index += 1
    return line


def _split_statements(line: str) -> list[str]:
    statements = []
    quote = None
    escaped = False
    start = 0
    for index, char in enumerate(line):
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif quote:
            if char == quote:
                quote = None
        elif char in {"'", '"'}:
            quote = char
        elif char == ";":
            statement = line[start:index].strip()
            if statement:
                statements.append(statement)
            start = index + 1
    statement = line[start:].strip()
    if statement:
        statements.append(statement)
    return statements


def _parse_action(statement: str, line_number: int) -> dict:
    action_line = statement.strip()
    if action_line in {"beep", "beep()"}:
        return {"operation": "beep"}

    match = re.fullmatch(r"(?:say|speak)\s+(.+)", action_line)
    if match is None:
        match = re.fullmatch(r"(?:say|speak)\((.*)\)", action_line)
    if match is not None:
        try:
            text = ast.literal_eval(match.group(1).strip())
        except (ValueError, SyntaxError) as error:
            raise PluginLanguageError(
                f"Line {line_number}: say/speak requires a quoted string"
            ) from error
        if not isinstance(text, str) or not text or len(text) > 256:
            raise PluginLanguageError(
                f"Line {line_number}: spoken text must contain 1 to 256 characters"
            )
        return {"operation": "say", "text": text}

    match = re.fullmatch(r"(?:sound|play_sound)\s+([a-z]+)", action_line)
    if match is None:
        match = re.fullmatch(
            r"(?:sound|play_sound)\(\s*['\"]([a-z]+)['\"]\s*\)", action_line
        )
    if match is not None:
        role = match.group(1)
        if role not in SOUND_ROLES:
            raise PluginLanguageError(f"Line {line_number}: unsupported sound role")
        return {"operation": "sound", "role": role}

    raise PluginLanguageError(
        f"Line {line_number}: supported actions are say/speak, sound/play_sound, and beep"
    )


def parse_source(source: str) -> dict:
    if not isinstance(source, str):
        raise PluginLanguageError("Program source must be text")
    # CSRA Script is one evolving language. Its compact focus-rule form and
    # extended declarations are lowered by the compiler to one Script AST.
    general_source = re.search(
        r"(?m)^\s*(?:function\b|(?:let|var)\b|on\s+[A-Za-z_][A-Za-z0-9_]*\s*\()",
        source,
    ) is not None
    size_limit = MAX_GENERAL_SOURCE_SIZE if general_source else MAX_SOURCE_SIZE
    if len(source.encode("utf-8")) > size_limit:
        limit_label = "10 MiB" if general_source else "16 KiB"
        raise PluginLanguageError(f"Program source exceeds {limit_label}")
    if general_source:
        from csra.script_syntax import parse_script

        return parse_script(source)

    rules = []
    action_count = 0
    current_rule = None
    block_style = None
    action_indent = None

    for line_number, raw_line in enumerate(source.splitlines(), start=1):
        if "\t" in raw_line:
            raise PluginLanguageError(f"Line {line_number}: tabs are not allowed")
        uncommented = _strip_source_comment(raw_line)
        line = uncommented.strip()
        if not line:
            continue
        indent = len(uncommented) - len(uncommented.lstrip(" "))

        if line in {"end", "}"}:
            if current_rule is None or block_style not in {"lua", "brace"}:
                raise PluginLanguageError(
                    f"Line {line_number}: unexpected block terminator"
                )
            if not current_rule["actions"]:
                raise PluginLanguageError(
                    f"Line {line_number}: each rule must have at least one action"
                )
            current_rule = None
            block_style = None
            action_indent = None
            continue

        expression = None
        style = None
        header_match = _HEADER_RE.fullmatch(line)
        if header_match:
            style = "indent"
            expression = header_match.group(1)
        else:
            lua_match = re.fullmatch(r"on focus(?: when (.+))? do", line)
            if lua_match:
                style = "lua"
                expression = lua_match.group(1)
            else:
                brace_match = re.fullmatch(
                    r"(?:on focus(?: when (.+))?|on_focus(?:\((.*)\))?)\s*\{",
                    line,
                )
                if brace_match:
                    style = "brace"
                    expression = brace_match.group(1) or brace_match.group(2)

        if style is not None:
            if indent:
                raise PluginLanguageError(
                    f"Line {line_number}: rule headers cannot be indented"
                )
            if current_rule is not None:
                if block_style in {"lua", "brace"}:
                    raise PluginLanguageError(
                        f"Line {line_number}: close the previous rule with end or }}"
                    )
                if not current_rule["actions"]:
                    raise PluginLanguageError(
                        f"Line {line_number}: each rule must have at least one action"
                    )
            conditions = (
                _parse_conditions(expression, line_number) if expression else []
            )
            current_rule = {"conditions": conditions, "actions": []}
            rules.append(current_rule)
            if len(rules) > MAX_RULES:
                raise PluginLanguageError("Program exceeds 32 rules")
            block_style = style
            action_indent = None
            continue

        if current_rule is None or block_style is None:
            raise PluginLanguageError(
                f"Line {line_number}: expected 'on focus:' or 'on focus when ...:' "
                "using ':', 'do', or '{'"
            )
        if block_style == "indent":
            if indent == 0:
                raise PluginLanguageError(
                    f"Line {line_number}: actions must be indented beneath their rule"
                )
            if action_indent is None:
                action_indent = indent
            elif indent != action_indent:
                raise PluginLanguageError(
                    f"Line {line_number}: action indentation must be consistent"
                )
        elif indent == 0:
            raise PluginLanguageError(
                f"Line {line_number}: indent actions inside the explicit block"
            )

        for statement in _split_statements(line):
            action = _parse_action(statement, line_number)
            current_rule["actions"].append(action)
            action_count += 1
            if action_count > MAX_ACTIONS_PER_EVENT:
                raise PluginLanguageError("Program exceeds 8 actions per focus event")
            if len(current_rule["actions"]) > MAX_ACTIONS_PER_RULE:
                raise PluginLanguageError(f"Line {line_number}: too many actions")

    if block_style in {"lua", "brace"}:
        raise PluginLanguageError("The final rule must be closed with 'end' or '}'")
    if current_rule is not None and not current_rule["actions"]:
        raise PluginLanguageError("The final rule must have at least one action")
    if not rules:
        raise PluginLanguageError("Program must contain at least one focus rule")
    return {"version": LEGACY_RULE_PROGRAM_VERSION, "rules": rules}


def _validate_program(program: object) -> dict:
    if isinstance(program, dict) and program.get("script_kind") == "csra-script":
        if (
            set(program) != {"script_kind", "functions", "handlers", "initializers"}
            or not isinstance(program["functions"], dict)
            or not isinstance(program["handlers"], dict)
            or not isinstance(program["initializers"], list)
        ):
            raise PluginLanguageError("Invalid CSRA Script program")
        return program
    if not isinstance(program, dict) or set(program) != {"version", "rules"}:
        raise PluginLanguageError("Invalid compiled program structure")
    if (
        type(program["version"]) is not int
        or program["version"] != LEGACY_RULE_PROGRAM_VERSION
        or not isinstance(program["rules"], list)
    ):
        raise PluginLanguageError("Unsupported compiled program version")
    if not 1 <= len(program["rules"]) <= MAX_RULES:
        raise PluginLanguageError("Compiled program has an invalid rule count")
    total_actions = 0
    for rule in program["rules"]:
        if not isinstance(rule, dict) or set(rule) != {"conditions", "actions"}:
            raise PluginLanguageError("Invalid compiled rule")
        conditions = rule["conditions"]
        actions = rule["actions"]
        if (
            not isinstance(conditions, list)
            or len(conditions) > MAX_CONDITIONS_PER_RULE
            or not isinstance(actions, list)
            or not 1 <= len(actions) <= MAX_ACTIONS_PER_RULE
        ):
            raise PluginLanguageError("Compiled rule exceeds its limits")
        total_actions += len(actions)
        if total_actions > MAX_ACTIONS_PER_EVENT:
            raise PluginLanguageError("Compiled program exceeds its action budget")
        for condition in conditions:
            if not isinstance(condition, dict) or set(condition) != {
                "field",
                "operator",
                "value",
            }:
                raise PluginLanguageError("Invalid compiled condition")
            field = condition["field"]
            if not isinstance(field, str) or field not in {"role", "editable", "protected"}:
                raise PluginLanguageError("Unsupported compiled condition field")
            operator = condition["operator"]
            if not isinstance(operator, str) or operator not in {"==", "!="}:
                raise PluginLanguageError("Unsupported compiled condition operator")
            value = condition["value"]
            if field == "role":
                if not isinstance(value, str) or not value or len(value) > 64:
                    raise PluginLanguageError("Invalid compiled role condition")
            elif not isinstance(value, bool):
                raise PluginLanguageError("Invalid compiled boolean condition")
        for action in actions:
            if not isinstance(action, dict) or not isinstance(action.get("operation"), str) or action.get("operation") not in {
                "say",
                "sound",
                "beep",
            }:
                raise PluginLanguageError("Unsupported compiled action")
            operation = action["operation"]
            if operation == "say":
                if set(action) != {"operation", "text"}:
                    raise PluginLanguageError("Invalid compiled speech action")
                if not isinstance(action["text"], str) or not 1 <= len(action["text"]) <= 256:
                    raise PluginLanguageError("Invalid compiled speech text")
            elif operation == "sound":
                if (
                    set(action) != {"operation", "role"}
                    or not isinstance(action["role"], str)
                    or action["role"] not in SOUND_ROLES
                ):
                    raise PluginLanguageError("Invalid compiled sound action")
            elif set(action) != {"operation"}:
                raise PluginLanguageError("Invalid compiled beep action")
    return program


def _rules_as_script(program: dict) -> dict:
    """Lower the compact focus-rule form into the shared Script AST/runtime."""
    body = []
    for rule in program["rules"]:
        actions = []
        for action in rule["actions"]:
            method, arguments = {
                "say": ("speak", [{"type": "literal", "value": action.get("text", ""), "line": 1}]),
                "sound": ("play_sound", [{"type": "literal", "value": action.get("role", "element"), "line": 1}]),
                "beep": ("beep", []),
            }[action["operation"]]
            actions.append({
                "type": "expression",
                "value": {
                    "type": "call",
                    "callee": {
                        "type": "property",
                        "object": {"type": "name", "name": "reader", "line": 1},
                        "name": method,
                        "line": 1,
                    },
                    "arguments": arguments,
                    "line": 1,
                },
                "line": 1,
            })
        if rule["conditions"]:
            condition = None
            for item in rule["conditions"]:
                left = {
                    "type": "property",
                    "object": {"type": "name", "name": "event", "line": 1},
                    "name": item["field"],
                    "line": 1,
                }
                comparison = {
                    "type": "binary",
                    "operator": item["operator"],
                    "left": left,
                    "right": {"type": "literal", "value": item["value"], "line": 1},
                    "line": 1,
                }
                condition = comparison if condition is None else {
                    "type": "binary",
                    "operator": "and",
                    "left": condition,
                    "right": comparison,
                    "line": 1,
                }
            body.append({
                "type": "if",
                "condition": condition,
                "body": actions,
                "else": [],
                "line": 1,
            })
        else:
            body.extend(actions)
    return {
        "script_kind": "csra-script",
        "functions": {},
        "handlers": {"focus": {"parameter": "event", "body": body, "line": 1}},
        "initializers": [],
    }


def _keystream(salt: bytes, length: int) -> bytes:
    stream = bytearray()
    counter = 0
    while len(stream) < length:
        stream.extend(
            hashlib.sha256(b"CSRA script obfuscation v1" + salt + struct.pack("<I", counter)).digest()
        )
        counter += 1
    return bytes(stream[:length])


def compile_source(source: str) -> bytes:
    program = parse_source(source)
    if "rules" in program:
        program = _rules_as_script(program)
    payload = json.dumps(program, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(payload, level=9)
    salt = os.urandom(16)
    mask = _keystream(salt, len(compressed))
    encoded = bytes(left ^ right for left, right in zip(compressed, mask))
    result = SCRIPT_BYTECODE_MAGIC + salt + encoded
    bytecode_limit = MAX_GENERAL_BYTECODE_SIZE
    if len(result) > bytecode_limit:
        raise PluginLanguageError(f"Compiled program exceeds {bytecode_limit // 1024} KiB")
    return result


def decode_program(bytecode: bytes) -> dict:
    if not isinstance(bytecode, bytes):
        raise PluginLanguageError("Invalid or oversized compiled program")
    if bytecode.startswith(SCRIPT_BYTECODE_MAGIC):
        magic = SCRIPT_BYTECODE_MAGIC
        bytecode_limit = MAX_GENERAL_BYTECODE_SIZE
        program_limit = MAX_GENERAL_PROGRAM_SIZE
    elif bytecode.startswith(LEGACY_BYTECODE_MAGIC):
        magic = LEGACY_BYTECODE_MAGIC
        bytecode_limit = MAX_BYTECODE_SIZE
        program_limit = MAX_PROGRAM_SIZE
    else:
        raise PluginLanguageError("Invalid compiled program header")
    if not len(magic) + 16 < len(bytecode) <= bytecode_limit:
        raise PluginLanguageError("Invalid or oversized compiled program")
    salt_start = len(magic)
    salt = bytecode[salt_start : salt_start + 16]
    encoded = bytecode[salt_start + 16 :]
    mask = _keystream(salt, len(encoded))
    compressed = bytes(left ^ right for left, right in zip(encoded, mask))
    decompressor = zlib.decompressobj()
    try:
        payload = decompressor.decompress(compressed, program_limit + 1)
        if len(payload) > program_limit or decompressor.unconsumed_tail:
            raise PluginLanguageError("Compiled program expands beyond its size limit")
        payload += decompressor.flush()
    except zlib.error as error:
        raise PluginLanguageError("Compiled program data is corrupt") from error
    if len(payload) > program_limit or not decompressor.eof or decompressor.unused_data:
        raise PluginLanguageError("Compiled program data is corrupt")
    try:
        program = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PluginLanguageError("Compiled program is not valid UTF-8 data") from error
    program = _validate_program(program)
    # Decode old compact-rule bytecode once at the file boundary. All active
    # source and runtime code consumes the current CSRA Script AST.
    if "rules" in program:
        return _rules_as_script(program)
    return program


def interpret(program: dict, event: dict) -> list[dict]:
    program = _validate_program(program)
    if "rules" in program:
        program = _rules_as_script(program)
    if not isinstance(event, dict):
        raise PluginLanguageError("Event context must be an object")
    if not isinstance(event.get("role", ""), str) or len(event.get("role", "")) > 64:
        raise PluginLanguageError("Event role is invalid")
    if not isinstance(event.get("editable", False), bool) or not isinstance(event.get("protected", False), bool):
        raise PluginLanguageError("Event flags must be booleans")
    if event.get("protected", False):
        return []
    actions = []
    reader = {
        "speak": lambda text: actions.append({"operation": "say", "text": str(text)}),
        "stop_speech": lambda: actions.append({"operation": "stop"}),
        "play_sound": lambda role: actions.append({"operation": "sound", "role": str(role)}),
        "beep": lambda: actions.append({"operation": "beep"}),
    }
    from csra.script_syntax import ScriptRuntime

    runtime = ScriptRuntime(program)
    runtime.dispatch("focus", event, {"reader": reader})
    return actions


def compile_package(source_path: Path, output_path: Path, addon_id: str, name: str, version: str) -> Path:
    source_path = Path(source_path)
    output_path = Path(output_path)
    if not isinstance(addon_id, str) or not _ID_RE.fullmatch(addon_id):
        raise PluginLanguageError("Add-on ID must use lowercase letters, digits, dots, '_' or '-'")
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise PluginLanguageError("Add-on name must contain 1 to 80 characters")
    if not isinstance(version, str) or len(version) > 32 or not _VERSION_RE.fullmatch(version):
        raise PluginLanguageError("Version must use X.Y.Z format")
    if output_path.suffix.casefold() != ".csraplugin":
        raise PluginLanguageError("Output package must use the .csraplugin extension")
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing file: {output_path}")
    if source_path.stat().st_size > MAX_GENERAL_SOURCE_SIZE:
        raise PluginLanguageError("Program source exceeds 10 MiB")
    source = source_path.read_text(encoding="utf-8-sig")
    bytecode = compile_source(source)
    manifest = {
        "format_version": 2,
        "id": addon_id,
        "name": name,
        "version": version,
        "type": "script",
        "entry": "program.csrb",
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with output_path.open("xb") as package_file:
            created = True
            with zipfile.ZipFile(
                package_file, "w", compression=zipfile.ZIP_DEFLATED
            ) as package:
                package.writestr(
                    "manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                )
                package.writestr("program.csrb", bytecode)
    except Exception:
        if created:
            try:
                output_path.unlink()
            except FileNotFoundError:
                pass
        raise
    return output_path


def _read_boolean(value: str) -> bool:
    normalized = value.casefold()
    if normalized in {"yes", "true", "1"}:
        return True
    if normalized in {"no", "false", "0"}:
        return False
    raise argparse.ArgumentTypeError("Use true or false")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="csra-plugin")
    commands = parser.add_subparsers(dest="command", required=True)
    test_parser = commands.add_parser("test", help="interpret a source file with a simulated focus event")
    test_parser.add_argument("source", type=Path)
    test_parser.add_argument("--role", default="element")
    test_parser.add_argument("--editable", type=_read_boolean, default=False)
    test_parser.add_argument("--protected", type=_read_boolean, default=False)
    compile_parser = commands.add_parser("compile", help="compile and package a script add-on")
    compile_parser.add_argument("source", type=Path)
    compile_parser.add_argument("--id", required=True)
    compile_parser.add_argument("--name", required=True)
    compile_parser.add_argument("--version", required=True)
    compile_parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "test":
            if args.source.stat().st_size > MAX_GENERAL_SOURCE_SIZE:
                raise PluginLanguageError("Program source exceeds 10 MiB")
            source = args.source.read_text(encoding="utf-8-sig")
            program = decode_program(compile_source(source))
            actions = interpret(
                program,
                {
                    "role": args.role,
                    "editable": args.editable,
                    "protected": args.protected,
                },
            )
            print(json.dumps(actions, ensure_ascii=False, indent=2))
        else:
            result = compile_package(
                args.source, args.output, args.id, args.name, args.version
            )
            print(f"Compiled add-on: {result}")
    except (OSError, UnicodeError, PluginLanguageError, zipfile.BadZipFile) as error:
        print(f"csra-plugin: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
