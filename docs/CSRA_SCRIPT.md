# CSRA Script

CSRA Script is a language owned by CSRA. It is not Python. Its grammar grows
from the existing focus-rule form to include functions, variables,
expressions, event handlers, conditionals, loops, and calls to public CSRA
APIs. New capabilities evolve with the reader; authors do not select among
source-language versions.

## Focus rules

The existing forms continue to work:

```text
on focus when role == button:
  say "Button focused"
```

```text
on focus do
  say "Focused"
end
```

## General scripts

The language also supports functions, variables, expressions, and general
event handlers. Extended blocks use braces and semicolons or line breaks to
end statements. Functions and event handlers are declared at file scope:

```text
let prefix = "Focused ";

function describe(role) {
  return prefix .. role;
}

on focus(event) {
  if (event.role == "button") {
    reader.speak(describe(event.role));
  } else {
    reader.play_sound(event.role);
  }
}
```

`var` is an alias for `let`. Focus event data exposes `role`, `editable`,
`protected`, and `description`; value-change events expose `role`, `value`, and
`protected`. Both events also expose `event.object`, a portable accessible
object snapshot with `role`, `description`, `editable`, `protected`, and
`value`. The snapshot contains only properties currently supplied by the
provider; it never exposes UIA/MSAA objects. Protected snapshots contain no
description or value. Function parameters are local. Variables
declared at file scope persist for the lifetime of the loaded script; handler
variables persist between events. The host currently dispatches `focus` and
`value_change` for UIA combo-box and slider value changes. Other event names
can be declared for future host APIs but are not dispatched yet. A handler may
omit its parameter, in which case its event is available as `event`.

Top-level statements run once when CSRA loads the extension. CSRA dispatches
`on shutdown(event)` before closing the reader; the event currently provides
`reason`, set to `reader_exit`. An initialization error disables that
extension for the session and removes any gestures it registered.

Supported statements are declarations, assignment, function and event
declarations, `if` / `else`, `while`, `return`, and expression statements.
Expressions include strings, numbers, booleans (`true` and `false`), `null`,
property access, function calls, unary `!` and `-`, arithmetic, comparisons,
`&&` / `and`, `||` / `or`, and string concatenation with `..`.

The initial reader API exposes `reader.speak(text)`,
`reader.stop_speech()`, `reader.play_sound(role)`, and `reader.beep()` when the
extension declares the corresponding permissions. Reader API 1.2 also exposes
`reader.get_setting(id)` and `reader.set_setting(id, value)` with the
`settings.read` and `settings.write` permissions. Setting IDs are dotted paths
into existing persisted CSRA configuration entries, for example
`general.navigation_sounds`; supported live settings take effect immediately.
The API will grow through versioned contracts for commands and broader reader
behavior; scripts should call those contracts instead of relying on internal
Python or Rust objects.

```text
on focus(event) {
  if (reader.get_setting("general.navigation_sounds")) {
    reader.speak("Navigation sounds are enabled");
  }
}
```

Scripts can register global key chords during initialization and handle them
through `on command(event)`. The extension must declare the `keyboard.bind`
permission. Each command event provides the requested command ID and the
normalized gesture; bindings are removed when initialization fails or CSRA
shuts down.

```text
reader.bind_gesture("CapsLock+T", "announce_time");

on command(event) {
  if (event.command == "announce_time") {
    reader.speak("Command received");
  }
}
```

The parser and runtime currently apply a one-million execution-step limit per
event to stop an accidental infinite loop from freezing CSRA. This is a
runtime guard, not a permission boundary. Format-3 extensions remain trusted
packages and must be installed only from sources the user trusts.

## Language evolution

CSRA Script is one language that evolves with the reader. Focus rules are its
compact form; functions, variables, control flow, and API calls extend the
same language and run through the same runtime. Authors do not select a
source-language version. Compiled bytecode headers are internal storage
formats and do not define separate languages; the reader can load existing
compiled add-ons while new source is compiled to the current runtime format.
