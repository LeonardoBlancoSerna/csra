# CSRA

CSRA is an experimental screen reader prototype for Windows. It combines a
Rust/PyO3 extension, UI Automation, MSAA event monitoring, and a wxPython
interface. TGSpeechBox is the default speech engine; Windows SAPI 5 and an
optional 32-bit SAPI 4 proxy are also available. When configured, Java Access
Bridge adds focus announcements for Java controls. CSRA does not yet offer full
parity with mature Windows screen readers.

## Building from source

Clone the repository with its pinned TGSpeechBox source dependency:

```powershell
git clone --recurse-submodules https://github.com/LeonardoBlancoSerna/csra.git
```

If the repository was cloned without submodules, initialize them before
building:

```powershell
git submodule update --init --recursive
```

CSRA includes [TGSpeechBox](https://github.com/tgeczy/TGSpeechBox) as a Git
submodule at `TGSpeechBox/`, pinned to the revision recorded by this repository
(currently `097739c5309e449d7efe04b6369690f58e71b93c`). This is the cloned
upstream source tree, not a separately installed package. CSRA's Python
integration and runtime files are under `python/csra/tgspeechbox/`; the wheel
includes those files. The source archive built by the project also includes
the upstream source tree and its license notices. Initialize the submodule
before building so the required source and license files are present.

The native extension is built for the active Python interpreter; any existing
`csra_core.cp313-win_amd64.pyd` file in a development copy is not a dependency
and is not distributed. To build and install:

1. Install 64-bit Python 3.8 or later, Rust, and the Visual Studio C++ build
   tools for Windows.
2. From a developer terminal at the project root, run:

   ```powershell
   py -m pip install .
   ```

   Maturin builds the PyO3 module for that interpreter and installs `pywin32`
   and `wxPython`.
3. From the project root, run `csra` or `py -m csra.main`. In a source copy you
   can also run `python main.py` from `python\csra`.
   CSRA stays in the system tray; use **Caps Lock/Insert + C** to open the
   keyboard-navigable CSRA menu (arrows, Enter, or Escape), and
   **Caps Lock/Insert + Arrows** to inspect parent, first child, and sibling
   elements.

This project has been verified on Windows x64 with CPython 3.13. The package
metadata allows building from source with Python 3.8+, but not all combinations
have been tested. Prebuilt binaries for other versions are not included.

## Building the Windows installer

The standalone Windows build freezes CSRA and its dependencies with py2exe,
then packages the resulting folder with Inno Setup. The supported build target
is Windows x64 with CPython 3.13, wxPython, pywin32, Rust, and the Visual Studio
C++ build tools installed. Install Inno Setup and the build tools into the
project environment:

```powershell
venv\Scripts\python.exe -m pip install .
venv\Scripts\python.exe -m pip install -r packaging\requirements-build.txt
```

To build just the standalone folder, run:

```powershell
venv\Scripts\python.exe -m SCons freeze
```

To build both the standalone folder and `dist\CSRA-Setup-0.1.0-GPL-3.0-x64.exe`, run:

```powershell
venv\Scripts\python.exe -m SCons
```

The installer is per-user and leaves `%APPDATA%\CSRA` intact on uninstall.
SAPI 4 remains optional and needs a separately installed 32-bit Python runtime
with `comtypes`.

The Windows installer is a combined GPL-3.0 distribution because it includes
the eSpeak NG phonemizer with TGSpeechBox. The original CSRA source files are
licensed under MIT; third-party components keep their own licenses. The
installer shows the GPL-3.0 terms and installs a corresponding source archive
under `licenses\source`. The Python wheel/package metadata also declares
GPL-3.0 for the combined distribution. Building the installer requires the
matching eSpeak NG Git source checkout used for its bundled DLL. The bundled
DLL reports version 1.52.0. To provide the upstream source revision used by the
release build, run:

```powershell
git clone --depth 1 --branch 1.52.0 https://github.com/espeak-ng/espeak-ng.git build\espeak-ng-source-1.52.0
```

The build pins the source archive to commit
`4870adfa25b1a32b4361592f1be8a40337c58d6c` and records bundled DLL checksums.
The source publisher must confirm that this upstream revision corresponds to
the packaged DLL; do not distribute the installer if that cannot be confirmed.

The standalone frozen folder also includes the source archive and cannot be
built with the `freeze` target until the same source check succeeds. Do not
publish a wheel from this tree without distributing its corresponding source
archive as well.

The original install-completion chime plays synchronously after file
installation and before the installer can launch CSRA. CSRA also plays short
original start and exit cues; the start sound completes before the spoken
“CSRA ready” announcement, and the exit cue runs on the background shutdown
thread so it does not block the wx UI. Regenerate all three sounds with
`python creator-sounds.py --all`; the installer chime is written to
`packaging\assets`, and the lifecycle cues to `python\csra\assets\sounds`.

## Web navigation and sounds

**Caps Lock/Insert + Space** toggles web/browse mode. While active and focus is
not in an edit field, H/L/I/E/W/G/U/S/C/P find headings, lists, list items,
edit fields, spelling/grammar/invalid items, images, links, separators,
combo boxes, and paragraphs/text respectively. Digits 1-6 find headings of that
level (or list position when the corresponding option is enabled). **Shift +
shortcut** searches backward. Escape exits web mode.

**Caps Lock/Insert + R** starts screen review from the focused control. Left and
Right move through visible UI Automation controls in top-to-bottom,
left-to-right screen order; Up moves to the parent container and Down to its
first visible child. The review is a bounded snapshot of the UIA Control View
tree; press the shortcut again to stop it and start a fresh snapshot. It does
not expose a pixel-level review cursor, OCR, IAccessible2-only content, or
NVDA's full object model. Focus, value-change,
and selection events are monitored through both UIA and a separate MSAA
WinEvent listener. UIA and MSAA events are processed independently so a window
that mixes provider-specific controls can expose them all. Identical focus
announcements arriving within 80 ms are coalesced. Screen review and object
navigation remain UIA-only and are explicitly reported as unsupported while a
Java Access Bridge window is focused. The Java Access Bridge
reader can announce focused Java controls when the user's
`.accessibility.properties` enables `com.sun.java.accessibility.AccessBridge`
and the 64-bit `WindowsAccessBridge-64.dll` is discoverable in `%JAVA_HOME%\bin`,
beside `java.exe`, or through `CSRA_JAB_DLL`. Configure the property in
Settings > General, then restart Java applications. JAB window tracking is
used to route UIA-only features; it does not suppress UIA or MSAA focus events
for other controls hosted in the same window. If the JAB DLL cannot be loaded,
CSRA reports the failure and continues with the other providers.
JAB currently supports focus announcements only: it does not provide Java
screen review, object navigation, value-change monitoring, or full NVDA
compatibility. IAccessible2 is not implemented. The native WinEvent
integration test creates standard Windows controls and exercises focus,
value-change, selection, password protection, and hook shutdown. It is ignored
by default because it requires a Windows desktop; run it explicitly from the
project root with:

```powershell
cargo test --lib win_event_monitor_dispatches_native_events_and_unhooks_on_stop -- --ignored --nocapture
```

In **Settings > Sounds** you can enable navigation, typing, and progress sounds
and choose separate navigation and keyboard themes. The navigation default is
the `default` pack from the NVDA navSounds add-on (by Ahmed Samy /
AhmedTheBest). Keyboard feedback uses `1blueSwitch`, with separate WAVs for
letters and numbers. Both packs are copied into CSRA's runtime assets, and the
navigation pack's `math.wav` is omitted.

License note (see `python\csra\assets\sounds\SOUND-ASSET-NOTICES.txt` for
details): the navSounds "Default" set (and "KF", per the same author grant)
authored by Ahmed Samy are licensed under CC BY 4.0 with attribution
"Sonidos de navegación de Ahmed Samy". The CSRA start/exit/installer chimes
are original CSRA assets and are also marked CC BY 4.0. The `1blueSwitch`
keyboard set is marked for transition to CC BY 4.0 as well, but the explicit
CC BY 4.0 grant shared by the author names "Default" and "KF" only;
1blueSwitch needs explicit author confirmation (or replacement with a clearly
CC BY 4.0/original keyboard theme) before it can be treated as safely
relicensed.

Custom WAV themes can be placed in `%APPDATA%\CSRA\sounds\<id>\` with a
`manifest.json` containing `{"name": "Display name"}` and optional role WAV
files like `button.wav`, `link.wav`, `editabletext.wav`, `listitem.wav`, and
`treeviewitem.wav`.

The installer adds its per-user installation directory to the user's `PATH`,
creates Start Menu shortcuts for **CSRA**, **Configuración de CSRA**, and
**CSRA Plugin**, and removes only its own PATH entry on uninstall.
`csra-plugin` is a standalone console executable for `.csras` test and compile
commands; it does not require CSRA to be running.

In **Settings > Voice**, TGSpeechBox is the default engine and Adam is the
default voice for new configurations. Existing saved voice selections are
preserved. If a speech engine fails during startup, CSRA reports the failure
instead of silently hiding why it selected a fallback. **Apply Rust Upsampler
processing (SAPI 5 and SAPI 4)** enables PCM upsampling/filtering in Rust for
compatible 16-bit mono PCM input.

In **Settings > Voice**, selecting TGSpeechBox reveals its engine-specific
controls in the same page: language, output sample rate, pitch inflection,
punctuation pauses, rate boost, number reading, voice-quality settings, legacy
pitch, stop-closure, and spelling-diphthong options. Language-pack choices are
stored as per-user overrides under `%APPDATA%\CSRA`; bundled packs are never
edited. Controls requiring optional DLL exports are disabled when unavailable.
The separate NVDA language-pack tuning panel contains additional pack-specific
controls that CSRA does not expose.

## Add-ons

CSRA installs `.csraplugin` packages from **Settings > Add-ons**. Resource
packages provide GNU gettext catalogs (`.mo`) and WAV themes. Format 2 also
supports restricted focus-event rules written in `.csras`; these compile to
validated, obfuscated `.csrb` bytecode and cannot execute Python, Rust, Lua,
native code, or access files/network. Test and compile with `csra-plugin` (or
`python -m csra.pluginlang`). Scripts become active after restarting CSRA.
Obfuscation is not encryption or a security boundary. See
[docs/ADDONS.md](docs/ADDONS.md) for add-on formats and the current scripting
language limits. See [docs/ROADMAP.md](docs/ROADMAP.md) for the planned
scripting and driver APIs. The initial public speech driver contract is in
[docs/API_V1.md](docs/API_V1.md).

## Known limits

- TGSpeechBox is MIT-licensed, but its bundled eSpeak NG DLL is GPL-3.0 and is
  loaded into the CSRA process. The corresponding license texts are included
  with built distributions; including the license texts alone does not establish
  compliance with all GPL distribution obligations, and the bundle must not be
  presented as MIT-only. A separate eSpeak NG process or another phonemizer is
  needed before claiming an MIT-only distribution, as discussed in
  [TGSpeechBox issue #232](https://github.com/tgeczy/TGSpeechBox/issues/232).

## TGSpeechBox licensing context (issue reference)

This project asked the TGSpeechBox maintainer about shipping CSRA with
TGSpeechBox as the default synthesizer. Reference:
[tgeczy/TGSpeechBox#232 — "What would happen if we had a screen reader for Windows that used TGSpeechBox as its default built-in synthesizer?"](https://github.com/tgeczy/TGSpeechBox/issues/232)
(opened by @LeonardoBlancoSerna, 2026-12-08).

Direct citation from maintainer @tgeczy's reply (2026-12-09):

> Hi Leonardo, that's lovely to hear, thank you for asking first!
>
> You don't need my permission: TGSpeechBox is MIT, so you can ship it in CSRA, as its default voice too. Keep the LICENSE file and the copyright notices with it, as the MIT License asks (they include NV Access's, see "Why MIT" in the readme).
>
> The part to watch is eSpeak NG. The engine, the frontend and the packs are MIT, but eSpeak NG is GPL-3.0. Your own code can stay MIT, but a build that ships eSpeak NG linked into it has to follow the GPL-3.0 as a whole: the source of the whole program available, under the GPL. That's why our SAPI engine and the phone apps are GPL-3.0 builds while the engine itself stays MIT (readme, "What's GPLv3"). If you'd rather keep CSRA's builds MIT, there are two ways:
>
> - Run eSpeak NG as a separate program (espeak-ng.exe), and get the IPA from it over the command line or a pipe, rather than linking the library.
> - Use another phonemizer. The engine takes IPA from anything that makes it, and someone has already run it with Gruut.
>
> I'm not a lawyer, so for anything you're unsure about, the FSF's GPL FAQ is the place to check.
>
> About the readme: let's see once CSRA is public on GitHub.

This is the context for CSRA's current licensing split: original CSRA source
files are MIT-licensed, while the combined Windows distribution that bundles
the eSpeak NG phonemizer/DLL is distributed under GPL-3.0.
- Navigation uses the UIA Control View tree and moves one relation at a time;
  providers may expose elements differently. This is not a complete UIA implementation.
- Focused sliders announce their UI Automation range value as it changes, and
  combo boxes announce the selected item when their provider exposes the
  Selection pattern. Updates are polled on the UIA worker thread; provider
  support and responsiveness vary by application.
- The global keyboard hook may require appropriate permissions and may not work
  in secure desktops or some applications.
- Java support requires an accessible Java runtime with the Java Access Bridge
  enabled and a compatible 64-bit JAB DLL. CSRA currently announces focus only;
  Java screen review, object navigation, and value changes are not supported.
- UIA-protected fields never expose their text to speech. Privacy mode is on by
  default and only allows the configured beep.
- SAPI 4 runs via a 32-bit Python JSON proxy process (optional). `CSRA_SAPI4_PYTHON`
  can point to a 32-bit interpreter with `comtypes` installed; otherwise CSRA tries
  `py -3.15-32`.
- SAPI 5 requires components/voices registered for the same architecture as the
  running Python process.
- Preferences are stored in `%APPDATA%\CSRA\config.json`.
