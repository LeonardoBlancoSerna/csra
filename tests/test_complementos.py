import io
import json
import os
import sys
import tempfile
import unittest
import wave
import zipfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.addons import (
    get_addon_documentation,
    install_addon,
    discover_addons,
    load_script_addons,
)
from csra.pluginlang import (
    PluginLanguageError,
    compile_source,
    decode_program,
    interpret,
    main as plugin_language_main,
    parse_source,
)
from csra.sounds import SoundPlayer, get_sound_themes


def _wav_pcm():
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(b"\0\0" * 8)
    return output.getvalue()


class AddonTests(unittest.TestCase):
    def _package(self, path, manifest, files):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            for name, contents in files.items():
                archive.writestr(name, contents)

    def test_installs_sound_addon_and_resolves_its_wav(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "installed"
            package = Path(directory) / "theme.csraplugin"
            manifest = {
                "format_version": 1, "id": "test.theme", "name": "Test theme",
                "version": "1.0.0", "type": "sound_theme", "entry": "sounds",
            }
            self._package(package, manifest, {"sounds/button.wav": _wav_pcm()})
            install_addon(package, root)
            self.assertEqual(discover_addons(root)[0]["id"], "test.theme")
            with patch("csra.addons.ADDONS_DIR", str(root)):
                themes = get_sound_themes()
            theme_id = "addon:test.theme"
            self.assertEqual(themes[theme_id]["name"], "Test theme")
            player = object.__new__(SoundPlayer)
            player.theme = theme_id
            with patch("csra.addons.ADDONS_DIR", str(root)):
                self.assertEqual(
                    player._event_file(("element", "button")),
                    root / "test.theme" / "sounds" / "button.wav",
                )

    def test_rejects_unsafe_paths_and_executable_code(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "bad.csraplugin"
            manifest = {
                "format_version": 1, "id": "test.bad", "name": "Invalid",
                "version": "1.0.0", "type": "sound_theme", "entry": "sounds",
            }
            for files, expected in (
                ({"sounds/../../outside.wav": _wav_pcm()}, "unsafe path"),
                (
                    {"sounds/plugin.py": b"print('no')"},
                    "cannot include native or general-purpose code",
                ),
            ):
                self._package(package, manifest, files)
                with self.assertRaisesRegex(ValueError, expected):
                    install_addon(package, Path(directory) / "installed")

    def test_interprets_only_matching_unprotected_focus_events(self):
        program = parse_source(
            'on focus when role == "button" and editable == false:\n'
            '  say "Button focused"\n'
            "  sound button\n"
        )
        self.assertEqual(
            interpret(
                program,
                {"role": "button", "editable": False, "protected": False},
            ),
            [
                {"operation": "say", "text": "Button focused"},
                {"operation": "sound", "role": "button"},
            ],
        )
        self.assertEqual(
            interpret(
                program,
                {"role": "button", "editable": False, "protected": True},
            ),
            [],
        )
        self.assertEqual(
            interpret(
                program,
                {"role": "link", "editable": False, "protected": False},
            ),
            [],
        )

    def test_equivalent_python_lua_and_rust_inspired_syntaxes_compile_identically(self):
        examples = (
            'on focus when role == "button" and editable == false:\n'
            '    say "Button focused"\n'
            "    sound button\n",
            "on focus when role == 'button' and editable == false do\n"
            "    speak('Button focused'); play_sound('button')\n"
            "end\n",
            'on_focus(when role == "button" && is_editable == False) {\n'
            '  speak("Button focused"); sound("button");\n'
            "}\n",
        )

        parsed = [parse_source(example) for example in examples]

        self.assertEqual(parsed[0], parsed[1])
        self.assertEqual(parsed[1], parsed[2])
        self.assertEqual(
            interpret(
                parsed[0],
                {"role": "button", "editable": False, "protected": False},
            ),
            [
                {"operation": "say", "text": "Button focused"},
                {"operation": "sound", "role": "button"},
            ],
        )

    def test_supports_indentation_comments_and_rejects_bad_explicit_blocks(self):
        source = (
            "-- Lua-style comment\n"
            "on focus do # Python-style comment\n"
            '        say("Focused")\n'
            "end\n"
        )
        self.assertEqual(
            parse_source(source)["rules"][0]["actions"],
            [{"operation": "say", "text": "Focused"}],
        )
        with self.assertRaisesRegex(PluginLanguageError, "closed with"):
            parse_source('on_focus() {\n  beep()\n')
        with self.assertRaisesRegex(PluginLanguageError, "unexpected block"):
            parse_source("end\n")

    def test_compiles_installs_and_loads_a_restricted_script_addon(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "example.csras"
            package = root / "example.csraplugin"
            installed = root / "installed"
            source.write_text(
                'on focus when role == "button":\n'
                '  say "Custom button"\n',
                encoding="utf-8",
            )
            with redirect_stdout(StringIO()):
                result = plugin_language_main(
                    [
                        "compile",
                        str(source),
                        "--id",
                        "org.example.focus",
                        "--name",
                        "Focus helper",
                        "--version",
                        "1.0.0",
                        "--output",
                        str(package),
                    ]
                )
            self.assertEqual(result, 0)
            with zipfile.ZipFile(package) as archive:
                bytecode = archive.read("program.csrb")
                self.assertNotIn(b"Custom button", bytecode)
            install_addon(package, installed)
            scripts = load_script_addons(installed)
            self.assertEqual(len(scripts), 1)
            self.assertEqual(scripts[0]["id"], "org.example.focus")
            self.assertEqual(
                interpret(
                    scripts[0]["program"],
                    {"role": "button", "editable": False, "protected": False},
                ),
                [{"operation": "say", "text": "Custom button"}],
            )

    def test_installs_source_extension_with_permissions_docs_and_install_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "extension.csraplugin"
            manifest = {
                "format_version": 3,
                "id": "org.example.extension",
                "name": "Extension",
                "version": "1.0.0",
                "type": "extension",
                "entry": "addon/main.csras",
            }
            files = {
                "permisions.json": json.dumps(
                    {
                        "format_version": 1,
                        "permissions": ["focus.observe", "speech.speak"],
                    }
                ),
                "addon/main.csras": 'on focus:\n  say "Focused"\n',
                "addon/install-actions.csras": 'announce "Installed successfully"\n',
                "doc/es/index.html": "<html><body>Ayuda</body></html>",
                "doc/en/index.html": "<html><body>Help</body></html>",
            }
            self._package(package, manifest, files)
            installed = root / "installed"
            result = install_addon(package, installed)
            self.assertEqual(result["permissions"], ["focus.observe", "speech.speak"])
            self.assertEqual(result["install_announcements"], ["Installed successfully"])
            discovered = discover_addons(installed)[0]
            self.assertEqual(
                get_addon_documentation(discovered, "es_MX"),
                installed / "org.example.extension" / "doc" / "es" / "index.html",
            )
            self.assertEqual(
                get_addon_documentation(discovered, "fr"),
                installed / "org.example.extension" / "doc" / "en" / "index.html",
            )
            scripts = load_script_addons(installed)
            self.assertEqual(scripts[0]["permissions"], ["focus.observe", "speech.speak"])
            self.assertEqual(
                interpret(
                    scripts[0]["program"],
                    {"role": "button", "editable": False, "protected": False},
                ),
                [{"operation": "say", "text": "Focused"}],
            )

    def test_rejects_extension_actions_without_permissions_or_unsafe_install_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "extension.csraplugin"
            manifest = {
                "format_version": 3,
                "id": "org.example.bad",
                "name": "Invalid extension",
                "version": "1.0.0",
                "type": "extension",
                "entry": "addon/main.csras",
            }
            base_files = {
                "permisions.json": json.dumps(
                    {"format_version": 1, "permissions": ["focus.observe"]}
                ),
                "addon/main.csras": 'on focus:\n  say "Focused"\n',
                "doc/en/index.html": "<html><body>Help</body></html>",
            }
            self._package(package, manifest, base_files)
            with self.assertRaisesRegex(ValueError, "without declaring speech.speak"):
                install_addon(package, Path(directory) / "installed")

            base_files["permisions.json"] = json.dumps(
                {
                    "format_version": 1,
                    "permissions": ["focus.observe", "speech.speak"],
                }
            )
            base_files["addon/install-actions.csras"] = "run command\n"
            self._package(package, manifest, base_files)
            with self.assertRaisesRegex(ValueError, "only announce"):
                install_addon(package, Path(directory) / "installed")

            base_files["addon/install-actions.csras"] = 'say "Ready"\n'
            base_files["doc/en/index.html"] = (
                '<html><body><script>fetch("https://example.invalid")</script></body></html>'
            )
            self._package(package, manifest, base_files)
            with self.assertRaisesRegex(ValueError, "cannot contain <script>"):
                install_addon(package, Path(directory) / "installed")
            base_files["doc/en/index.html"] = (
                '<html><body><a href="https://example.invalid">outside</a></body></html>'
            )
            self._package(package, manifest, base_files)
            with self.assertRaisesRegex(ValueError, "URLs must stay within"):
                install_addon(package, Path(directory) / "installed")

    def test_rejects_arbitrary_code_and_invalid_compiled_programs(self):
        with self.assertRaisesRegex(PluginLanguageError, "expected 'on focus"):
            parse_source("import os\n")
        compiled = compile_source("on focus:\n  beep\n")
        with self.assertRaises(PluginLanguageError):
            decode_program(compiled[:-1] + bytes([compiled[-1] ^ 0xFF]))
        with self.assertRaises(PluginLanguageError):
            decode_program(b"not bytecode")

    def test_test_command_executes_the_compiled_bytecode_with_fixture_context(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "example.csras"
            source.write_text(
                'on focus when role == "link":\n'
                '  say "Link focused"\n',
                encoding="utf-8",
            )
            output = StringIO()
            with redirect_stdout(output):
                result = plugin_language_main(
                    ["test", str(source), "--role", "link"]
                )
            self.assertEqual(result, 0)
            self.assertEqual(
                json.loads(output.getvalue()),
                [{"operation": "say", "text": "Link focused"}],
            )


if __name__ == "__main__":
    unittest.main()
