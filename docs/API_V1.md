# CSRA Public API, Version 1

This document describes the first version of CSRA's public host API. The
definitions live in `csra.api.v1`. Internal engine classes and modules are
implementation details unless a symbol is exported from that package.

## Event data

`csra.api.v1.EVENT_API_VERSION` versions the event data contract independently
from reader operations and speech drivers. It is currently `"1.0"`.
`FocusEvent` is the focus-transition snapshot shared by the host and CSRA
Script runtime. It contains `role`, `editable`, `protected`, and `description`.
Its `to_mapping()` method preserves those top-level fields and adds an `object`
mapping for the `AccessibleObjectSnapshot` contract. That snapshot contains
`role`, `description`, `editable`, `protected`, and `value`; values not supplied
by the current provider are empty or false. Protected controls never expose
their description or value. Provider-owned UIA/MSAA objects are not included.

`csra.api.v1.ValueChangeEvent` is dispatched as `on value_change(event)` for
focused UIA combo-box and slider value changes. It contains `role`, `value`,
and `protected`, and its nested `object` mapping carries the accessible value
snapshot. The provider filters password controls before dispatch. Both event
types are immutable snapshots and contain no provider-owned COM objects. The
existing top-level fields remain available to existing script source.

## Reader operations

`csra.api.v1.ReaderAPI` is the script-facing contract for reader operations.
Its current version is `READER_API_VERSION == "1.2"`. `ReaderAPIAdapter`
connects those methods to the running host while checking the extension's
declared permissions on every call:

- `speak(text)` and `stop_speech()` require `speech.speak`.
- `play_sound(role)` requires `sound.play`.
- `beep()` requires `sound.beep`.
- `get_setting(setting_id)` requires `settings.read`.
- `set_setting(setting_id, value)` requires `settings.write`.
- `bind_gesture(gesture, command_id)` requires `keyboard.bind`.

Setting IDs use dotted paths into the reader's persisted configuration, such
as `general.navigation_sounds` or `tgspeechbox.rate`. Reads return detached,
JSON-compatible values. Writes update an existing setting, persist it, and
apply supported live reader or active synthesizer settings immediately.
Unknown paths are rejected; adding a setting path is an additive Reader API
change. Values must be JSON-compatible. This API operates on CSRA
configuration, not arbitrary Python attributes.

`bind_gesture` registers one global key chord for the calling extension. The
extension must declare `on command(event)`; a matching gesture dispatches an
event containing `command` and the normalized `gesture`. Chords use `+` between
modifier names and one key, for example `CapsLock+T` or `Control+Alt+F1`.
Supported modifiers are CapsLock, Insert, Control, Alt, Shift, and Windows;
supported keys include letters, digits, F1–F24, and common navigation keys.
Each gesture can have one owner. CSRA removes that extension's bindings if
startup fails or the reader shuts down.

CSRA runs top-level script statements once during extension initialization and
dispatches `on shutdown(event)` before reader teardown. The shutdown snapshot
currently contains `reason == "reader_exit"`. If initialization fails, CSRA
disables that extension for the current session and removes its gestures.

The general CSRA Script runtime exposes this object as `reader`. These
operations are intentionally routed through the public contract so future
reader internals can change without changing script source.

## Accessing the active speech driver

`TTSManager.speech_driver` returns the active speech engine through the
versioned API:

```python
driver = tts_manager.speech_driver
if driver is not None:
    print(driver.info.name, driver.info.api_version)
    for voice in driver.list_voices():
        print(voice.id, voice.name, voice.language)
```

The returned adapter belongs to the current engine instance. Request it again
after switching synthesizers. CSRA currently exposes the built-in TGSpeechBox,
SAPI 5, and SAPI 4 engines through this adapter. Third-party driver discovery
and loading use the folder package format described below. The settings dialog
lists discovered drivers and lets the user select one.

## Contract

Import the public definitions from:

```python
from csra.api.v1 import (
    API_VERSION,
    SpeechDriver,
    SpeechDriverInfo,
    SpeechDriverSettings,
    SettingInfo,
    VoiceInfo,
    validate_speech_driver,
)
```

`API_VERSION` is `"1.0"`. The `SpeechDriver` protocol defines these operations:

| Member | Contract |
| --- | --- |
| `info` | `SpeechDriverInfo` with stable driver ID, display name, API version, architecture, and declared capabilities. |
| `speak(text, interrupt=True)` | Queue text for speech. When supported, `interrupt=True` replaces current and queued speech. |
| `stop()` | Stop current speech and clear pending speech when supported. |
| `list_voices()` | Return a sequence of normalized `VoiceInfo` values. |
| `select_voice(voice_id)` | Select a voice by its opaque string ID. IDs remain stable for the lifetime of the driver instance. |
| `get_settings()` | Return the driver's current setting values. |
| `set_setting(setting_id, value)` | Set a supported setting. Unsupported settings raise `NotImplementedError`; invalid values may raise `ValueError`. |
| `close()` | Release driver resources. |

Drivers may also implement `SpeechDriverSettings.setting_info` to return a
sequence of `SettingInfo` records. Each record declares an ID, display name,
value type, optional numeric bounds, optional choice values, and a
description. This metadata is optional so existing API v1 drivers remain
compatible. Drivers must still validate values in `set_setting`; UI metadata
does not replace driver-side validation. The built-in compatibility adapter
describes the active engine's settings and only accepts setting IDs it exposes.

`VoiceInfo` contains `id`, `name`, optional `language`, and optional
driver-specific `metadata`. The metadata mapping is copied and read-only.
Voice IDs are opaque; clients must not assume they are numeric or parse them.

`SpeechDriverInfo.capabilities` is an immutable set of supported operations.
The initial capability names are `speech.speak`, `speech.stop`,
`voices.list`, `voices.select`, `settings.read`, and `settings.write`.
Callers should check this set before presenting optional controls or invoking
an operation. The built-in compatibility adapter derives the set from the
active engine's available methods.

`SpeechDriverInfo.architecture` is descriptive metadata. Version 1 uses
`"native"` for a driver that runs in the host architecture and `"x86"` for a
32-bit worker-backed driver. This field does not load or bridge a driver by
itself.

`validate_speech_driver(driver)` is the host's compatibility check. It requires
`SpeechDriverInfo`, a supported architecture, the current API major version,
and a minor version no newer than the host's. It also verifies that every
protocol method is callable. The host runs this check when exposing a built-in
engine through `TTSManager.speech_driver`; a future third-party loader should
use the same check before activating a driver. An incompatible driver is
rejected with a descriptive `TypeError` or `ValueError`.

## Implementing a driver

A driver implementation must provide all members in the `SpeechDriver`
protocol. It should use a stable reverse-domain ID, expose only settings it
supports, preserve voice IDs while initialized, and release native resources
from `close()`. It must not retain host-owned buffers after an API call unless
the API explicitly transfers ownership.

Version 1 describes the Python host contract. A future native driver ABI and
the 32-bit worker IPC protocol will be versioned separately; they are not
defined by this Python protocol.

## Installing a Python speech driver

CSRA discovers driver directories inside `%APPDATA%/CSRA/drivers`. Each
directory is named with the driver ID and contains `driver.json`, `driver.py`,
and optional helper modules or native dependencies. A folder can be installed
with `csra.speech_drivers.install_driver_directory(source)`. The package
manifest has this shape:

```json
{
  "format_version": 1,
  "id": "org.example.my-voice",
  "name": "Example Voice",
  "api_version": "1.0",
  "architecture": "native",
  "capabilities": [
    "speech.speak",
    "speech.stop",
    "voices.list",
    "voices.select",
    "settings.read",
    "settings.write"
  ],
  "entry": "driver.py"
}
```

`driver.py` exports `create_driver()`, which returns an object implementing
`SpeechDriver`. Relative imports can load helper modules from the same folder.
The manifest and the returned driver's ID, name, API version, architecture,
and capabilities must agree. Python drivers run in process with the reader and
have the current user's privileges; install only code you trust. A 32-bit
driver marked `"x86"` is recognized as an architecture but cannot be activated
until the separate worker is implemented. A native driver and every DLL it
loads must match CSRA's process architecture.

The host exposes installed driver metadata without importing driver code via
`TTSManager.available_speech_drivers()`. To activate one from host code, call
`TTSManager.switch_synthesizer(driver_id)`. CSRA validates the returned object
before activation and calls `close()` when the TTS manager shuts down.

## Compatibility policy

CSRA will keep public API versions separate from its application version.
Compatible additions may be made within a major API version. A breaking
change requires a new major version and migration guidance. Drivers should
check `SpeechDriverInfo.api_version` and report unsupported versions clearly.

The current built-in adapter preserves CSRA's existing engine methods. It is a
compatibility layer for the host API, not a guarantee that internal classes
such as `csra.tts.SAPI5Engine` are themselves public extension points.
