import unittest
from unittest.mock import Mock

from esim_backend import CardError, Lpac
from manager import Manager
from unittest.mock import patch


class Modem:
    def __init__(self, enabled):
        self.enabled = enabled
        self.current = "A"
        self.writes = []

    def command(self, command, *args, **kwargs):
        if command == "AT+CGMM":
            return "-CNV"
        if command == "AT+QNETDEVCTL?":
            return "3,1" if self.enabled else "2,0"
        if command == "AT+QCCID":
            return self.current
        assert command in ("AT+QNETDEVCTL=1,3,1", "AT+QNETDEVCTL=1,2,0")
        self.enabled = command.endswith("3,1")
        self.writes.append(self.enabled)


class CellularTest(unittest.TestCase):
    def setUp(self):
        self.card = Modem(True)
        self.backend = Lpac("lpac", None)
        self.backend.snapshot = lambda card: ("eid", [
            {"iccid": item, "profileState": "enabled" if card.current == item else "disabled"}
            for item in ("A", "B")])

        def enable(card, *args):
            self.assertFalse(card.enabled)
            self.assertEqual(args, ("profile", "enable", "B", "1"))
            card.current = "B"
        self.backend.run = Mock(side_effect=enable)

    def change(self, target, expected):
        return self.backend.change_cellular(self.card, "eid", target, "A", expected)

    def test_off_then_on_same_profile(self):
        self.assertFalse(self.change("A", True)[1])
        self.assertTrue(self.change("A", False)[1])
        self.assertEqual(self.card.writes, [False, True])
        self.backend.run.assert_not_called()

    def test_switch_after_disconnect_and_before_dial(self):
        self.assertTrue(self.change("B", True)[1])
        self.assertEqual(self.card.writes, [False, True])
        self.assertEqual(self.card.current, "B")

    def test_select_different_profile_from_all_off(self):
        self.card.enabled = False
        self.assertTrue(self.change("B", False)[1])
        self.assertEqual(self.card.writes, [True])

    def test_failed_switch_leaves_data_off(self):
        self.backend.run.side_effect = CardError("switch failed")
        with self.assertRaises(CardError):
            self.change("B", True)
        self.assertEqual(self.card.writes, [False])

    def test_stale_click_does_not_write(self):
        with self.assertRaises(CardError):
            self.change("B", False)
        self.assertFalse(self.card.writes)

    def test_confirmation_precedes_device_changes(self):
        ui = Mock(busy=False, data_enabled=True)
        ui.profiles = self.backend.snapshot(self.card)[1]
        with patch("manager.messagebox.askyesno", return_value=False) as prompt:
            Manager.toggle_data(ui, ui.profiles[1])
            prompt.assert_called_once()
            ui.start.assert_not_called()
        with patch("manager.messagebox.askyesno", return_value=True):
            Manager.toggle_data(ui, ui.profiles[1])
            ui.start.assert_called_once()
