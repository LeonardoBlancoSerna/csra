import ctypes
import re
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105

VK_CAPITAL = 0x14
VK_INSERT = 0x2D
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_SHIFT = 0x10
VK_SPACE = 0x20
VK_BACK = 0x08
VK_ESCAPE = 0x1B
VK_S = 0x53
VK_C = 0x43
VK_H = 0x48
VK_L = 0x4C
VK_I = 0x49
VK_E = 0x45
VK_W = 0x57
VK_G = 0x47
VK_U = 0x55
VK_P = 0x50
VK_R = 0x52
VK_DIGIT_FIRST = 0x31
VK_DIGIT_LAST = 0x36
VK_UP = 0x26
VK_DOWN = 0x28
VK_LEFT = 0x25
VK_RIGHT = 0x27

_GESTURE_MODIFIERS = {
    "capslock": "CapsLock", "insert": "Insert",
    "ctrl": "Control", "control": "Control",
    "alt": "Alt", "shift": "Shift",
    "win": "Windows", "windows": "Windows",
}
_GESTURE_KEYS = {
    "space": VK_SPACE, "enter": 0x0D, "escape": VK_ESCAPE,
    "tab": 0x09, "backspace": VK_BACK, "delete": 0x2E,
    "up": VK_UP, "down": VK_DOWN, "left": VK_LEFT, "right": VK_RIGHT,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
}
_GESTURE_MODIFIER_ORDER = ("CapsLock", "Insert", "Control", "Alt", "Shift", "Windows")


def normalize_gesture(gesture):
    """Normalize a single-key chord and return its ID, modifiers, and VK."""
    if not isinstance(gesture, str) or not gesture.strip():
        raise ValueError("Gesture must be a non-empty key chord")
    parts = [part.strip() for part in gesture.split("+")]
    if any(not part for part in parts):
        raise ValueError(f"Invalid gesture {gesture!r}")
    modifiers = set()
    key = None
    for part in parts:
        modifier = _GESTURE_MODIFIERS.get(part.casefold())
        if modifier:
            if modifier in modifiers:
                raise ValueError(f"Duplicate modifier in gesture {gesture!r}")
            modifiers.add(modifier)
        elif key is None:
            key = part
        else:
            raise ValueError("A gesture must contain exactly one non-modifier key")
    if key is None:
        raise ValueError("A gesture must include a non-modifier key")
    folded_key = key.casefold()
    if len(key) == 1 and key.isascii() and key.isalpha():
        key_name, virtual_key = key.upper(), ord(key.upper())
    elif re.fullmatch(r"[0-9]", key):
        key_name, virtual_key = key, ord(key)
    elif re.fullmatch(r"f(?:[1-9]|1[0-9]|2[0-4])", folded_key):
        number = int(folded_key[1:])
        key_name, virtual_key = f"F{number}", 0x70 + number - 1
    else:
        aliases = {"esc": "escape", "return": "enter", "pgup": "pageup", "pgdn": "pagedown"}
        folded_key = aliases.get(folded_key, folded_key)
        virtual_key = _GESTURE_KEYS.get(folded_key)
        if virtual_key is None:
            raise ValueError(f"Unsupported key {key!r} in gesture")
        key_name = next(name.title() for name, vk in _GESTURE_KEYS.items() if vk == virtual_key)
    ordered_modifiers = [name for name in _GESTURE_MODIFIER_ORDER if name in modifiers]
    canonical = "+".join((*ordered_modifiers, key_name))
    return canonical, frozenset(modifiers), virtual_key

LLKHF_INJECTED = 0x00000010
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.GetMessageW.restype = ctypes.c_int
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class CSRAKeyboardHook:
    def __init__(
        self,
        on_open_menu=None,
        on_silence=None,
        on_navigate=None,
        on_toggle_web_mode=None,
        on_navigate_web=None,
        is_web_mode_active=None,
        is_editing_active=None,
        on_typing=None,
        on_toggle_screen_review=None,
        on_gesture=None,
    ):
        self.on_open_menu = on_open_menu
        self.on_silence = on_silence
        self.on_navigate = on_navigate
        self.on_toggle_web_mode = on_toggle_web_mode
        self.on_toggle_screen_review = on_toggle_screen_review
        self.on_navigate_web = on_navigate_web
        self.is_web_mode_active = is_web_mode_active or (lambda: False)
        self.is_editing_active = is_editing_active or (lambda: False)
        self.on_typing = on_typing
        self.on_gesture = on_gesture

        self.caps_down = False
        self.caps_used_as_modifier = False
        self.insert_down = False
        self.insert_used_as_modifier = False
        self.menu_active = False
        self.last_caps_tap = 0.0
        self._menu_down = False
        self._direction_keys_down = set()
        self._web_keys_down = set()
        self._space_down = False
        self._review_down = False
        self._registered_gestures = {}
        self._gesture_lock = threading.RLock()
        self._gesture_keys_down = set()

        self.active = False
        self.hook_id = None
        # Asegurar _started para evitar AttributeError en start()
        if not hasattr(self, '_started'):
            self._started = threading.Event()

    def register_gesture(self, gesture, addon_id, command_id):
        canonical, modifiers, virtual_key = normalize_gesture(gesture)
        entry = (str(addon_id), str(command_id), canonical, modifiers, virtual_key)
        with self._gesture_lock:
            existing = self._registered_gestures.get(canonical)
            if existing is not None and existing[:2] != entry[:2]:
                raise ValueError(f"Gesture {canonical!r} is already assigned")
            self._registered_gestures[canonical] = entry
        return canonical

    def unregister_gesture(self, gesture):
        canonical, _modifiers, _virtual_key = normalize_gesture(gesture)
        with self._gesture_lock:
            self._registered_gestures.pop(canonical, None)

    def _matching_gesture(self, virtual_key):
        pressed = set()
        if self.caps_down:
            pressed.add("CapsLock")
        if self.insert_down:
            pressed.add("Insert")
        for name, vk in (
            ("Control", VK_CONTROL), ("Alt", VK_MENU), ("Shift", VK_SHIFT),
        ):
            if user32.GetAsyncKeyState(vk) & 0x8000:
                pressed.add(name)
        if any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (VK_LWIN, VK_RWIN)):
            pressed.add("Windows")
        with self._gesture_lock:
            for entry in self._registered_gestures.values():
                if entry[4] == virtual_key and entry[3] == pressed:
                    return entry
        return None

        self.hook_id = None
        self.hook_proc_ref = None
        self.thread = None
        self.thread_id = None
        self.active = False
        self._started = threading.Event()
        self._startup_error = None

    def _hook_proc(self, nCode, wParam, lParam):
        if nCode < 0:
            return user32.CallNextHookEx(self.hook_id, nCode, wParam, lParam)

        p_kbd = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        vk = p_kbd.vkCode
        flags = p_kbd.flags
        is_injected = bool(flags & LLKHF_INJECTED)

        if is_injected:
            return user32.CallNextHookEx(self.hook_id, nCode, wParam, lParam)

        is_keydown = wParam in (WM_KEYDOWN, WM_SYSKEYDOWN)
        is_keyup = wParam in (WM_KEYUP, WM_SYSKEYUP)
        if is_keyup:
            self._gesture_keys_down.discard(vk)

        if self.menu_active:
            if vk == VK_CAPITAL and is_keyup:
                self.caps_down = False
                self.caps_used_as_modifier = True
                self.last_caps_tap = 0.0
            elif vk == VK_INSERT and is_keyup:
                self.insert_down = False
                self.insert_used_as_modifier = True
            elif vk == VK_C and is_keyup:
                self._menu_down = False
            elif vk == VK_R and is_keyup:
                self._review_down = False
            return user32.CallNextHookEx(self.hook_id, nCode, wParam, lParam)

        if vk in (VK_CONTROL, VK_LCONTROL, VK_RCONTROL):
            if is_keydown and self.on_silence:
                try:
                    self.on_silence()
                except Exception as error:
                    print("Error silencing speech:", error)
            return user32.CallNextHookEx(self.hook_id, nCode, wParam, lParam)

        if vk == VK_CAPITAL:
            if is_keydown:
                if not self.caps_down:
                    self.caps_down = True
                    self.caps_used_as_modifier = False
                return 1
            elif is_keyup:
                self.caps_down = False
                if not self.caps_used_as_modifier:
                    now = time.time()
                    if now - self.last_caps_tap <= 0.40:
                        self.last_caps_tap = 0.0
                        user32.keybd_event(VK_CAPITAL, 0x45, KEYEVENTF_EXTENDEDKEY, 0)
                        user32.keybd_event(VK_CAPITAL, 0x45, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
                    else:
                        self.last_caps_tap = now
                else:
                    self.last_caps_tap = 0.0
                return 1

        if vk == VK_INSERT:
            if is_keydown:
                if not self.insert_down:
                    self.insert_down = True
                    self.insert_used_as_modifier = False
                return 1

        if is_keydown and vk not in self._gesture_keys_down:
            gesture = self._matching_gesture(vk)
            if gesture is not None:
                addon_id, command_id, canonical, modifiers, _virtual_key = gesture
                self._gesture_keys_down.add(vk)
                if "CapsLock" in modifiers:
                    self.caps_used_as_modifier = True
                if "Insert" in modifiers:
                    self.insert_used_as_modifier = True
                if self.on_gesture:
                    try:
                        self.on_gesture(addon_id, command_id, canonical)
                    except Exception as error:
                        print("Error dispatching CSRA Script gesture:", error)
                return 1
            elif is_keyup:
                self.insert_down = False
                if not self.insert_used_as_modifier:
                    user32.keybd_event(VK_INSERT, 0x52, KEYEVENTF_EXTENDEDKEY, 0)
                    user32.keybd_event(VK_INSERT, 0x52, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
                return 1

        if vk == VK_C and is_keyup:
            self._menu_down = False
        if vk == VK_SPACE and is_keyup:
            self._space_down = False
        if vk == VK_R and is_keyup:
            self._review_down = False
        if vk in (VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT) and is_keyup:
            self._direction_keys_down.discard(vk)

        is_csra_modifier = self.caps_down or self.insert_down
        if is_csra_modifier:
            directions = {
                VK_UP: "parent",
                VK_DOWN: "child",
                VK_LEFT: "previous",
                VK_RIGHT: "next",
            }
            if vk == VK_C:
                if is_keydown:
                    if self.caps_down:
                        self.caps_used_as_modifier = True
                    if self.insert_down:
                        self.insert_used_as_modifier = True
                    if not self._menu_down and self.on_open_menu:
                        try:
                            self.on_open_menu()
                        except Exception as error:
                            print("Error opening CSRA menu:", error)
                    self._menu_down = True
                return 1
            if vk == VK_SPACE:
                if is_keydown:
                    if not self._space_down and self.on_toggle_web_mode:
                        try:
                            self.on_toggle_web_mode()
                        except Exception as error:
                            print("Error toggling web mode:", error)
                    self._space_down = True
                    if self.caps_down:
                        self.caps_used_as_modifier = True
                    if self.insert_down:
                        self.insert_used_as_modifier = True
                return 1
            if vk == VK_R:
                if is_keydown:
                    if not self._review_down and self.on_toggle_screen_review:
                        try:
                            self.on_toggle_screen_review()
                        except Exception as error:
                            print("Error toggling screen review:", error)
                    self._review_down = True
                    if self.caps_down:
                        self.caps_used_as_modifier = True
                    if self.insert_down:
                        self.insert_used_as_modifier = True
                return 1
            if vk in directions:
                if is_keydown:
                    if self.caps_down:
                        self.caps_used_as_modifier = True
                    if self.insert_down:
                        self.insert_used_as_modifier = True
                    if vk not in self._direction_keys_down and self.on_navigate:
                        try:
                            self.on_navigate(directions[vk])
                        except Exception as error:
                            print("Error requesting navigation:", error)
                    self._direction_keys_down.add(vk)
                return 1

        if is_keyup:
            self._web_keys_down.discard(vk)

        try:
            web_active = self.is_web_mode_active()
            editing = self.is_editing_active()
        except Exception as error:
            print("Error reading web mode state:", error)
            web_active = False
            editing = True

        if web_active and not editing:
            web_keys = {
                VK_H: "h", VK_L: "l", VK_I: "i", VK_E: "e", VK_W: "w",
                VK_G: "g", VK_U: "u", VK_S: "s", VK_C: "c", VK_P: "p",
            }
            if vk == VK_ESCAPE:
                if is_keydown and vk not in self._web_keys_down and self.on_toggle_web_mode:
                    self.on_toggle_web_mode()
                if is_keydown:
                    self._web_keys_down.add(vk)
                return 1
            if VK_DIGIT_FIRST <= vk <= VK_DIGIT_LAST:
                if is_keydown:
                    if vk not in self._web_keys_down and self.on_navigate_web:
                        backward = bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
                        self.on_navigate_web(str(vk - VK_DIGIT_FIRST + 1), backward)
                    self._web_keys_down.add(vk)
                return 1
            if vk in web_keys:
                if is_keydown:
                    if vk not in self._web_keys_down and self.on_navigate_web:
                        backward = bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
                        self.on_navigate_web(web_keys[vk], backward)
                    self._web_keys_down.add(vk)
                return 1

        modifier_for_typing = any(
            user32.GetAsyncKeyState(key) & 0x8000
            for key in (VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)
        )
        if is_keydown and self.on_typing and not (
            self.caps_down or self.insert_down or modifier_for_typing
        ):
            typing_type = None
            if vk == VK_SPACE:
                typing_type = "space"
            elif vk == VK_BACK:
                typing_type = "delete"
            elif 0x41 <= vk <= 0x5A:
                typing_type = "letter"
            elif 0x30 <= vk <= 0x39 or 0x60 <= vk <= 0x69:
                typing_type = "number"
            elif 0xBA <= vk <= 0xC0 or 0xDB <= vk <= 0xDF:
                typing_type = "key"
            if typing_type:
                try:
                    self.on_typing(typing_type)
                except Exception as error:
                    print("Error playing typing sound:", error)

        return user32.CallNextHookEx(self.hook_id, nCode, wParam, lParam)

    def start(self):
        if self.active:
            return
        self._started.clear()
        self._startup_error = None
        self.active = True
        self.thread = threading.Thread(target=self._thread_loop, daemon=True)
        self.thread.start()
        if not self._started.wait(timeout=3.0):
            self.stop()
            raise RuntimeError("Timed out starting the keyboard hook")
        if self._startup_error:
            error = self._startup_error
            self.stop()
            raise RuntimeError(error)

    def _thread_loop(self):
        self.thread_id = kernel32.GetCurrentThreadId()
        self.hook_proc_ref = HOOKPROC(self._hook_proc)
        hmod = kernel32.GetModuleHandleW(None)
        self.hook_id = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.hook_proc_ref, hmod, 0)
        if not self.hook_id:
            self._startup_error = f"Error installing keyboard hook: {ctypes.get_last_error()}"
            self.active = False
            self._started.set()
            return

        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._started.set()
        try:
            while self.active:
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self.hook_id:
                if not user32.UnhookWindowsHookEx(self.hook_id):
                    print("Error removing keyboard hook:", ctypes.get_last_error())
                self.hook_id = None
            self.thread_id = None
            self.hook_proc_ref = None
            self.active = False

    def stop(self):
        if not self.thread:
            return
        self.active = False
        if self.thread_id:
            WM_QUIT = 0x0012
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        if self.thread.is_alive():
            self.thread.join(timeout=3.0)
        if self.thread.is_alive():
            raise RuntimeError("Keyboard hook thread did not stop in time")
        self.thread = None

    # compatibility aliases
    iniciar = start
    detener = stop
