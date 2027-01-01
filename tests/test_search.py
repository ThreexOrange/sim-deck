import itertools
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import serial

from discovery import (CardEntry, Endpoint, Probe, RetryNote, check_data, modem_status, module_drops,
                       probe_cellular, restart_module, search_modem)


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


class RestartTest(unittest.TestCase):
    def setUp(self):
        self.ports = self.enterContext(patch("discovery.module_ports", return_value={"COM42"}))
        self.serial = self.enterContext(patch("discovery.serial.Serial"))
        self.enterContext(patch("discovery.time.sleep"))
        self.enterContext(patch("discovery.time.monotonic", side_effect=itertools.count(0, 0.5)))
        self.link = MagicMock()
        self.link.__enter__.return_value = self.link
        self.serial.return_value = self.link

    def test_reboots_only_the_detected_module(self):
        self.link.read.return_value = b"\r\nOK\r\n"
        self.assertTrue(restart_module())
        self.assertEqual(self.serial.call_args.args[0], "COM42")
        self.link.write.assert_called_once_with(b"AT+CFUN=1,1\r")

    def test_waits_for_a_port_that_comes_and_goes(self):
        self.ports.side_effect = [set(), {"COM42"}, {"COM42"}]
        self.link.read.return_value = b"\r\nOK\r\n"
        self.serial.side_effect = [serial.SerialException("gone"), self.link]
        self.assertTrue(restart_module())

    def test_no_replay_on_lost_ack_or_multiple_devices(self):
        self.link.read.side_effect = serial.SerialException("rebooting")
        self.assertFalse(restart_module(3))
        self.link.write.assert_called_once()
        self.ports.return_value = {"COM1", "COM2"}
        self.assertFalse(restart_module(3))
        self.link.write.assert_called_once()

    def test_no_module_or_refusal_is_reported(self):
        self.link.read.return_value = b"\r\nERROR\r\n"
        self.assertFalse(restart_module(3))
        self.ports.return_value = set()
        self.assertFalse(restart_module(3))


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
        self.enterContext(patch("discovery.signal_text", return_value="信号 4G -91 dBm"))
        self.registered = self.enterContext(patch("discovery.registered", return_value=True))
        self.set_data = self.enterContext(patch("discovery.set_cellular"))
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
        self.status.side_effect = [(3, False)] * 11 + [(3, False), (3, True)]
        self.probe.side_effect = [Probe(False)] * 5 + [Probe(True, "连接耗时 150 毫秒")]
        message = self.check()
        self.assertIn("可达", message)
        self.assertIn("150 毫秒", message)
        self.assertIn("-91 dBm", message)
        self.engine.recover_data.assert_called_once()

    def test_automatic_dial_in_progress_is_not_restarted(self):
        self.status.side_effect = [(3, False), (3, False), (3, True)]
        self.probe.return_value = Probe(True)
        self.assertIn("可达", self.check())
        self.engine.recover_data.assert_not_called()

    def test_slow_registration_is_never_interrupted(self):
        self.status.side_effect = [(3, False)] * 45 + [(3, True)]
        self.registered.side_effect = [False] * 40 + [True] * 10
        self.probe.return_value = Probe(True)
        self.assertIn("可达", self.check())
        self.engine.recover_data.assert_not_called()

    def test_no_network_does_not_redial(self):
        self.status.return_value = (3, False)
        self.registered.return_value = False
        self.probe.return_value = None
        self.assertIn("尚未注册", self.check())
        self.engine.recover_data.assert_not_called()

    def test_unfinished_redial_is_completed(self):
        self.status.side_effect = [(0, False), (3, True)]
        self.probe.return_value = Probe(True)
        self.assertIn("可达", self.check())
        self.set_data.assert_called_once()

    def test_working_site_prevents_redial(self):
        self.status.return_value = (3, False)
        self.probe.return_value = Probe(True)
        self.assertIn("可达", self.check())
        self.engine.recover_data.assert_not_called()

    def test_refresh_is_read_only(self):
        for state in ((3, False), (3, True)):
            self.status.return_value = state
            self.probe.return_value = Probe(False, "连接超时")
            with patch("discovery.module_ports", return_value={"COM42"}):
                modem_status(self.engine, [self.modem], Mock())
        self.engine.recover_data.assert_not_called()
        self.probe.assert_called_once()

    def test_dial_failure_is_not_online(self):
        self.status.return_value = (3, False)
        self.probe.return_value = None
        self.assertIn("未拨通", self.check())
        self.engine.recover_data.assert_called_once()

    def test_failed_probe_never_resets_live_session(self):
        self.status.return_value = (3, True)
        self.probe.return_value = Probe(False, "连接超时")
        message = self.check()
        self.assertIsInstance(message, RetryNote)
        self.assertIn("无法访问", message)
        self.assertIn("连接超时", message)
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
        run.return_value = Mock(returncode=0, stdout=b"192.0.2.10 401 0.010 0.160")
        self.assertEqual(probe_cellular(), (True, "连接耗时 150 毫秒"))
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("--interface")+1], "192.0.2.10")
        self.assertEqual(args[args.index("--noproxy")+1], "*")
        run.return_value.stdout = b"192.0.2.11 200 0 0"
        self.assertFalse(probe_cellular().reached)
        run.return_value.stdout = b"192.0.2.10 000 0 0"
        self.assertFalse(probe_cellular().reached)

    @patch.object(Path, "is_file", return_value=True)
    @patch.object(Path, "read_text", return_value='{"source":"192.0.2.10","host":"example.org"}')
    @patch("discovery.subprocess.run")
    def test_failure_names_the_cause(self, run, read, exists):
        for code, text in ((28, "超时"), (45, "源地址"), (6, "域名"), (99, "99")):
            run.return_value = Mock(returncode=code, stdout=b"")
            reached, detail = probe_cellular()
            self.assertFalse(reached)
            self.assertIn(text, detail)
