import unittest
from unittest.mock import Mock

from esim_backend import CardError, Lpac, cellular_status, signal_text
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

    def test_recovery_only_retries_same_disconnected_automatic_profile(self):
        card = Mock(current="A")
        card.command.side_effect = ["-CNV", "A", "3,0", CardError("no address"), None, None, "3,1"]
        with patch("esim_backend.time.sleep"):
            self.backend.recover_data(card, "eid", "A")
        writes = [c.args[0] for c in card.command.call_args_list if "QNETDEVCTL=" in c.args[0]]
        self.assertEqual(writes, ["AT+QNETDEVCTL=1,0,0", "AT+QNETDEVCTL=1,3,1"])
        self.backend.run.assert_not_called()

    def test_recovery_never_modifies_changed_or_disabled_profile(self):
        for replies in (["2,0"], ["3,1", "192.0.2.5,255.255.255.0"], ["1,0", CardError("no address")],
                        ["3,0", "192.0.2.5,255.255.255.0"]):
            card = Mock(current="A")
            card.command.side_effect = ["-CNV", "A", *replies]
            self.backend.recover_data(card, "eid", "A")
            self.assertFalse(any("QNETDEVCTL=" in c.args[0] for c in card.command.call_args_list))
        with self.assertRaises(CardError):
            self.backend.recover_data(self.card, "other", "A")
        with self.assertRaises(CardError):
            self.backend.recover_data(self.card, "eid", "B")
        self.assertFalse(self.card.writes)

    def test_recovery_restores_auto_dial_on_timeout(self):
        card = Mock(current="A")
        card.command.side_effect = ["-CNV", "A", "3,0", CardError("no address"), CardError("timeout"), None, "3,1"]
        with self.assertRaises(CardError):
            self.backend.recover_data(card, "eid", "A")
        self.assertEqual(card.command.call_args_list[-2].args[0], "AT+QNETDEVCTL=1,3,1")

    def test_recovery_repeats_a_failed_dial(self):
        card = Mock(current="A")
        card.command.side_effect = ["-CNV", "A", "3,0", CardError("no address"), None,
                                    CardError("busy"), CardError("busy"), None, "3,1"]
        with patch("esim_backend.time.sleep"):
            self.backend.recover_data(card, "eid", "A")
        self.assertEqual(card.command.call_args_list[-2].args[0], "AT+QNETDEVCTL=1,3,1")


class ModemReportTest(unittest.TestCase):
    def test_assigned_address_overrides_disconnected_flag(self):
        for replies, expected in (
                (["3,0", "192.0.2.5,255.255.255.0,192.0.2.1"], (3, True)),
                (["3,1", "0.0.0.0,0.0.0.0"], (3, False)),
                (["3,0", CardError("no address")], (3, False)),
                (["3,1", CardError("unsupported")], (3, True)),
                (["2,0"], (2, False))):
            card = Mock()
            card.command.side_effect = replies
            self.assertEqual(cellular_status(card), expected)

    def test_signal_reports_known_levels_only(self):
        for reply, expected in (
                ("99,99,255,255,21,50,68,48,255", "信号 4G -91 dBm / 5G -109 dBm"),
                ("99,99,255,255,21,20,255,255,255", "信号 4G -121 dBm，偏弱"),
                ("99,99,255,255,255,255", ""), ("bad", "")):
            card = Mock()
            card.command.return_value = reply
            self.assertEqual(signal_text(card), expected)
        card.command.side_effect = CardError("unsupported")
        self.assertEqual(signal_text(card), "")
