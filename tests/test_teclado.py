import ctypes
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.keyboard import (
    CSRAKeyboardHook,
    HOOKPROC,
    KBDLLHOOKSTRUCT,
    VK_H,
    VK_INSERT,
    VK_CAPITAL,
    VK_UP,
    VK_RIGHT,
    VK_R,
    VK_SPACE,
    WM_KEYDOWN,
    WM_KEYUP,
)


class KeyboardHookTests(unittest.TestCase):
    def _send(self, hook, vk, message):
        event = KBDLLHOOKSTRUCT(vkCode=vk, flags=0)
        return hook._hook_proc(0, message, ctypes.byref(event))

    def test_hook_callback_uses_pointer_sized_result(self):
        self.assertEqual(HOOKPROC._restype_, ctypes.c_ssize_t)

    def test_navigation_does_not_repeat_while_key_is_held(self):
        directions = []
        hook = CSRAKeyboardHook(on_navigate=directions.append)
        with patch("csra.keyboard.user32.CallNextHookEx", return_value=0):
            self._send(hook, VK_INSERT, WM_KEYDOWN)
            self._send(hook, VK_RIGHT, WM_KEYDOWN)
            self._send(hook, VK_RIGHT, WM_KEYDOWN)
            self._send(hook, VK_RIGHT, WM_KEYUP)
            self._send(hook, VK_INSERT, WM_KEYUP)
        self.assertEqual(directions, ["next"])

    def test_modifier_space_toggles_web_mode_once_on_key_repeat(self):
        toggles = []
        hook = CSRAKeyboardHook(on_toggle_web_mode=lambda: toggles.append(True))
        with patch("csra.keyboard.user32.CallNextHookEx", return_value=0):
            self._send(hook, VK_INSERT, WM_KEYDOWN)
            first = self._send(hook, VK_SPACE, WM_KEYDOWN)
            self._send(hook, VK_SPACE, WM_KEYDOWN)
        self.assertEqual(toggles, [True])
        self.assertEqual(first, 1)

    def test_modifier_r_toggles_screen_review_once_on_key_repeat(self):
        toggles = []
        hook = CSRAKeyboardHook(
            on_toggle_screen_review=lambda: toggles.append(True)
        )
        with patch("csra.keyboard.user32.CallNextHookEx", return_value=0):
            self._send(hook, VK_INSERT, WM_KEYDOWN)
            first = self._send(hook, VK_R, WM_KEYDOWN)
            self._send(hook, VK_R, WM_KEYDOWN)
            self._send(hook, VK_R, WM_KEYUP)
            self._send(hook, VK_INSERT, WM_KEYUP)
        self.assertEqual(toggles, [True])
        self.assertEqual(first, 1)

    def test_web_shortcut_searches_backwards_when_shift_is_down(self):
        searches = []
        hook = CSRAKeyboardHook(
            on_navigate_web=lambda key, backward: searches.append((key, backward)),
            is_web_mode_active=lambda: True,
            is_editing_active=lambda: False,
        )
        with patch("csra.keyboard.user32.GetAsyncKeyState", return_value=0x8000):
            with patch("csra.keyboard.user32.CallNextHookEx", return_value=0):
                result = self._send(hook, VK_H, WM_KEYDOWN)
        self.assertEqual(searches, [("h", True)])
        self.assertEqual(result, 1)

    def test_web_shortcut_does_not_intercept_edit_fields(self):
        searches = []
        hook = CSRAKeyboardHook(
            on_navigate_web=lambda *args: searches.append(args),
            is_web_mode_active=lambda: True,
            is_editing_active=lambda: True,
        )
        with patch("csra.keyboard.user32.CallNextHookEx", return_value=42):
            result = self._send(hook, VK_H, WM_KEYDOWN)
        self.assertEqual(searches, [])
        self.assertEqual(result, 42)

    def test_typing_callback_reports_a_kind_without_forwarding_text(self):
        events = []
        hook = CSRAKeyboardHook(on_typing=events.append)
        with patch("csra.keyboard.user32.GetAsyncKeyState", return_value=0):
            with patch("csra.keyboard.user32.CallNextHookEx", return_value=0):
                self._send(hook, VK_H, WM_KEYDOWN)
        self.assertEqual(events, ["letter"])

    def test_typing_callback_distinguishes_numbers_from_letters(self):
        events = []
        hook = CSRAKeyboardHook(on_typing=events.append)
        with patch("csra.keyboard.user32.GetAsyncKeyState", return_value=0):
            with patch("csra.keyboard.user32.CallNextHookEx", return_value=0):
                self._send(hook, 0x31, WM_KEYDOWN)
        self.assertEqual(events, ["number"])

    def test_menu_mode_passes_arrows_through_even_while_modifier_is_held(self):
        directions = []
        hook = CSRAKeyboardHook(on_navigate=directions.append)
        hook.menu_active = True
        hook.caps_down = True

        with patch("csra.keyboard.user32.CallNextHookEx", return_value=42):
            result = self._send(hook, VK_UP, WM_KEYDOWN)

        self.assertEqual(result, 42)
        self.assertEqual(directions, [])

    def test_menu_mode_clears_modifier_state_when_caps_lock_is_released(self):
        hook = CSRAKeyboardHook()
        hook.menu_active = True
        hook.caps_down = True

        with patch("csra.keyboard.user32.CallNextHookEx", return_value=0):
            self._send(hook, VK_CAPITAL, WM_KEYUP)

        self.assertFalse(hook.caps_down)


if __name__ == "__main__":
    unittest.main()
