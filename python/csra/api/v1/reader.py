"""Versioned reader operations exposed to CSRA Script runtimes."""

from __future__ import annotations

from typing import Callable, Protocol, runtime_checkable


READER_API_VERSION = "1.2"


@runtime_checkable
class ReaderAPI(Protocol):
    """Stable script-facing operations implemented by the CSRA host."""

    @property
    def api_version(self) -> str: ...

    def speak(self, text: str) -> None: ...

    def stop_speech(self) -> None: ...

    def play_sound(self, role: str) -> None: ...

    def beep(self) -> None: ...

    def get_setting(self, setting_id: str): ...

    def set_setting(self, setting_id: str, value) -> None: ...
    def bind_gesture(self, gesture: str, command_id: str) -> str: ...


class ReaderAPIAdapter:
    """Bind public reader operations to the running CSRA application.

    Capabilities are checked at call time as well as during package
    validation, so dynamically selected method references cannot bypass the
    add-on's declared permissions.
    """

    api_version = READER_API_VERSION

    def __init__(
        self,
        permissions,
        *,
        speak: Callable[[str], None],
        stop_speech: Callable[[], None],
        play_sound: Callable[[str], None],
        beep: Callable[[], None],
        get_setting: Callable[[str], object] | None = None,
        set_setting: Callable[[str, object], None] | None = None,
        bind_gesture: Callable[[str, str], str] | None = None,
    ):
        self._permissions = frozenset(permissions)
        self._speak = speak
        self._stop_speech = stop_speech
        self._play_sound = play_sound
        self._beep = beep
        self._get_setting = get_setting
        self._set_setting = set_setting
        self._bind_gesture = bind_gesture

    def _require(self, permission: str) -> None:
        if permission not in self._permissions:
            raise PermissionError(f"Reader API call requires {permission}")

    def speak(self, text: str) -> None:
        self._require("speech.speak")
        self._speak(str(text))

    def stop_speech(self) -> None:
        self._require("speech.speak")
        self._stop_speech()

    def play_sound(self, role: str) -> None:
        self._require("sound.play")
        self._play_sound(str(role))

    def beep(self) -> None:
        self._require("sound.beep")
        self._beep()

    def get_setting(self, setting_id: str):
        self._require("settings.read")
        if self._get_setting is None:
            raise NotImplementedError("Reader settings are not available")
        return self._get_setting(str(setting_id))

    def set_setting(self, setting_id: str, value) -> None:
        self._require("settings.write")
        if self._set_setting is None:
            raise NotImplementedError("Reader settings are not available")
        self._set_setting(str(setting_id), value)

    def bind_gesture(self, gesture: str, command_id: str) -> str:
        self._require("keyboard.bind")
        if self._bind_gesture is None:
            raise NotImplementedError("Keyboard gestures are not available")
        return self._bind_gesture(str(gesture), str(command_id))
