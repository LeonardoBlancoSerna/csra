import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from csra.gui import mostrar_menu_csra, wx


class CSRAMenuTests(unittest.TestCase):
    def test_menu_uses_keyboard_choice_dialog_and_opens_settings(self):
        dialog = Mock()
        dialog.ShowModal.return_value = wx.ID_OK
        dialog.GetSelection.return_value = 0
        open_settings = Mock()
        exit_reader = Mock()

        with patch("csra.gui.wx.SingleChoiceDialog", return_value=dialog) as factory:
            mostrar_menu_csra(object(), open_settings, exit_reader)

        factory.assert_called_once()
        dialog.SetSelection.assert_called_once_with(0)
        dialog.Destroy.assert_called_once_with()
        open_settings.assert_called_once_with()
        exit_reader.assert_not_called()

    def test_cancelled_menu_does_not_run_an_action(self):
        dialog = Mock()
        dialog.ShowModal.return_value = wx.ID_CANCEL
        open_settings = Mock()
        exit_reader = Mock()

        with patch("csra.gui.wx.SingleChoiceDialog", return_value=dialog):
            mostrar_menu_csra(object(), open_settings, exit_reader)

        open_settings.assert_not_called()
        exit_reader.assert_not_called()
        dialog.Destroy.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
