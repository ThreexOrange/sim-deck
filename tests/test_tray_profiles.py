import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import background
from cellular import Choice, Radio, menu_rows
from discovery import CardEntry, Endpoint, restart_module
from esim_backend import CardError
from sim_deck import Deck


class TrayProfiles(unittest.TestCase):
    def setUp(self):
        self.card = CardEntry(Endpoint("at", "COM42", "Test"), eid="one", iccid="A", profiles=[
            {"profileState": "enabled", "iccid": "A"}, {"profileState": "disabled", "iccid": "B"}])
        self.radio = Radio(self.card, True, True, (("4G", -93), ("5G", -106)))
        self.names = {"A": "主卡", "B": "旅行卡"}

    def entries(self, radio, busy=False):
        rows = menu_rows(radio, self.names, "已连接", "101 ms", busy)
        return {row[0]: row[1:] for row in rows if row}

    def test_signal_and_latency(self):
        self.assertEqual(self.radio.bars, 2)
        self.assertIn("101 ms", next(iter(self.entries(self.radio))))
        for db, count in [(-120, 1), (-110, 2), (-100, 3), (-90, 4)]:
            self.assertEqual(Radio(levels=(("4G", db),)).bars, count)
        self.assertEqual(Radio().bars, 0)

    def test_menu_current_off_and_switch(self):
        rows = self.entries(self.radio)
        self.assertEqual(rows["主卡"], (None, True))
        self.assertEqual(rows["旅行卡"][0], Choice("one", "A", True, "B", True))
        self.assertEqual(rows["关闭蜂窝数据"][0], Choice("one", "A", True, "A", False))
        self.assertIsNone(self.entries(self.radio, busy=True)["旅行卡"][0])
        off = replace(self.radio, enabled=False)
        self.assertTrue(self.entries(off)["主卡"][0].valid(off))
        self.assertEqual(self.entries(off)["关闭蜂窝数据"], (None, True))

    def test_old_menu_rejected_after_state_changes(self):
        choice = self.entries(self.radio)["旅行卡"][0]
        self.assertTrue(choice.valid(self.radio))
        stale = [Radio(), replace(self.radio, enabled=False),
                 replace(self.radio, card=replace(self.card, eid="other")),
                 replace(self.radio, card=replace(self.card, profiles=self.card.profiles[:1]))]
        for radio in stale:
            self.assertFalse(choice.valid(radio))

    def test_cancel_stops_before_accessing_port(self):
        d = Mock(switching=False, manual_dialog=False, restarting=False, maintaining=False,
                 ending=False, scanning=False, details=None, radio=self.radio)
        d.names.return_value = self.names
        with patch("sim_deck.messagebox.askyesno", return_value=False) as ask, patch("sim_deck.threading.Thread") as t:
            Deck.choose(d, self.entries(self.radio)["旅行卡"][0])
            ask.assert_called_once()
            t.assert_not_called()
            self.assertFalse(d.manual_dialog)

    def test_native_menu_maps_frozen_selection(self):
        tray = object.__new__(background.Tray)
        tray.rows = menu_rows(self.radio, self.names, "已连接", "101 ms")
        tray.user = Mock()
        tray.on_action = Mock()
        def click(*args):
            index = next(i for i, row in enumerate(tray.rows, 1) if row and row[0] == "旅行卡")
            tray.rows = ()
            return index
        tray.user.TrackPopupMenu.side_effect = click
        tray.menu(1)
        tray.on_action.assert_called_once_with(Choice("one", "A", True, "B", True))


class StartupTest(unittest.TestCase):
    def test_boot_claim_only_once(self):
        with tempfile.TemporaryDirectory() as folder, patch("background.winreg.OpenKey"), \
                patch("background.winreg.QueryValueEx", side_effect=[(10, 4), (10, 4), (11, 4)]):
            self.assertEqual([background.claim_boot(Path(folder)) for _ in range(3)], [True, False, True])

    @patch("sim_deck.claim_boot", return_value=True)
    def test_manual_launch_never_runs_signin_restart(self, claim):
        d = Mock(boot=False, keep_running=True)
        d.engine.state.power = {}
        Deck.start_up(d)
        claim.assert_not_called()
        d.open_module.assert_not_called()
        d.boot = True
        Deck.start_up(d)
        d.open_module.assert_called_once()

    @patch("discovery.module_ports", return_value={"COM42"})
    @patch("discovery.AtLink")
    def test_verified_reboot_bounded_after_port_loss(self, link, ports):
        device = MagicMock()
        link.return_value.__enter__.return_value = device
        device.command.side_effect = ["-CNV", CardError("gone")]
        self.assertFalse(restart_module(3, verify=True))
        self.assertEqual([c.args[0] for c in device.command.call_args_list], ["AT+CGMM", "AT+CFUN=1,1"])
