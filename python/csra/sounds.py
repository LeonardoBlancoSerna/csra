import json
import os
import queue
import sys
import threading
import winsound
from pathlib import Path
from typing import Any, Dict, Optional

from csra.addons import addons_of_type

SOUNDS_DIR = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "CSRA" / "sounds"
ASSETS_DIR = Path(__file__).resolve().parent / "assets" / "sounds"
NAVSOUNDS_DIR = ASSETS_DIR / "navigation" / "default"
KEYBOARD_THEMES_DIR = ASSETS_DIR / "keyboard"
DEFAULT_KEYBOARD_THEME = "1blueSwitch"

SOUND_THEMES = {
    "classic": {"name": "Classic", "tones": {"button": (880, 30), "edit": (700, 40), "list": (600, 30), "listitem": (740, 25), "link": (1000, 30), "text": (520, 25), "progress": (440, 20), "default": (660, 30), "typing": (1200, 15), "space": (900, 20), "delete": (500, 25)}},
    "soft": {"name": "Soft", "tones": {"button": (660, 35), "edit": (540, 45), "list": (480, 35), "listitem": (580, 30), "link": (760, 35), "text": (420, 30), "progress": (360, 25), "default": (520, 35), "typing": (900, 18), "space": (700, 22), "delete": (420, 28)}},
    "bright": {"name": "Bright", "tones": {"button": (1100, 28), "edit": (900, 35), "list": (780, 28), "listitem": (960, 22), "link": (1250, 28), "text": (700, 22), "progress": (560, 18), "default": (840, 28), "typing": (1500, 12), "space": (1100, 18), "delete": (620, 22)}},
}

EVENT_TO_FILE = {
    "button": "button.wav",
    "edit": "editabletext.wav",
    "list": "list.wav",
    "listitem": "listitem.wav",
    "link": "link.wav",
    "text": "statictext.wav",
    "image": "icon.wav",
    "checkbox": "checkbox.wav",
    "combobox": "combobox.wav",
    "radiobutton": "radiobutton.wav",
    "tab": "tab.wav",
    "slider": "slider.wav",
    "progress": "progressbar.wav",
    "default": "unknown.wav",
}
KEYBOARD_EVENT_TO_FILE = {
    "letter": "letter.wav",
    "number": "number.wav",
    "key": "type.wav",
    "space": "type.wav",
    "delete": "type.wav",
}


def default_sound_theme() -> str:
    if NAVSOUNDS_DIR.is_dir():
        return "navsounds"
    return "classic"


def default_keyboard_sound_theme() -> str:
    if (KEYBOARD_THEMES_DIR / DEFAULT_KEYBOARD_THEME).is_dir():
        return DEFAULT_KEYBOARD_THEME
    return "classic"


def get_keyboard_sound_themes() -> Dict[str, Dict[str, Any]]:
    themes: Dict[str, Dict[str, Any]] = {
        "classic": {"name": "Classic", "builtin": True}
    }
    if (KEYBOARD_THEMES_DIR / DEFAULT_KEYBOARD_THEME).is_dir():
        themes[DEFAULT_KEYBOARD_THEME] = {
            "name": DEFAULT_KEYBOARD_THEME,
            "builtin": False,
            "path": str(KEYBOARD_THEMES_DIR / DEFAULT_KEYBOARD_THEME),
        }
    return themes


def calculate_progress_beep(percentage: int):
    """Return an NVDA-like ascending beep (frequency_hz, duration_ms) for a percentage."""
    percentage = max(0, min(100, int(percentage)))
    # NVDA-style behavior: pitch rises as progress increases (low=0%, high=100%).
    # Map 0..100 to 220..1760 Hz (three octaves), which is clear and not shrill.
    frequency = int(220 * (2 ** ((percentage / 100.0) * 3.0)))
    return min(4000, max(110, frequency)), 40


def get_sound_themes() -> Dict[str, Dict[str, Any]]:
    themes: Dict[str, Dict[str, Any]] = {}
    for theme_id, theme in SOUND_THEMES.items():
        themes[theme_id] = {"name": theme["name"], "builtin": True}
    if NAVSOUNDS_DIR.is_dir():
        themes["navsounds"] = {
            "name": "navSounds",
            "builtin": False,
            "path": str(NAVSOUNDS_DIR),
        }
    if SOUNDS_DIR.is_dir():
        for item in sorted(SOUNDS_DIR.iterdir(), key=lambda p: p.name.lower()):
            if not item.is_dir():
                continue
            manifest = item / "manifest.json"
            name = item.name
            if manifest.is_file():
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        name = str(data.get("name") or data.get("nombre") or name)
                except Exception:
                    pass
            themes[item.name] = {"name": name, "builtin": False, "path": str(item)}
    for addon in addons_of_type("sound_theme"):
        themes[f"addon:{addon['id']}"] = {
            "name": addon.get("name", addon["id"]),
            "builtin": False,
            "path": str(Path(addon["directory"]) / "sounds"),
            "addon": True,
        }
    return themes


class SoundPlayer:
    """Plays non-verbal sounds in a background thread."""

    def __init__(
        self,
        theme: str = "classic",
        keyboard_theme: Optional[str] = None,
    ):
        self.theme = theme or default_sound_theme()
        self.keyboard_theme = keyboard_theme or default_keyboard_sound_theme()
        self._queue: "queue.Queue[Optional[tuple]]" = queue.Queue(maxsize=64)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="CSRA-sounds", daemon=True)
        self._thread.start()

    def change_theme(self, theme: str):
        self.theme = theme or default_sound_theme()

    def change_keyboard_theme(self, theme: str):
        self.keyboard_theme = theme or default_keyboard_sound_theme()

    # compatibility aliases
    def cambiar_tema(self, theme: str):
        self.change_theme(theme)

    def play_element(self, role: str):
        self._enqueue(("element", role or "default"))

    def elemento(self, role: str):
        self.play_element(role)

    def play_typing(self, kind: str = "key"):
        self._enqueue(("typing", kind or "key"))

    def escritura(self, kind: str = "key"):
        self.play_typing(kind)

    def play_progress(self, percentage: int):
        self._enqueue(("progress", int(percentage)))

    def progreso(self, percentage: int):
        self.play_progress(percentage)

    def close(self):
        if self._stop.is_set():
            return
        self._stop.set()
        self._clear_queue()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=2.0)

    def cerrar(self):
        self.close()

    def _enqueue(self, event):
        if self._stop.is_set():
            return
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(event)
            except queue.Full:
                pass

    def _clear_queue(self):
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def _loop(self):
        while not self._stop.is_set():
            try:
                event = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if event is None:
                return
            kind, value = event
            try:
                path = self._event_file(event)
                if path:
                    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
                else:
                    self._tone(event)
            except Exception:
                try:
                    self._tone(event)
                except Exception:
                    pass

    def _tone(self, event):
        kind, value = event
        if kind == "progress":
            freq, duration = calculate_progress_beep(value)
        elif kind == "typing":
            tones = self._theme_tones()
            key = "space" if value == "space" else "delete" if value == "delete" else "typing"
            freq, duration = tones.get(key, tones.get("typing", (1200, 15)))
        elif kind == "element":
            tones = self._theme_tones()
            freq, duration = tones.get(value, tones.get("default", (660, 30)))
        else:
            freq, duration = 660, 30
        winsound.Beep(int(freq), int(duration))

    def _theme_tones(self):
        theme = SOUND_THEMES.get(self.theme) or SOUND_THEMES["classic"]
        return theme.get("tones", SOUND_THEMES["classic"]["tones"])

    def _event_file(self, event) -> Optional[Path]:
        kind, value = event
        if kind == "typing":
            keyboard_theme = get_keyboard_sound_themes().get(self.keyboard_theme)
            if not keyboard_theme or keyboard_theme.get("builtin"):
                return None
            filename = KEYBOARD_EVENT_TO_FILE.get(value, KEYBOARD_EVENT_TO_FILE["key"])
            candidate = Path(keyboard_theme["path"]) / filename
            if not candidate.is_file():
                print(f"Sound file not found: {candidate} (keyboard theme: {self.keyboard_theme})")
                return None
            return candidate
        if kind == "progress":
            file_key = "progress"
        else:
            file_key = value or "default"
        filename = EVENT_TO_FILE.get(file_key) or EVENT_TO_FILE.get("default")
        if not filename:
            return None
        themes = get_sound_themes()
        theme = themes.get(self.theme) or themes.get(default_sound_theme()) or themes.get("classic")
        if not theme or theme.get("builtin"):
            return None
        base = Path(theme.get("path", ""))
        candidate = base / filename
        if candidate.is_file():
            return candidate
        # Log and try default fallback
        fallback_name = EVENT_TO_FILE.get("default", "default.wav")
        fallback = base / fallback_name
        if fallback.is_file():
            print(f"Using fallback sound: {fallback}")
            return fallback
        print(f"Sound file not found: {candidate} (theme: {self.theme}), no fallback available")
        return None
