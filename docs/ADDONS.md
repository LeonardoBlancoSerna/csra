# CSRA Add-ons

CSRA distributes add-ons as ZIP files with the `.csraplugin` extension. The
installer validates paths, file types, and sizes, then extracts each package to
`%APPDATA%\\CSRA\\addons\\<id>`. CSRA must be restarted to activate rule
add-ons. Install packages only from sources you trust.

See the [CSRA development roadmap](ROADMAP.md) for the planned scripting and
driver APIs. The capabilities described below reflect the current
implementation; the roadmap describes future work.

## Resources: format 1

Resource add-ons use `format_version: 1` and contain no code. The root of the
package contains `manifest.json` and the resource declared by that manifest:

```json
{
  "format_version": 1,
  "id": "org.example.theme",
  "name": "Example theme",
  "version": "1.0.0",
  "type": "sound_theme",
  "entry": "sounds"
}
```

### Gettext translations

Use `type: "translation"`, set `locale` to a language code (`es`, `en`,
`es_ES`, and so on), and include a compiled GNU gettext catalog at
`locale/<language>/LC_MESSAGES/csra.mo`. The `entry` value must match that
path. The package may contain only the manifest and that `.mo` catalog.

### Sound themes

Use `type: "sound_theme"` and `entry: "sounds"`. Include PCM WAV files in
`sounds/`. Supported names include `button.wav`, `link.wav`,
`editabletext.wav`, `listitem.wav`, and `treeviewitem.wav`. Missing files use
the screen reader's fallback sound. Each theme must include at least one WAV
file.

## CSRA rules: format 2

The first version of the CSRA language is a restricted rule language, not an
interface for running Python, Rust, or Lua programs. Scripts can react only to
focus and request fixed speech, a role sound, or a beep. Its syntax accepts
equivalent forms inspired by Python, Lua, and Rust; it does not run those
languages or provide their APIs. There are no variables, loops, imports,
file/network access, native calls, or dynamic text from the focused control.
Events from protected controls are not delivered to add-ons.

### Indented blocks (Python-like style)

```text
on focus when role == "button" and editable == false:
    say "Focused button"
    sound button

on focus when role == "link":
    sound link
```

### `do` / `end` blocks (Lua-like style)

```text
on focus when role == 'button' and editable == false do
    speak('Focused button')
    play_sound('button')
end
```

### Braces and `&&` (Rust-like style)

```text
on_focus(when role == "button" && is_editable == false) {
    speak("Focused button");
    sound("button");
}
```

Language rules:

- Blocks may use `on focus ...:` headers with indented actions,
  `on focus ... do` / `end`, or `on_focus(...) {` / `}`. Explicit blocks
  require a closing marker. Actions in indented blocks must use consistent
  space indentation.
- Conditions support `==` or `!=` comparisons of `role` with a string, or of
  `editable` / `protected` with a boolean. Conditions can be combined with
  `and` or `&&`. The aliases `is_editable` and `is_protected` are also
  accepted.
- Supported equivalent actions are `say "text"`, `speak("text")`,
  `sound button`, `sound("button")`, `play_sound("button")`, `beep`, and
  `beep()`. `say` / `speak` announce only a literal string of 1–256
  characters; they do not interpolate variables. Multiple actions on one
  line can be separated with `;`.
- Line comments begin with `#` or `--`.
- A program may contain up to 32 rules and at most 8 total actions per event.
  Source files are limited to 16 KiB. CSRA activates at most 32 rule add-ons.

Test source without installing it by using a simulated event:

```powershell
python -m csra.pluginlang test example.csras --role button --editable false --protected false
```

Compile and package the program as an installable add-on:

```powershell
csra-plugin compile example.csras `
  --id org.example.focus `
  --name "Focus announcements" `
  --version 1.0.0 `
  --output example.csraplugin
```

Rule add-ons use `format_version: 2` and contain only `manifest.json` and
`program.csrb`. The compiler translates the text into validated, compressed,
obfuscated bytecode. Obfuscation is not encryption, does not protect secrets,
and does not prevent reverse engineering. The runtime still validates the
structure, limits its size, and accepts only documented operations. The same
interpreter is used in tests and in CSRA.

## Compatibility and current scope

The `source-nvda` directory used for the original analysis contains NVDA's
screen reader source, not third-party `.nvda-addon` packages. NVDA's
architecture includes Python global plugins, application modules, speech
synthesizers, braille display drivers, translations, dictionaries, braille
tables, and sounds. CSRA borrows ideas such as manifests, events,
compatibility, and resources, but its current language does not implement
those APIs and does not provide feature parity with NVDA add-ons.

The current language is limited to CSRA's existing features: focus events,
roles exposed by its UI Automation integration, speech, and sound themes.
Scripts receive no COM pointers or control text. Format 2 has no permissions
manifest; format-3 extensions declare permissions that are checked against
the supported operations listed below.

## Structured extensions: format 3

Format 3 adds a structured extension package without changing formats 1 and 2.
The manifest must set `type` to `extension`, and `entry` must point to the
main source script inside `addon/`:

```json
{
  "format_version": 3,
  "id": "org.example.extension",
  "name": "Example extension",
  "version": "1.0.0",
  "type": "extension",
  "entry": "addon/main.csras"
}
```

```text
manifest.json
permisions.json
addon/
  main.csras
  install-actions.csras   (optional)
doc/
  en/index.html
  es/index.html
```

The filename `permisions.json` is currently misspelled in the format. Keep
that spelling for compatibility with the existing format-3 implementation.
It uses this structure:

```json
{
  "format_version": 1,
  "permissions": ["focus.observe", "accessibility.value.observe", "speech.speak", "sound.play", "sound.beep", "settings.read", "settings.write", "keyboard.bind"]
}
```

Only the currently supported permissions are accepted. Installation rejects
scripts whose event handlers or reader API calls are not covered by the
manifest: `on focus(event)` requires `focus.observe`, `on value_change(event)`
requires `accessibility.value.observe`, `reader.speak()` requires
`speech.speak`, `reader.play_sound()` requires `sound.play`, and
`reader.beep()` requires `sound.beep`. `reader.get_setting()` requires
`settings.read` and `reader.set_setting()` requires `settings.write`.
`reader.bind_gesture()` and `on command(event)` require `keyboard.bind`. The
user still decides whether to install an add-on; declaring a permission does
not enable a capability that CSRA does not yet implement.
Top-level script statements run once when the extension loads, and
`on shutdown(event)` runs during reader teardown without requiring a separate
permission.

`.csras` scripts are distributed as readable source text and are validated
and compiled in memory when loaded. The focus-rule form is the compact form
of CSRA Script; the same language also provides functions, variables,
expressions, control flow, event handlers, and calls to public reader APIs.
Package format numbers describe the add-on container, not separate CSRA Script
languages. Format 3 does not run Python, Rust, Lua, system commands, or native
code.

See [CSRA Script](CSRA_SCRIPT.md) for the syntax and current API surface.

The package must include at least one UTF-8 HTML document at
`doc/<language>/index.html`. CSRA tries the system language, then its base
language (for example, `es` for `es_MX`), and finally English. It opens the
document in a dialog using `wx.html2.WebView` (the system web engine). To keep
the content local, the validator rejects scripts, external resources, embedded
styles, and external links; internal fragment links are allowed. CSRA reports
when documentation is unavailable in all supported languages.

The optional `addon/install-actions.csras` file supports only lines of the
form `announce "message"` (or `say "message"`), with up to four messages of
256 characters each. They are shown to the user after installation. They
cannot run commands, access the file system, or perform other installation
operations. This limit remains until the language has a broader lifecycle API
and capability model.
