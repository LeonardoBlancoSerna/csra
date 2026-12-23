# CSRA Development Roadmap

This roadmap describes the intended direction for CSRA's scripting and driver
platform. It is a planning document, not a release schedule or a promise of
specific delivery dates. The existing package formats remain supported while
the platform grows.

## Direction

CSRA will provide a first-class scripting language and stable extension APIs
designed for CSRA. The goal is a powerful, extensible model inspired by
screen-reader scripting systems such as JAWS Script, rather than Python add-ons
or a small set of focus rules. Trusted scripts should be able to customize
reader behavior broadly, including commands, event handling, application
support, and speech.

Drivers will use documented interfaces so synthesizers and braille devices can
be added independently of CSRA's internal implementation. Native drivers may
load vendor DLLs. A separate 32-bit worker will allow a 64-bit CSRA process to
use 32-bit engines through a defined inter-process protocol.

## Current foundation

- Add-on packages use the `.csraplugin` format and are validated before
  installation.
- Resource add-ons support gettext translations and WAV sound themes.
- CSRA Script accepts the existing focus-rule form as a compact way to write
  scripts, alongside functions, variables, expressions, event handlers,
  conditions, loops, and speech/sound API calls. The host dispatches focus
  and UIA combo-box/slider value-change events. All source forms and supported
  compiled entries are lowered to the same AST and runtime.
- Add-on package format numbers describe containers; they do not select a
  CSRA Script language version. The language evolves with the reader.
- Format-3 extensions add readable `.csras` source, declared permissions,
  localized HTML documentation, and limited post-install announcements.
- The speech layer has an internal `BaseTTS` interface and integrations for
  TGSpeechBox and SAPI 5, plus the optional SAPI 4 worker.
- Public speech API v1 is available from `csra.api.v1`. The active built-in
  engine is exposed through `TTSManager.speech_driver` using a compatibility
  adapter with declared operation capabilities and host-side API, architecture,
  and method validation. The speech contract includes optional typed setting
  metadata, and its built-in adapter exposes the active engine's supported
  settings. Reader operations and event payloads also expose independent API
  version constants. Python driver packages can be discovered, validated, and
  loaded in process; the settings dialog lists them. Reader API 1.2 exposes
  settings access through dotted IDs in persisted configuration and key chord
  registration; events include portable accessible-object snapshots. Runtime
  initialization and shutdown handlers are connected. The 32-bit worker and
  package management UI remain unimplemented.

These are current capabilities, not the final scripting or driver API. In
particular, format-3 permissions do not grant access to capabilities that the
runtime does not implement.

## Planned stages

## Immediate priorities

The following items are the next implementation sequence based on the current
code. They make the public APIs usable by extension authors before expanding
the language and native driver surface:

1. Complete the script API contract: stable accessible snapshots, reader
   settings, command registration, and key bindings are now exposed in Reader
   API 1.2. Continue validating compatibility as the contract grows.
2. Improve the connected startup/shutdown lifecycle with extension unload
   behavior, source-mapped diagnostics, and a script development workflow.
3. Expand host-dispatched events and app-specific script selection only after
   each event payload and lifecycle rule has a versioned public definition.
4. Complete external speech driver lifecycle management: enable, disable,
   update, remove, and report load failures in the settings UI; then add
   archive packages and driver examples.
5. Define the braille contract and implement a working driver before starting
   the x86 worker, whose IPC must cover audio, cancellation, failures, and
   restart in addition to ordinary requests and responses.

These priorities do not narrow script permissions. They establish documented
interfaces first; scripts that receive broad reader access remain trusted
code, as described above.

### 1. Define stable public APIs

- Publish versioned contracts for scripts, events, reader objects, speech,
  settings, and drivers.
- Separate public extension interfaces from CSRA's internal Python and Rust
  implementation details.
- Define compatibility rules, deprecation periods, and migration notes before
  exposing APIs to third-party authors.
- Keep the current package formats readable and supported as the new runtime
  is introduced.

### 2. Grow CSRA Script into a general-purpose language

- Add modules, richer data structures, additional event types, and
  application-specific handlers to the initial language runtime.
- Support user-defined commands and key or gesture bindings.
- Add global scripts and application-specific scripts with explicit load and
  unload behavior.
- Provide direct access to documented CSRA APIs for events, accessible
  objects, speech, settings, and reader behavior.
- Add diagnostics, source mapping, and development tools for editing,
  compiling, and debugging scripts.

Scripts that are granted broad access will be treated as trusted code. The
installer and documentation should make that trust model clear. The design
will prioritize a stable public API and compatibility across CSRA versions,
rather than restricting scripts to a few fixed actions.

### 3. Establish the synthesizer and braille driver contracts

- Extend the public speech API beyond its initial v1 contract with
  initialization and speech completion notifications; v1 already reports
  operation capabilities.
- Add an equivalent driver contract for braille displays.
- Allow drivers to declare capabilities and settings so CSRA can expose them
  in its user interface.
- Extend the available folder-based Python loader with archive packaging,
  install/update/remove controls, and drivers implemented in CSRA Script or
  native adapters.
- Add examples and document configuration, localization, and compatibility
  expectations for third-party drivers.

### 4. Add a 32-bit native driver worker

- Build a dedicated 32-bit Rust worker and communicate with it from 64-bit
  CSRA over a versioned IPC protocol.
- Define the protocol for requests, responses, audio and speech notifications,
  errors, cancellation, timeouts, and worker restart.
- Support drivers that declare straightforward native DLL exports, with
  argument and return types, calling conventions, and memory ownership made
  explicit.
- Provide native adapters for APIs that cannot be represented by a simple
  function declaration, including COM-based engines such as SAPI.
- Migrate the SAPI 5 32-bit path and `sapi4_worker.py` onto the shared worker
  protocol where practical.
- Keep architecture-specific binaries and DLL dependencies explicit in the
  driver package. A 64-bit process cannot load a 32-bit DLL in-process.

The bridge will standardize how CSRA starts and communicates with drivers; it
cannot automatically understand every vendor DLL. Each driver must describe
the DLL's ABI or provide an adapter for its API.

### 5. Complete extension management and compatibility tooling

- Add user-facing controls to inspect, enable, disable, update, and remove
  extensions and drivers.
- Add API and driver version checks, clear incompatibility reports, and
  migration guidance.
- Provide templates, reference documentation, example extensions, and a
  packaging toolchain.
- Add test harnesses for script APIs, event behavior, driver contracts, and
  32-bit worker communication.

## Compatibility principles

- Version public APIs independently from CSRA's internal release number.
- Preserve existing public behavior within a major API version where
  practical.
- Deprecate old interfaces before removing them and provide migration
  instructions.
- Keep driver IPC protocol versions explicit so a worker or driver can report
  what it supports.
- Treat changes to internal implementation as independent from changes to the
  public scripting and driver contracts.

## Open design decisions

- Which language implementation best supports a stable CSRA Script runtime,
  fast startup, useful diagnostics, and binary distribution?
- Which driver functions can be declared in package metadata, and which need
  a native adapter?
- Should each native driver receive its own worker process, or should workers
  be shared by compatible drivers?
- What audio transport gives low latency while remaining robust across process
  boundaries?
- How should extensions declare supported CSRA API versions and migration
  requirements?
