import json
import queue
import sys
import threading
import time
import traceback
from pathlib import Path
import wave

import winsound
import wx

if __package__ in (None, "") and "__file__" in globals():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from csra import CSRACore
from csra.addons import load_script_addons
from csra.api.v1 import FocusEvent, ReaderAPIAdapter, ValueChangeEvent
from csra.localization import _, detect_system_language, set_language
from csra.gui import CSRATaskBarIcon, show_settings_dialog, show_csra_menu
from csra.keyboard import CSRAKeyboardHook, normalize_gesture
from csra.java_access_bridge_reader import JavaAccessBridgeReader
from csra.security import protected_field_announcement
from csra.sounds import (
    SoundPlayer,
    default_keyboard_sound_theme,
    default_sound_theme,
)
from csra.tts import TTSManager


class UIAWorker:
    """Runs all COM/UI Automation activity on a single MTA thread."""

    _NAVIGATION_METHODS = {
        "parent": "navigate_parent",
        "child": "navigate_first_child",
        "previous": "navigate_previous_sibling",
        "next": "navigate_next_sibling",
    }
    _JAVA_UNSUPPORTED_METHODS = {
        "navigate_parent",
        "navigate_first_child",
        "navigate_previous_sibling",
        "navigate_next_sibling",
        "start_web_mode",
        "search_in_web_mode",
        "start_screen_review",
        "navigate_screen_review",
    }

    def __init__(self, on_focus, on_result, on_progress, on_web_result=None, on_value_change=None):
        self.on_focus = on_focus
        self.on_result = on_result
        self.on_progress = on_progress
        self.on_web_result = on_web_result
        self.on_value_change = on_value_change
        self._queue = queue.Queue(maxsize=32)
        self._ready = threading.Event()
        self._startup_error = None
        self._closing = False
        self._last_progress_error = None
        self._last_control_update = None
        self._last_control_update_error = None
        self._control_update_needs_baseline = True
        self._focus_protected = False
        self.screen_review_active = False
        self._thread = threading.Thread(target=self._run, name="CSRA-UIA", daemon=True)
        self._jab_reader = None
        self.startup_warnings = []

    def start(self):
        self._thread.start()
        if not self._ready.wait(timeout=10):
            self._closing = True
            while True:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
            try:
                self._queue.put_nowait(("stop", (), None, None))
            except queue.Full:
                pass
            raise RuntimeError("Timed out starting UI Automation worker")
        if self._startup_error:
            raise RuntimeError(
                _("Could not start UI Automation: {}").format(self._startup_error)
            )

    def navigate(self, direction):
        if self.screen_review_active:
            if not self._closing:
                self._enqueue("navigate_screen_review", (direction,))
            return
        method = self._NAVIGATION_METHODS.get(direction)
        if method and not self._closing:
            self._enqueue(method)

    def set_screen_review(self, active, callback):
        if self._closing:
            return
        self.screen_review_active = bool(active)
        self._enqueue(
            "start_screen_review" if active else "stop_screen_review",
            callback=self._on_screen_review_result,
            context=(bool(active), callback),
        )

    def _on_screen_review_result(self, description, error, context):
        active, callback = context
        if active and (error or not description):
            self.screen_review_active = False
            self._enqueue("stop_screen_review")
        callback(description, error, active)

    def set_web_mode(self, active, callback):
        if not self._closing:
            self._enqueue(
                "start_web_mode" if active else "exit_web_mode",
                callback=callback,
                context=active,
            )

    def navigate_web(self, element_type, filter_value, backward):
        if not self._closing:
            self._enqueue(
                "search_in_web_mode",
                (element_type, filter_value, backward),
                callback=self._dispatch_web_result,
                context=element_type,
            )

    def _dispatch_web_result(self, description, error, context):
        handler = self.on_web_result or self.on_result
        if handler:
            wx.CallAfter(handler, description, error, context)

    def _dispatch_focus_event(self, description, is_protected, role, editable):
        self._focus_protected = bool(is_protected)
        self._control_update_needs_baseline = True
        wx.CallAfter(self.on_focus, description, is_protected, role, editable)

    def _update_focused_control(self, core):
        if self._focus_protected:
            self._last_control_update = None
            self._control_update_needs_baseline = False
            return
        update = core.get_focused_control_update()
        if self._control_update_needs_baseline:
            self._last_control_update = update
            self._control_update_needs_baseline = False
            return
        if update == self._last_control_update:
            return
        self._last_control_update = update
        if update:
            value, role = update
            if self.on_value_change is not None:
                wx.CallAfter(self.on_value_change, value, role)
            else:
                self._dispatch_focus_event(f"{role}: {value}", False, role, False)

    def _enqueue(self, method, args=(), callback=None, context=None):
        try:
            self._queue.put_nowait((method, args, callback, context))
        except queue.Full:
            print("Request dropped: UIA queue is full")

    def stop(self):
        if not self._thread.is_alive():
            return
        self._closing = True
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._queue.put_nowait(("stop", (), None, None))
        self._thread.join(timeout=5)
        if self._thread.is_alive():
            print("UI Automation worker did not stop within 5 seconds")

    def _run(self):
        core = None
        self._jab_reader = JavaAccessBridgeReader(self._dispatch_focus_event)
        try:
            try:
                self._jab_reader.start()
            except Exception as error:
                self.startup_warnings.append(
                    f"Could not start Java Access Bridge reader: {error}"
                )
                print(f"Could not start Java Access Bridge reader: {error}")
            core = CSRACore()
            core.start_focus_listener(self._dispatch_focus_event)
            try:
                core.start_msaa_listener(self._dispatch_focus_event)
            except Exception as error:
                self.startup_warnings.append(
                    f"Could not start MSAA event monitor: {error}"
                )
                print(f"Could not start MSAA event monitor: {error}")
        except Exception as error:
            self._startup_error = error
            if self._jab_reader:
                try:
                    self._jab_reader.stop()
                except Exception:
                    traceback.print_exc()
            if core:
                try:
                    core.stop_focus_listener()
                except Exception:
                    traceback.print_exc()
            self._ready.set()
            return

        self._ready.set()
        try:
            while True:
                try:
                    method, args, callback, context = self._queue.get(timeout=0.2)
                except queue.Empty:
                    try:
                        self._update_focused_control(core)
                    except Exception as error:
                        message = str(error)
                        if message != self._last_control_update_error:
                            print(f"Error querying focused UIA control value: {error}")
                            self._last_control_update_error = message
                    try:
                        progress = core.get_focused_progress()
                        self._last_progress_error = None
                        if progress is not None:
                            wx.CallAfter(self.on_progress, progress)
                    except Exception as error:
                        message = str(error)
                        if message != self._last_progress_error:
                            print(f"Error querying UIA progress bar: {error}")
                            self._last_progress_error = message
                    continue
                if method == "stop":
                    break
                try:
                    if (
                        method in self._JAVA_UNSUPPORTED_METHODS
                        and core.foreground_is_java_access_bridge()
                    ):
                        message = _(
                            "Java screen review and object navigation are not supported"
                        )
                        if callback:
                            wx.CallAfter(
                                callback,
                                None,
                                RuntimeError(message),
                                context,
                            )
                        elif self.on_result:
                            wx.CallAfter(self.on_result, message, None)
                        continue
                    description = getattr(core, method)(*args)
                    if callback:
                        wx.CallAfter(callback, description, None, context)
                    elif self.on_result:
                        if (
                            method in self._NAVIGATION_METHODS.values()
                            or method == "navigate_screen_review"
                        ) and description:
                            try:
                                role = core.get_cursor_type()
                            except Exception as error:
                                print(f"Could not identify UIA element: {error}")
                                role = "element"
                            wx.CallAfter(self.on_result, description, None, role)
                        else:
                            wx.CallAfter(self.on_result, description, None)
                except Exception as error:
                    if callback:
                        wx.CallAfter(callback, None, error, context)
                    elif self.on_result:
                        wx.CallAfter(self.on_result, None, error)
        finally:
            if self._jab_reader:
                try:
                    self._jab_reader.stop()
                except Exception:
                    traceback.print_exc()
            try:
                core.stop_msaa_listener()
            except Exception:
                traceback.print_exc()
            try:
                core.stop_focus_listener()
            except Exception:
                traceback.print_exc()


class CSRAApp:
    def __init__(self):
        self.tts = None
        self.core = None
        self.hook = None
        self.wx_app = None
        self.window = None
        self.tray = None
        self.password_beep_mode = True
        self.privacy_mode = True
        self.web_mode = False
        self.screen_review_mode = False
        self.focus_editable = False
        self.focus_protected = False
        self.sounds = None
        self.navigation_sounds = True
        self.typing_sounds = True
        self.typing_sounds_only_in_edit_fields = True
        self.progress_sounds = True
        self.progress_report = "beep"
        self.sound_theme = default_sound_theme()
        self.keyboard_sound_theme = default_keyboard_sound_theme()
        self.addon_programs = []
        self._script_gestures = {}
        self.list_numbers = False
        self._last_progress = None
        self._last_progress_spoken = None
        self._closing = False
        self._cleanup_started = False
        self._last_focus_announcement = None
        self._startup_errors = []
        self._startup_deadline = 0.0
        self._startup_timer = None

    def on_focus_event(self, description, is_protected, role="element", editable=False):
        if self._closing:
            return
        self.focus_editable = bool(editable)
        self.focus_protected = bool(is_protected)
        self._last_progress = None
        self._last_progress_spoken = None
        # UIA and MSAA can both describe the same focus transition. Suppress
        # only an immediately repeated identical announcement; provider
        # selection itself must not hide other controls in a hybrid window.
        # Use a 100ms debounce window to avoid double-announcements while still
        # allowing legitimate rapid focus changes. This is tracked per-instance
        # since CSRA typically runs UIA/MSAA events on a single thread via wx.CallAfter.
        signature = (str(description or "").strip(), bool(is_protected), str(role), bool(editable))
        now = time.monotonic()
        previous = self._last_focus_announcement
        if previous and previous[0] == signature and now - previous[1] <= 0.10:
            # Optionally log suppressed announcements for debugging:
            # print(f"Suppressed duplicate focus announcement: {signature}")
            return
        self._last_focus_announcement = (signature, now)
        if self.navigation_sounds and self.sounds and not is_protected:
            self.sounds.play_element(role)
        if is_protected:
            if self.password_beep_mode:
                wx.CallAfter(self._beep)
            announcement = protected_field_announcement(self.privacy_mode)
            if announcement:
                wx.CallAfter(self._speak, announcement)
        elif description:
            wx.CallAfter(self._speak, description)
        if self.addon_programs and not is_protected:
            wx.CallAfter(
                self._run_addon_focus_rules,
                role,
                bool(editable),
                str(description or ""),
            )

    def _run_addon_focus_rules(self, role, editable, description=""):
        if self._closing:
            return
        event = FocusEvent(
            role=str(role)[:64],
            editable=bool(editable),
            protected=False,
            description=str(description),
        ).to_mapping()
        self._dispatch_script_event("focus", event)

    def on_accessible_value_change(self, value, role):
        if self._closing:
            return
        value = str(value)
        role = str(role)[:64]
        if self.navigation_sounds and self.sounds:
            self.sounds.play_element(role)
        self._speak(f"{role}: {value}")
        event = ValueChangeEvent(role=role, value=value).to_mapping()
        wx.CallAfter(self._dispatch_script_event, "value_change", event)

    def _dispatch_script_event(self, event_name, event):
        if self._closing or event.get("protected", False):
            return
        event_permissions = {
            "focus": "focus.observe",
            "value_change": "accessibility.value.observe",
        }
        required_permission = event_permissions.get(event_name)
        for addon in self.addon_programs:
            try:
                if addon.get("disabled"):
                    continue
                if required_permission not in addon.get("permissions", ()):
                    continue
                runtime = addon.get("runtime")
                if runtime is None:
                    raise RuntimeError("CSRA Script runtime was not initialized")
                permissions = addon.get("permissions", ())
                reader_api = self._reader_api_for_addon(addon)
                runtime.dispatch(event_name, event, {"reader": reader_api})
            except Exception as error:
                print(f"Error running CSRA add-on {addon['id']}: {error}")

    def _reader_api_for_addon(self, addon):
        return ReaderAPIAdapter(
            addon.get("permissions", ()),
            speak=lambda text: self._speak(text, interrupt=False),
            stop_speech=self._silence,
            play_sound=lambda sound_role: (
                self.sounds.play_element(sound_role)
                if self.navigation_sounds and self.sounds
                else None
            ),
            beep=self._beep,
            get_setting=self._get_reader_setting,
            set_setting=self._set_reader_setting,
            bind_gesture=lambda gesture, command_id: self._bind_script_gesture(
                addon, gesture, command_id
            ),
        )

    def _bind_script_gesture(self, addon, gesture, command_id):
        if "keyboard.bind" not in addon.get("permissions", ()):
            raise PermissionError("Gesture registration requires keyboard.bind")
        if not isinstance(command_id, str) or not command_id.strip():
            raise ValueError("Command ID must be a non-empty string")
        command_id = command_id.strip()
        if len(command_id) > 128 or any(char.isspace() for char in command_id):
            raise ValueError("Command ID must be at most 128 characters without spaces")
        if "command" not in addon["runtime"].program.get("handlers", {}):
            raise ValueError("Add-on must declare an on command(event) handler")
        canonical, _modifiers, _key = normalize_gesture(gesture)
        existing = self._script_gestures.get(canonical)
        assignment = (addon["id"], command_id)
        if existing is not None and existing != assignment:
            raise ValueError(f"Gesture {canonical!r} is already assigned")
        if self.hook:
            canonical = self.hook.register_gesture(canonical, *assignment)
        self._script_gestures[canonical] = assignment
        return canonical

    def _remove_script_gestures(self, addon_id):
        for gesture, assignment in tuple(self._script_gestures.items()):
            if assignment[0] == addon_id:
                self._script_gestures.pop(gesture, None)
                if self.hook:
                    self.hook.unregister_gesture(gesture)

    def _dispatch_script_command(self, addon_id, command_id, gesture):
        if self._closing:
            return
        addon = next(
            (item for item in self.addon_programs if item["id"] == addon_id),
            None,
        )
        if addon is None or "keyboard.bind" not in addon.get("permissions", ()):
            return
        if addon.get("disabled"):
            return
        try:
            addon["runtime"].dispatch(
                "command",
                {"command": command_id, "gesture": gesture},
                {"reader": self._reader_api_for_addon(addon)},
            )
        except Exception as error:
            print(f"Error running command in CSRA add-on {addon_id}: {error}")

    def _on_script_gesture(self, addon_id, command_id, gesture):
        if not self._closing:
            wx.CallAfter(
                self._dispatch_script_command,
                addon_id,
                command_id,
                gesture,
            )

    def _get_reader_setting(self, setting_id):
        """Read a JSON-compatible value by its stable dotted config ID."""
        if not isinstance(setting_id, str) or not setting_id or setting_id.startswith("."):
            raise ValueError("Setting ID must be a non-empty dotted path")
        value = self.tts.config
        for part in setting_id.split("."):
            if not part or not isinstance(value, dict) or part not in value:
                raise LookupError(f"Unknown reader setting {setting_id!r}")
            value = value[part]
        return json.loads(json.dumps(value, ensure_ascii=False))

    def _set_reader_setting(self, setting_id, value):
        """Persist a setting and apply reader-facing values immediately."""
        if not isinstance(setting_id, str) or not setting_id or setting_id.startswith("."):
            raise ValueError("Setting ID must be a non-empty dotted path")
        parts = setting_id.split(".")
        if any(not part for part in parts):
            raise ValueError("Setting ID contains an empty path component")
        try:
            value = json.loads(json.dumps(value, ensure_ascii=False))
        except (TypeError, ValueError) as error:
            raise ValueError("Reader setting values must be JSON-compatible") from error
        parent = self.tts.config
        for part in parts[:-1]:
            if not isinstance(parent, dict) or part not in parent or not isinstance(parent[part], dict):
                raise LookupError(f"Unknown reader setting {setting_id!r}")
            parent = parent[part]
        if not isinstance(parent, dict) or parts[-1] not in parent:
            raise LookupError(f"Unknown reader setting {setting_id!r}")
        previous = parent[parts[-1]]
        if isinstance(previous, bool):
            valid_type = isinstance(value, bool)
        elif isinstance(previous, int):
            valid_type = isinstance(value, int) and not isinstance(value, bool)
        elif isinstance(previous, float):
            valid_type = isinstance(value, (int, float)) and not isinstance(value, bool)
        else:
            valid_type = isinstance(value, type(previous))
        if not valid_type:
            raise ValueError(f"Value type does not match reader setting {setting_id!r}")
        parent[parts[-1]] = value
        try:
            self._apply_reader_setting(parts, value)
            self.tts.save_config(raise_errors=True)
        except Exception:
            parent[parts[-1]] = previous
            try:
                self._apply_reader_setting(parts, previous)
                self.tts.save_config(raise_errors=True)
            except Exception as rollback_error:
                print(f"Could not restore reader setting {setting_id!r}: {rollback_error}")
            raise

    def _apply_reader_setting(self, parts, value):
        if len(parts) != 2:
            return
        section, key = parts
        general_fields = {
            "password_beep_mode": "password_beep_mode",
            "privacy_mode": "privacy_mode",
            "navigation_sounds": "navigation_sounds",
            "typing_sounds": "typing_sounds",
            "typing_sounds_only_in_edit_fields": "typing_sounds_only_in_edit_fields",
            "progress_sounds": "progress_sounds",
            "progress_report": "progress_report",
            "list_numbers": "list_numbers",
        }
        if section == "general":
            attribute = general_fields.get(key)
            if attribute:
                setattr(self, attribute, value)
                if key == "progress_report":
                    if value not in {"off", "beep", "speak", "both"}:
                        value = "off"
                        self.progress_report = value
                    self.progress_sounds = value in ("beep", "both")
                elif key == "progress_sounds":
                    # Keep report mode coherent when only legacy flag is changed.
                    if not value and getattr(self, "progress_report", "beep") in {"beep", "both"}:
                        self.progress_report = "off"
                    elif value and getattr(self, "progress_report", "off") == "off":
                        self.progress_report = "beep"
            elif key == "language":
                set_language(value)
            elif key in {"sound_theme", "keyboard_sound_theme"}:
                if key == "sound_theme":
                    self.sound_theme = value
                else:
                    self.keyboard_sound_theme = value
                if self.sounds:
                    self.sounds = SoundPlayer(self.sound_theme, self.keyboard_sound_theme)
            elif key == "upsampler_enabled" and self.tts:
                self.tts.set_upsampler(value)
            return
        if section in {"tgspeechbox", "sapi4", "sapi5", self.tts.current_synthesizer}:
            engine = self.tts.current_engine if section == self.tts.current_synthesizer else None
            if engine is None:
                return
            setters = {
                "rate": "set_rate", "velocidad": "set_rate",
                "pitch": "set_pitch", "tono": "set_pitch",
                "volume": "set_volume", "volumen": "set_volume",
                "voice_index": "select_voice",
            }
            method = getattr(engine, setters.get(key, ""), None)
            if method:
                method(value)

    def _beep(self):
        if not self._closing:
            winsound.MessageBeep(winsound.MB_ICONASTERISK)

    def _speak(self, text, interrupt=True):
        if not self._closing and self.tts:
            try:
                self.tts.speak(text, interrupt=interrupt)
                return True
            except Exception as error:
                print(f"Error sending speech: {error}")
        return False

    def _announce_startup(self):
        if self._closing or not self.tts:
            return

        engine = self.tts.current_engine
        if hasattr(engine, "ready") and hasattr(engine, "error"):
            proxy_error = engine.error
            if not engine.ready and not proxy_error:
                if time.monotonic() < self._startup_deadline:
                    self._startup_timer = wx.CallLater(100, self._announce_startup)
                    return
                proxy_error = "Timed out starting SAPI 4 proxy"

            if proxy_error:
                self._startup_errors.append(
                    f"Could not start SAPI 4: {proxy_error}. Trying SAPI 5."
                )
                try:
                    self.tts.use_sapi5_on_error(proxy_error)
                except Exception as error:
                    self._startup_errors.append(f"Could not start SAPI 5: {error}")
                    self._show_startup_error()
                    return

        message = _("CSRA ready")
        if self._startup_errors:
            message += ". " + _("Some components are not available")
        spoke = self._speak(message)

        if self._startup_errors or not spoke:
            if not spoke:
                self._startup_errors.append(
                    _("Could not send announcement to synthesizer. Check voice settings.")
                )
            self._show_startup_error()

    def _show_startup_error(self):
        details = "\n".join(f"- {error}" for error in self._startup_errors)
        wx.MessageBox(
            _("CSRA started with limitations:\n\n{}").format(details),
            _("CSRA startup notice"),
            wx.OK | wx.ICON_WARNING,
            self.window,
        )

    def _play_lifecycle_sound(self, cue, asynchronous=False):
        sound_path = (
            Path(sys.executable).resolve().parent
            / "csra"
            / "assets"
            / "sounds"
            / f"csra-{cue}.wav"
        )
        if not sound_path.is_file():
            sound_path = (
                Path(__file__).resolve().parent
                / "assets"
                / "sounds"
                / f"csra-{cue}.wav"
            )
        if not sound_path.is_file():
            return 0.0
        try:
            with wave.open(str(sound_path), "rb") as sound_file:
                duration = sound_file.getnframes() / sound_file.getframerate()
            flags = winsound.SND_FILENAME
            if asynchronous:
                flags |= winsound.SND_ASYNC
            winsound.PlaySound(str(sound_path), flags)
            return duration
        except (OSError, RuntimeError, wave.Error) as error:
            print(f"Could not play CSRA {cue} sound: {error}")
            return 0.0

    def _on_navigate(self, description, error, role="element"):
        if self._closing:
            return
        if error:
            print(f"UIA navigation error: {error}")
        elif description:
            if self.navigation_sounds and self.sounds:
                self.sounds.play_element(role)
            self._speak(description)
        else:
            self._speak(_("There is no element in that direction"))

    def _toggle_screen_review(self):
        if self._closing or not self.core:
            return
        active = not self.screen_review_mode
        self.screen_review_mode = active
        self.core.set_screen_review(active, self._on_screen_review_changed)

    def _on_screen_review_changed(self, description, error, active):
        if self._closing:
            return
        if error:
            self.screen_review_mode = False
            print(f"Error changing screen review: {error}")
            self._speak(_("Could not change screen review"))
            return
        if active and not description:
            self.screen_review_mode = False
            self._speak(_("No accessible elements are visible on screen"))
            return
        self.screen_review_mode = bool(active)
        if active:
            self._speak(_("Screen review started. {}").format(description))
        else:
            self._speak(_("Screen review stopped"))

    def _on_progress(self, percentage):
        if self._closing:
            return
        mode = getattr(self, "progress_report", "beep" if self.progress_sounds else "off")
        if mode not in {"off", "beep", "speak", "both"}:
            mode = "beep" if self.progress_sounds else "off"
        if mode == "off":
            return
        try:
            percentage = int(round(float(percentage)))
        except Exception:
            return
        percentage = max(0, min(100, percentage))
        if percentage == self._last_progress:
            return

        previous = self._last_progress
        self._last_progress = percentage

        # NVDA-like: beeps follow value changes (rising pitch); speech is rate-limited
        # to avoid chatter while still announcing milestones and completion.
        if mode in ("beep", "both") and self.sounds:
            self.sounds.play_progress(percentage)

        if mode in ("speak", "both"):
            last_spoken = getattr(self, "_last_progress_spoken", None)
            should_speak = (
                last_spoken is None
                or percentage == 100
                or percentage == 0
                or abs(percentage - int(last_spoken)) >= 10
            )
            if should_speak:
                self._last_progress_spoken = percentage
                self._speak(_("{percent}%").format(percent=percentage), interrupt=False)

    def _on_typing(self, typing_type):
        if self._closing or not self.typing_sounds or not self.sounds:
            return
        if self.focus_protected:
            return
        if self.typing_sounds_only_in_edit_fields and not self.focus_editable:
            return
        self.sounds.play_typing(typing_type)

    def _toggle_web_mode(self):
        if self._closing or not self.core:
            return
        self.web_mode = not self.web_mode
        self.core.set_web_mode(self.web_mode, self._on_web_mode_changed)

    def _on_web_mode_changed(self, description, error, active):
        if self._closing:
            return
        if error:
            self.web_mode = False
            print(f"Error changing web mode: {error}")
            self._speak(_("Could not change web mode"))
            return
        if active:
            if description:
                self._speak(_("Web mode activated. {}").format(description))
            else:
                self._speak(_("Web mode activated"))
        else:
            self._speak(_("Web mode disabled"))

    def _navigate_web(self, key, backward=False):
        if not self.web_mode or not self.core:
            return
        types = {
            "h": ("heading", None),
            "l": ("list", None),
            "i": ("listitem", None),
            "e": ("edit", None),
            "w": ("invalid", None),
            "g": ("image", None),
            "u": ("link", None),
            "s": ("separator", None),
            "c": ("combobox", None),
            "p": ("paragraph", None),
        }
        if key.isdigit():
            if self.list_numbers:
                element_type, filter_value = ("listitem", int(key))
            else:
                element_type, filter_value = ("heading", int(key))
        else:
            element_type, filter_value = types.get(key, (None, None))
        if element_type:
            self.core.navigate_web(element_type, filter_value, backward)

    def _on_web_result(self, description, error, element_type):
        if self._closing:
            return
        if error:
            print(f"Web navigation error: {error}")
            self._speak(_("Error searching for element"))
            return
        if not description:
            self._speak(_("No other element of that type was found"))
            return
        sound_role = {
            "heading": "text",
            "list": "list",
            "listitem": "listitem",
            "edit": "edit",
            "invalid": "edit",
            "image": "image",
            "link": "link",
            "separator": "separator",
            "combobox": "combobox",
            "paragraph": "text",
        }.get(element_type)
        if self.navigation_sounds and self.sounds and sound_role:
            self.sounds.play_element(sound_role)
        self._speak(description)

    def _open_settings(self):
        if not self._closing and self.tts:
            show_settings_dialog(self.tts, self)

    def _open_menu(self):
        if self._closing or not self.tts or not self.window:
            return
        if self.hook:
            self.hook.menu_active = True
        try:
            show_csra_menu(self.window, self._open_settings, self.quit)
        finally:
            if self.hook:
                self.hook.menu_active = False

    def run(self, open_settings=False):
        self.wx_app = wx.App(False)
        self.window = wx.Frame(None, title="CSRA")
        self.window.Hide()
        self.wx_app.SetTopWindow(self.window)

        try:
            self.tts = TTSManager()
            self._startup_errors.extend(
                getattr(self.tts, "startup_errors", [])
            )
            general = self.tts.config.get("general", {})
            configured_language = general.get("language") or general.get("idioma")
            target_language = configured_language or detect_system_language()
            try:
                set_language(target_language)
            except (RuntimeError, ValueError) as error:
                self._startup_errors.append(
                    _("Could not load configured language: {}").format(error)
                )
                try:
                    set_language(detect_system_language())
                except Exception:
                    set_language("en")
            self.password_beep_mode = general.get("password_beep_mode", general.get("modo_pitido_contrasena", True))
            self.privacy_mode = general.get("privacy_mode", general.get("modo_privacidad", True))
            self.navigation_sounds = general.get("navigation_sounds", general.get("sonidos_navegacion", True))
            self.typing_sounds = general.get("typing_sounds", general.get("sonidos_escritura", True))
            self.typing_sounds_only_in_edit_fields = general.get(
                "typing_sounds_only_in_edit_fields", general.get("sonidos_solo_edicion", True)
            )
            self.progress_sounds = general.get("progress_sounds", general.get("sonidos_progreso", True))
            self.progress_report = general.get("progress_report", "beep" if self.progress_sounds else "off")
            if not isinstance(self.progress_report, str) or self.progress_report not in {"off", "beep", "speak", "both"}:
                self.progress_report = "beep" if self.progress_sounds else "off"
            self.sound_theme = general.get("sound_theme", general.get("tema_sonido", default_sound_theme()))
            self.keyboard_sound_theme = general.get(
                "keyboard_sound_theme", default_keyboard_sound_theme()
            )
            self.list_numbers = general.get("list_numbers", general.get("numeros_lista", False))
            self.sounds = SoundPlayer(
                self.sound_theme, self.keyboard_sound_theme
            )
            self.addon_programs = load_script_addons()
            for addon in self.addon_programs:
                try:
                    addon["runtime"].initialize(
                        {"reader": self._reader_api_for_addon(addon)}
                    )
                except Exception as error:
                    addon["disabled"] = True
                    self._remove_script_gestures(addon["id"])
                    message = f"Could not initialize CSRA add-on {addon['id']}: {error}"
                    self._startup_errors.append(message)
                    print(message)

            self.core = UIAWorker(
                self.on_focus_event,
                self._on_navigate,
                lambda percentage: wx.CallAfter(self._on_progress, percentage),
                self._on_web_result,
                self.on_accessible_value_change,
            )
            core_available = False
            try:
                self.core.start()
                core_available = True
            except Exception as error:
                self._startup_errors.append(f"Could not start UI Automation: {error}")
            finally:
                self._startup_errors.extend(
                    getattr(self.core, "startup_warnings", [])
                )

            if core_available:
                self.hook = CSRAKeyboardHook(
                    on_open_menu=lambda: wx.CallAfter(self._open_menu),
                    on_silence=lambda: wx.CallAfter(self._silence),
                    on_navigate=self.core.navigate,
                    on_toggle_web_mode=lambda: wx.CallAfter(self._toggle_web_mode),
                    on_toggle_screen_review=lambda: wx.CallAfter(
                        self._toggle_screen_review
                    ),
                    on_navigate_web=lambda key, backward: wx.CallAfter(self._navigate_web, key, backward),
                    is_web_mode_active=lambda: self.web_mode,
                    is_editing_active=lambda: self.focus_editable,
                    on_typing=lambda typing_type: wx.CallAfter(self._on_typing, typing_type),
                    on_gesture=self._on_script_gesture,
                )
                for gesture, (addon_id, command_id) in self._script_gestures.items():
                    self.hook.register_gesture(gesture, addon_id, command_id)
                try:
                    self.hook.start()
                except Exception as error:
                    self._startup_errors.append(f"Could not install keyboard hook: {error}")
                    self.hook = None

            self.tray = CSRATaskBarIcon(self._open_settings, self.quit)
            self._startup_deadline = time.monotonic() + 15
            startup_sound_duration = self._play_lifecycle_sound(
                "start", asynchronous=True
            )
            if startup_sound_duration:
                self._startup_timer = wx.CallLater(
                    round(startup_sound_duration * 1000), self._announce_startup
                )
            else:
                wx.CallAfter(self._announce_startup)
            if open_settings:
                wx.CallAfter(self._open_settings)
            self.wx_app.MainLoop()
        except Exception as error:
            traceback.print_exc()
            wx.MessageBox(
                _("Could not start CSRA:\n\n{}").format(error),
                _("CSRA startup error"),
                wx.OK | wx.ICON_ERROR,
                self.window,
            )
            self.quit()
            self.wx_app.MainLoop()

    def _silence(self):
        if not self._closing and self.tts:
            try:
                self.tts.stop()
            except Exception as error:
                print(f"Error sending silence command: {error}")

    def quit(self):
        if self._cleanup_started:
            return
        self._cleanup_started = True
        for addon in self.addon_programs:
            if addon.get("disabled"):
                continue
            try:
                addon["runtime"].dispatch(
                    "shutdown",
                    {"reason": "reader_exit"},
                    {"reader": self._reader_api_for_addon(addon)},
                )
            except Exception as error:
                print(f"Error shutting down CSRA add-on {addon['id']}: {error}")
            self._remove_script_gestures(addon["id"])
        self._closing = True
        if self.tts:
            try:
                self.tts.close_sapi5()
            except Exception:
                traceback.print_exc()
        threading.Thread(target=self._cleanup_background, name="CSRA-exit", daemon=True).start()

    def _cleanup_background(self):
        if self.sounds:
            try:
                self.sounds.close()
            except Exception:
                traceback.print_exc()
        if self.hook:
            try:
                self.hook.stop()
            except Exception:
                traceback.print_exc()
        if self.tts:
            try:
                self.tts.close_tgsb()
            except Exception:
                traceback.print_exc()
            try:
                self.tts.close_sapi4()
            except Exception:
                traceback.print_exc()
        if self.core:
            try:
                self.core.stop()
            except Exception:
                traceback.print_exc()
        self._play_lifecycle_sound("exit")
        wx.CallAfter(self._finalize_ui)

    def _finalize_ui(self):
        if self.tray:
            self.tray.RemoveIcon()
            self.tray.Destroy()
            self.tray = None
        if self.window:
            self.window.Destroy()
            self.window = None
        if self.wx_app and self.wx_app.IsMainLoopRunning():
            self.wx_app.ExitMainLoop()


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    CSRAApp().run(open_settings="--settings" in arguments)


if __name__ == "__main__":
    main()
