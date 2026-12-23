import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from discovery import CardEntry, Endpoint, check_data, module_drops, probe_cellular, search_modem


class ModemSearchTest(unittest.TestCase):
    modem = CardEntry(Endpoint("at", "COM42", "USB AT Port"), eid="8" * 32)
    reader = CardEntry(Endpoint("pcsc", "reader", "USB Reader"), eid="9" * 32)

    def setUp(self):
        self.ports = self.enterContext(patch("discovery.module_ports", return_value={"COM42"}))
        self.data = self.enterContext(patch("discovery.check_data", return_value="COM42"))
        self.drops = self.enterContext(patch("discovery.module_drops", return_value=set()))

    @patch("discovery.time.sleep")
    @patch("discovery.scan_hardware", return_value=31)
    @patch("discovery.inventory")
    def test_repeated_new_disconnects_after_restart(self, inventory, scan, sleep):
        inventory.return_value = []
        self.drops.side_effect = [{"1", "2"}, {"1", "2"}, {"1", "2", "3"}, {"2", "3", "4"}]
        progress = Mock()
        _, message = search_modem(None, (), progress)
        self.assertIn("断开 3 次", message)
        self.assertIn("已请求重启", progress.call_args.args[0])
        self.data.assert_not_called()

    @patch("discovery.time.sleep")
    @patch("discovery.time.monotonic", side_effect=[0, 1, 5, 8, 11])
    @patch("discovery.scan_hardware", return_value=29)
    @patch("discovery.inventory")
    def test_same_com_after_new_removal_restarts_stability_timer(self, inventory, scan, clock, sleep):
        inventory.return_value = [self.modem]
        self.drops.side_effect = [set(), set(), set(), {"1"}, {"1"}, {"1"}]
        search_modem(None, (), Mock())
        self.assertEqual(inventory.call_count, 5)

    @patch("discovery.scan_hardware", return_value=23)
    @patch("discovery.inventory")
    def test_readable_modem_still_checks_network(self, inventory, scan):
        inventory.return_value = [self.modem]
        cards, _ = search_modem(None, (), Mock())
        self.assertEqual(cards, [self.modem])
        scan.assert_called_once()
        self.data.assert_called_once()

    @patch("discovery.scan_hardware", return_value=30)
    @patch("discovery.inventory")
    def test_disabled_adapter_not_hidden_by_readable_card(self, inventory, scan):
        inventory.return_value = [self.modem]
        cards, note = search_modem(None, (), Mock())
        self.assertEqual(cards, [self.modem])
        self.assertIn("Remote NDIS", note)
        self.data.assert_not_called()

    @patch("discovery.time.sleep")
    @patch("discovery.scan_hardware", return_value=23)
    @patch("discovery.inventory")
    def test_other_at_device_cannot_mask_modem(self, inventory, scan, sleep):
        other = CardEntry(Endpoint("at", "COM11", "Other"))
        inventory.side_effect = [[other], [other], [other, self.modem]]
        search_modem(None, (), Mock())
        self.assertEqual(self.data.call_args.args[1], self.modem)

    @patch("discovery.time.sleep")
    @patch("discovery.scan_hardware", return_value=0)
    @patch("discovery.inventory")
    def test_reader_does_not_mask_delayed_modem(self, inventory, scan, sleep):
        inventory.side_effect = [[self.reader], [self.reader], [self.reader, self.modem]]
        cards, message = search_modem(None, ("COM42",), Mock())
        self.assertEqual(cards, [self.reader, self.modem])
        self.assertIn("COM42", message)
        scan.assert_called_once()
        inventory.assert_called_with(None, ("COM42",))

    @patch("discovery.scan_hardware", return_value=28)
    @patch("discovery.inventory")
    def test_cancel_keeps_reader_and_does_not_retry(self, inventory, scan):
        inventory.return_value = [self.reader]
        cards, message = search_modem(None, (), Mock())
        self.assertEqual(cards, [self.reader])
        self.assertIn("取消", message)
        scan.assert_called_once()

    @patch("discovery.time.sleep")
    @patch("discovery.time.monotonic", side_effect=[0, 2, 5, 8, 10, 24])
    @patch("discovery.scan_hardware", return_value=29)
    @patch("discovery.inventory")
    def test_transient_reappearance_is_not_success(self, inventory, scan, clock, sleep):
        inventory.side_effect = [[], [self.modem], [], [self.modem], [], []]
        cards, message = search_modem(None, (), Mock())
        self.assertEqual(cards, [])
        self.assertIn("无法稳定读取", message)
        scan.assert_called_once()

    @patch("discovery.time.sleep")
    @patch("discovery.time.monotonic", side_effect=[0, 3, 6, 9])
    @patch("discovery.scan_hardware", return_value=29)
    @patch("discovery.inventory")
    def test_recovered_card_must_remain_present(self, inventory, scan, clock, sleep):
        inventory.side_effect = [[], [self.modem], [self.modem], [self.modem]]
        cards, message = search_modem(None, (), Mock())
        self.assertEqual(cards, [self.modem])
        self.assertIn("COM42", message)
        self.assertEqual(inventory.call_count, 4)


class DropTest(unittest.TestCase):
    @patch("discovery.subprocess.run")
    def test_only_counts_matching_usb_parent(self, run):
        def event(record, device):
            return (f"<Event><System><EventRecordID>{record}</EventRecordID></System>"
                    f"<EventData><Data Name='DeviceInstanceId'>{device}</Data></EventData></Event>")
        root = r"USB\VID_2C7C&amp;PID_0900"
        events = [event(1, root + r"\TEST"), event(2, root + r"&amp;MI_04\TEST"),
                  event(3, r"USB\OTHER\TEST"), event(4, root + r"\TEST")]
        run.return_value.stdout = ("<Events xmlns='urn:test'>" + "".join(events) + "</Events>").encode("utf-16")
        self.assertEqual(module_drops(), {"1", "4"})
        run.return_value.stdout = b"broken"
        self.assertFalse(module_drops())


class ConnectionTest(unittest.TestCase):
    def setUp(self):
        self.modem = CardEntry(Endpoint("at", "COM42", "USB AT Port"), eid="eid", iccid="A")
        self.engine = Mock()
        self.enterContext(patch("discovery.time.sleep"))
        self.enterContext(patch.object(Endpoint, "open"))
        self.enterContext(patch("discovery.supports_cellular_switch", return_value=True))
        self.status = self.enterContext(patch("discovery.cellular_status"))
        self.probe = self.enterContext(patch("discovery.probe_cellular"))

    def check(self):
        return check_data(self.engine, self.modem, Mock())

    def test_off_stays_off(self):
        self.status.return_value = (2, False)
        self.assertIn("关闭", self.check())
        self.engine.recover_data.assert_not_called()
        self.probe.assert_not_called()

    def test_disconnected_retries_once_and_waits_for_dhcp(self):
        self.status.side_effect = [(3, False), (3, False), (3, True)]
        self.probe.side_effect = [False, True]
        self.assertIn("可达", self.check())
        self.engine.recover_data.assert_called_once()
        self.assertEqual(self.probe.call_count, 2)

    def test_dial_failure_is_not_online(self):
        self.status.return_value = (3, False)
        self.assertIn("未拨通", self.check())
        self.engine.recover_data.assert_called_once()
        self.probe.assert_not_called()

    def test_failed_probe_never_resets_live_session(self):
        self.status.return_value = (3, True)
        self.probe.return_value = False
        self.assertIn("无法访问", self.check())
        self.engine.recover_data.assert_not_called()

    def test_unconfigured_probe_never_claims_internet(self):
        self.status.return_value = (3, True)
        self.probe.return_value = None
        self.assertIn("未检测外网", self.check())


class ProbeTest(unittest.TestCase):
    @patch.object(Path, "is_file", return_value=True)
    @patch.object(Path, "read_text", return_value='{"source":"192.0.2.10","host":"example.org"}')
    @patch("discovery.subprocess.run")
    def test_no_proxy_or_fallback_and_auth_error_is_reachable(self, run, read, exists):
        run.return_value = Mock(returncode=0, stdout=b"192.0.2.10 401")
        self.assertTrue(probe_cellular())
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("--interface")+1], "192.0.2.10")
        self.assertEqual(args[args.index("--noproxy")+1], "*")
        run.return_value.stdout = b"192.0.2.11 200"
        self.assertFalse(probe_cellular())
        run.return_value.stdout = b"192.0.2.10 000"
        self.assertFalse(probe_cellular())
