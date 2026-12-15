"""Focus announcements from the Windows Java Access Bridge."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import queue
import shutil
import sys
import threading
import time

from csra.java_access_bridge import is_bridge_enabled


_JOBJECT64 = ctypes.c_int64
_MAX_QUEUED_EVENTS = 256
_PUMP_INTERVAL = 0.02
_WINDOW_SCAN_INTERVAL = 0.5
_FOCUS_POLL_INTERVAL = 0.15
_WM_QUIT = 0x0012
_PM_REMOVE = 0x0001
_GA_ROOT = 2
_JAB_ROLES = {
    "password text": "edit",
    "text": "edit",
    "push button": "button",
    "toggle button": "toggle button",
    "check box": "checkbox",
    "radio button": "radio button",
    "combo box": "combobox",
    "list item": "list item",
    "page tab": "tab",
    "page tab list": "tab list",
    "popup menu": "menu",
    "menu item": "menu item",
    "progress bar": "progress bar",
    "scroll bar": "scroll bar",
    "column header": "column header",
    "row header": "row header",
    "hyperlink": "link",
    "group box": "group",
    "spin box": "spin button",
}


def _dll_candidates():
    override = os.environ.get("CSRA_JAB_DLL")
    if override:
        yield Path(override)

    filenames = ("WindowsAccessBridge-64.dll", "windowsaccessbridge.dll")
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        for filename in filenames:
            yield Path(java_home) / "bin" / filename

    java_executable = shutil.which("java")
    if java_executable:
        for filename in filenames:
            yield Path(java_executable).resolve().parent / filename

    executable_dir = Path(sys.executable).resolve().parent
    package_dir = Path(__file__).resolve().parent
    for directory in (executable_dir, executable_dir / "csra", package_dir):
        for filename in filenames:
            yield directory / filename


def find_jab_dll():
    seen = set()
    for candidate in _dll_candidates():
        try:
            candidate = candidate.resolve()
        except OSError:
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_file():
            return candidate
    return None


class _AccessibleContextInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_wchar * 1024),
        ("description", ctypes.c_wchar * 1024),
        ("role", ctypes.c_wchar * 256),
        ("role_en_US", ctypes.c_wchar * 256),
        ("states", ctypes.c_wchar * 256),
        ("states_en_US", ctypes.c_wchar * 256),
        ("indexInParent", ctypes.c_int),
        ("childrenCount", ctypes.c_int),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("accessibleComponent", wintypes.BOOL),
        ("accessibleAction", wintypes.BOOL),
        ("accessibleSelection", wintypes.BOOL),
        ("accessibleText", wintypes.BOOL),
        ("accessibleValue", wintypes.BOOL),
    ]


_FocusGainedCallback = ctypes.CFUNCTYPE(
    None, ctypes.c_long, _JOBJECT64, _JOBJECT64
)
_EnumWindowsCallback = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
) if hasattr(ctypes, "WINFUNCTYPE") else ctypes.CFUNCTYPE(
    wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
)


def describe_accessible_context(info):
    role_name = (info.role_en_US or info.role or "element").strip().lower()
    role = _JAB_ROLES.get(role_name, role_name[:128] or "element")
    states = {
        state.strip().lower()
        for state in (info.states_en_US or info.states or "").split(",")
        if state.strip()
    }
    protected = role_name == "password text" or "protected" in states
    editable = "editable" in states or role == "edit"
    if protected:
        return "protected Java field", True, role, editable

    parts = []
    name = (info.name or "").strip()
    if name:
        parts.append(name[:256])
    if role:
        parts.append(role)
    for state, label in (
        ("checked", "checked"),
        ("selected", "selected"),
        ("expanded", "expanded"),
        ("collapsed", "collapsed"),
    ):
        if state in states:
            parts.append(label)
    return " ".join(parts), False, role, editable


class JavaAccessBridgeReader:
    """Runs JAB's Windows message pump away from the wx and UIA threads."""

    def __init__(self, on_focus):
        self.on_focus = on_focus
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._pending_events = queue.Queue(maxsize=_MAX_QUEUED_EVENTS)
        self._thread = None
        self._thread_id = None
        self._error = None
        self._java_windows = set()
        self._last_focus = {}
        self._active_java_window = None
        self._dll = None
        self._focus_callback = None
        self._mark_window = None
        self._release_window = None

    def start(self):
        if not is_bridge_enabled():
            return False
        dll_path = find_jab_dll()
        if dll_path is None:
            raise RuntimeError(
                "Java Access Bridge is enabled, but its 64-bit DLL was not found. "
                "Set CSRA_JAB_DLL to WindowsAccessBridge-64.dll."
            )

        from csra.csra_core import (
            mark_java_access_bridge_window,
            release_java_access_bridge_window,
        )

        self._mark_window = mark_java_access_bridge_window
        self._release_window = release_java_access_bridge_window
        self._thread = threading.Thread(
            target=self._run,
            args=(dll_path,),
            name="CSRA-Java-Access-Bridge",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout=10):
            self.stop()
            raise RuntimeError("Timed out starting Java Access Bridge")
        if self._error:
            raise RuntimeError(self._error)
        return True

    def stop(self):
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout=5)
        if self._thread.is_alive():
            raise RuntimeError("Java Access Bridge did not stop within 5 seconds")
        self._thread = None

    def _run(self, dll_path):
        try:
            self._dll = ctypes.CDLL(str(dll_path))
            self._configure_dll()
            self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
            self._dll.Windows_run()
            self._focus_callback = _FocusGainedCallback(self._on_focus_gained)
            self._set_callback("setFocusGainedFP", self._focus_callback)
            self._ready.set()
            next_scan = 0.0
            next_focus_poll = 0.0
            while not self._stop.is_set():
                self._pump_messages()
                self._drain_events()
                now = time.monotonic()
                if now >= next_scan:
                    self._scan_java_windows()
                    next_scan = now + _WINDOW_SCAN_INTERVAL
                if now >= next_focus_poll:
                    self._poll_focused_java_window()
                    next_focus_poll = now + _FOCUS_POLL_INTERVAL
                self._stop.wait(_PUMP_INTERVAL)
        except Exception as error:
            self._error = f"Could not run Java Access Bridge: {error}"
        finally:
            try:
                if self._dll is not None and self._focus_callback is not None:
                    self._set_callback("setFocusGainedFP", None)
            except Exception as error:
                print(f"Could not unregister Java Access Bridge callback: {error}")
            self._drain_events()
            self._clear_focus_references()
            for hwnd in self._java_windows:
                try:
                    self._release_window(hwnd)
                except Exception as error:
                    print(f"Could not release Java provider window: {error}")
            self._java_windows.clear()
            self._focus_callback = None
            self._dll = None
            self._ready.set()

    def _configure_dll(self):
        dll = self._dll
        dll.Windows_run.argtypes = []
        dll.Windows_run.restype = None
        dll.setFocusGainedFP.argtypes = [ctypes.c_void_p]
        dll.setFocusGainedFP.restype = None
        dll.releaseJavaObject.argtypes = [ctypes.c_long, _JOBJECT64]
        dll.releaseJavaObject.restype = None
        dll.getTopLevelObject.argtypes = [ctypes.c_long, _JOBJECT64]
        dll.getTopLevelObject.restype = _JOBJECT64
        dll.getHWNDFromAccessibleContext.argtypes = [ctypes.c_long, _JOBJECT64]
        dll.getHWNDFromAccessibleContext.restype = wintypes.HWND
        dll.getAccessibleContextInfo.argtypes = [
            ctypes.c_long,
            _JOBJECT64,
            ctypes.POINTER(_AccessibleContextInfo),
        ]
        dll.getAccessibleContextInfo.restype = wintypes.BOOL
        dll.isJavaWindow.argtypes = [wintypes.HWND]
        dll.isJavaWindow.restype = wintypes.BOOL
        dll.getAccessibleContextWithFocus.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(ctypes.c_long),
            ctypes.POINTER(_JOBJECT64),
        ]
        dll.getAccessibleContextWithFocus.restype = wintypes.BOOL
        dll.isSameObject.argtypes = [ctypes.c_long, _JOBJECT64, _JOBJECT64]
        dll.isSameObject.restype = wintypes.BOOL

        user32 = ctypes.windll.user32
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = wintypes.LPARAM
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.EnumWindows.argtypes = [_EnumWindowsCallback, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL

    def _set_callback(self, function_name, callback):
        pointer = ctypes.cast(callback, ctypes.c_void_p) if callback else None
        getattr(self._dll, function_name)(pointer)

    def _on_focus_gained(self, vm_id, event, source):
        try:
            self._pending_events.put_nowait((int(vm_id), int(source)))
        except queue.Full:
            self._release_object(vm_id, source)
        finally:
            self._release_object(vm_id, event)

    def _pump_messages(self):
        message = wintypes.MSG()
        user32 = ctypes.windll.user32
        while user32.PeekMessageW(
            ctypes.byref(message), None, 0, 0, _PM_REMOVE
        ):
            if message.message == _WM_QUIT:
                self._stop.set()
                break
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

    def _drain_events(self):
        while True:
            try:
                vm_id, source = self._pending_events.get_nowait()
            except queue.Empty:
                return
            try:
                retained = self._read_and_announce(vm_id, source)
            except Exception as error:
                print(f"Error reading Java accessible focus: {error}")
                retained = False
            if not retained:
                self._release_object(vm_id, source)

    def _scan_java_windows(self):
        windows = set()

        @_EnumWindowsCallback
        def collect(hwnd, _lparam):
            try:
                if self._dll.isJavaWindow(hwnd):
                    handle = self._handle_value(hwnd)
                    if handle:
                        windows.add(handle)
            except Exception as error:
                print(f"Could not identify Java window: {error}")
            return True

        ctypes.windll.user32.EnumWindows(collect, 0)
        for hwnd in windows:
            self._mark_window(hwnd)
        for hwnd in self._java_windows - windows:
            self._release_window(hwnd)
            self._release_focus_reference(hwnd)

        self._java_windows = windows

    def _read_and_announce(self, vm_id, source):
        info = _AccessibleContextInfo()
        if not self._dll.getAccessibleContextInfo(vm_id, source, ctypes.byref(info)):
            return False

        top_level = self._dll.getTopLevelObject(vm_id, source)
        if not top_level:
            return False
        try:
            hwnd = self._handle_value(
                self._dll.getHWNDFromAccessibleContext(vm_id, top_level)
            )
        finally:
            self._release_object(vm_id, top_level)
        if not hwnd:
            return False

        self._mark_window(hwnd)
        root_hwnd = self._root_window(hwnd)
        if root_hwnd != self._foreground_window():
            return False

        description, protected, role, editable = describe_accessible_context(info)
        if not description:
            return False

        previous = self._last_focus.get(hwnd)
        if previous and previous[0] == int(vm_id):
            if self._dll.isSameObject(
                int(vm_id), _JOBJECT64(int(source)), _JOBJECT64(previous[1])
            ):
                return False
        self._release_focus_reference(hwnd)
        self._last_focus[hwnd] = (int(vm_id), int(source))
        self.on_focus(description, protected, role, editable)
        return True

    def _poll_focused_java_window(self):
        foreground = self._foreground_window()
        if foreground not in self._java_windows:
            self._clear_focus_references()
            return
        if (
            self._active_java_window is not None
            and self._active_java_window != foreground
        ):
            self._release_focus_reference(self._active_java_window)
        self._active_java_window = foreground
        vm_id = ctypes.c_long()
        source = _JOBJECT64()
        if not self._dll.getAccessibleContextWithFocus(
            wintypes.HWND(foreground),
            ctypes.byref(vm_id),
            ctypes.byref(source),
        ):
            return
        retained = False
        try:
            retained = self._read_and_announce(vm_id.value, source.value)
        except Exception as error:
            print(f"Error polling Java accessible focus: {error}")
        if not retained:
            self._release_object(vm_id.value, source.value)

    def _release_focus_reference(self, hwnd):
        previous = self._last_focus.pop(hwnd, None)
        if previous:
            self._release_object(previous[0], previous[1])

    def _clear_focus_references(self):
        for hwnd in tuple(self._last_focus):
            self._release_focus_reference(hwnd)
        self._active_java_window = None

    def _release_object(self, vm_id, context):
        if context and self._dll is not None:
            self._dll.releaseJavaObject(int(vm_id), _JOBJECT64(int(context)))

    @staticmethod
    def _handle_value(hwnd):
        if not hwnd:
            return 0
        return int(hwnd if isinstance(hwnd, int) else hwnd.value or 0)

    @staticmethod
    def _root_window(hwnd):
        root = ctypes.windll.user32.GetAncestor(wintypes.HWND(hwnd), _GA_ROOT)
        return JavaAccessBridgeReader._handle_value(root) or hwnd

    @staticmethod
    def _foreground_window():
        foreground = ctypes.windll.user32.GetForegroundWindow()
        if not foreground:
            return 0
        root = ctypes.windll.user32.GetAncestor(foreground, _GA_ROOT)
        return JavaAccessBridgeReader._handle_value(root or foreground)
