"""Stable host-facing speech driver API, version 1.

Drivers written against this module can be adapted to CSRA's speech host
without depending on the internal implementation of ``csra.tts``.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable


API_VERSION = "1.0"
_CAPABILITIES = frozenset(
    {
        "speech.speak",
        "speech.stop",
        "voices.list",
        "voices.select",
        "settings.read",
        "settings.write",
    }
)


@dataclass(frozen=True)
class SpeechDriverInfo:
    """Stable identity and compatibility information for a speech driver."""

    id: str
    name: str
    api_version: str = API_VERSION
    architecture: str = "native"
    capabilities: frozenset[str] = frozenset()

    def __post_init__(self):
        for field_name, value in (("id", self.id), ("name", self.name)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Speech driver {field_name} must be a non-empty string")
        try:
            capabilities = frozenset(self.capabilities)
        except TypeError as error:
            raise ValueError("Speech driver capabilities must be an iterable of strings") from error
        if any(not isinstance(capability, str) or not capability for capability in capabilities):
            raise ValueError("Speech driver capabilities must be non-empty strings")
        unknown = capabilities - _CAPABILITIES
        if unknown:
            raise ValueError(f"Unsupported speech driver capabilities: {sorted(unknown)!r}")
        object.__setattr__(self, "capabilities", capabilities)


@dataclass(frozen=True)
class VoiceInfo:
    """A normalized voice entry exposed to CSRA and its extensions."""

    id: str
    name: str
    language: str | None = None
    metadata: Mapping[str, Any] | None = None

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("Voice ID must be a non-empty string")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("Voice name must be a non-empty string")
        if self.language is not None and not isinstance(self.language, str):
            raise ValueError("Voice language must be a string or None")
        if self.metadata is not None:
            if not isinstance(self.metadata, Mapping):
                raise ValueError("Voice metadata must be a mapping or None")
            if any(not isinstance(key, str) for key in self.metadata):
                raise ValueError("Voice metadata keys must be strings")
            object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))


@dataclass(frozen=True)
class SettingInfo:
    """User-interface metadata for one driver setting.

    ``value_type`` is one of ``boolean``, ``integer``, ``number``, ``string``,
    ``choice``, or ``any``. Bounds apply to numeric values; choices contain
    the exact values accepted by the driver.
    """

    id: str
    name: str
    value_type: str
    minimum: int | float | None = None
    maximum: int | float | None = None
    choices: tuple[Any, ...] = ()
    description: str = ""

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("Setting ID must be a non-empty string")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("Setting name must be a non-empty string")
        value_types = {"boolean", "integer", "number", "string", "choice", "any"}
        if not isinstance(self.value_type, str) or self.value_type not in value_types:
            raise ValueError(f"Unsupported setting value type {self.value_type!r}")
        for bound_name, bound in (("minimum", self.minimum), ("maximum", self.maximum)):
            if bound is not None and (
                isinstance(bound, bool) or not isinstance(bound, (int, float))
            ):
                raise ValueError(f"Setting {bound_name} must be numeric or None")
        if self.minimum is not None and self.maximum is not None:
            if self.minimum > self.maximum:
                raise ValueError("Setting minimum cannot exceed maximum")
        if isinstance(self.choices, str):
            raise ValueError("Setting choices must be a sequence of values, not a string")
        choices = tuple(self.choices)
        if any(
            not isinstance(choice, (str, int, float, bool))
            or isinstance(choice, str) and not choice
            for choice in choices
        ):
            raise ValueError("Setting choices must be non-empty scalar values")
        if len(choices) != len(set(choices)):
            raise ValueError("Setting choices must be unique")
        if choices and self.value_type != "choice":
            raise ValueError("Only choice settings may declare choices")
        if self.value_type == "choice" and not choices:
            raise ValueError("Choice settings must declare at least one choice")
        if self.value_type not in {"integer", "number"} and (
            self.minimum is not None or self.maximum is not None
        ):
            raise ValueError("Only numeric settings may declare bounds")
        if not isinstance(self.description, str):
            raise ValueError("Setting description must be a string")
        object.__setattr__(self, "choices", choices)

    def validate_value(self, value: Any) -> None:
        """Raise ``ValueError`` when a value does not match this setting."""
        valid = {
            "boolean": lambda item: isinstance(item, bool),
            "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
            "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
            "string": lambda item: isinstance(item, str),
            "choice": lambda item: item in self.choices,
            "any": lambda item: True,
        }[self.value_type](value)
        if not valid:
            raise ValueError(f"Invalid value for driver setting {self.id!r}")
        if self.minimum is not None and value < self.minimum:
            raise ValueError(f"Value for driver setting {self.id!r} is below its minimum")
        if self.maximum is not None and value > self.maximum:
            raise ValueError(f"Value for driver setting {self.id!r} exceeds its maximum")


@runtime_checkable
class SpeechDriver(Protocol):
    """Host contract implemented by speech drivers.

    ``speak`` queues speech. ``interrupt=True`` replaces pending/current
    speech when the engine supports interruption. Voice IDs are opaque strings
    and must remain stable for the lifetime of a driver instance.
    """

    @property
    def info(self) -> SpeechDriverInfo: ...

    def speak(self, text: str, interrupt: bool = True) -> None: ...

    def stop(self) -> None: ...

    def list_voices(self) -> Sequence[VoiceInfo]: ...

    def select_voice(self, voice_id: str) -> None: ...

    def get_settings(self) -> Mapping[str, Any]: ...

    def set_setting(self, setting_id: str, value: Any) -> None: ...

    def close(self) -> None: ...


class SpeechDriverSettings(Protocol):
    """Optional setting metadata supported by drivers that expose a schema."""

    @property
    def setting_info(self) -> Sequence[SettingInfo]: ...


def validate_speech_driver(driver: object) -> SpeechDriver:
    """Validate the public shape and API compatibility of a speech driver."""
    info = getattr(driver, "info", None)
    if not isinstance(info, SpeechDriverInfo):
        raise TypeError("Speech driver info must be a SpeechDriverInfo")
    if not info.id or not info.name:
        raise ValueError("Speech driver ID and name must not be empty")
    try:
        parts = info.api_version.split(".")
        if len(parts) != 2 or any(not part.isdecimal() for part in parts):
            raise ValueError
        major, minor = map(int, parts)
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("Speech driver API version must use MAJOR.MINOR format") from error
    supported_major, supported_minor = map(int, API_VERSION.split("."))
    if major != supported_major or minor > supported_minor:
        raise ValueError(
            f"Unsupported speech driver API version {info.api_version!r}; "
            f"CSRA supports {API_VERSION!r}"
        )
    if info.architecture not in {"native", "x86"}:
        raise ValueError(f"Unsupported speech driver architecture {info.architecture!r}")
    required_methods = (
        "speak",
        "stop",
        "list_voices",
        "select_voice",
        "get_settings",
        "set_setting",
        "close",
    )
    missing = [name for name in required_methods if not callable(getattr(driver, name, None))]
    if missing:
        raise TypeError(f"Speech driver is missing required methods: {', '.join(missing)}")
    return driver


class LegacySpeechDriverAdapter:
    """Expose an existing CSRA engine through the versioned driver contract.

    This adapter keeps the current built-in engines working while the host
    moves from the internal ``get_voices`` / ``set_rate`` methods to the
    public API. It also preserves each engine's original voice selector
    behind a stable string ID.
    """

    def __init__(self, engine: Any, info: SpeechDriverInfo):
        self._engine = engine
        self._info = info
        self._voice_selectors: dict[str, Any] = {}
        self._setting_info = self._describe_settings()

    @property
    def info(self) -> SpeechDriverInfo:
        return self._info

    @property
    def setting_info(self) -> Sequence[SettingInfo]:
        return self._setting_info

    def _describe_settings(self) -> tuple[SettingInfo, ...]:
        get_parameters = getattr(self._engine, "get_parameters", None)
        if not callable(get_parameters):
            return ()
        values = get_parameters()
        if not isinstance(values, Mapping):
            return ()
        try:
            from csra.tgspeechbox.engine import (
                AJUSTES_TGSB_DESLIZADORES,
                IDIOMAS_TGSB,
            )
        except ImportError:
            AJUSTES_TGSB_DESLIZADORES = {}
            IDIOMAS_TGSB = ()
        choices_by_setting = {
            "language": tuple(code for code, _name in IDIOMAS_TGSB),
            "pause_mode": ("off", "short", "long"),
            "sample_rate": (11025, 16000, 22050, 44100),
        }
        excluded = {"synthesizer", "sintetizador", "voice_index", "upsampler_enabled"}
        settings = {}
        for setting_id, value in values.items():
            if not isinstance(setting_id, str) or setting_id in excluded:
                continue
            setting_id = "volume" if setting_id == "volumen" else setting_id
            if setting_id in settings:
                continue
            choices = choices_by_setting.get(setting_id, ())
            value_type = (
                "choice" if choices
                else "boolean" if isinstance(value, bool)
                else "integer" if isinstance(value, int)
                else "number" if isinstance(value, float)
                else "string" if isinstance(value, str)
                else "any"
            )
            bounds = AJUSTES_TGSB_DESLIZADORES.get(setting_id)
            if setting_id in {"rate", "pitch", "volume"}:
                bounds = (0, 100)
            minimum, maximum = bounds if bounds and value_type in {"integer", "number"} else (None, None)
            if choices:
                value_type = "choice"
            settings[setting_id] = SettingInfo(
                id=setting_id,
                name=setting_id.replace("_", " ").capitalize(),
                value_type=value_type,
                minimum=minimum,
                maximum=maximum,
                choices=choices,
            )
        return tuple(settings.values())

    def speak(self, text: str, interrupt: bool = True) -> None:
        self._engine.speak(text, interrupt=interrupt)

    def stop(self) -> None:
        self._engine.stop()

    def list_voices(self) -> Sequence[VoiceInfo]:
        voices = []
        selectors: dict[str, Any] = {}
        for index, voice in enumerate(self._engine.get_voices()):
            if not isinstance(voice, Mapping):
                continue
            selector = voice.get("id", voice.get("indice", voice.get("index", index)))
            voice_id = str(selector)
            name = voice.get("name", voice.get("nombre", voice_id))
            language = voice.get("language", voice.get("idioma"))
            metadata = {
                str(key): value
                for key, value in voice.items()
                if key not in {"id", "indice", "index", "name", "nombre", "language", "idioma"}
            }
            selectors[voice_id] = selector
            voices.append(
                VoiceInfo(
                    id=voice_id,
                    name=str(name),
                    language=str(language) if language else None,
                    metadata=metadata,
                )
            )
        self._voice_selectors = selectors
        return tuple(voices)

    def select_voice(self, voice_id: str) -> None:
        try:
            selector = self._voice_selectors[voice_id]
        except KeyError:
            # Allow selection by an opaque engine ID before list_voices has
            # been called, while keeping known selectors in their native type.
            selector = voice_id
        self._engine.select_voice(selector)

    def get_settings(self) -> Mapping[str, Any]:
        return dict(self._engine.get_parameters())

    def set_setting(self, setting_id: str, value: Any) -> None:
        supported = {setting.id for setting in self._setting_info}
        if setting_id not in supported:
            raise NotImplementedError(f"Driver does not support setting {setting_id!r}")
        next(setting for setting in self._setting_info if setting.id == setting_id).validate_value(value)
        setters = {
            "rate": "set_rate",
            "pitch": "set_pitch",
            "volume": "set_volume",
        }
        setter_name = setters.get(setting_id)
        if setter_name:
            setter = getattr(self._engine, setter_name, None)
            if setter is None:
                raise NotImplementedError(f"Driver does not support setting {setting_id!r}")
            setter(value)
            return

        set_settings = getattr(self._engine, "set_settings", None)
        if set_settings is None:
            raise NotImplementedError(f"Driver does not support setting {setting_id!r}")
        settings = dict(self._engine.get_parameters())
        settings[setting_id] = value
        set_settings(settings)

    def close(self) -> None:
        self._engine.close()
