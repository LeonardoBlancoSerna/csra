import ctypes
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.java_access_bridge_reader import (
    _AccessibleContextInfo,
    JavaAccessBridgeReader,
    describe_accessible_context,
    find_jab_dll,
)


class JavaAccessBridgeReaderTests(unittest.TestCase):
    def test_password_role_never_uses_the_accessible_name(self):
        info = _AccessibleContextInfo()
        info.name = "Sensitive password value"
        info.role_en_US = "password text"
        info.states_en_US = "editable,focusable,focused"

        announcement, protected, role, editable = describe_accessible_context(info)

        self.assertEqual(announcement, "protected Java field")
        self.assertTrue(protected)
        self.assertEqual(role, "edit")
        self.assertTrue(editable)
        self.assertNotIn("Sensitive password value", announcement)

    def test_protected_state_never_uses_the_accessible_name(self):
        info = _AccessibleContextInfo()
        info.name = "Sensitive field value"
        info.role_en_US = "text"
        info.states_en_US = "editable,protected"

        announcement, protected, _role, _editable = describe_accessible_context(info)

        self.assertEqual(announcement, "protected Java field")
        self.assertTrue(protected)
        self.assertNotIn("Sensitive field value", announcement)

    def test_regular_focus_uses_name_role_and_safe_states(self):
        info = _AccessibleContextInfo()
        info.name = "Save"
        info.role_en_US = "push button"
        info.states_en_US = "enabled,focusable,focused"

        self.assertEqual(
            describe_accessible_context(info),
            ("Save button", False, "button", False),
        )

    def test_focus_polling_reads_only_the_foreground_java_window(self):
        class FakeBridge:
            @staticmethod
            def getAccessibleContextWithFocus(hwnd, vm_id, source):
                ctypes.cast(
                    vm_id, ctypes.POINTER(ctypes.c_long)
                ).contents.value = 42
                ctypes.cast(
                    source, ctypes.POINTER(ctypes.c_int64)
                ).contents.value = 99
                return True

        reader = JavaAccessBridgeReader(Mock())
        reader._java_windows = {123}
        reader._foreground_window = Mock(return_value=123)
        reader._dll = FakeBridge()
        reader._read_and_announce = Mock(return_value=True)

        reader._poll_focused_java_window()

        reader._read_and_announce.assert_called_once_with(42, 99)

    def test_focus_polling_ignores_background_java_windows(self):
        reader = JavaAccessBridgeReader(Mock())
        reader._java_windows = {123}
        reader._foreground_window = Mock(return_value=456)
        reader._dll = Mock()
        reader._clear_focus_references = Mock()

        reader._poll_focused_java_window()

        reader._dll.getAccessibleContextWithFocus.assert_not_called()
        reader._clear_focus_references.assert_called_once_with()

    def test_jab_dll_override_is_resolved_first(self):
        with tempfile.TemporaryDirectory() as directory:
            dll = Path(directory) / "bridge.dll"
            dll.touch()
            with patch.dict(os.environ, {"CSRA_JAB_DLL": str(dll)}):
                self.assertEqual(find_jab_dll(), dll.resolve())


if __name__ == "__main__":
    unittest.main()
