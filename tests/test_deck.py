import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cellular import Radio
from discovery import CardEntry, Endpoint, Probe, RetryNote
from sim_deck import Deck, QUIET_TICKS
from manager import Manager


class QuietRefreshTest(unittest.TestCase):
    port = Endpoint("at", "COM42", "USB AT Port")
    card = CardEntry(port, iccid="A")

    def skip(self, endpoints=None, cards=None, skipped=0):
        endpoints = [self.port] if endpoints is None else endpoints
        deck = SimpleNamespace(skipped=skipped, endpoints=[self.port])
        return Deck.can_skip(deck, endpoints, [self.card] if cards is None else cards)

    def test_only_unchanged_and_complete_modem_reads_are_skipped(self):
        self.assertTrue(self.skip())
        self.assertFalse(self.skip(skipped=QUIET_TICKS))
        self.assertFalse(self.skip(cards=[]))
        self.assertFalse(self.skip(cards=[CardEntry(self.port, state="SIM 尚未就绪")]))
        self.assertFalse(self.skip(endpoints=[]))
        self.assertFalse(self.skip(endpoints=[self.port, Endpoint("pcsc", "reader", "Reader")]))


class RestartButtonTest(unittest.TestCase):
    def deck(self, **state):
        values = dict(scanning=False, restarting=False, switching=False, ending=False, details=None, root=Mock(), events=Mock(), buttons=())
        deck = Mock(spec=Deck)
        for name, value in {**values, **state}.items():
            setattr(deck, name, value)
        return deck

    @patch("sim_deck.threading.Thread")
    @patch("sim_deck.messagebox.askyesno", return_value=True)
    def test_never_starts_during_other_modem_work(self, ask, thread):
        for state in ({"scanning": True}, {"restarting": True}, {"details": object()}):
            Deck.restart(self.deck(**state))
        ask.assert_not_called()
        thread.assert_not_called()

    @patch("sim_deck.threading.Thread")
    def test_requires_confirmation(self, thread):
        with patch("sim_deck.messagebox.askyesno", return_value=False):
            Deck.restart(self.deck())
        thread.assert_not_called()
        with patch("sim_deck.messagebox.askyesno", return_value=True):
            Deck.restart(self.deck())
        thread.assert_called_once()

    def test_result_returns_to_the_normal_state(self):
        deck = self.deck(restarting=True)
        Deck.restarted(deck, "未能连上")
        self.assertFalse(deck.restarting)
        deck.opened.assert_called_once_with("未能连上")


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.deck = Mock(spec=Deck)
        self.deck.root, self.deck.events = Mock(), Mock()
        for name in ("search_label", "summary", "items"):
            setattr(self.deck, name, Mock())
        self.deck.generation = 1
        self.deck.deferred = None
        self.deck.radio = Radio()
        self.deck.buttons = ()
        self.deck.cards = []
        self.deck.recheck = self.deck.drop_warning = False
        self.deck.scanning = self.deck.probing = True

    def deliver(self, kind, payload):
        if kind == "result":
            payload = (*payload, Radio())
        if kind == "probe":
            payload = (self.deck.generation, payload)
        self.deck.events.get_nowait.return_value = (kind, payload)
        Deck.poll(self.deck)

    @patch("sim_deck.log")
    def test_failure_is_rechecked_until_site_answers(self, log):
        self.deliver("result", ([], RetryNote("暂时无法访问")))
        self.assertTrue(self.deck.recheck)
        self.deliver("probe", Probe(False, "连接超时"))
        self.assertTrue(self.deck.recheck)
        self.deck.show_status.reset_mock()
        self.deliver("probe", Probe(True, "连接耗时 150 毫秒"))
        self.assertFalse(self.deck.recheck)
        self.assertIn("已恢复", log.call_args.args[1])
        self.assertTrue(self.deck.probe.reached)

    def test_late_probe_does_not_replace_a_newer_result(self):
        self.deliver("result", ([], "蜂窝数据开关已关闭。"))
        self.deck.show_status.reset_mock()
        self.deck.generation += 1
        self.deck.events.get_nowait.return_value = ("probe", (1, Probe(True)))
        Deck.poll(self.deck)
        self.deck.show_status.assert_not_called()

    @patch("sim_deck.threading.Thread")
    def test_recheck_never_overlaps_a_scan_or_another_probe(self, thread):
        self.deck.recheck = True
        for scanning, probing in ((True, False), (False, True)):
            self.deck.scanning, self.deck.probing = scanning, probing
            Deck.recheck_site(self.deck)
        thread.assert_not_called()
        self.deck.scanning = self.deck.probing = False
        Deck.recheck_site(self.deck)
        thread.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class DetailRenderTest(unittest.TestCase):
    def setUp(self):
        self.card = CardEntry(Endpoint("at", "COM42", "AT"), eid="eid", iccid="A",
                              profiles=[{"iccid": "A", "profileState": "enabled"}])

    @patch("sim_deck.Manager")
    def test_open_uses_matching_inventory_without_second_read(self, manager):
        d = Mock(autoscan=True, scanning=False, restarting=False, manual_dialog=False,
                 switching=False, in_settings=False, ending=False, details=None)
        d.radio = Radio(self.card, True, True)
        view = Deck.open_detail(d, self.card)
        view.refresh.assert_not_called()
        view.show_profiles.assert_called_once_with(("eid", self.card.profiles))
        self.assertTrue(view.cellular and view.data_enabled)
        d.details = None
        d.radio = Radio()
        Deck.open_detail(d, self.card)
        view.refresh.assert_called_once()

    def test_same_refresh_keeps_rows_and_selection(self):
        m = Mock(busy=False, eid="eid", profiles=self.card.profiles, cellular=True,
                 data_enabled=True, selected_id="A")
        Manager.refresh(m)
        finish = m.start.call_args.args[2]
        finish((("eid", self.card.profiles), True, True))
        m.clear_rows.assert_not_called()
        m.show_profiles.assert_not_called()
        finish((("eid", self.card.profiles), True, False))
        m.show_profiles.assert_called_once_with(("eid", self.card.profiles), "A")

    @patch("manager.messagebox.showwarning")
    def test_failed_read_invalidates_old_rows(self, warning):
        m = Mock(busy=True, reading=True, eid="eid", profiles=self.card.profiles,
                 cellular=True, data_enabled=True)
        Manager.finished(m, None, None, OSError())
        self.assertIsNone(m.eid)
        self.assertIsNone(m.data_enabled)
        m.clear_rows.assert_called_once()
