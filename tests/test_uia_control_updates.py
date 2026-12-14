import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.main import UIAWorker


class FocusedControlUpdateTests(unittest.TestCase):
    def test_worker_uses_first_control_value_as_baseline_then_announces_changes(self):
        announcements = []
        worker = UIAWorker(
            on_focus=lambda *args: announcements.append(args),
            on_result=None,
            on_progress=None,
        )

        class FakeCore:
            updates = [
                ("20 (20%)", "slider"),
                ("20 (20%)", "slider"),
                ("30 (30%)", "slider"),
            ]

            def get_focused_control_update(self):
                return self.updates.pop(0)

        core = FakeCore()
        with patch("csra.main.wx.CallAfter", side_effect=lambda callback, *args: callback(*args)):
            worker._update_focused_control(core)
            worker._update_focused_control(core)
            worker._update_focused_control(core)

        self.assertEqual(
            announcements,
            [("slider: 30 (30%)", False, "slider", False)],
        )

    def test_worker_announces_combo_box_selection_changes(self):
        announcements = []
        worker = UIAWorker(
            on_focus=lambda *args: announcements.append(args),
            on_result=None,
            on_progress=None,
        )

        class FakeCore:
            updates = [
                ("Primera opción", "combobox"),
                ("Segunda opción", "combobox"),
            ]

            def get_focused_control_update(self):
                return self.updates.pop(0)

        core = FakeCore()
        with patch("csra.main.wx.CallAfter", side_effect=lambda callback, *args: callback(*args)):
            worker._update_focused_control(core)
            worker._update_focused_control(core)

        self.assertEqual(
            announcements,
            [("combobox: Segunda opción", False, "combobox", False)],
        )

    def test_worker_does_not_announce_values_for_protected_focus(self):
        announcements = []
        worker = UIAWorker(
            on_focus=lambda *args: announcements.append(args),
            on_result=None,
            on_progress=None,
        )

        class FakeCore:
            updates = [("0", "slider"), ("1", "slider")]

            def get_focused_control_update(self):
                return self.updates.pop(0)

        core = FakeCore()
        worker._update_focused_control(core)
        worker._dispatch_focus_event("protected field", True, "edit", True)
        with patch("csra.main.wx.CallAfter", side_effect=lambda callback, *args: callback(*args)):
            worker._update_focused_control(core)

        self.assertEqual(announcements, [("protected field", True, "edit", True)])


if __name__ == "__main__":
    unittest.main()
