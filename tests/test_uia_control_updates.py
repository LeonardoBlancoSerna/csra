import os
import sys
import unittest
from unittest.mock import Mock, patch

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
        with patch("csra.main.wx.CallAfter", side_effect=lambda callback, *args: callback(*args)):
            worker._dispatch_focus_event("protected field", True, "edit", True)
            worker._update_focused_control(core)

        self.assertEqual(announcements, [("protected field", True, "edit", True)])

    def test_worker_preserves_optional_provider_startup_errors_for_the_ui(self):
        worker = UIAWorker(
            on_focus=lambda *_args: None,
            on_result=None,
            on_progress=None,
        )
        worker._queue.put(("stop", (), None, None))
        jab_reader = Mock()
        jab_reader.start.side_effect = RuntimeError("JAB DLL missing")
        core = Mock()
        core.start_msaa_listener.side_effect = RuntimeError("hook denied")

        with patch(
            "csra.main.JavaAccessBridgeReader", return_value=jab_reader
        ), patch("csra.main.CSRACore", return_value=core):
            worker._run()

        self.assertEqual(
            worker.startup_warnings,
            [
                "Could not start Java Access Bridge reader: JAB DLL missing",
                "Could not start MSAA event monitor: hook denied",
            ],
        )
        jab_reader.stop.assert_called_once_with()
        core.stop_focus_listener.assert_called_once_with()

    def test_worker_does_not_run_uia_navigation_on_a_jab_owned_window(self):
        announcements = []
        worker = UIAWorker(
            on_focus=lambda *_args: None,
            on_result=lambda *args: announcements.append(args),
            on_progress=None,
        )
        worker._queue.put(("navigate_parent", (), None, None))
        worker._queue.put(("stop", (), None, None))
        jab_reader = Mock()
        core = Mock()
        core.foreground_is_java_access_bridge.return_value = True

        with patch(
            "csra.main.JavaAccessBridgeReader", return_value=jab_reader
        ), patch("csra.main.CSRACore", return_value=core), patch(
            "csra.main.wx.CallAfter", side_effect=lambda callback, *args: callback(*args)
        ):
            worker._run()

        core.navigate_parent.assert_not_called()
        self.assertEqual(len(announcements), 1)
        self.assertIn("Java", announcements[0][0])
        self.assertIsNone(announcements[0][1])


if __name__ == "__main__":
    unittest.main()
