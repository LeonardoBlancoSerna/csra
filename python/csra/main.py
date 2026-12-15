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
from csra.localization import _, detect_system_language, set_language
from csra.gui import CSRATaskBarIcon, show_settings_dialog, show_csra_menu
from csra.keyboard import CSRAKeyboardHook
from csra.java_access_bridge_reader import JavaAccessBridgeReader
from csra.pluginlang import MAX_ACTIONS_PER_EVENT, interpret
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

    def __init__(self, on_focus, on_result, on_progress, on_web_result=None):
        self.on_focus = on_focus
        self.on_result = on_result
        self.on_progress = on_progress
        self.on_web_result = on_web_result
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
            self._dispatch_focus_event(
                f"{role}: {value}",
                False,
                role,
                False,
            )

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
        self.sound_theme = default_sound_theme()
        self.keyboard_sound_theme = default_keyboard_sound_theme()
        self.addon_programs = []
        self.list_numbers = False
        self._last_progress = None
        self._closing = False
        self._cleanup_started = False
        self._startup_errors = []
        self._startup_deadline = 0.0
        self._startup_timer = None

    def on_focus_event(self, description, is_protected, role="element", editable=False):
        if self._closing:
            return
        self.focus_editable = bool(editable)
        self.focus_protected = bool(is_protected)
        self._last_progress = None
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
            wx.CallAfter(self._run_addon_focus_rules, role, bool(editable))

    def _run_addon_focus_rules(self, role, editable):
        if self._closing:
            return
        event = {"role": str(role)[:64], "editable": bool(editable), "protected": False}
        actions_executed = 0
        for addon in self.addon_programs:
            try:
                actions = interpret(addon["program"], event)
                for action in actions:
                    if actions_executed >= MAX_ACTIONS_PER_EVENT:
                        return
                    operation = action["operation"]
                    permissions = addon.get("permissions", ())
                    if operation == "say" and "speech.speak" in permissions:
                        self._speak(action["text"], interrupt=False)
                    elif (
                        operation == "sound"
                        and "sound.play" in permissions
                        and self.navigation_sounds
                        and self.sounds
                    ):
                        self.sounds.play_element(action["role"])
                    elif operation == "beep" and "sound.beep" in permissions:
                        self._beep()
                    actions_executed += 1
            except Exception as error:
                print(f"Error running CSRA add-on {addon['id']}: {error}")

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
        if self._closing or not self.progress_sounds or not self.sounds:
            return
        percentage = max(0, min(100, int(round(percentage))))
        if percentage == self._last_progress:
            return
        self._last_progress = percentage
        self.sounds.play_progress(percentage)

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
            self.sound_theme = general.get("sound_theme", general.get("tema_sonido", default_sound_theme()))
            self.keyboard_sound_theme = general.get(
                "keyboard_sound_theme", default_keyboard_sound_theme()
            )
            self.list_numbers = general.get("list_numbers", general.get("numeros_lista", False))
            self.sounds = SoundPlayer(
                self.sound_theme, self.keyboard_sound_theme
            )
            self.addon_programs = load_script_addons()

            self.core = UIAWorker(
                self.on_focus_event,
                self._on_navigate,
                lambda percentage: wx.CallAfter(self._on_progress, percentage),
                self._on_web_result,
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
                )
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
